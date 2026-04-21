"""Thread archive helpers for conversation-history memory."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

import aiofiles
from pydantic import BaseModel
from sqlmodel import col, select

from we0_agent.core.we0.memory.query_normalizer import MemoryQueryNormalizer
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage.db import get_session
from we0_agent.core.storage.schema import SessionRow


class ThreadArchiveMatch(BaseModel):
    path: str
    line_number: int
    line: str


class ThreadArchiveService:
    """Archive chat threads to markdown and grep them."""

    _STATE_FILE = ".archive-state.json"
    _TITLE_SANITIZER = re.compile(r'[/\\\\:*?"<>|]+')
    _SYSTEM_PREFIX_RE = re.compile(r"^\[System:.*?\]\s*", re.DOTALL)

    @classmethod
    def archive_dir(cls) -> Path:
        return Path(Instance.directory()) / "threads"

    @classmethod
    def state_path(cls) -> Path:
        return cls.archive_dir() / cls._STATE_FILE

    @classmethod
    async def archive_all(cls) -> int:
        cls.archive_dir().mkdir(parents=True, exist_ok=True)
        count = 0
        async for db in get_session():
            rows = (await db.execute(
                select(SessionRow).order_by(col(SessionRow.time_created).asc(), col(SessionRow.id).asc())
            )).scalars().all()
            for row in rows:
                if row.title.startswith("⏰ Cron:") or row.is_incognito:
                    continue
                archived = await cls._archive_session(row)
                count += 1 if archived else 0
            break

        await cls._write_state({"lastArchiveTime": int(datetime.now(timezone.utc).timestamp() * 1000)})
        return count

    @classmethod
    async def grep(cls, keyword: str, *, limit: int = 20) -> List[ThreadArchiveMatch]:
        archive_dir = cls.archive_dir()
        if not archive_dir.exists():
            return []

        pattern = keyword.lower()
        normalized_pattern = cls._normalize_cjk_query(pattern)
        matches: List[ThreadArchiveMatch] = []
        for path in sorted(archive_dir.glob("*.md")):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                for index, line in enumerate(await handle.readlines(), start=1):
                    lowered_line = line.lower()
                    normalized_line = cls._normalize_cjk_query(lowered_line)
                    if pattern in lowered_line or normalized_pattern in normalized_line:
                        matches.append(ThreadArchiveMatch(
                            path=path.as_posix(),
                            line_number=index,
                            line=line.rstrip(),
                        ))
                        if len(matches) >= limit:
                            return matches
        return matches

    @classmethod
    async def _archive_session(cls, row: SessionRow) -> bool:
        messages = await Session.stream_messages(row.id)
        if not messages:
            return False

        lines: List[str] = []
        title = cls._sanitize_title(row.title or "Untitled")
        lines.append("---")
        lines.append(f"threadId: {row.id}")
        lines.append(f'title: "{title.replace("\"", "\\\"")}"')
        lines.append(f"createdAt: {cls._format_frontmatter_time(row.time_created)}")
        lines.append(f"updatedAt: {cls._format_frontmatter_time(row.time_updated)}")
        lines.append(f"model: {await cls._resolve_model(row.id)}")
        lines.append(f"messageCount: {len(messages)}")
        lines.append("---")
        lines.append("")

        for message in messages:
            role = cls._role_label(message)
            body = cls._message_text(message)
            if not body:
                continue
            lines.append(f"## {role} ({cls._format_message_time(message.info.time.created)})")
            lines.append("")
            lines.append(body)
            lines.append("")

        if len(lines) <= 8:
            return False

        filename = f"{cls._format_date_prefix(row.time_created)}_{title[:60].strip().replace(' ', '_')}.md"
        path = cls.archive_dir() / filename
        async with aiofiles.open(path, "w", encoding="utf-8") as handle:
            await handle.write("\n".join(lines))
        return True

    @classmethod
    async def _resolve_model(cls, session_id: str) -> str:
        try:
            model = await Session.get_last_model(session_id)
        except Exception:
            return "unknown"
        return model.model_id or "unknown"

    @classmethod
    def _message_text(cls, message: MessageWithParts) -> str:
        texts = [
            part.text.strip()
            for part in message.parts
            if isinstance(part, TextPart) and part.text.strip()
        ]
        if not texts:
            return ""
        body = "\n".join(texts).strip()
        return cls._SYSTEM_PREFIX_RE.sub("", body).strip()

    @staticmethod
    def _role_label(message: MessageWithParts) -> str:
        if isinstance(message.info, UserMessage):
            return "User"
        if isinstance(message.info, AssistantMessage):
            return "Assistant"
        return str(message.info.role).title()

    @classmethod
    def _sanitize_title(cls, title: str) -> str:
        return cls._TITLE_SANITIZER.sub("_", title).strip() or "Untitled"

    @staticmethod
    def _format_frontmatter_time(timestamp_ms: int | None) -> str:
        if not timestamp_ms:
            return "unknown"
        return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).isoformat()

    @staticmethod
    def _format_message_time(timestamp_s: float) -> str:
        dt = datetime.fromtimestamp(timestamp_s, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M")

    @staticmethod
    def _format_date_prefix(timestamp_ms: int | None) -> str:
        if not timestamp_ms:
            return "unknown-date"
        dt = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")

    @classmethod
    async def _write_state(cls, state: dict[str, Any]) -> None:
        cls.archive_dir().mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(cls.state_path(), "w", encoding="utf-8") as handle:
            await handle.write(json.dumps(state, ensure_ascii=False))

    @classmethod
    def _normalize_cjk_query(cls, value: str) -> str:
        return MemoryQueryNormalizer.normalize_cjk_query(value)
