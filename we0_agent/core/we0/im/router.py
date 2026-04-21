from __future__ import annotations

import inspect
import os
import time
from collections.abc import Awaitable, Callable

from loguru import logger

from we0_agent.core.we0.im.config import IMRoutingConfig
from we0_agent.core.we0.im.models import (
    IMConversationBinding,
    IMConversationRef,
    IMInboundMessage,
    IMRoute,
)
from we0_agent.core.we0.im.store import IMBindingStore
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db

ProjectResolver = Callable[[IMInboundMessage], str | None | Awaitable[str | None]]


class IMRoutingError(RuntimeError):
    """Raised when an IM conversation cannot be mapped to a project/session."""


class IMRouter:
    """Resolve IM conversations to project/session bindings."""

    def __init__(
            self,
            *,
            project_resolver: ProjectResolver | None = None,
            routing: IMRoutingConfig | None = None,
    ) -> None:
        self._project_resolver = project_resolver
        self._routing = routing or IMRoutingConfig()

    async def get_binding(self, conversation: IMConversationRef) -> IMConversationBinding | None:
        return await IMBindingStore.get(conversation.key())

    async def resolve(
            self,
            inbound: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        conversation = inbound.conversation
        binding = await self.get_binding(conversation)

        resolved_project = project_dir
        if resolved_project is None and binding is not None:
            resolved_project = binding.project_dir
        if resolved_project is None:
            resolved_project = await self._resolve_project_dir(inbound)
        if resolved_project is None:
            raise IMRoutingError(
                f"No project binding for IM conversation {conversation.key()}. "
                "Bind the conversation to a project before using IM."
            )

        target_session_id = session_id or (binding.session_id if binding else None)
        resolved_title = title or self._default_session_title(inbound)
        if target_session_id is None and not self._routing.auto_create_session:
            raise IMRoutingError(
                f"No session binding for IM conversation {conversation.key()}. "
                "Bind the conversation to a session or enable automatic session creation."
            )
        return await self.bind(
            conversation=conversation,
            project_dir=resolved_project,
            session_id=target_session_id,
            title=resolved_title,
            metadata=(binding.metadata if binding else None),
            allow_recreate_missing_session=(
                    binding is not None
                    and session_id is None
                    and target_session_id is not None
            ),
        )

    async def bind(
            self,
            *,
            conversation: IMConversationRef,
            project_dir: str,
            session_id: str | None = None,
            title: str | None = None,
            metadata: dict | None = None,
            allow_recreate_missing_session: bool = False,
    ) -> IMRoute:
        normalized_project = os.path.abspath(os.path.expanduser(project_dir))
        resolved_session_id, created = await self._ensure_session(
            normalized_project,
            session_id=session_id,
            title=title,
            allow_recreate_missing_session=allow_recreate_missing_session,
        )

        existing = await self.get_binding(conversation)
        now = time.time()
        binding = IMConversationBinding(
            conversation_key=conversation.key(),
            platform=conversation.platform,
            chat_id=conversation.chat_id,
            thread_id=conversation.thread_id,
            project_dir=normalized_project,
            session_id=resolved_session_id,
            created_at=existing.created_at if existing else now,
            updated_at=now,
            metadata=dict(existing.metadata if existing else (metadata or {})),
        )
        await IMBindingStore.upsert(binding)
        return IMRoute(binding=binding, created_session=created)

    async def start_new_session(
            self,
            *,
            conversation: IMConversationRef,
            project_dir: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        binding = await self.get_binding(conversation)
        resolved_project = project_dir or (binding.project_dir if binding else None)
        if resolved_project is None:
            raise IMRoutingError(
                f"Cannot start a new IM session for {conversation.key()} without a project binding."
            )
        return await self.bind(
            conversation=conversation,
            project_dir=resolved_project,
            session_id=None,
            title=title,
            metadata=binding.metadata if binding else None,
        )

    async def _resolve_project_dir(self, inbound: IMInboundMessage) -> str | None:
        if self._project_resolver is None:
            return None
        result = self._project_resolver(inbound)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, str):
            return None
        return os.path.abspath(os.path.expanduser(result))

    async def _ensure_session(
            self,
            project_dir: str,
            *,
            session_id: str | None = None,
            title: str | None = None,
            allow_recreate_missing_session: bool = False,
    ) -> tuple[str, bool]:
        async def _run() -> tuple[str, bool]:
            await storage_db.init()
            if session_id:
                row = await Session.get(session_id)
                if row is None:
                    if allow_recreate_missing_session:
                        logger.warning(
                            f"IM binding pointed to missing session in {project_dir}: "
                            f"{session_id}. Creating a fresh session instead."
                        )
                        row = await Session.create(title=title)
                        return row.id, True
                    raise IMRoutingError(
                        f"Session not found in project {project_dir}: {session_id}"
                    )
                return row.id, False
            row = await Session.create(title=title)
            return row.id, True

        return await Instance.provide(project_dir, _run, init=instance_bootstrap)

    def _default_session_title(self, inbound: IMInboundMessage) -> str:
        fallback = self._routing.fallback_title.strip() or "IM conversation"
        sender = (inbound.sender_name or inbound.sender_id or "IM").strip()
        raw_text = (inbound.text or "").strip()
        text = raw_text.splitlines()[0][:40] if raw_text else ""
        mode = self._routing.title_mode
        if mode == "platform":
            platform = inbound.conversation.platform.strip()
            return f"{platform.title()} conversation" if platform else fallback
        if mode == "sender":
            return sender or fallback
        if text and sender:
            return f"{sender}: {text}"
        if text:
            return text
        if inbound.attachments:
            if sender:
                return f"{sender}: {len(inbound.attachments)} attachment(s)"
            return f"{len(inbound.attachments)} attachment(s)"
        if sender:
            return f"{sender}: {fallback}"
        return fallback
