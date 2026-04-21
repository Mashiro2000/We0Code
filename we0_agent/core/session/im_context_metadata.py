from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from we0_agent.core.session.message import (
    CompactionPart,
    CompactionPreservedSegment,
    CompactionPreservedTail,
    CompactionSummaryMetadata,
    TextPart,
)


IMContextTier = Literal["temporary", "persisted"]
IMContextCategory = Literal["onboarding", "reminder", "memory", "room", "skills", "thread", "summary"]
IM_EPHEMERAL_ROOM_SOURCES = frozenset({
    "ephemeral_context",
    "private_relationship",
    "recent_private_chat_continuity",
    "recent_return_aftereffect",
    "recent_group_history",
    "people_profiles",
    "group_rules",
    "recent_group_interactions",
})


class IMContextTextMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    im_context_tier: IMContextTier
    im_context_category: IMContextCategory


class IMMemorySnippetMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    content: str


class IMOnboardingInstructionMetadata(IMContextTextMetadata):
    source: Literal["onboarding_instruction"] = "onboarding_instruction"
    im_context_tier: Literal["temporary"] = "temporary"
    im_context_category: Literal["onboarding"] = "onboarding"


class IMReminderContextMetadata(IMContextTextMetadata):
    source: Literal["context_reminder"] = "context_reminder"
    im_context_tier: Literal["temporary"] = "temporary"
    im_context_category: Literal["reminder"] = "reminder"


class IMEphemeralContextMetadata(IMContextTextMetadata):
    source: str = "ephemeral_context"
    im_context_tier: Literal["temporary"] = "temporary"
    im_context_category: Literal["room"] = "room"

    @field_validator("source")
    @classmethod
    def _validate_source(cls, value: str) -> str:
        if value not in IM_EPHEMERAL_ROOM_SOURCES:
            raise ValueError(f"Unsupported IM ephemeral room source: {value}")
        return value


class IMSemanticMemoryMetadata(IMContextTextMetadata):
    source: Literal["semantic_memory"] = "semantic_memory"
    im_context_tier: Literal["temporary"] = "temporary"
    im_context_category: Literal["memory"] = "memory"
    memories: list[IMMemorySnippetMetadata] = Field(default_factory=list)


class IMSelectedSkillsMetadata(IMContextTextMetadata):
    source: Literal["selected_skills"] = "selected_skills"
    im_context_tier: Literal["temporary"] = "temporary"
    im_context_category: Literal["skills"] = "skills"
    skills: list[str] = Field(default_factory=list)


class IMParentThreadMetadata(IMContextTextMetadata):
    source: Literal["parent_thread"] = "parent_thread"
    im_context_tier: Literal["persisted"] = "persisted"
    im_context_category: Literal["thread"] = "thread"


class IMCompactionSummaryTextMetadata(IMContextTextMetadata):
    source: Literal["compaction_summary"] = "compaction_summary"
    im_context_tier: Literal["persisted"] = "persisted"
    im_context_category: Literal["summary"] = "summary"
    summary_message_id: str
    preserved_tail: CompactionPreservedTail | None = None
    preserved_segment: CompactionPreservedSegment | None = None
    messages_summarized: int | None = None


class IMContextMetadataFactory:
    @staticmethod
    def onboarding_instruction() -> dict[str, Any]:
        return IMOnboardingInstructionMetadata().model_dump()

    @staticmethod
    def context_reminder() -> dict[str, Any]:
        return IMReminderContextMetadata().model_dump()

    @staticmethod
    def ephemeral_context(*, source: str = "ephemeral_context") -> dict[str, Any]:
        return IMEphemeralContextMetadata(source=source).model_dump()

    @staticmethod
    def volatile_layer(source: str) -> dict[str, Any]:
        if source == "onboarding_instruction":
            return IMContextMetadataFactory.onboarding_instruction()
        if source == "context_reminder":
            return IMContextMetadataFactory.context_reminder()
        if source in IM_EPHEMERAL_ROOM_SOURCES:
            return IMContextMetadataFactory.ephemeral_context(source=source)
        raise ValueError(f"Unsupported IM volatile metadata source: {source}")

    @staticmethod
    def semantic_memory(*, memories: list[IMMemorySnippetMetadata]) -> dict[str, Any]:
        return IMSemanticMemoryMetadata(memories=memories).model_dump()

    @staticmethod
    def selected_skills(*, skills: list[str]) -> dict[str, Any]:
        return IMSelectedSkillsMetadata(skills=skills).model_dump()

    @staticmethod
    def parent_thread() -> dict[str, Any]:
        return IMParentThreadMetadata().model_dump()

    @staticmethod
    def compaction_summary(
            *,
            summary_message_id: str,
            summary_metadata: CompactionSummaryMetadata | None = None,
    ) -> dict[str, Any]:
        payload = IMCompactionSummaryTextMetadata(
            summary_message_id=summary_message_id,
            preserved_tail=summary_metadata.preserved_tail if summary_metadata is not None else None,
            preserved_segment=summary_metadata.preserved_segment if summary_metadata is not None else None,
            messages_summarized=summary_metadata.messages_summarized if summary_metadata is not None else None,
        )
        return payload.model_dump(exclude_none=True)


class IMContextOrdering:
    @staticmethod
    def source_priority(source: object) -> int:
        if source == "compaction_summary":
            return -380
        if source == "parent_thread":
            return -370
        if source == "durable_memory_prefix":
            return -360
        if source == "onboarding_instruction":
            return -350
        if source == "context_reminder":
            return -300
        if source == "semantic_memory":
            return -250
        if source in IM_EPHEMERAL_ROOM_SOURCES:
            return -200
        if source == "selected_skills":
            return -150
        return 0

    @staticmethod
    def insert_synthetic_part(
            parts: list[Any],
            part: TextPart,
            *,
            preserve_compaction_marker: bool,
    ) -> None:
        new_priority = IMContextOrdering.source_priority((part.metadata or {}).get("source"))
        insert_idx = 0
        while insert_idx < len(parts):
            existing = parts[insert_idx]
            if preserve_compaction_marker and isinstance(existing, CompactionPart):
                insert_idx += 1
                continue
            if not isinstance(existing, TextPart) or not existing.synthetic:
                break
            existing_priority = IMContextOrdering.source_priority((existing.metadata or {}).get("source"))
            if existing_priority > new_priority:
                break
            insert_idx += 1
        parts.insert(insert_idx, part)
