"""Shared CLI runtime helpers — lightweight, no heavy deps."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from functools import wraps
from pathlib import Path
from typing import Optional, ParamSpec

import click

from we0_agent.core.we0.config.we0_init import ensure_we0_config

P = ParamSpec("P")


class We0CliRuntime:
    """Shared runtime helpers for we0 CLI commands."""

    @staticmethod
    def run(coro: Coroutine[object, object, None]) -> None:
        asyncio.run(coro)

    @staticmethod
    def ensure_ready() -> None:
        ensure_we0_config()

    @staticmethod
    def format_lines(pairs: Sequence[tuple[str, object]]) -> str:
        return "\n".join(f"{key}={value}" for key, value in pairs)

    @classmethod
    def invoke(
            cls,
            handler: Callable[[], Awaitable[Optional[str]]],
            *,
            ensure_config: bool = True,
    ) -> None:
        async def _run() -> None:
            if ensure_config:
                cls.ensure_ready()
            result = await handler()
            if result is not None:
                click.echo(result)

        cls.run(_run())

    @classmethod
    def invoke_project(
            cls,
            project_dir: str,
            handler: Callable[[], Awaitable[Optional[str]]],
            *,
            ensure_config: bool = True,
    ) -> None:
        async def _run() -> None:
            if ensure_config:
                cls.ensure_ready()
            from we0_agent.core.project.bootstrap import instance_bootstrap
            from we0_agent.core.project.instance import Instance

            resolved_dir = str(Path(project_dir).expanduser().resolve())
            result = await Instance.provide(resolved_dir, handler, init=instance_bootstrap)
            if result is not None:
                click.echo(result)

        cls.run(_run())


def we0_async_command(*, ensure_config: bool = True) -> Callable[
    [Callable[P, Awaitable[Optional[str]]]], Callable[P, None]]:
    """Wrap async click handlers with shared we0 config bootstrap."""

    def decorator(func: Callable[P, Awaitable[Optional[str]]]) -> Callable[P, None]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
            We0CliRuntime.invoke(lambda: func(*args, **kwargs), ensure_config=ensure_config)

        return wrapper

    return decorator
