"""Cron storage — session-level isolation following TaskStorageState / TodoStorageState pattern

Dual-track storage:
  Track 1 — In-memory session tasks keyed by session_id (non-durable, die with session)
  Track 2 — File-backed tasks in sessions/<session_id>/crons.json (durable)

Original TS functions (minified → readable):
  lgT  → add_session_task
  AN_  → get_session_tasks
  HN_  → remove_session_tasks
  Ml_  → read_scheduled_tasks
  hU7  → write_scheduled_tasks
  yCT  → has_scheduled_tasks_sync
  ZU7  → create_task
  Gl_  → delete_tasks
  PG_  → get_all_tasks
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from time import time
from typing import Dict, List, Optional

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.cron import CronTask
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.path_resolver.path_resolver import PathResolver
from we0_agent.core.session.cron import CronSession
from we0_agent.core.utils.lock import Lock

# ── Constants ──────────────────────────────────────────────────────────

MAX_JOBS = 50  # IU7


class CronStorageState:
    """Cron storage state — session-level isolation following TaskStorageState pattern.

    Track 1: _session_tasks[session_id] → in-memory list
    Track 2: sessions/<session_id>/crons.json → file-backed
    """

    _base_dir: Optional[Path] = None
    _default_base_dir: Optional[Path] = None
    _session_tasks: Dict[str, List[CronTask]] = {}

    @staticmethod
    def _configured_base_dir() -> Path:
        return ProjectPathResolver.current(Constants.PathConstants.We0clawDir).sessions_dir

    @classmethod
    async def _cron_path(cls, session_id: str) -> Path:
        return PathResolver.scoped_path(
            await cls.get_base_dir(),
            session_id,
            item_id="crons",
            suffix="json",
        )

    # ── Base dir (lazy init) ───────────────────────────────────────────

    @classmethod
    async def get_base_dir(cls) -> Path:
        resolved = PathResolver.resolve_contextual_base_dir(
            configured_base_dir_factory=cls._configured_base_dir,
            current_base_dir=cls._base_dir,
            default_base_dir=cls._default_base_dir,
        )
        cls._base_dir = resolved.base_dir
        cls._default_base_dir = resolved.default_base_dir
        return cls._base_dir

    # ── Track 1: In-memory session tasks ───────────────────────────────

    @classmethod
    def add_session_task(cls, session_id: str, task: CronTask) -> None:
        """lgT — push to in-memory array for this session."""
        cls._session_tasks.setdefault(session_id, []).append(task)

    @classmethod
    def get_session_tasks(cls, session_id: str) -> List[CronTask]:
        """AN_ — return current session tasks (copy)."""
        return list(cls._session_tasks.get(session_id, []))

    @classmethod
    def remove_session_tasks(cls, session_id: str, ids: List[str]) -> int:
        """HN_ — remove by ids from session, return count removed."""
        tasks = cls._session_tasks.get(session_id)
        if not tasks:
            return 0
        id_set = set(ids)
        before = len(tasks)
        cls._session_tasks[session_id] = [t for t in tasks if t.id not in id_set]
        return before - len(cls._session_tasks[session_id])

    @classmethod
    def clear_session_tasks(cls, session_id: str) -> None:
        """Reset session tasks for a given session (shutdown / testing)."""
        cls._session_tasks.pop(session_id, None)

    # ── Track 2: File-backed tasks ─────────────────────────────────────

    @classmethod
    async def read(cls, session_id: str) -> List[CronTask]:
        """Ml_ — read & validate sessions/<session_id>/crons.json."""
        filepath = await cls._cron_path(session_id)

        try:
            async with await Lock.read(filepath.as_posix()):
                async with aiofiles.open(filepath, "r", encoding="utf-8") as f:
                    raw = await f.read()
        except (FileNotFoundError, PermissionError):
            return []

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(f"[CronStorage] malformed JSON in {filepath}")
            return []

        if not isinstance(data, list):
            return []

        valid: List[CronTask] = []
        for item in data:
            try:
                task = CronTask.model_validate(item)
            except Exception:
                logger.debug(f"[CronStorage] skipping malformed task: {item}")
                continue
            if not CronSession.parse_cron(task.cron):
                logger.debug(f"[CronStorage] skipping task {task.id} with invalid cron '{task.cron}'")
                continue
            valid.append(task)
        return valid

    @classmethod
    async def write(cls, session_id: str, tasks: List[CronTask]) -> None:
        """hU7 — write tasks to sessions/<session_id>/crons.json.

        Strips ``durable`` field before writing (matching TS behaviour).
        """
        filepath = await cls._cron_path(session_id)
        filepath.parent.mkdir(parents=True, exist_ok=True)

        data = [t.model_dump(exclude_none=True) for t in tasks]
        content = json.dumps(data, indent=2, ensure_ascii=False)

        async with await Lock.write(filepath.as_posix()):
            async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
                await f.write(content)

    @classmethod
    async def remove(cls, session_id: str) -> None:
        """Remove storage file for a session."""
        filepath = await cls._cron_path(session_id)
        try:
            os.unlink(filepath)
        except FileNotFoundError:
            pass

    # ── Combined operations ────────────────────────────────────────────

    @classmethod
    async def create_task(
            cls,
            session_id: str,
            cron: str,
            prompt: str,
            recurring: bool,
            durable: bool,
    ) -> str:
        """ZU7 — create a new cron task. Returns the 8-char job ID."""
        job_id = uuid.uuid4().hex[:8]
        task = CronTask(
            id=job_id,
            cron=cron,
            prompt=prompt,
            created_at=time() * 1000,  # milliseconds, matching TS Date.now()
            recurring=True if recurring else None,
        )

        if not durable:
            cls.add_session_task(session_id, task)
            return job_id

        # Durable: read → append → write
        tasks = await cls.read(session_id)
        tasks.append(task)
        await cls.write(session_id, tasks)
        return job_id

    @classmethod
    async def delete_tasks(
            cls,
            session_id: str,
            ids: List[str],
    ) -> None:
        """Gl_ — delete tasks by IDs from both tracks."""
        if not ids:
            return

        # Try session track first
        if cls.remove_session_tasks(session_id, ids) == len(ids):
            return  # all were session tasks

        # Also remove from file
        id_set = set(ids)
        tasks = await cls.read(session_id)
        remaining = [t for t in tasks if t.id not in id_set]
        if len(remaining) == len(tasks):
            return  # nothing to remove from file
        await cls.write(session_id, remaining)

    @classmethod
    async def get_all_tasks(cls, session_id: str) -> List[CronTask]:
        """PG_ — merge durable (file) + session (memory) tasks."""
        file_tasks = await cls.read(session_id)
        session = cls.get_session_tasks(session_id)
        return [*file_tasks, *session]
