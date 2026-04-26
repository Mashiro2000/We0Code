"""Session storage and management."""
from __future__ import annotations

import json
import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, ClassVar, Dict, List, Optional, Type, cast

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import delete as sa_delete
from sqlalchemy import func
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
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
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
from we0_agent.core.session.runtime_permission import SessionRuntimePermissionStore
from we0_agent.core.session.session_config import (
    PermissionMode,
    ReasoningVisibility,
    SessionConfig,
    SessionConfigResolver,
    SessionProjectRootResolver,
    UsageUpdatesMode,
)
from we0_agent.core.session.thinking_state import set_thinking_enabled as set_project_thinking_enabled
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


@dataclass(frozen=True, slots=True)
class SessionHistoryStats:
    message_count: int = 0
    message_updated_at: int = 0
    part_count: int = 0
    part_updated_at: int = 0


@dataclass(frozen=True, slots=True)
class SessionReferenceResolution:
    info: SessionInfo | None = None
    error: str | None = None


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
        return cast(Part, cls.model_validate(raw))
    return None


class Session:
    """Session management."""

    _last_user_message_cache: ClassVar[dict[str, UserMessage | None]] = {}

    @staticmethod
    def _remember_last_user_message(message: UserMessage) -> None:
        cached = Session._last_user_message_cache.get(message.session_id)
        if cached is None or float(message.time.created or 0) >= float(cached.time.created or 0):
            Session._last_user_message_cache[message.session_id] = message

    @staticmethod
    def _invalidate_last_user_message_cache(session_id: str) -> None:
        Session._last_user_message_cache.pop(session_id, None)

    @staticmethod
    async def get_last_user_message(session_id: str) -> UserMessage | None:
        if session_id in Session._last_user_message_cache:
            return Session._last_user_message_cache[session_id]

        async for db in get_session():
            result = await db.execute(
                select(MessageRow)
                .where(col(MessageRow.session_id) == session_id)
                .order_by(col(MessageRow.time_created).desc(), col(MessageRow.id).desc())
            )
            for row in result.scalars():
                raw = _parse_json_blob(row.data)
                if not isinstance(raw, dict) or raw.get("role") != "user":
                    continue
                raw["id"] = row.id
                raw["session_id"] = row.session_id
                try:
                    message = UserMessage.model_validate(raw)
                except ValidationError:
                    continue
                Session._last_user_message_cache[session_id] = message
                return message

        Session._last_user_message_cache[session_id] = None
        return None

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
            name=row.name,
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
            permission=Session._permission_payload(
                Session.display_permission_rules(
                    session_id=row.id,
                    directory=row.directory,
                )
            ),
            revert=revert,
        )

    @staticmethod
    def project_permission_rules(directory: str) -> Ruleset:
        try:
            settings = SettingsStore.current_for_directory(directory)
        except Exception:
            return []
        return settings.permission_rules

    @staticmethod
    def runtime_permission_rules(session_id: str) -> Ruleset | None:
        return SessionRuntimePermissionStore.get(session_id)

    @staticmethod
    def effective_permission_rules(
            session_id: str,
            *,
            directory: str | None = None,
    ) -> Ruleset:
        project_rules = Session.project_permission_rules(directory) if directory else []
        runtime_rules = Session.runtime_permission_rules(session_id)
        if runtime_rules is None:
            return project_rules
        return [*project_rules, *runtime_rules]

    @staticmethod
    def display_permission_rules(
            *,
            session_id: str,
            directory: str,
    ) -> Ruleset | None:
        runtime_rules = Session.runtime_permission_rules(session_id)
        if runtime_rules is not None:
            return runtime_rules
        rules = Session.project_permission_rules(directory)
        if not rules:
            return None
        return rules

    @staticmethod
    def _permission_payload(rules: Ruleset | None) -> List[dict[str, object]] | None:
        if not rules:
            return None
        return [rule.model_dump(mode="python") for rule in rules]

    @staticmethod
    def _clear_in_memory_permission_approvals() -> None:
        from we0_agent.core.permission.permission import get_permission_state

        get_permission_state()["approved"].clear()

    @staticmethod
    async def _rows_for_project(project_id: str) -> List[SessionRow]:
        async for db in get_session():
            result = await db.execute(
                select(SessionRow)
                .where(col(SessionRow.project_id) == project_id)
                .order_by(
                    col(SessionRow.time_updated).desc(),
                    col(SessionRow.time_created).desc(),
                    col(SessionRow.id).desc(),
                )
            )
            return list(result.scalars().all())
        return []

    @staticmethod
    async def _publish_project_session_updates(project_id: str) -> None:
        for session_row in await Session._rows_for_project(project_id):
            await Bus.publish(
                BusEvents.SessionUpdated,
                SessionInfoPayload(info=Session.from_row(session_row)),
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

        if isinstance(msg, UserMessage):
            Session._remember_last_user_message(msg)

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
        now = int(_time.time() * 1000)
        row: Optional[PartRow] = None
        async for db in get_session():
            result = await db.execute(select(PartRow).where(col(PartRow.id) == part_id))
            row = result.scalars().first()
            if row is None:
                continue

            raw = _parse_json_blob(row.data)
            if not isinstance(raw, dict):
                raw = {}

            current_value = raw.get(field)
            if not isinstance(current_value, str):
                current_value = ""
            raw[field] = current_value + delta

            stmt = (
                sa_update(PartRow)
                .where(col(PartRow.id) == part_id)
                .values(
                    data=json.dumps(raw, ensure_ascii=False),
                    time_updated=now,
                )
            )
            await db.execute(stmt)
            await db.commit()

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
        async for db in get_session():
            msg_rows = (await db.execute(
                select(MessageRow)
                .where(col(MessageRow.session_id) == session_id)
                .order_by(col(MessageRow.time_created), col(MessageRow.id))
            )).scalars().all()

            if not msg_rows:
                return []

            part_rows = (await db.execute(
                select(PartRow)
                .where(col(PartRow.session_id) == session_id)
                .order_by(col(PartRow.message_id), col(PartRow.id))
            )).scalars().all()

            parts_by_message: dict[str, list[Part]] = {}
            for part_row in part_rows:
                part = _parse_part(part_row)
                if part is None:
                    continue
                parts_by_message.setdefault(part_row.message_id, []).append(part)

            result: List[MessageWithParts] = []
            for msg_row in msg_rows:
                raw = _parse_json_blob(msg_row.data)
                if not isinstance(raw, dict):
                    continue
                raw["id"] = msg_row.id
                raw["session_id"] = msg_row.session_id
                role = raw.get("role")
                if role == "user":
                    msg: Message = UserMessage.model_validate(raw)
                elif role == "assistant":
                    msg = AssistantMessage.model_validate(raw)
                else:
                    continue

                result.append(MessageWithParts(
                    info=msg,
                    parts=parts_by_message.get(msg_row.id, []),
                ))
            return result
        return []

    @staticmethod
    async def stream_recent_team_notice_parts(
            session_id: str,
            *,
            limit: int = 8,
    ) -> List[TextPart]:
        """Return recent synthetic team-message parts after the last real user turn."""
        if limit <= 0:
            return []

        async for db in get_session():
            msg_rows = (await db.execute(
                select(MessageRow)
                .where(col(MessageRow.session_id) == session_id)
                .order_by(col(MessageRow.time_created).desc(), col(MessageRow.id).desc())
            )).scalars().all()

            if not msg_rows:
                return []

            recent_team_message_ids: list[str] = []
            for msg_row in msg_rows:
                raw = _parse_json_blob(msg_row.data)
                if not isinstance(raw, dict) or raw.get("role") != "user":
                    continue

                if raw.get("variant") == "team_message":
                    recent_team_message_ids.append(msg_row.id)
                    if len(recent_team_message_ids) >= limit:
                        break
                    continue

                break

            if not recent_team_message_ids:
                return []

            chronological_ids = list(reversed(recent_team_message_ids))
            order_by_message_id = {
                message_id: index
                for index, message_id in enumerate(chronological_ids)
            }

            part_rows = (await db.execute(
                select(PartRow)
                .where(col(PartRow.session_id) == session_id)
                .where(col(PartRow.message_id).in_(chronological_ids))
                .order_by(col(PartRow.message_id), col(PartRow.id))
            )).scalars().all()

            parts: List[TextPart] = []
            for part_row in part_rows:
                part = _parse_part(part_row)
                if isinstance(part, TextPart):
                    parts.append(part)

            parts.sort(key=lambda part: (order_by_message_id.get(part.message_id, limit), part.id))
            return [
                part
                for part in parts
                if part.synthetic is True
                   and not part.ignored
                   and bool(part.text.strip())
                   and isinstance(part.metadata, dict)
                   and part.metadata.get("source") == "team_message"
            ]

        return []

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
    async def history_stats(session_id: str) -> SessionHistoryStats:
        """Return cheap aggregate stats for session history change detection."""
        async for db in get_session():
            message_result = await db.execute(
                select(
                    func.count(col(MessageRow.id)),
                    func.max(col(MessageRow.time_updated)),
                ).where(col(MessageRow.session_id) == session_id)
            )
            message_count_raw, message_updated_raw = message_result.one()

            part_result = await db.execute(
                select(
                    func.count(col(PartRow.id)),
                    func.max(col(PartRow.time_updated)),
                ).where(col(PartRow.session_id) == session_id)
            )
            part_count_raw, part_updated_raw = part_result.one()

            return SessionHistoryStats(
                message_count=int(message_count_raw or 0),
                message_updated_at=int(message_updated_raw or 0),
                part_count=int(part_count_raw or 0),
                part_updated_at=int(part_updated_raw or 0),
            )
        return SessionHistoryStats()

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
    def normalize_title_text(title: str) -> str:
        return " ".join(str(title or "").split())

    @staticmethod
    def normalize_name_text(name: str) -> str:
        return " ".join(str(name or "").split())

    @staticmethod
    def display_label(
            *,
            name: str | None,
            title: str | None,
            session_id: str | None,
    ) -> str:
        normalized_name = Session.normalize_name_text(name or "")
        if normalized_name:
            return normalized_name
        normalized_title = Session.normalize_title_text(title or "")
        if normalized_title:
            return normalized_title
        return str(session_id or "").strip()

    @staticmethod
    async def resolve_reference(
            reference: str,
            *,
            project_id: str | None = None,
    ) -> SessionReferenceResolution:
        normalized_reference = Session.normalize_title_text(reference)
        if not normalized_reference:
            return SessionReferenceResolution(error="Session reference is required.")

        row = await Session.get(normalized_reference)
        if row is not None:
            if project_id is not None and row.project_id != project_id:
                return SessionReferenceResolution(
                    error="Session belongs to a different project and cannot be resumed here."
                )
            return SessionReferenceResolution(info=Session.from_row(row))

        sessions = await Session.list()
        if project_id is not None:
            sessions = [info for info in sessions if info.project_id == project_id]

        normalized_name = normalized_reference.casefold()
        name_matches = [
            info
            for info in sessions
            if Session.normalize_name_text(info.name or "").casefold() == normalized_name
        ]
        if len(name_matches) == 1:
            return SessionReferenceResolution(info=name_matches[0])
        if len(name_matches) > 1:
            return SessionReferenceResolution(
                error=f'Multiple sessions match name "{normalized_reference}". Use session_id instead.'
            )

        normalized_title = normalized_reference.casefold()
        title_matches = [
            info
            for info in sessions
            if Session.normalize_title_text(info.title).casefold() == normalized_title
        ]
        if len(title_matches) == 1:
            return SessionReferenceResolution(info=title_matches[0])
        if len(title_matches) > 1:
            return SessionReferenceResolution(
                error=f'Multiple sessions match title "{normalized_reference}". Use session_id instead.'
            )
        return SessionReferenceResolution(error=f"Session not found: {normalized_reference}")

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
    async def set_name(session_id: str, name: str | None) -> str | None:
        """Set optional session display name."""
        row = await Session.get(session_id)
        if row is None:
            raise RuntimeError("No active session to rename.")

        normalized_name = Session.normalize_name_text(name or "")
        stored_name = normalized_name or None
        if stored_name is not None:
            rows = await Session._rows_for_project(row.project_id)
            target_name = stored_name.casefold()
            for existing_row in rows:
                if existing_row.id == session_id:
                    continue
                if Session.normalize_name_text(existing_row.name or "").casefold() == target_name:
                    raise ValueError(f'Session name "{stored_name}" is already in use.')

        now = int(_time.time() * 1000)
        stmt = (
            sa_update(SessionRow)
            .where(col(SessionRow.id) == session_id)
            .values(name=stored_name, time_updated=now)
        )
        updated_row: Optional[SessionRow] = None
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()
            result = await db.execute(select(SessionRow).where(col(SessionRow.id) == session_id))
            updated_row = result.scalars().first()
        if updated_row:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=Session.from_row(updated_row)))
        return stored_name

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
        """Get the effective current model for a session."""
        config = await Session.get_config(session_id)
        return config.model

    @staticmethod
    async def get_config(
            session_id: str,
            *,
            fallback_model: MessageModel | None = None,
    ) -> SessionConfig:
        row = await Session.get(session_id)
        return await SessionConfigResolver.resolve(
            directory=row.directory if row is not None else None,
            fallback_model=fallback_model,
        )

    @staticmethod
    async def set_model(
            session_id: str,
            model: MessageModel | None,
    ) -> None:
        if model is None:
            return
        row = await Session.get(session_id)
        if row is None:
            return
        project_root = await SessionProjectRootResolver.resolve(row.directory)
        SettingsStore.set_default_chat_model_selection(
            model.provider_id,
            model.model_id,
            project_root=project_root,
        )

    @staticmethod
    async def set_thinking_enabled(
            session_id: str,
            enabled: bool | None,
    ) -> None:
        if enabled is None:
            return
        row = await Session.get(session_id)
        if row is None:
            return
        project_root = await SessionProjectRootResolver.resolve(row.directory)
        set_project_thinking_enabled(enabled, project_root=project_root, persist=True)

    @staticmethod
    async def set_permission_mode(
            session_id: str,
            permission_mode: PermissionMode | None,
    ) -> None:
        if permission_mode is None:
            return
        row = await Session.get(session_id)
        if row is None:
            return
        project_root = await SessionProjectRootResolver.resolve(row.directory)
        SettingsStore.set_acp_permission_mode(permission_mode, project_root=project_root)

    @staticmethod
    async def set_reasoning_visibility(
            session_id: str,
            reasoning_visibility: ReasoningVisibility | None,
    ) -> None:
        if reasoning_visibility is None:
            return
        row = await Session.get(session_id)
        if row is None:
            return
        project_root = await SessionProjectRootResolver.resolve(row.directory)
        SettingsStore.set_acp_reasoning_visibility(reasoning_visibility, project_root=project_root)

    @staticmethod
    async def set_usage_updates(
            session_id: str,
            usage_updates: UsageUpdatesMode | None,
    ) -> None:
        if usage_updates is None:
            return
        row = await Session.get(session_id)
        if row is None:
            return
        project_root = await SessionProjectRootResolver.resolve(row.directory)
        SettingsStore.set_acp_usage_updates(usage_updates, project_root=project_root)

    @staticmethod
    async def get_last_user_agent(session_id: str) -> Optional[str]:
        """Get the latest user-scoped agent so mode switches persist across turns."""
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage) and mwp.info.agent:
                return await Session._normalize_last_user_agent(
                    session_id=session_id,
                    agent_name=mwp.info.agent,
                )
        return None

    @staticmethod
    async def _normalize_last_user_agent(
            *,
            session_id: str,
            agent_name: str,
    ) -> str | None:
        normalized_agent_name = str(agent_name or "").strip()
        if not normalized_agent_name:
            return None
        if normalized_agent_name != "team-lead":
            return normalized_agent_name

        from we0_agent.core.team.teammate_manager import teammate_manager

        if teammate_manager.get_by_session(session_id) is not None:
            return normalized_agent_name

        from we0_agent.core.agent.agent import Agent

        return await Agent.default_agent()

    @staticmethod
    async def get_last_user_mode(session_id: str) -> AgentMode:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return mwp.info.mode or AgentMode.TUI
        return AgentMode.TUI

    @staticmethod
    async def get_last_user_source(session_id: str) -> Optional[ChannelSource]:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return mwp.info.source
        return None

    @staticmethod
    async def get_last_user_user_id(session_id: str) -> Optional[str]:
        msgs = await Session.stream_messages(session_id)
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                return mwp.info.user_id
        return None

    @staticmethod
    async def create(
            parent_id: Optional[str] = None,
            title: Optional[str] = None,
            permission: Ruleset | None = None,
            is_incognito: bool = False,
    ) -> SessionRow:
        """Create new session and publish events."""
        from we0_agent.core.session.processor import ascending_id

        now = int(_time.time() * 1000)
        iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{now % 1000:03d}Z"
        default_title = f"child-{iso}" if parent_id else f"session-{iso}"

        row = SessionRow(
            id=ascending_id("session"),
            name=None,
            project_id=Instance.project().id,
            directory=Instance.directory(),
            parent_id=parent_id,
            title=title or default_title,
            version="1.0.0",
            time_created=now,
            time_updated=now,
            is_incognito=is_incognito,
        )

        stmt = sqlite_insert(SessionRow).values(
            id=row.id,
            name=row.name,
            project_id=row.project_id,
            directory=row.directory,
            parent_id=row.parent_id,
            title=row.title,
            version=row.version,
            time_created=row.time_created,
            time_updated=row.time_updated,
            is_incognito=row.is_incognito,
        )
        async for db in get_session():
            await db.execute(stmt)
            await db.commit()

        if permission is not None:
            SettingsStore.set_permission_rules(
                permission,
                project_root=Instance.worktree(),
            )
            Session._clear_in_memory_permission_approvals()

        info = Session.from_row(row)
        await Bus.publish(BusEvents.SessionCreated, SessionInfoPayload(info=info))
        if permission is not None:
            await Session._publish_project_session_updates(row.project_id)
        else:
            await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=info))
        return row

    @staticmethod
    async def set_permission(
            session_id: str,
            permission: Ruleset,
    ) -> None:
        """Persist project-scoped permission rules for the session's project."""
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
            project_root = await SessionProjectRootResolver.resolve(row.directory)
            SettingsStore.set_permission_rules(
                permission,
                project_root=project_root,
            )
            Session._clear_in_memory_permission_approvals()
            await Session._publish_project_session_updates(row.project_id)

    @staticmethod
    async def set_runtime_permission(
            session_id: str,
            permission: Ruleset | None,
    ) -> None:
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
        if row is None:
            return
        SessionRuntimePermissionStore.set(session_id, permission)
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
        Session._invalidate_last_user_message_cache(session_id)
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
        """Delete a session and all session-scoped rows."""
        row = await Session.get(session_id)
        info = Session.from_row(row) if row else None
        delete_parts = sa_delete(PartRow).where(col(PartRow.session_id) == session_id)
        delete_messages = sa_delete(MessageRow).where(col(MessageRow.session_id) == session_id)
        delete_session = sa_delete(SessionRow).where(col(SessionRow.id) == session_id)
        async for db in get_session():
            await db.execute(delete_parts)
            await db.execute(delete_messages)
            await db.execute(delete_session)
            await db.commit()
        Session._invalidate_last_user_message_cache(session_id)
        SessionRuntimePermissionStore.clear(session_id)
        if info is not None:
            await Bus.publish(BusEvents.SessionDeleted, SessionInfoPayload(info=info))

    @staticmethod
    def plan(session: SessionRow) -> str:
        """Generate plan file path for session."""
        return ProjectPathResolver.for_project(
            Constants.PathConstants.we0_dir,
            session.project_id,
        ).session_file(session.id, "plan", suffix="md").as_posix()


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
