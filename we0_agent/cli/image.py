"""Image generation CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command
from we0_agent.core.we0.image.service import ImageService


@click.group()
def image() -> None:
    """Generate or edit images with configured providers."""


@image.command("models")
@we0_async_command()
async def image_models() -> str:
    """List enabled image-generation models."""

    return ImageService.format_model_list()


@image.command("generate")
@we0_async_command()
@click.argument("prompt")
@click.option("--model", "model_selector", default=None, help="Image model id or alias.")
@click.option("--provider", "provider_id", default=None, help="Provider id override.")
@click.option("--output", "output_path", default=None, help="Optional output image path.")
@click.option(
    "--reference",
    "reference_paths",
    multiple=True,
    help="Optional reference image path. Repeats are allowed.",
)
async def image_generate(
    prompt: str,
    model_selector: str | None,
    provider_id: str | None,
    output_path: str | None,
    reference_paths: tuple[str, ...],
) -> str:
    """Generate one image."""

    artifact = await ImageService.generate(
        prompt,
        model_selector=model_selector,
        provider_id=provider_id,
        output_path=output_path,
        reference_paths=tuple(str(path) for path in reference_paths),
    )
    return artifact.path


@image.command("edit")
@we0_async_command()
@click.argument("source_path")
@click.argument("prompt")
@click.option("--model", "model_selector", default=None, help="Image model id or alias.")
@click.option("--provider", "provider_id", default=None, help="Provider id override.")
@click.option("--output", "output_path", default=None, help="Optional output image path.")
async def image_edit_command(
    source_path: str,
    prompt: str,
    model_selector: str | None,
    provider_id: str | None,
    output_path: str | None,
) -> str:
    """Edit one existing image."""

    artifact = await ImageService.generate(
        prompt,
        model_selector=model_selector,
        provider_id=provider_id,
        output_path=output_path,
        reference_paths=(source_path,),
    )
    return artifact.path
