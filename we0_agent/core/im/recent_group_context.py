"""Recent cross-group context for private IM chats."""
from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel

from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage.schema import SessionRow

_SENDER_ID_RE = re.compile(r"^Sender ID:\s*(.+)$", re.MULTILINE)
_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


class IMIdentity(BaseModel):
    sender_id: str | None = None
    sender_name: str | None = None
    sender_username: str | None = None


class VisibleGroupMessage(BaseModel):
    label: str
    text: str
    timestamp: float | None = None
    sender_id: str | None = None
    sender_name: str | None = None
    sender_username: str | None = None
    is_alma: bool = False


class RecentGroupInteractionsService:
    """Build Alma-style recent group context for private chats."""

    MAX_GROUPS = 3
    MAX_BINDINGS = 8
    WINDOW_BEFORE = 2
    WINDOW_AFTER = 3

    @classmethod
    async def build_for_private_chat(
            cls,
            *,
            session_id: str,
            user_id: str | None,
    ) -> str | None:
        identity = await cls._resolve_identity(session_id=session_id, user_id=user_id)
        if identity is None:
            return None

        group_bindings = [
            binding
            for binding in sorted(
                await IMBindingStore.list(),
                key=lambda item: item.updated_at,
                reverse=True,
            )
            if binding.platform == "telegram" and str(binding.chat_id).startswith("-")
        ][: cls.MAX_BINDINGS]
        if not group_bindings:
            return None

        snippets: list[str] = []
        for binding in group_bindings:
            snippet = await cls._build_group_snippet(binding.project_dir, binding.session_id, binding.chat_id, identity)
            if not snippet:
                continue
            snippets.append(snippet)
            if len(snippets) >= cls.MAX_GROUPS:
                break

        if not snippets:
            return None

        return (
                "⚠️ RECENT GROUP INTERACTIONS WITH THIS USER "
                "(This user was recently chatting with you in group chats. "
                "Use this context to understand what they might be following up on):\n"
                + "\n\n".join(snippets)
                + "\n---END CROSS-GROUP CONTEXT---"
        )

    @classmethod
    async def _resolve_identity(
            cls,
            *,
            session_id: str,
            user_id: str | None,
    ) -> IMIdentity | None:
        messages = await Session.stream_messages(session_id)
        sender_id = cls._sender_id_from_user_id(user_id)
        for message in reversed(messages):
            if not isinstance(message.info, UserMessage):
                continue
            parsed = cls._parse_identity_from_message(message)
            if sender_id and not parsed.sender_id:
                parsed.sender_id = sender_id
            if parsed.sender_id or parsed.sender_username or parsed.sender_name:
                return parsed
        if not sender_id:
            return None
        return IMIdentity(sender_id=sender_id)

    @classmethod
    async def _build_group_snippet(
            cls,
            project_dir: str,
            session_id: str,
            chat_id: str,
            identity: IMIdentity,
    ) -> str | None:
        async def _load() -> tuple[SessionRow | None, list[MessageWithParts]]:
            row = await Session.get(session_id)
            messages = await Session.stream_messages(session_id)
            return row, messages

        row, messages = await Instance.provide(project_dir, _load, init=instance_bootstrap)
        visible = cls._visible_group_messages(messages)
        if not visible:
            return None

        match_indexes = [
            index
            for index, message in enumerate(visible)
            if cls._matches_identity(message, identity)
        ]
        if not match_indexes:
            return None

        last_match = match_indexes[-1]
        start = max(0, last_match - cls.WINDOW_BEFORE)
        end = min(len(visible), last_match + cls.WINDOW_AFTER)
        title = chat_id
        if row is not None:
            normalized_title = row.title.strip()
            if normalized_title:
                title = normalized_title
        excerpt = "\n".join(
            f"[{cls._format_time(message.timestamp)}] [{message.label}]: {message.text}"
            for message in visible[start:end]
        )
        return f"--- {title} (chatId: {chat_id}) ---\n{excerpt}"

    @classmethod
    def _visible_group_messages(cls, messages: list[MessageWithParts]) -> list[VisibleGroupMessage]:
        visible: list[VisibleGroupMessage] = []
        for message in messages:
            text = cls._extract_visible_text(message)
            if not text:
                continue
            if isinstance(message.info, AssistantMessage):
                visible.append(VisibleGroupMessage(
                    label="Alma",
                    text=text,
                    timestamp=message.info.time.created,
                    is_alma=True,
                ))
                continue
            if not isinstance(message.info, UserMessage):
                continue
            identity = cls._parse_identity_from_message(message)
            label = (
                    identity.sender_name
                    or identity.sender_username
                    or identity.sender_id
                    or "Unknown"
            )
            visible.append(VisibleGroupMessage(
                label=label,
                text=text,
                timestamp=message.info.time.created,
                sender_id=identity.sender_id,
                sender_name=identity.sender_name,
                sender_username=identity.sender_username,
            ))
        return visible

    @classmethod
    def _parse_identity_from_message(cls, message: MessageWithParts) -> IMIdentity:
        sender_id = None
        sender_name = None
        sender_username = None
        for part in message.parts:
            if not isinstance(part, TextPart) or not part.synthetic:
                continue
            text = (part.text or "").strip()
            if not text.startswith("[IM Context]"):
                continue
            if match := _SENDER_ID_RE.search(text):
                sender_id = match.group(1).strip()
            if match := _SENDER_NAME_RE.search(text):
                sender_name = match.group(1).strip()
            if match := _SENDER_USERNAME_RE.search(text):
                sender_username = cls._normalize_username(match.group(1).strip())
        return IMIdentity(
            sender_id=sender_id,
            sender_name=sender_name,
            sender_username=sender_username,
        )

    @classmethod
    def _extract_visible_text(cls, message: MessageWithParts) -> str:
        parts = [
            " ".join(part.text.split())
            for part in message.parts
            if isinstance(part, TextPart)
               and not part.synthetic
               and part.text
               and part.text.strip()
        ]
        return "\n".join(parts).strip()

    @classmethod
    def _matches_identity(cls, message: VisibleGroupMessage, identity: IMIdentity) -> bool:
        if identity.sender_id and message.sender_id and message.sender_id == identity.sender_id:
            return True
        if (
                identity.sender_username
                and message.sender_username
                and cls._normalize_username(message.sender_username) == identity.sender_username
        ):
            return True
        if (
                identity.sender_name
                and message.sender_name
                and message.sender_name.strip() == identity.sender_name.strip()
        ):
            return True
        return False

    @staticmethod
    def _sender_id_from_user_id(user_id: str | None) -> str | None:
        if not user_id or ":" not in user_id:
            return None
        _platform, _, sender_id = user_id.partition(":")
        return sender_id.strip() or None

    @staticmethod
    def _normalize_username(raw: str | None) -> str | None:
        text = (raw or "").strip()
        if not text:
            return None
        return f"@{text.lstrip('@')}"

    @staticmethod
    def _format_time(timestamp: float | None) -> str:
        if timestamp is None:
            return "??:??"
        return datetime.fromtimestamp(timestamp).strftime("%H:%M")
