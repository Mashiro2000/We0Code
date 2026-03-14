"""
Cron Scheduler —

核心循环：每秒 tick，idle 时 fire，fire 后入队分发。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from time import time
from typing import Dict, Optional, Set

from loguru import logger

from we0_agent.core.background.cron_dispatcher import CronPrompt, cron_dispatcher
from we0_agent.core.session.cron import CronSession
from we0_agent.core.session.status import SessionStatus
from we0_agent.core.storage.cron_storage import CronStorageState

TICK_INTERVAL_S = 1.0


class CronScheduler:
    """Per-session cron scheduler。

    每个 session 创建一个实例，随 session 生命周期启停。
    """

    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self._next_fire_times: Dict[str, float] = {}  # task_id → ms timestamp
        self._deleting: Set[str] = set()  # 正在异步删除中的 task IDs
        self._task: Optional[asyncio.Task] = None
        self._stopped = False

    # ── Lifecycle ──────────────────────────────────────────────────────

    def start(self) -> None:
        """启动 scheduler"""
        self._stopped = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
            logger.info(f"[CronScheduler] started for session={self._session_id}")

    def stop(self) -> None:
        """停止 scheduler"""
        self._stopped = True
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        self._next_fire_times.clear()
        logger.info(f"[CronScheduler] stopped for session={self._session_id}")

    # ── Main loop ─────────────────────────────────────────────────────

    async def _run(self) -> None:
        """Background task: tick every second."""
        # Startup: check for missed one-shot tasks
        await self._check_missed()

        while not self._stopped:
            try:
                await asyncio.sleep(TICK_INTERVAL_S)
                if self._stopped:
                    break
                await self._tick()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception(f"[CronScheduler] tick error session={self._session_id}")

    # ── Tick ────────────────────────────────────────

    async def _tick(self) -> None:
        status = SessionStatus.get(self._session_id)
        if status.type == "busy":
            return

        now_ms = time() * 1000
        all_tasks = await CronStorageState.get_all_tasks(self._session_id)

        if not all_tasks:
            self._next_fire_times.clear()
            return

        seen: Set[str] = set()

        for task in all_tasks:
            seen.add(task.id)
            if task.id in self._deleting:
                continue

            # 计算或获取 next fire time
            fire_time = self._next_fire_times.get(task.id)
            if fire_time is None:
                if task.recurring:
                    fire_time = CronSession.recurring_jittered_fire_time(
                        task.cron, task.created_at, task.id
                    ) or float("inf")
                else:
                    fire_time = CronSession.one_shot_jittered_fire_time(
                        task.cron, task.created_at, task.id
                    ) or float("inf")
                self._next_fire_times[task.id] = fire_time
                logger.debug(
                    f"[CronScheduler] scheduled {task.id} for "
                    f"{'never' if fire_time == float('inf') else fire_time}"
                )

            # Not yet time
            if now_ms < fire_time:
                continue

            # FIRE!
            logger.info(
                f"[CronScheduler] firing {task.id}"
                f"{' (recurring)' if task.recurring else ''}"
            )
            await cron_dispatcher.push_or_resume(
                self._session_id,
                CronPrompt(task_id=task.id, prompt=task.prompt, recurring=bool(task.recurring)),
            )

            # Post-fire logic
            aged = CronSession.is_recurring_task_aged(task, now_ms)

            if task.recurring and not aged:
                # Reschedule
                next_time = CronSession.recurring_jittered_fire_time(
                    task.cron, now_ms, task.id
                ) or float("inf")
                self._next_fire_times[task.id] = next_time
            else:
                # Delete (one-shot, or recurring aged out)
                if aged:
                    age_hours = int((now_ms - task.created_at) / 1000 / 60 / 60)
                    logger.info(
                        f"[CronScheduler] recurring task {task.id} aged out "
                        f"({age_hours}h since creation), deleting after final fire"
                    )
                self._deleting.add(task.id)
                self._next_fire_times.pop(task.id, None)
                try:
                    await CronStorageState.delete_tasks(self._session_id, [task.id])
                except Exception:
                    logger.exception(f"[CronScheduler] failed to delete task {task.id}")
                finally:
                    self._deleting.discard(task.id)

        # Garbage-collect stale entries
        if not seen:
            self._next_fire_times.clear()
            return
        for task_id in list(self._next_fire_times.keys()):
            if task_id not in seen:
                del self._next_fire_times[task_id]

    # ── Missed task detection ─────────────

    async def _check_missed(self) -> None:
        """启动时检测错过的 one-shot tasks"""
        try:
            all_tasks = await CronStorageState.get_all_tasks(self._session_id)
            now_ms = time() * 1000
            missed = [
                t for t in CronSession.get_missed_tasks(all_tasks, now_ms)
                if not t.recurring
            ]
            if not missed:
                return

            logger.info(f"[CronScheduler] found {len(missed)} missed one-shot task(s)")

            notification = self._build_missed_notification(missed)
            await cron_dispatcher.push_or_resume(
                self._session_id,
                CronPrompt(task_id="missed", prompt=notification, recurring=False),
            )

            # 清理已 miss 的 tasks
            await CronStorageState.delete_tasks(
                self._session_id, [t.id for t in missed]
            )
        except Exception:
            logger.exception(f"[CronScheduler] _check_missed error")

    @staticmethod
    def _build_missed_notification(tasks: list) -> str:

        plural = len(tasks) > 1
        msg = (
            f"The following one-shot scheduled task{'s were' if plural else ' was'} "
            f"missed while Claude was not running. "
            f"{'They have' if plural else 'It has'} already been removed from storage.\n"
            f"Do NOT execute {'these prompts' if plural else 'this prompt'} yet. "
            f"First use the AskUserQuestion tool to ask whether to run "
            f"{'each one' if plural else 'it'} now. Only execute if the user confirms.\n\n"
        )
        for t in tasks:
            created = datetime.fromtimestamp(t.created_at / 1000).strftime("%Y-%m-%d %H:%M:%S")
            schedule = CronSession.human_schedule(t.cron)
            msg += f"[{schedule}, created {created}]\n```\n{t.prompt}\n```\n\n"
        return msg

    # ── Utility ────────────────────────────────────────────────────────

    def get_next_fire_time(self) -> Optional[float]:
        """返回最近的 fire time（ms），无则 None"""
        if not self._next_fire_times:
            return None
        min_time = min(self._next_fire_times.values())
        return None if min_time == float("inf") else min_time


class CronSchedulerManager:
    """Scheduler 注册表 — 按 session_id 管理 CronScheduler 生命周期。"""

    _schedulers: Dict[str, CronScheduler] = {}

    @classmethod
    def get_or_create(cls, session_id: str) -> CronScheduler:
        """获取或创建 session 的 scheduler"""
        if session_id not in cls._schedulers:
            cls._schedulers[session_id] = CronScheduler(session_id)
        return cls._schedulers[session_id]

    @classmethod
    def stop(cls, session_id: str) -> None:
        """停止并移除 session 的 scheduler"""
        scheduler = cls._schedulers.pop(session_id, None)
        if scheduler:
            scheduler.stop()

    @classmethod
    def stop_all(cls) -> None:
        """停止所有 scheduler（shutdown 时调用）"""
        for scheduler in cls._schedulers.values():
            scheduler.stop()
        cls._schedulers.clear()
