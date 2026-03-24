"""Mode-aware facade for prompt context assembly."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, PrivateAttr

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.session.context_builders.base import (
    BaseContextBuilder,
    SelectionCandidate,
    SemanticMemoryPayload,
)
from we0_agent.core.session.context_builders.im import IMContextBuilder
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
