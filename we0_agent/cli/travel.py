"""Travel CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import alma_async_command, AlmaCliRuntime


@click.group()
def travel() -> None:
    """Manage Alma travel state."""


@travel.command("status")
@alma_async_command()
async def travel_status() -> str:
    """Show current travel status."""
    from we0_agent.core.storage.travel_storage import TravelStorage

    status = await TravelStorage.read_status()
    return AlmaCliRuntime.format_lines([
        ("traveling", str(status.traveling).lower()),
        ("destination", status.destination or "(none)"),
        ("day", status.day),
        ("budget", status.budget),
        ("mood", status.mood),
        ("departed_at", status.departed_at or "(none)"),
        ("events", len(status.events)),
    ])


@travel.command("go")
@alma_async_command()
@click.argument("destination")
@click.option("--budget", default=5000, type=int, show_default=True)
async def travel_go(destination: str, budget: int) -> str:
    """Start a new trip."""
    from we0_agent.core.storage.travel_storage import TravelStorage

    await TravelStorage.go(destination, budget)
    return "ok"


@travel.command("event")
@alma_async_command()
@click.argument("summary")
async def travel_event(summary: str) -> str:
    """Append a travel event."""
    from we0_agent.core.storage.travel_storage import TravelStorage

    await TravelStorage.add_event(summary)
    return "ok"


@travel.command("advance")
@alma_async_command()
async def travel_advance() -> str:
    """Advance travel to the next day."""
    from we0_agent.core.storage.travel_storage import TravelStorage

    await TravelStorage.advance_day()
    return "ok"


@travel.command("home")
@alma_async_command()
async def travel_home() -> str:
    """Finish the current trip."""
    from we0_agent.core.storage.travel_storage import TravelStorage

    await TravelStorage.go_home()
    return "ok"
