"""Session storage and management."""
from __future__ import annotations

import json
import os
import time as _time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Type

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import col

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import (
    MessagePartDeltaPayload,
    MessagePartRemovedPayload,
    MessagePartUpdatedPayload,
    MessageRemovedPayload,
    MessageUpdatedPayload,
    SessionInfo,
    SessionInfoPayload,
    SessionRevert,
    SessionSummary,
    SessionTime,
)
from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    Message,
    MessageModel,
    Part,
    Tokens,
    UserMessage,
)
from we0_agent.core.session.message import (
    TextPart, ReasoningPart, ToolPart, StepStartPart, StepFinishPart,
    SnapshotPart, PatchPart, FilePart, AgentPart, RetryPart,
)
from we0_agent.core.storage.db import get_session
from we0_agent.core.storage.schema import MessageRow, PartRow, SessionRow

_PART_TYPE_MAP: Dict[str, Type[BaseModel]] = {
    "text": TextPart,
    "reasoning": ReasoningPart,
    "tool": ToolPart,
    "step-start": StepStartPart,
    "step-finish": StepFinishPart,
    "snapshot": SnapshotPart,
    "patch": PatchPart,
    "file": FilePart,
    "agent": AgentPart,
    "compaction": CompactionPart,
    "retry": RetryPart,
}


def _parse_json_blob(raw: Optional[str]) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _parse_part(row: PartRow) -> Optional[Part]:
    """Parse database row into typed Part object."""
    raw = json.loads(row.data)
    raw["id"] = row.id
    raw["message_id"] = row.message_id
    raw["session_id"] = row.session_id
    if cls := _PART_TYPE_MAP.get(raw.get("type")):
        return cls.model_validate(raw)  # type: ignore[return-value]
    return None


