"""Emotion, fatigue, sleep/wake/rest CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import alma_async_command, AlmaCliRuntime


@click.group()
def emotion() -> None:
    """Manage Alma emotion state."""


@emotion.command("status")
@alma_async_command()
async def emotion_status() -> str:
    """Show current base emotion and fatigue."""
    from we0_agent.core.storage.emotion_storage import EmotionStorage

    base = await EmotionStorage.read_base()
    fatigue = await EmotionStorage.read_fatigue()
    return AlmaCliRuntime.format_lines([
        ("mood", base.mood),
        ("energy", base.energy),
        ("valence", base.valence),
        ("description", base.description or "(empty)"),
        ("fatigue", fatigue.fatigue),
        ("manual_sleep", str(fatigue.manual_sleep).lower()),
    ])


@emotion.command("set-base")
@alma_async_command()
@click.argument("mood")
@click.argument("energy", type=int)
@click.argument("valence", type=int)
@click.argument("reason", required=False, default="")
async def emotion_set_base(mood: str, energy: int, valence: int, reason: str) -> str:
    """Update base emotion."""
    from we0_agent.core.storage.emotion_storage import EmotionData, EmotionStorage

    await EmotionStorage.write_base(EmotionData(
        mood=mood,
        energy=energy,
        valence=valence,
        description=reason,
    ))
    return "ok"


@emotion.command("set-context")
@alma_async_command()
@click.argument("context_key")
@click.argument("mood")
@click.argument("valence", type=int)
@click.argument("trigger", required=False, default="")
async def emotion_set_context(context_key: str, mood: str, valence: int, trigger: str) -> str:
    """Update one chat-scoped context emotion."""
    from we0_agent.core.storage.emotion_storage import EmotionData, EmotionStorage

    await EmotionStorage.write_context(
        context_key,
        EmotionData(
            mood=mood,
            energy=5,
            valence=valence,
            description=trigger,
        ),
    )
    return "ok"


@emotion.command("clear-context")
@alma_async_command()
@click.argument("context_key")
async def emotion_clear_context(context_key: str) -> str:
    """Remove one chat-scoped context emotion."""
    from we0_agent.core.storage.emotion_storage import EmotionStorage

    deleted = await EmotionStorage.delete_context(context_key)
    return "ok" if deleted else "not_found"


# --- Standalone commands registered on root cli via lazy_subcommands ---

@click.command("fatigue")
@alma_async_command()
async def fatigue_status() -> str:
    """Show fatigue state."""
    from we0_agent.core.storage.emotion_storage import EmotionStorage

    fatigue = await EmotionStorage.read_fatigue()
    return AlmaCliRuntime.format_lines([
        ("fatigue", fatigue.fatigue),
        ("manual_sleep", str(fatigue.manual_sleep).lower()),
    ])


@click.command("sleep")
@alma_async_command()
async def sleep_cmd() -> str:
    """Enter manual sleep mode."""
    from we0_agent.core.storage.emotion_storage import EmotionStorage, FatigueData

    fatigue = await EmotionStorage.read_fatigue()
    await EmotionStorage.write_fatigue(FatigueData(
        fatigue=max(fatigue.fatigue, 75),
        manual_sleep=True,
    ))
    return "ok"


@click.command("wake")
@alma_async_command()
async def wake_cmd() -> str:
    """Exit manual sleep mode."""
    from we0_agent.core.storage.emotion_storage import EmotionStorage, FatigueData

    fatigue = await EmotionStorage.read_fatigue()
    await EmotionStorage.write_fatigue(FatigueData(
        fatigue=fatigue.fatigue,
        manual_sleep=False,
    ))
    return "ok"


@click.command("rest")
@alma_async_command()
async def rest_cmd() -> str:
    """Fully recover fatigue."""
    from we0_agent.core.storage.emotion_storage import FatigueData, EmotionStorage

    await EmotionStorage.write_fatigue(FatigueData(fatigue=0, manual_sleep=False))
    return "ok"
