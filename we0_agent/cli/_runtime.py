"""Shared CLI runtime helpers — lightweight, no heavy deps."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from functools import wraps
from pathlib import Path
from typing import Optional, ParamSpec

import click

from we0_agent.core.config.alma_init import ensure_alma_config

P = ParamSpec("P")


class AlmaCliRuntime:
    """Shared runtime helpers for Alma-style CLI commands."""

    @staticmethod
    def run(coro: Coroutine[object, object, None]) -> None:
        asyncio.run(coro)

    @staticmethod
    def ensure_ready() -> None:
        ensure_alma_config()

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


def alma_async_command(*, ensure_config: bool = True) -> Callable[
    [Callable[P, Awaitable[Optional[str]]]], Callable[P, None]]:
    """Wrap async click handlers with shared Alma config bootstrap."""

    def decorator(func: Callable[P, Awaitable[Optional[str]]]) -> Callable[P, None]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
            AlmaCliRuntime.invoke(lambda: func(*args, **kwargs), ensure_config=ensure_config)

        return wrapper

    return decorator
