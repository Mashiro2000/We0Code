"""Video understanding CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command
from we0_agent.core.we0.video.service import VideoAnalysisService


@click.group()
def video() -> None:
    """Analyze videos with configured Gemini providers."""


@video.command("models")
@we0_async_command()
async def video_models() -> str:
    """List enabled Gemini video-analysis models."""

    return VideoAnalysisService.format_model_list()


@video.command("analyze")
@we0_async_command()
@click.argument("source_path")
@click.argument("prompt")
@click.option("--model", "model_selector", default=None, help="Video model id or selector.")
@click.option("--provider", "provider_id", default=None, help="Provider id override.")
async def video_analyze(
        source_path: str,
        prompt: str,
        model_selector: str | None,
        provider_id: str | None,
) -> str:
    """Analyze one video/audio file with Gemini native multimodal understanding."""

    result = await VideoAnalysisService.analyze(
        source_path,
        prompt,
        model_selector=model_selector,
        provider_id=provider_id,
    )
    return result.render()