class Session:
    """Session management."""

    @staticmethod
    def from_row(row: SessionRow) -> SessionInfo:
        """Construct SessionInfo from database row."""
        summary: Optional[SessionSummary] = None
        if (
                row.summary_additions is not None
                or row.summary_deletions is not None
                or row.summary_files is not None
                or row.summary_diffs is not None
        ):
            diffs = _parse_json_blob(row.summary_diffs)
            summary = SessionSummary(
                additions=int(row.summary_additions or 0),
                deletions=int(row.summary_deletions or 0),
                files=int(row.summary_files or 0),
                diffs=diffs if isinstance(diffs, list) else None,
            )

        revert: Optional[SessionRevert] = None
        revert_raw = _parse_json_blob(row.revert)
        if isinstance(revert_raw, dict):
            try:
                revert = SessionRevert.model_validate(revert_raw)
            except ValidationError:
                revert = None

        return SessionInfo(
            id=row.id,
            slug=row.slug,
            project_id=row.project_id,
            directory=row.directory,
            parent_id=row.parent_id,
            title=row.title,
            version=row.version,
            time=SessionTime(
                created=float(row.time_created or 0),
                updated=float(row.time_updated or 0),
                compacting=float(row.time_compacting) if row.time_compacting is not None else None,
                archived=float(row.time_archived) if row.time_archived is not None else None,
            ),
            summary=summary,
            permission=_parse_json_blob(row.permission) if row.permission else None,
            revert=revert,
        )

    @staticmethod
    async def update_message(msg: Message) -> Message:
        """Upsert message and publish MessageUpdated event."""
        msg_id = msg.id
        session_id = msg.session_id
        time_created = int(msg.time.created)

        data = msg.model_dump(mode="json")
        data.pop("id", None)
        data.pop("session_id", None)

        now = int(_time.time() * 1000)

        stmt = (
            sqlite_insert(MessageRow)
            .values(
                id=msg_id,
                session_id=session_id,
                data=json.dumps(data, ensure_ascii=False),
                time_created=time_created,
                time_updated=now,
            )
            .on_conflict_do_update(
                index_elements=["id"],
                set_={"data": json.dumps(data, ensure_ascii=False), "time_updated": now},
            )
        )
        async for session in get_session():
            await session.execute(stmt)
            await session.commit()

        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=msg))
        return msg

    @staticmethod
    async def update_part(part: Part) -> Part:
        part_id = part.id
        message_id = part.message_id
        session_id = part.session_id

        data = part.model_dump(mode="json")
        data.pop("id", None)
        data.pop("message_id", None)
        data.pop("session_id", None)

        now = int(_time.time() * 1000)

        stmt = (
            sqlite_insert(PartRow)
            .values(
                id=part_id,
                message_id=message_id,
                session_id=session_id,
                data=json.dumps(data, ensure_ascii=False),
                time_created=now,
                time_updated=now,
            )
            .on_conflict_do_update(
                index_elements=["id"],
                set_={"data": json.dumps(data, ensure_ascii=False), "time_updated": now},
            )
        )
        async for session in get_session():
            await session.execute(stmt)
            await session.commit()

        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=part))
        return part

    @staticmethod
    async def update_part_delta(
            session_id: str,
            message_id: str,
            part_id: str,
            field: str,
            delta: str,
    ) -> None:
        await Bus.publish(BusEvents.MessagePartDelta, MessagePartDeltaPayload(
            session_id=session_id,
            message_id=message_id,
            part_id=part_id,
            field=field,
            delta=delta,
        ))

    @staticmethod
    async def parts(message_id: str) -> List[Part]:
        """Query all parts for a message ordered by id."""
        rows: List[Part] = []
        async for db in get_session():
            result = await db.execute(
                select(PartRow)
                .where(col(PartRow.message_id) == message_id)
                .order_by(col(PartRow.id))
            )
            for row in result.scalars().all():
                if part := _parse_part(row):
                    rows.append(part)
        return rows

    @staticmethod
    async def stream_messages(session_id: str) -> "List[MessageWithParts]":
        """Query all messages for session with their parts."""
        result: List[MessageWithParts] = []
        async for db in get_session():
            msg_rows = (await db.execute(
                select(MessageRow)
                .where(col(MessageRow.session_id) == session_id)
                .order_by(col(MessageRow.time_created), col(MessageRow.id))
            )).scalars().all()

            for msg_row in msg_rows:
                raw = json.loads(msg_row.data)
                raw["id"] = msg_row.id
                raw["session_id"] = msg_row.session_id
                role = raw.get("role")
                if role == "user":
                    msg: Message = UserMessage.model_validate(raw)
                elif role == "assistant":
                    msg = AssistantMessage.model_validate(raw)
                else:
                    continue

                part_rows = (await db.execute(
                    select(PartRow)
                    .where(col(PartRow.message_id) == msg_row.id)
                    .order_by(col(PartRow.id))
                )).scalars().all()

                parts: List[Part] = [
                    p for pr in part_rows if (p := _parse_part(pr))
                ]

                result.append(MessageWithParts(info=msg, parts=parts))
        return result

    @staticmethod
    async def touch(session_id: str) -> None:
        """Update session timestamp and publish SessionUpdated event."""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(time_updated=now)
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if row:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=Session.from_row(row)))

    @staticmethod
    async def get(session_id: str) -> Optional[SessionRow]:
        """Get session from database."""
        async for db in get_session():
            result = await db.execute(
                select(SessionRow).where(col(SessionRow.id) == session_id)
            )
            return result.scalars().first()
        return None

    @staticmethod
    async def list(directory: str | None = None) -> List[SessionInfo]:
        """List sessions ordered by most recently updated."""
        async for db in get_session():
            stmt = select(SessionRow)
            if directory is not None:
                stmt = stmt.where(col(SessionRow.directory) == directory)
            result = await db.execute(
                stmt.order_by(
                    col(SessionRow.time_updated).desc(),
                    col(SessionRow.time_created).desc(),
                    col(SessionRow.id).desc(),
                )
            )
            return [Session.from_row(row) for row in result.scalars().all()]
        return []

    @staticmethod
    def is_default_title(title: str) -> bool:
        """Check if title is a default auto-generated timestamp."""
        import re
        return bool(re.match(
            r"^(session-|child-)\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$",
            title,
        ))

    @staticmethod
    async def set_title(session_id: str, title: str) -> None:
        """Set session title."""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(title=title, time_updated=now)
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if row:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=Session.from_row(row)))

    @staticmethod
    def get_usage(
            model: Optional[Dict[str, Any]],
            usage: Optional[Dict[str, Any]],
            metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        usage = usage or {}
        metadata = metadata or {}

        def safe(v: Any) -> float:
            try:
                f = float(v)
                return f if f == f and abs(f) != float("inf") else 0.0
            except (TypeError, ValueError):
                return 0.0

        def first_present(*values: Any) -> Any:
            for value in values:
                if value is not None:
                    return value
            return None

        def nested_value(data: Any, *path: str) -> Any:
            current = data
            for key in path:
                if not isinstance(current, dict):
                    return None
                current = current.get(key)
            return current

        prompt_tokens = safe(first_present(
            usage.get("inputTokens"),
            usage.get("prompt_tokens"),
            0,
        ))
        completion_tokens = safe(first_present(
            usage.get("outputTokens"),
            usage.get("completion_tokens"),
            0,
        ))
        reasoning_tokens = safe(first_present(
            usage.get("reasoningTokens"),
            usage.get("reasoning_tokens"),
            nested_value(usage, "completion_tokens_details", "reasoning_tokens"),
            0,
        ))
        cache_read = safe(first_present(
            usage.get("cachedInputTokens"),
            usage.get("cache_read_input_tokens"),
            nested_value(usage, "prompt_tokens_details", "cached_tokens"),
            0,
        ))

        anthropic_meta = metadata.get("anthropic", {}) or {}
        bedrock_meta = (metadata.get("bedrock", {}) or {}).get("usage", {}) or {}
        venice_meta = (metadata.get("venice", {}) or {}).get("usage", {}) or {}
        cache_write = safe(first_present(
            usage.get("cacheCreationInputTokens"),
            usage.get("cache_creation_input_tokens"),
            nested_value(usage, "prompt_tokens_details", "cache_creation_tokens"),
            anthropic_meta.get("cacheCreationInputTokens"),
            bedrock_meta.get("cacheWriteInputTokens"),
            venice_meta.get("cacheCreationInputTokens"),
            0,
        ))
        output_text_tokens = safe(first_present(
            nested_value(usage, "completion_tokens_details", "text_tokens"),
            max(completion_tokens - reasoning_tokens, 0),
        ))

        has_split_cache = cache_read > 0 or cache_write > 0
        adjusted_input = safe(
            max(prompt_tokens - cache_read - cache_write, 0)
            if has_split_cache
            else prompt_tokens
        )

        total = safe(first_present(
            usage.get("totalTokens"),
            usage.get("total_tokens"),
            None,
        ))
        if total <= 0:
            total = adjusted_input + output_text_tokens + reasoning_tokens + cache_read + cache_write

        tokens = Tokens(
            total=int(total),
            input=int(adjusted_input),
            output=int(output_text_tokens),
            reasoning=int(reasoning_tokens),
        )
        tokens.cache.read = int(cache_read)
        tokens.cache.write = int(cache_write)

        cost_info = None
        if model:
            cost_info = model.get("cost")
            if cost_info and tokens.input + tokens.cache.read > 200_000:
                over_200k = cost_info.get("experimentalOver200K")
                if over_200k:
                    cost_info = over_200k

        def _price(tok: int, rate: Optional[float]) -> Decimal:
            return Decimal(tok) * Decimal(str(rate or 0)) / Decimal("1000000")

        cost = safe(float(
            _price(tokens.input, cost_info.get("input") if cost_info else None) +
            _price(tokens.output, cost_info.get("output") if cost_info else None) +
            _price(tokens.cache.read, (cost_info.get("cache") or {}).get("read") if cost_info else None) +
            _price(tokens.cache.write, (cost_info.get("cache") or {}).get("write") if cost_info else None) +
            _price(tokens.reasoning, cost_info.get("output") if cost_info else None)
        )) if cost_info else 0.0

        return {"cost": cost, "tokens": tokens}

    @staticmethod
    async def get_last_model(session_id: str) -> MessageModel:
        """Get last user message model from session history."""
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage) and mwp.info.model:
                return mwp.info.model
        raise RuntimeError("No model found in session history")

    @staticmethod
    async def get_last_user_agent(session_id: str) -> Optional[str]:
        """Get the latest user-scoped agent so mode switches persist across turns."""
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage) and mwp.info.agent:
                return mwp.info.agent
        return None

    @staticmethod
    async def get_last_user_mode(session_id: str) -> AgentMode:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return getattr(mwp.info, "mode", AgentMode.TUI) or AgentMode.TUI
        return AgentMode.TUI

    @staticmethod
    async def get_last_user_source(session_id: str) -> Optional[ChannelSource]:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return getattr(mwp.info, "source", None)
        return None

    @staticmethod
    async def get_last_user_user_id(session_id: str) -> Optional[str]:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return getattr(mwp.info, "user_id", None)
        return None

    @staticmethod
    async def create(
            parent_id: Optional[str] = None,
            title: Optional[str] = None,
            permission: Optional[Ruleset] = None,
    ) -> SessionRow:
        """Create new session and publish events."""
        from we0_agent.core.session.processor import ascending_id

        now = int(_time.time() * 1000)
        iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{now % 1000:03d}Z"
        default_title = f"child-{iso}" if parent_id else f"session-{iso}"

        row = SessionRow(
            id=ascending_id("session"),
            slug=uuid.uuid4().hex[:8],
            project_id=Instance.project().id,
            directory=Instance.directory(),
            parent_id=parent_id,
            title=title or default_title,
            version="1.0.0",
            permission=json.dumps([r.model_dump() for r in permission], ensure_ascii=False) if permission else None,
            time_created=now,
            time_updated=now,
        )

        stmt = sqlite_insert(SessionRow).values(
            id=row.id,
            slug=row.slug,
            project_id=row.project_id,
            directory=row.directory,
            parent_id=row.parent_id,
            title=row.title,
            version=row.version,
            permission=row.permission,
            time_created=row.time_created,
            time_updated=row.time_updated,
        )
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()

        info = Session.from_row(row)
        await Bus.publish(BusEvents.SessionCreated, SessionInfoPayload(info=info))
        await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=info))
        return row

    @staticmethod
    async def set_permission(
            session_id: str,
            permission: Ruleset,
    ) -> None:
        """Set session permission rules."""
        now = int(_time.time() * 1000)
        perm_json = json.dumps([r.model_dump() for r in permission], ensure_ascii=False)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(permission=perm_json, time_updated=now)
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if row:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=Session.from_row(row)))

    @staticmethod
    async def set_summary(
            session_id: str,
            summary: Optional[SessionSummary],
    ) -> Optional[SessionInfo]:
        """Persist session-level summary metadata and publish SessionUpdated."""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(
                summary_additions=summary.additions if summary else None,
                summary_deletions=summary.deletions if summary else None,
                summary_files=summary.files if summary else None,
                summary_diffs=json.dumps(summary.diffs,
                                         ensure_ascii=False) if summary and summary.diffs is not None else None,
                time_updated=now,
            )
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if not row:
            return None
        info = Session.from_row(row)
        await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=info))
        return info

    @staticmethod
    async def set_revert(
            session_id: str,
            revert: Optional[SessionRevert],
            summary: Optional[SessionSummary] = None,
    ) -> Optional[SessionInfo]:
        """Persist revert state and optional summary metadata."""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(
                revert=json.dumps(revert.model_dump(mode="json"), ensure_ascii=False) if revert else None,
                summary_additions=summary.additions if summary else None,
                summary_deletions=summary.deletions if summary else None,
                summary_files=summary.files if summary else None,
                summary_diffs=json.dumps(summary.diffs,
                                         ensure_ascii=False) if summary and summary.diffs is not None else None,
                time_updated=now,
            )
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if not row:
            return None
        info = Session.from_row(row)
        await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=info))
        return info

    @staticmethod
    async def clear_revert(session_id: str) -> Optional[SessionInfo]:
        """Clear revert state while preserving summary metadata."""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(
                revert=None,
                time_updated=now,
            )
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if not row:
            return None
        info = Session.from_row(row)
        await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=info))
        return info

    @staticmethod
    async def remove_message(session_id: str, message_id: str) -> None:
        """Remove message and its parts from session."""
        delete_parts = sa_delete(PartRow).where(col(PartRow.message_id) == message_id)
        stmt = sa_delete(MessageRow).where(col(MessageRow.id) == message_id)
        async for db in get_session():
            await db.execute(delete_parts)
            await db.execute(stmt)
            await db.commit()
        await Bus.publish(BusEvents.MessageRemoved, MessageRemovedPayload(
            session_id=session_id,
            message_id=message_id,
        ))

    @staticmethod
    async def remove_part(session_id: str, message_id: str, part_id: str) -> None:
        """Remove part from message."""
        stmt = sa_delete(PartRow).where(col(PartRow.id) == part_id)
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
        await Bus.publish(BusEvents.MessagePartRemoved, MessagePartRemovedPayload(
            session_id=session_id,
            message_id=message_id,
            part_id=part_id,
        ))

    @staticmethod
    async def set_directory(session_id: str, directory: str) -> None:
        """更新 session 的工作目录（EnterWorktree 后持久化新 cwd）"""
        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(directory=directory, time_updated=now)
        )
        row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            row = result.scalars().first()
        if row:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=Session.from_row(row)))

    @staticmethod
    async def delete(session_id: str) -> None:
        """Delete session and publish SessionDeleted event."""
        row = await Session.get(session_id)
        if not row:
            return
        info = Session.from_row(row)
        stmt = sa_delete(SessionRow).where(col(SessionRow.id) == session_id)
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
        await Bus.publish(BusEvents.SessionDeleted, SessionInfoPayload(info=info))

    @staticmethod
    def plan(session: SessionRow) -> str:
        """Generate plan file path for session."""
        created = session.time_created or 0
        return os.path.join(Constants.PathConstants.PlansPath, f"{created}-{session.slug}.md")


# ---------------------------------------------------------------------------
# MessageWithParts
# ---------------------------------------------------------------------------

class MessageWithParts(BaseModel):
    """Message with its associated parts."""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    info: Message
    parts: List[Part]

    @property
    def compaction_parts(self) -> List[CompactionPart]:
        return [p for p in self.parts if isinstance(p, CompactionPart)]
