"""Selfie CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import alma_async_command


@click.group()
def selfie() -> None:
    """Manage Alma selfie generation and album state."""


@selfie.command("take")
@alma_async_command()
@click.argument("prompt")
@click.option("--nsfw", is_flag=True, default=False, help="Reserved flag for future backend routing.")
@click.option("--output", "output_path", default=None, help="Optional output image path.")
async def selfie_take(prompt: str, nsfw: bool, output_path: str | None) -> str:
    """Generate one placeholder selfie image."""
    from we0_agent.core.selfie.service import SelfieService

    try:
        artifact = await SelfieService.take(prompt, nsfw=nsfw, output_path=output_path)
        return artifact.path
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("save")
@alma_async_command()
@click.argument("path")
async def selfie_save(path: str) -> str:
    """Save an approved selfie into the album."""
    from we0_agent.core.selfie.service import SelfieService

    try:
        return await SelfieService.save(path)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("list")
@alma_async_command()
async def selfie_list() -> str | None:
    """List saved selfie album paths."""
    from we0_agent.core.selfie.service import SelfieService

    items = await SelfieService.list_album()
    return "\n".join(items) if items else None


@selfie.command("latest")
@alma_async_command()
async def selfie_latest() -> str:
    """Return the latest saved selfie path."""
    from we0_agent.core.selfie.service import SelfieService

    latest = await SelfieService.latest_album()
    if latest is None:
        raise click.ClickException("selfie album is empty")
    return latest


@selfie.command("count")
@alma_async_command()
async def selfie_count() -> str:
    """Count saved selfies in the album."""
    from we0_agent.core.selfie.service import SelfieService

    return str(await SelfieService.count_album())
