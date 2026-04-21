"""Music generation CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command
from we0_agent.core.we0.music.service import We0MusicService


@click.group()
def sing() -> None:
    """Generate songs with Gemini Lyria 3."""


@sing.command("models")
@we0_async_command()
async def sing_models() -> str:
    """List enabled Gemini music-generation models."""
    return We0MusicService.format_model_list()


@sing.command("generate")
@we0_async_command()
@click.argument("prompt")
@click.option("--model", "model_selector", default=None, help="Optional model selector: clip, pro, or full model id.")
@click.option("--lyrics", default=None, help="Optional lyrics with [verse]/[chorus] structure.")
@click.option("--duration", "duration_seconds", default=60, type=int, show_default=True, help="Audio duration in seconds.")
@click.option("--instrumental", is_flag=True, help="Generate without vocals.")
async def sing_generate(
    prompt: str,
    model_selector: str | None,
    lyrics: str | None,
    duration_seconds: int,
    instrumental: bool,
) -> str:
    """Generate one song."""
    artifact = await We0MusicService.generate(
        prompt,
        model_selector=model_selector,
        lyrics=lyrics,
        duration_seconds=duration_seconds,
        instrumental=instrumental,
    )
    return artifact.path
