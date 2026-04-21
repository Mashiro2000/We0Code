from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.session.context_builders.base import (
    ContextReminderBlock,
    EphemeralContextBlock,
    SemanticMemoryPayload,
)
from we0_agent.core.session.im_context_metadata import IMContextMetadataFactory


class IMVolatileContextPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    onboarding_instruction: Optional[str] = None
    context_reminder_blocks: tuple[ContextReminderBlock, ...] = ()
    ephemeral_blocks: tuple[EphemeralContextBlock, ...] = ()

    @property
    def has_any(self) -> bool:
        return any(
            value and value.strip()
            for value in (
                self.onboarding_instruction,
            )
        ) or bool(self.context_reminder_blocks) or bool(self.ephemeral_blocks)

    def render_layers(self) -> tuple[tuple[str, str], ...]:
        layers: list[tuple[str, str]] = []
        if self.onboarding_instruction and self.onboarding_instruction.strip():
            layers.append(("onboarding_instruction", self.onboarding_instruction.strip()))
        reminder_text = "\n".join(
            block.text.strip()
            for block in self.context_reminder_blocks
            if block.text.strip()
        )
        if reminder_text:
            layers.append(("context_reminder", f"[Context: {reminder_text}]"))
        for block in self.ephemeral_blocks:
            normalized = block.text.strip()
            if normalized:
                layers.append((block.source, normalized))
        return tuple(layers)

    @staticmethod
    def layer_metadata(source: str) -> dict[str, Any]:
        return IMContextMetadataFactory.volatile_layer(source)


class IMTurnState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    user_message_id: str
    user_text: str = ""
    prompt_payload_computed: bool = False
    semantic_memory: Optional[SemanticMemoryPayload] = None
    volatile_payload: IMVolatileContextPayload = Field(default_factory=IMVolatileContextPayload)
    skills_computed: bool = False
    selected_skills: Optional[List[str]] = None
    selected_skills_payload: Optional[str] = None
    tools_computed: bool = False
    selected_tools: Optional[List[str]] = None


class IMTurnStateRegistry(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessions: Dict[str, IMTurnState] = Field(default_factory=dict)

    def begin_turn(
            self,
            *,
            session_id: str,
            user_message_id: str,
            user_text: str,
    ) -> IMTurnState:
        existing = self.sessions.get(session_id)
        if existing is None or existing.user_message_id != user_message_id:
            current = IMTurnState(
                user_message_id=user_message_id,
                user_text=user_text,
            )
            self.sessions[session_id] = current
            return current

        if user_text and existing.user_text != user_text:
            existing.user_text = user_text
        return existing

    def get(self, session_id: str) -> Optional[IMTurnState]:
        return self.sessions.get(session_id)

    def clear(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)


im_turn_state_registry = IMTurnStateRegistry()
