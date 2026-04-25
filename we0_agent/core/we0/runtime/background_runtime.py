from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Coroutine

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.we0.cron.service import We0CronService
from we0_agent.core.we0.heartbeat.service import HeartbeatService

GroupStatusCallback = Callable[[], list[dict[str, Any]]]
ClearSkippedCallback = Callable[[str], None]
SendMessageCallback = Callable[[str, str], Coroutine[Any, Any, None]]


@dataclass(slots=True, frozen=True)
class We0BackgroundRuntimeHooks:
    group_status: GroupStatusCallback
    clear_group_skipped: ClearSkippedCallback
    send_to_telegram: SendMessageCallback | None = None


class We0BackgroundRuntime:
    """Same-process detached background owner for IM heartbeat + cron."""

    _instances: ClassVar[dict[tuple[str, str], "We0BackgroundRuntime"]] = {}
    _SUPERVISOR_INTERVAL_SECONDS: ClassVar[float] = 5.0

    def __init__(self, *, project_dir: str) -> None:
        self._project_dir = str(Path(project_dir).expanduser().resolve())
        self._lock = asyncio.Lock()
        self._started = False
        self._supervisor_task: asyncio.Task[None] | None = None
        self._latest_session_id: str | None = None
        self._latest_hooks: We0BackgroundRuntimeHooks | None = None

    async def ensure_started(
            self,
            *,
            session_id: str | None,
            hooks: We0BackgroundRuntimeHooks,
    ) -> None:
        self._latest_session_id = session_id
        self._latest_hooks = hooks
        await self._ensure_services_once(session_id=session_id, hooks=hooks)
        self._ensure_supervisor()

    async def _ensure_services_once(
            self,
            *,
            session_id: str | None,
            hooks: We0BackgroundRuntimeHooks,
    ) -> None:
        from we0_agent.core.project.bootstrap import instance_bootstrap
        from we0_agent.core.storage import db as storage_db

        async with self._lock:
            async def _run() -> None:
                heartbeat = HeartbeatService.get_or_create(
                    project_dir=self._project_dir,
                    session_id=session_id,
                )
                cron = We0CronService.get_or_create(project_dir=self._project_dir)
                heartbeat.set_get_group_status(hooks.group_status)
                heartbeat.set_clear_group_skipped(hooks.clear_group_skipped)
                heartbeat.set_send_to_telegram(hooks.send_to_telegram)
                heartbeat_healthy = heartbeat.running or not heartbeat.enabled
                if self._started and heartbeat_healthy and cron.running:
                    return
                await storage_db.init()
                heartbeat.start()
                cron.start()
                if self._started:
                    return
                self._started = True
                logger.info("[We0Background] started detached runtime for {}", self._project_dir)

            await Instance.provide(self._project_dir, _run, init=instance_bootstrap)

    def _ensure_supervisor(self) -> None:
        if self._supervisor_task is not None and not self._supervisor_task.done():
            return
        self._supervisor_task = asyncio.create_task(self._supervisor_loop())

    async def _supervisor_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._SUPERVISOR_INTERVAL_SECONDS)
                await self._supervise_once()
        except asyncio.CancelledError:
            return

    async def _supervise_once(self) -> None:
        hooks = self._latest_hooks
        if hooks is None:
            return
        await self._ensure_services_once(
            session_id=self._latest_session_id,
            hooks=hooks,
        )

    async def restart(
            self,
            *,
            session_id: str | None,
            hooks: We0BackgroundRuntimeHooks,
    ) -> None:
        self.stop()
        await self.ensure_started(session_id=session_id, hooks=hooks)

    def stop(self) -> None:
        if self._supervisor_task is not None and not self._supervisor_task.done():
            self._supervisor_task.cancel()
        self._supervisor_task = None
        self._latest_session_id = None
        self._latest_hooks = None
        if not self._started:
            HeartbeatService.stop_for_project(self._project_dir)
            We0CronService.stop_for_project(self._project_dir)
            return
        HeartbeatService.stop_for_project(self._project_dir)
        We0CronService.stop_for_project(self._project_dir)
        self._started = False
        logger.info("[We0Background] stopped detached runtime for {}", self._project_dir)

    @property
    def started(self) -> bool:
        return self._started

    @classmethod
    def get_or_create(cls, *, project_dir: str) -> "We0BackgroundRuntime":
        key = cls._instance_key(project_dir)
        if key not in cls._instances:
            cls._instances[key] = cls(project_dir=project_dir)
        return cls._instances[key]

    @staticmethod
    def _instance_key(project_dir: str) -> tuple[str, str]:
        return (
            str(Path(project_dir).expanduser().resolve()),
            Constants.PathConstants.we0_profile_name,
        )

    @classmethod
    def stop_for_project(cls, project_dir: str) -> None:
        key = cls._instance_key(project_dir)
        runtime = cls._instances.pop(key, None)
        if runtime is None:
            HeartbeatService.stop_for_project(project_dir)
            We0CronService.stop_for_project(project_dir)
            return
        runtime.stop()
