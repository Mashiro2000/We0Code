"""Reflection CLI commands."""

from __future__ import annotations

import sys
from pathlib import Path

import aiofiles
import click

from we0_agent.cli._runtime import we0_async_command
from we0_agent.core.we0.reflection.service import ReflectionService


class ReflectionCliInputLoader:
    @staticmethod
    def source_count(
            *,
            content: str | None,
            from_file: str | None,
            use_stdin: bool,
    ) -> int:
        return sum([
            bool(content and content.strip()),
            bool(from_file and from_file.strip()),
            bool(use_stdin),
        ])

    @staticmethod
    async def load(
            *,
            content: str | None,
            from_file: str | None,
            use_stdin: bool,
    ) -> str:
        provided_sources = ReflectionCliInputLoader.source_count(
            content=content,
            from_file=from_file,
            use_stdin=use_stdin,
        )
        if provided_sources != 1:
            raise click.ClickException("provide exactly one of raw content, --from-file, or --stdin")

        if content and content.strip():
            return content
        if from_file and from_file.strip():
            path = Path(from_file).expanduser().resolve()
            if not path.is_file():
                raise click.ClickException(f"reflection source file not found: {path}")
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                return await handle.read()
        return sys.stdin.read()


@click.group()
def reflection() -> None:
    """Manage We0 diary/self-reflection state."""


@reflection.command("status")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_status(target_date: str | None) -> str:
    """Show reflection status for a date."""

    return (await ReflectionService.status(target_date)).render()


@reflection.command("context")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_context(target_date: str | None) -> str:
    """Render the full reflection context for a date."""

    return (await ReflectionService.context(target_date)).render()


@reflection.command("show")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_show(target_date: str | None) -> str:
    """Show the diary note for a date."""

    return (await ReflectionService.show(target_date)) or "(empty)"


@reflection.command("write")
@we0_async_command()
@click.argument("target_date", required=False)
@click.argument("content", required=False)
@click.option("--from-file", default=None, help="Read diary content from a markdown file.")
@click.option("--stdin", "use_stdin", is_flag=True, default=False, help="Read diary content from stdin.")
async def reflection_write(
        target_date: str | None,
        content: str | None,
        from_file: str | None,
        use_stdin: bool,
) -> str:
    """Write the diary note for a date."""

    loaded_content = await ReflectionCliInputLoader.load(
        content=content,
        from_file=from_file,
        use_stdin=use_stdin,
    )
    path = await ReflectionService.write(target_date, loaded_content)
    return path.as_posix()


@reflection.command("one-shot")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_one_shot(target_date: str | None) -> str:
    """Render the official reflection flow plus bundled context for one date."""

    return (await ReflectionService.one_shot(target_date)).render()


@reflection.command("close-soul")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_close_soul(target_date: str | None) -> str:
    """Explicitly close the soul-growth step when no real trait emerged."""

    return (await ReflectionService.close_soul(target_date)).render()


@reflection.command("close-memory")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_close_memory(target_date: str | None) -> str:
    """Explicitly close the long-term memory step when nothing deserves durable memory."""

    return (await ReflectionService.close_memory(target_date)).render()


@reflection.command("close-skill")
@we0_async_command()
@click.argument("target_date", required=False)
async def reflection_close_skill(target_date: str | None) -> str:
    """Explicitly close the skill-capture step when no reusable workflow emerged."""

    return (await ReflectionService.close_skill(target_date)).render()
