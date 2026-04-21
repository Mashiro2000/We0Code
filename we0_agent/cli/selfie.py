"""Selfie CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command
from we0_agent.core.we0.selfie.service import SelfieService


@click.group()
def selfie() -> None:
    """Manage We0 selfie generation and album state."""


@selfie.command("take")
@we0_async_command()
@click.argument("prompt")
@click.option("--model", "model_selector", default=None, help="Image model id or alias.")
@click.option("--provider", "provider_id", default=None, help="Provider id override.")
@click.option("--output", "output_path", default=None, help="Optional output image path.")
async def selfie_take(
    prompt: str,
    model_selector: str | None,
    provider_id: str | None,
    output_path: str | None,
) -> str:
    """Generate one selfie image."""

    try:
        artifact = await SelfieService.take(
            prompt,
            model_selector=model_selector,
            provider_id=provider_id,
            output_path=output_path,
        )
        return artifact.path
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("save")
@we0_async_command()
@click.argument("path")
async def selfie_save(path: str) -> str:
    """Save an approved selfie into the album."""

    try:
        return await SelfieService.save(path)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("list")
@we0_async_command()
async def selfie_list() -> str | None:
    """List saved selfie album paths."""

    items = await SelfieService.list_album()
    return "\n".join(items) if items else None


@selfie.command("latest")
@we0_async_command()
async def selfie_latest() -> str:
    """Return the latest saved selfie path."""

    latest = await SelfieService.latest_album()
    if latest is None:
        raise click.ClickException("selfie album is empty")
    return latest


@selfie.command("count")
@we0_async_command()
async def selfie_count() -> str:
    """Count saved selfies in the album."""

    return str(await SelfieService.count_album())
