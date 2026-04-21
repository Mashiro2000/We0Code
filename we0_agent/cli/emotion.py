"""Emotion, fatigue, sleep/wake/rest CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime


@click.group()
def emotion() -> None:
    """Manage We0 emotion state."""


@emotion.command("status")
@we0_async_command()
async def emotion_status() -> str:
    """Show current base emotion and fatigue."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    base = await EmotionStorage.read_base()
    fatigue = await EmotionStorage.get_fatigue_status()
    return We0CliRuntime.format_lines([
        ("mood", base.mood),
        ("energy", base.energy),
        ("valence", base.valence),
        ("description", base.description or "(empty)"),
        ("fatigue", fatigue.fatigue),
        ("fatigue_level", fatigue.level),
        ("manual_sleep", str(fatigue.data.manual_sleep).lower()),
        ("manual_wake", str(fatigue.data.manual_wake).lower()),
        ("message_count", fatigue.data.message_count),
    ])


@emotion.command("set-base")
@we0_async_command()
@click.argument("mood")
@click.argument("energy", type=int)
@click.argument("valence", type=int)
@click.argument("reason", required=False, default="")
async def emotion_set_base(mood: str, energy: int, valence: int, reason: str) -> str:
    """Update base emotion."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionData, EmotionStorage

    await EmotionStorage.write_base(EmotionData(
        mood=mood,
        energy=energy,
        valence=valence,
        description=reason,
    ))
    return "ok"


@emotion.command("set-context")
@we0_async_command()
@click.argument("context_key")
@click.argument("mood")
@click.argument("valence", type=int)
@click.argument("trigger", required=False, default="")
async def emotion_set_context(context_key: str, mood: str, valence: int, trigger: str) -> str:
    """Update one chat-scoped context emotion."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionData, EmotionStorage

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
@we0_async_command()
@click.argument("context_key")
async def emotion_clear_context(context_key: str) -> str:
    """Remove one chat-scoped context emotion."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    deleted = await EmotionStorage.delete_context(context_key)
    return "ok" if deleted else "not_found"


# --- Standalone commands registered on root cli via lazy_subcommands ---

@click.command("fatigue")
@we0_async_command()
async def fatigue_status() -> str:
    """Show fatigue state."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    fatigue = await EmotionStorage.get_fatigue_status()
    return We0CliRuntime.format_lines([
        ("fatigue", fatigue.fatigue),
        ("level", fatigue.level),
        ("manual_sleep", str(fatigue.data.manual_sleep).lower()),
        ("manual_wake", str(fatigue.data.manual_wake).lower()),
        ("message_count", fatigue.data.message_count),
        ("is_night", str(fatigue.is_night).lower()),
    ])


@click.command("sleep")
@we0_async_command()
async def sleep_cmd() -> str:
    """Enter manual sleep mode."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    await EmotionStorage.sleep_now()
    return "ok"


@click.command("wake")
@we0_async_command()
async def wake_cmd() -> str:
    """Exit manual sleep mode."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    await EmotionStorage.wake_now()
    return "ok"


@click.command("rest")
@we0_async_command()
async def rest_cmd() -> str:
    """Fully recover fatigue."""
    from we0_agent.core.we0.storage.emotion_storage import EmotionStorage

    await EmotionStorage.rest_now()
    return "ok"
