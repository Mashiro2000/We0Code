from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

from loguru import logger


class BackgroundTaskTracker:
    """Track IM background tasks and emit actionable failure logs."""

    @staticmethod
    def spawn(
            coro: Awaitable[Any],
            *,
            tasks: set[asyncio.Task[Any]],
            scope: str,
            name: str | None = None,
    ) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        if name is not None:
            task.set_name(name)
        return BackgroundTaskTracker.track(task, tasks=tasks, scope=scope)

    @staticmethod
    def track(
            task: asyncio.Task[Any],
            *,
            tasks: set[asyncio.Task[Any]],
            scope: str,
    ) -> asyncio.Task[Any]:
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        task.add_done_callback(
            lambda done: BackgroundTaskTracker._log_failure(done, scope=scope)
        )
        return task

    @staticmethod
    def _log_failure(task: asyncio.Task[Any], *, scope: str) -> None:
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error is None:
            return

        task_name = task.get_name() or "unnamed"
        logger.opt(exception=error).error(
            "{} background task failed (task={}, type={})",
            scope,
            task_name,
            type(error).__name__,
        )
