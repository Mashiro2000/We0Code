"""Profile-scoped heartbeat internal thread registry."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class HeartbeatThreadEntry(BaseModel):
    project_id: str
    project_dir: str
    session_id: str
    title: str = "💓 Heartbeat"
    updated_at: str


class HeartbeatThreadDocument(BaseModel):
    threads: dict[str, HeartbeatThreadEntry] = Field(default_factory=dict)


class HeartbeatThreadStorage:
    """Persist project -> internal heartbeat session mapping per profile."""

    PATH: Path | None = None

    @classmethod
    def path(cls) -> Path:
        if cls.PATH is not None:
            return cls.PATH
        return Path(Constants.PathConstants.we0_config_path) / ".heartbeat-threads.json"

    @classmethod
    def read_sync(cls) -> HeartbeatThreadDocument:
        path = cls.path()
        if not path.is_file():
            return HeartbeatThreadDocument()
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            return HeartbeatThreadDocument()
        if not raw:
            return HeartbeatThreadDocument()
        try:
            return HeartbeatThreadDocument.model_validate_json(raw)
        except Exception:
            return HeartbeatThreadDocument()

    @classmethod
    async def read(cls) -> HeartbeatThreadDocument:
        path = cls.path()
        if not path.is_file():
            return HeartbeatThreadDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = (await handle.read()).strip()
        if not raw:
            return HeartbeatThreadDocument()
        try:
            return HeartbeatThreadDocument.model_validate_json(raw)
        except Exception:
            return HeartbeatThreadDocument()

    @classmethod
    async def write(cls, document: HeartbeatThreadDocument) -> HeartbeatThreadDocument:
        path = cls.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

    @classmethod
    async def get(cls, project_id: str) -> HeartbeatThreadEntry | None:
        return (await cls.read()).threads.get(project_id)

    @classmethod
    async def put(
            cls,
            *,
            project_id: str,
            project_dir: str,
            session_id: str,
            title: str = "💓 Heartbeat",
    ) -> HeartbeatThreadEntry:
        document = await cls.read()
        entry = HeartbeatThreadEntry(
            project_id=project_id,
            project_dir=project_dir,
            session_id=session_id,
            title=title,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        document.threads[project_id] = entry
        await cls.write(document)
        return entry
