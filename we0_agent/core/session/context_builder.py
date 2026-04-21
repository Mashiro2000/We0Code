"""Mode-aware facade for prompt context assembly."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, PrivateAttr

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.session.context_builders.base import (
    BaseContextBuilder,
    ContextReminderBlock,
    EphemeralContextBlock,
    SelectionCandidate,
    SemanticMemoryPayload,
)
from we0_agent.core.we0.context_builders.im import IMContextBuilder
from we0_agent.core.session.context_builders.tui import TUIContextBuilder


class ContextBuilder(BaseModel):
    """Facade that delegates to mode-specific builders."""

    session_id: str
    provider_id: str
    model_id: str
    mode: AgentMode = AgentMode.TUI
    source: Optional[ChannelSource] = None
    user_id: Optional[str] = None
    parent_session_id: Optional[str] = None

    _delegate: BaseContextBuilder = PrivateAttr()

    def model_post_init(self, __context: object) -> None:
        payload = self.model_dump()
        self._delegate = self._builder_cls_for_mode()(**payload)

    def _builder_cls_for_mode(self) -> type[BaseContextBuilder]:
        return IMContextBuilder if self.mode.is_im else TUIContextBuilder

    @property
    def is_im(self) -> bool:
        return self._delegate.is_im

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        return await self._delegate.build_system(selected_skills=selected_skills)

    async def build_context_reminder(self, user_text: str = "") -> str:
        return await self._delegate.build_context_reminder(user_text=user_text)

    async def build_context_reminder_blocks(self, user_text: str = "") -> List[ContextReminderBlock]:
        current_impl = getattr(self.build_context_reminder, "__func__", None)
        if current_impl is not _ORIGINAL_CONTEXT_BUILDER_BUILD_CONTEXT_REMINDER:
            text = await self.build_context_reminder(user_text=user_text)
            normalized = (text or "").strip()
            if not normalized:
                return []
            return [ContextReminderBlock(source="context_reminder", text=normalized)]
        return await self._delegate.build_context_reminder_blocks(user_text=user_text)

    async def build_user_context_prefix(self) -> Optional[str]:
        return await self._delegate.build_user_context_prefix()

    async def build_onboarding_instruction(self) -> Optional[str]:
        return await self._delegate.build_onboarding_instruction()

    async def build_parent_thread_payload(self) -> Optional[str]:
        return await self._delegate.build_parent_thread_payload()

    async def build_ephemeral_context(self) -> Optional[str]:
        return await self._delegate.build_ephemeral_context()

    async def build_ephemeral_blocks(self) -> List[EphemeralContextBlock]:
        current_impl = getattr(self.build_ephemeral_context, "__func__", None)
        if current_impl is not _ORIGINAL_CONTEXT_BUILDER_BUILD_EPHEMERAL_CONTEXT:
            text = await self.build_ephemeral_context()
            normalized = (text or "").strip()
            if not normalized:
                return []
            return [EphemeralContextBlock(source="ephemeral_context", text=normalized)]
        return await self._delegate.build_ephemeral_blocks()

    async def build_semantic_memory(self, user_text: str) -> Optional[SemanticMemoryPayload]:
        return await self._delegate.build_semantic_memory(user_text)

    async def analyze_tools(
            self,
            user_text: str,
            available_tools: List[SelectionCandidate],
    ) -> Optional[List[str]]:
        return await self._delegate.analyze_tools(user_text, available_tools)

    async def analyze_skills(self, user_text: str) -> Optional[List[str]]:
        return await self._delegate.analyze_skills(user_text)

    async def build_selected_skills_payload(
            self,
            selected_skills: Optional[List[str]],
    ) -> Optional[str]:
        return await self._delegate.build_selected_skills_payload(selected_skills)


_ORIGINAL_CONTEXT_BUILDER_BUILD_EPHEMERAL_CONTEXT = ContextBuilder.build_ephemeral_context
_ORIGINAL_CONTEXT_BUILDER_BUILD_CONTEXT_REMINDER = ContextBuilder.build_context_reminder
