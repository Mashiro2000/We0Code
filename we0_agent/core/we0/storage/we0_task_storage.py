"""We0 task storage for We0-style ongoing work cards."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiofiles

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.we0_tasks import (
    We0Task,
    We0TaskDocument,
    We0TaskStatus,
)
from we0_agent.core.utils.lock import Lock

_MISSING = object()


class We0TaskStorage:
    """Read/write helpers for the we0 tasks.json file."""

    PATH: Path | None = None

    @classmethod
    def path(cls) -> Path:
        if cls.PATH is not None:
            return cls.PATH
        return Path(Constants.PathConstants.we0_tasks_path)

    @classmethod
    def read_sync(cls) -> We0TaskDocument:
        path = cls.path()
        if not path.is_file():
            return We0TaskDocument()
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return We0TaskDocument()
        if not raw.strip():
            return We0TaskDocument()
        try:
            return We0TaskDocument.model_validate_json(raw)
        except Exception:
            return We0TaskDocument()

    @classmethod
    async def read(cls) -> We0TaskDocument:
        path = cls.path()
        if not path.is_file():
            return We0TaskDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = await handle.read()
        if not raw.strip():
            return We0TaskDocument()
        try:
            return We0TaskDocument.model_validate_json(raw)
        except Exception:
            return We0TaskDocument()

    @classmethod
    async def write(cls, document: We0TaskDocument) -> We0TaskDocument:
        path = cls.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(by_alias=True, indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

    @classmethod
    async def list_tasks(cls) -> list[We0Task]:
        return (await cls.read()).tasks

    @classmethod
    def list_tasks_sync(cls) -> list[We0Task]:
        return cls.read_sync().tasks

    @classmethod
    async def get(cls, task_id: str) -> We0Task | None:
        for task in await cls.list_tasks():
            if task.id == task_id:
                return task
        return None

    @classmethod
    async def add(cls, title: str) -> We0Task:
        normalized_title = " ".join((title or "").split()).strip()
        if not normalized_title:
            raise ValueError("title cannot be empty")

        document = await cls.read()
        task = We0Task(
            id=cls._next_id({item.id for item in document.tasks}),
            title=normalized_title,
        )
        document.tasks.append(task)
        await cls.write(document)
        return task

    @classmethod
    async def update(
            cls,
            task_id: str,
            *,
            title: str | None = None,
            steps: list[str] | None = None,
            current_step: int | None = None,
            status: We0TaskStatus | None = None,
            thread: str | None | object = _MISSING,
    ) -> We0Task | None:
        document = await cls.read()
        for index, task in enumerate(document.tasks):
            if task.id != task_id:
                continue

            updated = task.model_copy(deep=True)
            if title is not None:
                normalized_title = " ".join(title.split()).strip()
                if not normalized_title:
                    raise ValueError("title cannot be empty")
                updated.title = normalized_title
            if steps is not None:
                updated.steps = [step for step in (" ".join(step.split()).strip() for step in steps) if step]
                if not updated.steps:
                    updated.current_step = 0
                else:
                    updated.current_step = min(max(updated.current_step, 0), len(updated.steps) - 1)
            if current_step is not None:
                if current_step < 0:
                    raise ValueError("current step must be >= 0")
                if updated.steps:
                    updated.current_step = min(current_step, len(updated.steps) - 1)
                else:
                    updated.current_step = current_step
            if status is not None:
                updated.status = status
            if thread is not _MISSING:
                updated.thread = (str(thread).strip() or None) if thread is not None else None

            updated.updated_at = datetime.now(timezone.utc).isoformat()
            document.tasks[index] = updated
            await cls.write(document)
            return updated
        return None

    @classmethod
    async def mark_done(cls, task_id: str) -> We0Task | None:
        return await cls.update(task_id, status="done")

    @classmethod
    async def delete(cls, task_id: str) -> bool:
        document = await cls.read()
        remaining = [task for task in document.tasks if task.id != task_id]
        if len(remaining) == len(document.tasks):
            return False
        document.tasks = remaining
        await cls.write(document)
        return True

    @staticmethod
    def _next_id(existing_ids: set[str]) -> str:
        while True:
            candidate = f"t{uuid.uuid4().hex[:5]}"
            if candidate not in existing_ids:
                return candidate
