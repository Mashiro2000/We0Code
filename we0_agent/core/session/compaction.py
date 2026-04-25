"""Session compaction for context management."""
from __future__ import annotations

import copy
import html
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional, cast

from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.common.domain.entities.bus_message import SessionCompactedPayload
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.agent_manager import BackgroundAgentInfo, get_agent_manager
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.file.time import FileTime
from we0_agent.core.memory.system_prompt_cache import system_prompt_cache
from we0_agent.core.memory.user_context_cache import user_context_cache
from we0_agent.core.we0.im.stable_file_cache import im_stable_file_cache
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ExperimentalChatMessagesTransformHookInput,
    ExperimentalChatMessagesTransformHookOutput,
    ExperimentalSessionCompactingHookInput,
    ExperimentalSessionCompactingHookOutput,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.session.im_context_metadata import IMContextMetadataFactory, IMContextOrdering
from we0_agent.core.session.llm import StreamInput
from we0_agent.core.session.message import (
    AssistantMessage,
    ContextOverflowError,
    CompactionPreservedSegment,
    CompactionPreservedTail,
    CompactionSummaryMetadata,
    CompactionPart,
    FILE_ATTACHMENT_CONTENT_SOURCE,
    MessageModel,
    MessagePath,
    MicrocompactBoundaryMetadata,
    PostCompactTaskStatusMetadata,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeStart,
    Tokens,
    ToolPart,
    ToolStateCompleted,
    UserMessage,
)
from we0_agent.core.session.processor import SessionProcessor, ascending_id, _now
from we0_agent.core.session.runtime_lane import (
    RuntimeGate,
    RuntimeGateDecision,
    RuntimeLaneRegistry,
)

if TYPE_CHECKING:
    from we0_agent.core.session.session import MessageWithParts
    from we0_agent.core.storage.schema import SessionRow

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

COMPACTION_BUFFER = 20_000
MICROCOMPACT_CLEARED_TOOL_RESULT = "[Old tool result content cleared]"
POST_COMPACT_MAX_RECENT_FILES = 5
POST_COMPACT_CANDIDATE_RECENT_FILES = 8
POST_COMPACT_TOKEN_BUDGET = 12_000
POST_COMPACT_PLAN_TOKEN_LIMIT = 4_000
POST_COMPACT_FILE_TOKEN_LIMIT = 3_000
POST_COMPACT_PLAN_MODE_TOKEN_LIMIT = 600
POST_COMPACT_TASK_STATUS_TOKEN_LIMIT = 800
POST_COMPACT_MAX_TASK_STATUS_CANDIDATES = 12
POST_COMPACT_MAX_INVOKED_SKILLS = 3
POST_COMPACT_SKILL_TOKEN_LIMIT = 3_000
COMPACTION_PRESERVE_MIN_TOKENS = 6_000
COMPACTION_PRESERVE_MIN_TEXT_MESSAGES = 4
COMPACTION_PRESERVE_MAX_TOKENS = 12_000
COMPACTION_MAX_PTL_RETRIES = 3
COMPACTION_MAX_INCOMPLETE_RETRIES = 2
TIME_BASED_MICROCOMPACT_TOOLS = frozenset({
    Constants.ToolNames.READ,
    Constants.ToolNames.WRITE,
    Constants.ToolNames.EDIT,
    Constants.ToolNames.BASH,
    Constants.ToolNames.GLOB,
    Constants.ToolNames.GREP,
    Constants.ToolNames.WEB_SEARCH,
    Constants.ToolNames.WEB_FETCH,
})

from we0_agent.common.constants.constants import Constants as _C
from we0_agent.core.session.prompt_registry import prompts

_COMPACTION_PROMPT = prompts.get(_C.PromptKeys.COMPACTION_SUMMARY)


def _compaction_settings():
    return SettingsStore.current().code.runtime.compaction


def _build_compaction_prompt(custom_prompt: str | None) -> str:
    extra = (custom_prompt or "").strip()
    if not extra:
        return _COMPACTION_PROMPT
    return (
        f"{_COMPACTION_PROMPT}\n\n"
        "Additional instructions for this summary:\n"
        f"{extra}"
    )


def _build_partial_compaction_prompt(custom_prompt: str | None) -> str:
    partial_note = (
        "Summarize only the earlier conversation shown above. "
        "More recent messages will remain available verbatim after compaction."
    )
    extra = (custom_prompt or "").strip()
    if not extra:
        return f"{_COMPACTION_PROMPT}\n\nAdditional instructions for this summary:\n{partial_note}"
    return (
        f"{_COMPACTION_PROMPT}\n\n"
        "Additional instructions for this summary:\n"
        f"{partial_note}\n"
        f"{extra}"
    )


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------

def _estimate_tokens(text: str) -> int:
    """Estimate token count (~4 chars/token)."""
    return max(1, len(text) // 4)


def _estimate_payload_tokens(payload: Any) -> int:
    """Estimate tokens for arbitrary model input payloads."""
    if payload is None:
        return 0
    if isinstance(payload, str):
        return _estimate_tokens(payload)
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        serialized = str(payload)
    return _estimate_tokens(serialized)


# ---------------------------------------------------------------------------
# Compaction history sanitizer
# ---------------------------------------------------------------------------

class CompactionHistorySanitizer:
    """Remove compaction-only noise before sending history to the summarizer."""

    _REINJECTED_TEXT_SOURCES = frozenset({
        "agent_md",
        "available_deferred_tools",
        "compaction_summary",
        "durable_memory_prefix",
        "parent_thread",
        "skills",
        "selected_skills",
        "semantic_memory",
        "context_reminder",
        "ephemeral_context",
        "private_relationship",
        "recent_private_chat_continuity",
        "recent_return_aftereffect",
        "recent_group_history",
        "people_profiles",
        "group_rules",
        "recent_group_interactions",
        "notification",
        "team_context",
        "teammate_mailbox",
        "mcp_server_instructions",
        "invoked_skills",
        "post_compact_plan",
        "post_compact_recent_file",
        "post_compact_recent_files",
        "post_compact_plan_mode",
        "post_compact_continue",
        "post_compact_task_status",
        FILE_ATTACHMENT_CONTENT_SOURCE,
    })
    _MEDIA_PLACEHOLDERS = {
        "document": "[document]",
        "image": "[image]",
        "image_url": "[image]",
    }

    @staticmethod
    def sanitize_history(messages: "List[MessageWithParts]") -> "List[MessageWithParts]":
        sanitized_messages: List["MessageWithParts"] = []
        for message in messages:
            sanitized_messages.append(message.model_copy(update={
                "parts": CompactionHistorySanitizer._sanitize_parts(message.parts),
            }))
        return sanitized_messages

    @staticmethod
    def sanitize_model_messages(messages: List[dict[str, Any]]) -> List[dict[str, Any]]:
        sanitized_messages: List[dict[str, Any]] = []
        for message in messages:
            sanitized_message = dict(message)
            if "content" in sanitized_message:
                sanitized_message["content"] = CompactionHistorySanitizer._sanitize_content(
                    sanitized_message["content"]
                )
            sanitized_messages.append(sanitized_message)
        return sanitized_messages

    @staticmethod
    def _sanitize_parts(parts: List[Any]) -> List[Any]:
        sanitized_parts: List[Any] = []
        for part in parts:
            if CompactionHistorySanitizer._should_strip_part(part):
                continue
            sanitized_parts.append(part)
        return sanitized_parts

    @staticmethod
    def _should_strip_part(part: Any) -> bool:
        if not isinstance(part, TextPart) or not part.synthetic:
            return False
        metadata = part.metadata or {}
        source = metadata.get("source")
        return isinstance(source, str) and source in CompactionHistorySanitizer._REINJECTED_TEXT_SOURCES

    @staticmethod
    def _sanitize_content(content: Any) -> Any:
        if not isinstance(content, list):
            return content

        sanitized_blocks: List[Any] = []
        for block in content:
            if not isinstance(block, dict):
                sanitized_blocks.append(block)
                continue

            placeholder = CompactionHistorySanitizer._media_placeholder(block)
            if placeholder is not None:
                sanitized_blocks.append({"type": "text", "text": placeholder})
                continue

            if block.get("type") == "tool_result" and isinstance(block.get("content"), list):
                sanitized_blocks.append({
                    **block,
                    "content": CompactionHistorySanitizer._sanitize_content(block["content"]),
                })
                continue

            sanitized_blocks.append(block)
        return sanitized_blocks

    @staticmethod
    def _media_placeholder(block: dict[str, Any]) -> str | None:
        block_type = block.get("type")
        if not isinstance(block_type, str):
            return None
        return CompactionHistorySanitizer._MEDIA_PLACEHOLDERS.get(block_type)


class CompactionPreservedTailPlanner:
    """Select a recent suffix to keep verbatim after compaction."""

    class Selection(BaseModel):
        start_index: int
        estimated_tokens: int
        text_message_count: int

    @staticmethod
    def build(
            messages: "List[MessageWithParts]",
            *,
            parent_id: str,
    ) -> List["MessageWithParts"]:
        from we0_agent.core.session.helper.loop_helper import messages_to_model

        parent_index = next(
            (index for index, message in enumerate(messages) if message.info.id == parent_id),
            -1,
        )
        if parent_index <= 0:
            return []

        floor_index = CompactionPreservedTailPlanner._floor_index(
            messages,
            parent_index=parent_index,
        )
        candidates = messages[floor_index:parent_index]
        user_indices = [
            index
            for index, message in enumerate(candidates)
            if isinstance(message.info, UserMessage)
        ]
        if len(user_indices) < 2:
            return []
        selection = CompactionPreservedTailPlanner._select_suffix(
            candidates,
            user_indices=user_indices,
            messages_to_model=messages_to_model,
        )
        if selection is None:
            return []
        return candidates[selection.start_index:]

    @staticmethod
    def summarize_prefix(
            messages: "List[MessageWithParts]",
            *,
            parent_id: str,
            preserved_tail: "List[MessageWithParts]",
    ) -> List["MessageWithParts"]:
        parent_index = next(
            (index for index, message in enumerate(messages) if message.info.id == parent_id),
            -1,
        )
        if parent_index <= 0:
            return messages
        floor_index = CompactionPreservedTailPlanner._floor_index(
            messages,
            parent_index=parent_index,
        )
        if not preserved_tail:
            return messages[floor_index:parent_index]

        preserved_ids = {
            message.info.id
            for message in preserved_tail
        }
        prefix: List["MessageWithParts"] = []
        for message in messages[floor_index:parent_index]:
            if message.info.id in preserved_ids:
                break
            prefix.append(message)
        return prefix

    @staticmethod
    def metadata(preserved_tail: "List[MessageWithParts]") -> dict[str, Any] | None:
        if not preserved_tail:
            return None
        metadata = CompactionSummaryMetadata(
            preserved_tail=CompactionPreservedTail(
                message_ids=[message.info.id for message in preserved_tail]
            )
        )
        return metadata.model_dump(exclude_none=True)

    @staticmethod
    def metadata_for_summary(
            *,
            preserved_tail: "List[MessageWithParts]",
            anchor_message_id: str,
    ) -> dict[str, Any] | None:
        if not preserved_tail:
            return None
        preserved_ids = [message.info.id for message in preserved_tail]
        metadata = CompactionSummaryMetadata(
            preserved_tail=CompactionPreservedTail(
                message_ids=preserved_ids,
            ),
            preserved_segment=CompactionPreservedSegment(
                head_message_id=preserved_ids[0],
                anchor_message_id=anchor_message_id,
                tail_message_id=preserved_ids[-1],
                message_ids=preserved_ids,
            ),
        )
        return metadata.model_dump(exclude_none=True)

    @staticmethod
    def _estimate_tokens(
            messages: "List[MessageWithParts]",
            *,
            messages_to_model,
    ) -> int:
        model_messages = messages_to_model(
            messages,
            include_tool_references=False,
        )
        return sum(_estimate_payload_tokens(message) for message in model_messages)

    @staticmethod
    def _select_suffix(
            messages: "List[MessageWithParts]",
            *,
            user_indices: List[int],
            messages_to_model,
    ) -> "Selection | None":
        fallback_selection: CompactionPreservedTailPlanner.Selection | None = None

        for start_index in reversed(user_indices[1:]):
            suffix = messages[start_index:]
            selection = CompactionPreservedTailPlanner.Selection(
                start_index=start_index,
                estimated_tokens=CompactionPreservedTailPlanner._estimate_tokens(
                    suffix,
                    messages_to_model=messages_to_model,
                ),
                text_message_count=CompactionPreservedTailPlanner._count_text_messages(suffix),
            )

            if selection.estimated_tokens > COMPACTION_PRESERVE_MAX_TOKENS:
                if fallback_selection is not None:
                    return fallback_selection
                continue

            fallback_selection = selection
            if (
                    selection.estimated_tokens >= COMPACTION_PRESERVE_MIN_TOKENS
                    and selection.text_message_count >= COMPACTION_PRESERVE_MIN_TEXT_MESSAGES
            ):
                return selection

        return fallback_selection

    @staticmethod
    def _count_text_messages(messages: "List[MessageWithParts]") -> int:
        return sum(
            1
            for message in messages
            if CompactionPreservedTailPlanner._has_text_content(message)
        )

    @staticmethod
    def _has_text_content(message: "MessageWithParts") -> bool:
        for part in message.parts:
            if not isinstance(part, TextPart):
                continue
            if part.ignored or part.display_only:
                continue
            if part.text:
                return True
        return False

    @staticmethod
    def _floor_index(
            messages: "List[MessageWithParts]",
            *,
            parent_index: int,
    ) -> int:
        latest_summary_index = -1
        for index, message in enumerate(messages[:parent_index]):
            if not isinstance(message.info, UserMessage):
                continue
            if not any(isinstance(part, CompactionPart) for part in message.parts):
                continue

            summary_index = next(
                (
                    candidate_index
                    for candidate_index in range(index + 1, parent_index)
                    if CompactionPreservedTailPlanner._is_completed_summary(
                        messages[candidate_index],
                        parent_id=message.info.id,
                    )
                ),
                -1,
            )
            if summary_index >= 0:
                latest_summary_index = summary_index

        if latest_summary_index < 0:
            return 0
        return latest_summary_index + 1

    @staticmethod
    def _is_completed_summary(
            message: "MessageWithParts",
            *,
            parent_id: str,
    ) -> bool:
        return (
            isinstance(message.info, AssistantMessage)
            and message.info.parent_id == parent_id
            and bool(message.info.summary)
            and bool(message.info.finish)
            and message.info.error is None
        )


class CompactionRetryPlanner:
    """Retry compaction after prompt-too-long by trimming the oldest turns."""

    _RETRY_NOTE = (
        "Earlier conversation was truncated after a compaction prompt-too-long error. "
        "Summarize only the remaining messages shown above."
    )
    _RETRY_MARKER_TEXT = "[earlier conversation truncated for compaction retry]"
    _RETRY_MARKER_SOURCE = "compaction_retry_marker"

    class TruncatedMessages(BaseModel):
        messages: List[Any] = Field(default_factory=list)
        dropped_groups: int = 0

    @staticmethod
    def build_prompt(prompt_text: str, *, attempt: int) -> str:
        if attempt <= 0:
            return prompt_text
        return "\n\n".join([prompt_text, CompactionRetryPlanner._RETRY_NOTE])

    @staticmethod
    def truncate_head(
            messages: "List[MessageWithParts]",
            *,
            error: ContextOverflowError | None = None,
    ) -> "TruncatedMessages | None":
        input_messages = CompactionRetryPlanner._strip_retry_marker(messages)
        groups = CompactionRetryPlanner._group_by_api_round(input_messages)
        if len(groups) < 2:
            return None
        drop_count = CompactionRetryPlanner._drop_count(
            groups,
            error=error,
        )
        remaining = [
            message
            for group in groups[drop_count:]
            for message in group
        ]
        if not remaining:
            return None
        if isinstance(remaining[0].info, AssistantMessage):
            remaining = [
                CompactionRetryPlanner._build_retry_marker(remaining[0]),
                *remaining,
            ]
        return CompactionRetryPlanner.TruncatedMessages(
            messages=remaining,
            dropped_groups=drop_count,
        )

    @staticmethod
    def _drop_count(
            groups: "List[List[MessageWithParts]]",
            *,
            error: ContextOverflowError | None,
    ) -> int:
        token_gap = CompactionRetryPlanner._prompt_too_long_token_gap(error)
        if token_gap is None:
            return min(
                max(1, int(len(groups) * 0.2)),
                len(groups) - 1,
            )

        accumulated = 0
        drop_count = 0
        for group in groups:
            accumulated += CompactionRetryPlanner._estimate_group_tokens(group)
            drop_count += 1
            if accumulated >= token_gap:
                break
        return min(max(drop_count, 1), len(groups) - 1)

    @staticmethod
    def _prompt_too_long_token_gap(
            error: ContextOverflowError | None,
    ) -> int | None:
        if error is None:
            return None

        for raw in [error.message, error.response_body]:
            parsed = CompactionRetryPlanner._parse_prompt_too_long_token_counts(raw)
            if parsed is None:
                continue
            actual_tokens, limit_tokens = parsed
            gap = actual_tokens - limit_tokens
            if gap > 0:
                return gap
        return None

    @staticmethod
    def _parse_prompt_too_long_token_counts(
            raw: str | None,
    ) -> tuple[int, int] | None:
        if not isinstance(raw, str) or not raw.strip():
            return None
        match = re.search(
            r"prompt is too long[^0-9]*(\d+)\s*tokens?\s*>\s*(\d+)",
            raw,
            re.IGNORECASE,
        )
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    @staticmethod
    def _estimate_group_tokens(
            messages: "List[MessageWithParts]",
    ) -> int:
        from we0_agent.core.session.helper.loop_helper import messages_to_model

        model_messages = messages_to_model(
            messages,
            include_tool_references=False,
        )
        return sum(_estimate_payload_tokens(message) for message in model_messages)

    @staticmethod
    def _group_by_api_round(
            messages: "List[MessageWithParts]",
    ) -> List["List[MessageWithParts]"]:
        groups: List[List["MessageWithParts"]] = []
        current: List["MessageWithParts"] = []
        last_assistant_id: str | None = None

        for message in messages:
            if (
                    isinstance(message.info, AssistantMessage)
                    and message.info.id != last_assistant_id
                    and current
            ):
                groups.append(current)
                current = [message]
            else:
                current.append(message)
            if isinstance(message.info, AssistantMessage):
                last_assistant_id = message.info.id

        if current:
            groups.append(current)
        return groups

    @staticmethod
    def _strip_retry_marker(
            messages: "List[MessageWithParts]",
    ) -> "List[MessageWithParts]":
        if not messages:
            return messages
        first = messages[0]
        if not isinstance(first.info, UserMessage):
            return messages
        if len(first.parts) != 1 or not isinstance(first.parts[0], TextPart):
            return messages
        part = first.parts[0]
        if (part.metadata or {}).get("source") != CompactionRetryPlanner._RETRY_MARKER_SOURCE:
            return messages
        return messages[1:]

    @staticmethod
    def _build_retry_marker(anchor: "MessageWithParts") -> "MessageWithParts":
        from we0_agent.core.session.session import MessageWithParts

        anchor_info = anchor.info
        if isinstance(anchor_info, UserMessage):
            model = anchor_info.model
            agent = anchor_info.agent
            mode = anchor_info.mode
            source = anchor_info.source
            user_id = anchor_info.user_id
        else:
            model = MessageModel(
                provider_id=anchor_info.provider_id,
                model_id=anchor_info.model_id,
            )
            agent = anchor_info.agent
            mode = AgentMode.TUI
            source = None
            user_id = None

        message_id = ascending_id("message")
        return MessageWithParts(
            info=UserMessage(
                id=message_id,
                session_id=anchor_info.session_id,
                time=TimeCreated(created=_now()),
                agent=agent,
                model=model,
                mode=mode,
                source=source,
                user_id=user_id,
            ),
            parts=[
                TextPart(
                    id=ascending_id("part"),
                    session_id=anchor_info.session_id,
                    message_id=message_id,
                    text=CompactionRetryPlanner._RETRY_MARKER_TEXT,
                    synthetic=True,
                    metadata={"source": CompactionRetryPlanner._RETRY_MARKER_SOURCE},
                )
            ],
        )


class InvokedSkillRestoreRecord(BaseModel):
    name: str
    location: str
    content: str
    allowed_tools: List[str] = Field(default_factory=list)

    @property
    def identity_key(self) -> str:
        return self.location.strip() or self.name.strip()


class InvokedSkillRestoreParser:
    _SKILL_TAG_RE = re.compile(r"<skill\b([^>]*)>([\s\S]*?)</skill>", re.IGNORECASE)
    _ATTR_RE = re.compile(r'(\w+)="([^"]*)"')

    @staticmethod
    def parse_output(output: str) -> InvokedSkillRestoreRecord | None:
        if not isinstance(output, str) or not output.strip():
            return None
        match = InvokedSkillRestoreParser._SKILL_TAG_RE.search(output)
        if match is None:
            return None

        raw_attrs = match.group(1) or ""
        attrs = {
            key: html.unescape(value)
            for key, value in InvokedSkillRestoreParser._ATTR_RE.findall(raw_attrs)
        }
        name = attrs.get("name", "").strip()
        location = attrs.get("location", "").strip()
        if not name or not location:
            return None

        allowed_tools = [
            item.strip()
            for item in attrs.get("allowed_tools", "").split(",")
            if item.strip()
        ]
        content = match.group(2).strip()
        return InvokedSkillRestoreRecord(
            name=name,
            location=location,
            content=content,
            allowed_tools=allowed_tools,
        )


class PostCompactionRestoreDiff:
    """Skip restore payload already visible in the preserved tail."""

    @staticmethod
    def should_restore_plan(
            *,
            plan_path: str,
            preserved_messages: "List[MessageWithParts]",
    ) -> bool:
        normalized_plan_path = PostCompactionRestoreDiff._normalize_path(plan_path)
        for message in preserved_messages:
            for part in message.parts:
                if not isinstance(part, TextPart):
                    continue
                metadata = part.metadata or {}
                if metadata.get("source") == "post_compact_plan":
                    existing_path = str(metadata.get("path") or "").strip()
                    if PostCompactionRestoreDiff._normalize_path(existing_path) == normalized_plan_path:
                        return False
            for path in PostCompactionRestoreDiff._read_tool_paths(message):
                if PostCompactionRestoreDiff._normalize_path(path) == normalized_plan_path:
                    return False
        return True

    @staticmethod
    def filter_recent_files(
            *,
            recent_files: List[str],
            preserved_messages: "List[MessageWithParts]",
    ) -> List[str]:
        visible_paths = PostCompactionRestoreDiff._visible_file_paths(preserved_messages)
        return [
            filepath
            for filepath in recent_files
            if PostCompactionRestoreDiff._normalize_path(filepath) not in visible_paths
        ]

    @staticmethod
    def has_visible_source(
            *,
            source: str,
            preserved_messages: "List[MessageWithParts]",
    ) -> bool:
        for message in preserved_messages:
            for part in message.parts:
                if not isinstance(part, TextPart):
                    continue
                if (part.metadata or {}).get("source") == source:
                    return True
        return False

    @staticmethod
    def visible_invoked_skill_keys(
            preserved_messages: "List[MessageWithParts]",
    ) -> set[str]:
        visible: set[str] = set()
        for message in preserved_messages:
            for part in message.parts:
                if not isinstance(part, ToolPart):
                    continue
                if part.tool != Constants.ToolNames.SKILL:
                    continue
                state = part.state
                if not isinstance(state, ToolStateCompleted):
                    continue
                parsed = InvokedSkillRestoreParser.parse_output(state.output)
                if parsed is None:
                    continue
                visible.add(parsed.identity_key)

            for part in message.parts:
                if not isinstance(part, TextPart):
                    continue
                metadata = part.metadata or {}
                if metadata.get("source") != "invoked_skills":
                    continue
                raw_keys = metadata.get("keys")
                if isinstance(raw_keys, list):
                    for item in raw_keys:
                        if isinstance(item, str) and item.strip():
                            visible.add(item.strip())
        return visible

    @staticmethod
    def filter_task_statuses(
            *,
            task_infos: List[BackgroundAgentInfo],
            preserved_messages: "List[MessageWithParts]",
    ) -> List[BackgroundAgentInfo]:
        visible_task_ids = PostCompactionRestoreDiff._visible_task_ids(preserved_messages)
        return [
            task_info
            for task_info in task_infos
            if task_info.id not in visible_task_ids
        ]

    @staticmethod
    def _visible_file_paths(messages: "List[MessageWithParts]") -> set[str]:
        visible_paths: set[str] = set()
        for message in messages:
            for path in PostCompactionRestoreDiff._read_tool_paths(message):
                visible_paths.add(PostCompactionRestoreDiff._normalize_path(path))
            for part in message.parts:
                if not isinstance(part, TextPart):
                    continue
                metadata = part.metadata or {}
                source = metadata.get("source")
                if source == "post_compact_plan":
                    existing_path = str(metadata.get("path") or "").strip()
                    if existing_path:
                        visible_paths.add(
                            PostCompactionRestoreDiff._normalize_path(existing_path)
                        )
                elif source == "post_compact_recent_file":
                    existing_path = str(metadata.get("path") or "").strip()
                    if existing_path:
                        visible_paths.add(
                            PostCompactionRestoreDiff._normalize_path(existing_path)
                        )
                elif source == "post_compact_recent_files":
                    for path in PostCompactionRestoreDiff._recent_files_metadata_paths(part):
                        visible_paths.add(PostCompactionRestoreDiff._normalize_path(path))
        return visible_paths

    @staticmethod
    def _visible_task_ids(messages: "List[MessageWithParts]") -> set[str]:
        visible_task_ids: set[str] = set()
        for message in messages:
            for part in message.parts:
                if not isinstance(part, TextPart):
                    continue
                metadata = part.metadata or {}
                source = metadata.get("source")
                task_id = None
                if source in {"notification", "post_compact_task_status"}:
                    raw_task_id = metadata.get("task_id")
                    if isinstance(raw_task_id, str) and raw_task_id.strip():
                        task_id = raw_task_id.strip()
                if task_id is None:
                    task_id = PostCompactionRestoreDiff._task_id_from_notification_text(part.text)
                if task_id:
                    visible_task_ids.add(task_id)
        return visible_task_ids

    @staticmethod
    def _read_tool_paths(message: "MessageWithParts") -> List[str]:
        paths: List[str] = []
        for part in message.parts:
            if not isinstance(part, ToolPart):
                continue
            if part.tool != Constants.ToolNames.READ:
                continue
            tool_input = part.state.input if part.state else {}
            if not isinstance(tool_input, dict):
                continue
            raw_path = tool_input.get("filepath") or tool_input.get("filePath") or tool_input.get("file_path")
            if isinstance(raw_path, str) and raw_path.strip():
                paths.append(raw_path.strip())
        return paths

    @staticmethod
    def _recent_files_metadata_paths(part: TextPart) -> List[str]:
        metadata = part.metadata or {}
        raw_paths = metadata.get("paths")
        if isinstance(raw_paths, list):
            return [
                str(path).strip()
                for path in raw_paths
                if isinstance(path, str) and path.strip()
            ]
        return [
            line[2:].strip()
            for line in part.text.splitlines()
            if line.startswith("- ") and line[2:].strip()
        ]

    @staticmethod
    def _normalize_path(path: str) -> str:
        raw = str(path or "").strip()
        if not raw:
            return ""
        try:
            return Path(raw).resolve().as_posix()
        except Exception:
            return raw

    @staticmethod
    def _task_id_from_notification_text(text: str) -> str | None:
        if "<task-notification>" not in text:
            return None
        match = re.search(r"<task-id>(.*?)</task-id>", text, re.DOTALL)
        if match is None:
            return None
        task_id = match.group(1).strip()
        return task_id or None


class ManualCompactionGate:
    """Centralized runtime/session gate for explicit `/compact` requests."""

    @staticmethod
    async def decision(
            session_id: str,
            *,
            session_row: Optional["SessionRow"] = None,
    ) -> RuntimeGateDecision | None:
        return await RuntimeGate.main_agent_only_decision(
            session_id,
            action="Manual compaction",
            session_row=session_row,
        )


class CompactionCacheSharingSupport:
    """Capability-gated prompt-cache sharing for compaction side requests."""

    @staticmethod
    def supports(provider_id: str, model_id: str) -> bool:
        try:
            model_card = model_card_manager.find_model_with_fallback(
                model_id,
                provider_id,
            )
        except KeyError:
            return False
        return model_card.supports_prompt_caching()


class TimeBasedMicrocompactDecision(BaseModel):
    gap_minutes: int
    keep_recent: int
    pre_tokens: int = 0
    tokens_saved: int = 0
    compacted_tool_ids: List[str] = Field(default_factory=list)


class TimeBasedMicrocompact:
    @staticmethod
    async def maybe_run(session_id: str) -> bool:
        from we0_agent.core.session.helper.loop_helper import filter_compacted
        from we0_agent.core.session.session import Session

        settings = _compaction_settings()
        microcompact = settings.microcompact
        if settings.prune is False or microcompact.enabled is False:
            return False

        decision = await RuntimeGate.main_agent_only_decision(
            session_id,
            action="Time-based microcompact",
        )
        if decision is not None:
            logger.debug("[microcompact] skip session={} gate={}", session_id, decision.code)
            return False

        messages = filter_compacted(await Session.stream_messages(session_id))
        evaluated = TimeBasedMicrocompact.evaluate(messages)
        if evaluated is None:
            return False

        updated_parts = TimeBasedMicrocompact._build_updates(messages, evaluated)
        if not updated_parts and TimeBasedMicrocompact._boundary_target(messages) is None:
            return False

        for part in updated_parts:
            await Session.update_part(part)
        boundary_part = TimeBasedMicrocompact._build_boundary_part(
            session_id=session_id,
            messages=messages,
            decision=evaluated,
        )
        if boundary_part is not None:
            await Session.update_part(boundary_part)

        logger.info(
            "[microcompact] session={} gap={}min cleared={} kept={} saved~{}",
            session_id,
            evaluated.gap_minutes,
            len(evaluated.compacted_tool_ids),
            evaluated.keep_recent,
            evaluated.tokens_saved,
        )
        return True

    @staticmethod
    def evaluate(
            messages: "List[MessageWithParts]",
    ) -> TimeBasedMicrocompactDecision | None:
        settings = _compaction_settings().microcompact
        if settings.enabled is False:
            return None

        last_assistant_ts = TimeBasedMicrocompact._last_assistant_timestamp(messages)
        if last_assistant_ts is None:
            return None

        gap_minutes = int((_now() - last_assistant_ts) / 60_000)
        if gap_minutes < settings.gap_threshold_minutes:
            return None

        compactable_parts = TimeBasedMicrocompact._compactable_parts(messages)
        if len(compactable_parts) < 2:
            return None

        keep_recent = max(1, settings.keep_recent)
        keep_ids = {
            TimeBasedMicrocompact._part_key(part)
            for part in compactable_parts[-keep_recent:]
        }

        compacted_tool_ids: List[str] = []
        tokens_saved = 0
        for part in compactable_parts:
            part_key = TimeBasedMicrocompact._part_key(part)
            if part_key in keep_ids:
                continue
            state = part.state
            if not isinstance(state, ToolStateCompleted):
                continue
            if state.time.compacted is not None:
                continue
            if not (state.output or "").strip():
                continue
            estimated_tokens = _estimate_tokens(state.output or "")
            if estimated_tokens <= 0:
                continue
            compacted_tool_ids.append(part_key)
            tokens_saved += estimated_tokens

        if not compacted_tool_ids:
            return None

        return TimeBasedMicrocompactDecision(
            gap_minutes=gap_minutes,
            keep_recent=keep_recent,
            pre_tokens=TimeBasedMicrocompact._estimate_pre_tokens(messages),
            tokens_saved=tokens_saved,
            compacted_tool_ids=compacted_tool_ids,
        )

    @staticmethod
    def _build_updates(
            messages: "List[MessageWithParts]",
            decision: TimeBasedMicrocompactDecision,
    ) -> List[ToolPart]:
        clear_ids = set(decision.compacted_tool_ids)
        updated_parts: List[ToolPart] = []
        for message in messages:
            for part in message.parts:
                if not isinstance(part, ToolPart):
                    continue
                if TimeBasedMicrocompact._part_key(part) not in clear_ids:
                    continue
                if not isinstance(part.state, ToolStateCompleted):
                    continue
                if part.state.time.compacted is not None:
                    continue
                updated_part = part.model_copy(deep=True)
                updated_state = cast(ToolStateCompleted, updated_part.state)
                updated_state.time.compacted = _now()
                updated_parts.append(updated_part)
        return updated_parts

    @staticmethod
    def _compactable_parts(messages: "List[MessageWithParts]") -> List[ToolPart]:
        compactable_parts: List[ToolPart] = []
        for message in messages:
            if not isinstance(message.info, AssistantMessage):
                continue
            for part in message.parts:
                if not isinstance(part, ToolPart):
                    continue
                if part.tool not in TIME_BASED_MICROCOMPACT_TOOLS:
                    continue
                if not isinstance(part.state, ToolStateCompleted):
                    continue
                compactable_parts.append(part)
        return compactable_parts

    @staticmethod
    def _last_assistant_timestamp(
            messages: "List[MessageWithParts]",
    ) -> float | None:
        for message in reversed(messages):
            if not isinstance(message.info, AssistantMessage):
                continue
            completed = message.info.time.completed
            if completed is not None:
                return completed
            return message.info.time.created
        return None

    @staticmethod
    def _part_key(part: ToolPart) -> str:
        return (part.call_id or part.id).strip()

    @staticmethod
    def _estimate_pre_tokens(messages: "List[MessageWithParts]") -> int:
        from we0_agent.core.session.helper.loop_helper import messages_to_model

        model_messages = messages_to_model(messages)
        return sum(_estimate_payload_tokens(message) for message in model_messages)

    @staticmethod
    def _boundary_target(
            messages: "List[MessageWithParts]",
    ) -> "MessageWithParts | None":
        for message in reversed(messages):
            if isinstance(message.info, UserMessage):
                return message
        return None

    @staticmethod
    def _build_boundary_part(
            *,
            session_id: str,
            messages: "List[MessageWithParts]",
            decision: TimeBasedMicrocompactDecision,
    ) -> TextPart | None:
        target = TimeBasedMicrocompact._boundary_target(messages)
        if target is None:
            return None

        metadata = {
            "source": "microcompact_boundary",
            "microcompact": MicrocompactBoundaryMetadata(
                trigger="auto",
                pre_tokens=decision.pre_tokens,
                tokens_saved=decision.tokens_saved,
                compacted_tool_ids=list(decision.compacted_tool_ids),
                cleared_attachment_ids=[],
            ).model_dump(exclude_none=True),
        }
        return TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=target.info.id,
            text="Context microcompacted",
            synthetic=True,
            ignored=True,
            time=TimeStart(start=_now(), end=_now()),
            metadata=metadata,
        )


class CompactionBoundaryMetadataBuilder:
    @staticmethod
    def metadata_for_summary(
            *,
            preserved_tail: "List[MessageWithParts]",
            anchor_message_id: str,
            messages: "List[MessageWithParts]",
            messages_summarized: int,
    ) -> dict[str, Any] | None:
        preserved_ids = [message.info.id for message in preserved_tail]
        discovered_tools = CompactionBoundaryMetadataBuilder.discovered_tool_names(messages)

        if not preserved_ids and not discovered_tools and messages_summarized <= 0:
            return None

        metadata = CompactionSummaryMetadata(
            preserved_tail=(
                CompactionPreservedTail(message_ids=preserved_ids)
                if preserved_ids else None
            ),
            preserved_segment=(
                CompactionPreservedSegment(
                    head_message_id=preserved_ids[0],
                    anchor_message_id=anchor_message_id,
                    tail_message_id=preserved_ids[-1],
                    message_ids=preserved_ids,
                )
                if preserved_ids else None
            ),
            pre_compact_discovered_tools=discovered_tools or None,
            messages_summarized=messages_summarized or None,
        )
        return metadata.model_dump(exclude_none=True)

    @staticmethod
    def discovered_tool_names(messages: "List[MessageWithParts]") -> List[str]:
        discovered_names: set[str] = set()
        for message in messages:
            carried = CompactionBoundaryMetadataBuilder._carried_discovered_tools(message)
            discovered_names.update(carried)
            for part in message.parts:
                if not isinstance(part, ToolPart):
                    continue
                state = part.state
                if not isinstance(state, ToolStateCompleted):
                    continue
                references = (state.metadata or {}).get("tool_references")
                if not isinstance(references, list):
                    continue
                for name in references:
                    if isinstance(name, str) and name.strip():
                        discovered_names.add(name.strip())
        return sorted(discovered_names)

    @staticmethod
    async def estimate_true_post_compact_token_count(
            *,
            summary_message: AssistantMessage,
            parent_message: "MessageWithParts",
            session_messages: "List[MessageWithParts]",
    ) -> int:
        from we0_agent.core.session.helper.loop_helper import (
            CompactionModelHistoryBuilder,
            messages_to_model,
        )
        from we0_agent.core.session.session import MessageWithParts, Session

        current_messages = [
            parent_message,
            MessageWithParts(
                info=summary_message,
                parts=await Session.parts(summary_message.id),
            ),
        ]
        model_history = CompactionModelHistoryBuilder.build(
            current_messages=current_messages,
            session_messages=session_messages,
        )
        model_messages = messages_to_model(model_history)
        return sum(_estimate_payload_tokens(message) for message in model_messages)

    @staticmethod
    def _carried_discovered_tools(message: "MessageWithParts") -> List[str]:
        if not isinstance(message.info, AssistantMessage):
            return []
        metadata = message.info.metadata or {}
        if not isinstance(metadata, dict):
            return []
        try:
            parsed = CompactionSummaryMetadata.model_validate(metadata)
        except Exception:
            return []
        tools = parsed.pre_compact_discovered_tools or []
        return [
            name.strip()
            for name in tools
            if isinstance(name, str) and name.strip()
        ]


class CompactionSummaryEnvelopeBuilder:
    """Format the persisted compact summary into a continuity-friendly wrapper."""

    _ANALYSIS_TAG_PATTERN = re.compile(r"<analysis>[\s\S]*?</analysis>", re.IGNORECASE)
    _SUMMARY_TAG_PATTERN = re.compile(r"<summary>([\s\S]*?)</summary>", re.IGNORECASE)

    @staticmethod
    def build(
            raw_summary: str,
            *,
            auto: bool,
            recent_messages_preserved: bool,
    ) -> str:
        formatted_summary = CompactionSummaryEnvelopeBuilder._format_summary(raw_summary)
        parts = [
            (
                "This session is being continued from a previous conversation that "
                "ran out of context. The summary below covers the earlier portion "
                "of the conversation."
            ),
            "",
            formatted_summary,
        ]
        if recent_messages_preserved:
            parts.extend(["", "Recent messages are preserved verbatim."])
        if auto:
            parts.extend([
                "",
                (
                    "Continue the conversation from where it left off without asking "
                    "the user any further questions. Resume directly and pick up the "
                    "last task as if the break never happened."
                ),
            ])
        return "\n".join(parts).strip()

    @staticmethod
    def _format_summary(raw_summary: str) -> str:
        summary = (raw_summary or "").strip()
        summary = CompactionSummaryEnvelopeBuilder._ANALYSIS_TAG_PATTERN.sub("", summary)
        match = CompactionSummaryEnvelopeBuilder._SUMMARY_TAG_PATTERN.search(summary)
        if match is not None:
            content = (match.group(1) or "").strip()
            summary = CompactionSummaryEnvelopeBuilder._SUMMARY_TAG_PATTERN.sub(
                f"Summary:\n{content}",
                summary,
                count=1,
            )
        summary = re.sub(r"\n{3,}", "\n\n", summary)
        return summary.strip()

    @staticmethod
    async def rewrite_message(
            *,
            session_id: str,
            message_id: str,
            auto: bool,
            recent_messages_preserved: bool,
    ) -> bool:
        from we0_agent.core.session.session import Session

        parts = await Session.parts(message_id)
        text_parts = CompactionSummaryEnvelopeBuilder._text_parts(parts)
        if not text_parts:
            return False

        raw_summary = CompactionSummaryEnvelopeBuilder._raw_summary(text_parts)
        if not raw_summary:
            return False

        wrapped = CompactionSummaryEnvelopeBuilder.build(
            raw_summary,
            auto=auto,
            recent_messages_preserved=recent_messages_preserved,
        )
        first = text_parts[0].model_copy(deep=True)
        first.text = wrapped
        await Session.update_part(first)

        for extra in text_parts[1:]:
            await Session.remove_part(session_id, message_id, extra.id)
        return True

    @staticmethod
    async def persist_to_parent_message(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            summary_metadata: CompactionSummaryMetadata | None = None,
    ) -> bool:
        from we0_agent.core.session.session import Session

        parts = await Session.parts(message_id)
        text_parts = CompactionSummaryEnvelopeBuilder._text_parts(parts)
        if not text_parts:
            return False

        text = CompactionSummaryEnvelopeBuilder._raw_summary(text_parts)
        if not text:
            return False

        now = _now()
        summary_part = TextPart(
            id=ascending_id("part"),
            message_id=parent_message.info.id,
            session_id=session_id,
            text=text,
            synthetic=True,
            time=TimeStart(start=now, end=now),
            metadata=IMContextMetadataFactory.compaction_summary(
                summary_message_id=message_id,
                summary_metadata=summary_metadata,
            ),
        )
        await Session.update_part(summary_part)
        IMContextOrdering.insert_synthetic_part(
            parent_message.parts,
            summary_part,
            preserve_compaction_marker=True,
        )

        for part in text_parts:
            await Session.remove_part(session_id, message_id, part.id)
        return True

    @staticmethod
    def _text_parts(parts: List[Any]) -> List[TextPart]:
        return [
            part for part in parts
            if isinstance(part, TextPart)
        ]

    @staticmethod
    def _raw_summary(text_parts: List[TextPart]) -> str:
        return "\n".join(
            part.text
            for part in text_parts
            if part.text.strip()
        ).strip()


class CompactionExecutionPlan(BaseModel):
    total_messages: int
    summarized_messages: int
    preserved_messages: int
    summarized_tokens: int = 0
    preserved_tokens: int = 0
    preserved_head_message_id: str | None = None
    preserved_tail_message_id: str | None = None


class CompactionOutcome(BaseModel):
    true_post_compact_token_count: int = 0
    usable_context: int | None = None
    will_retrigger_next_turn: bool = False
    retry_attempts: int = 0
    auto: bool = False


class CompactionTelemetry:
    @staticmethod
    def build_execution_plan(
            *,
            messages: "List[MessageWithParts]",
            messages_to_summarize: "List[MessageWithParts]",
            preserved_tail: "List[MessageWithParts]",
    ) -> CompactionExecutionPlan:
        return CompactionExecutionPlan(
            total_messages=len(messages),
            summarized_messages=len(messages_to_summarize),
            preserved_messages=len(preserved_tail),
            summarized_tokens=CompactionTelemetry._estimate_messages_tokens(
                messages_to_summarize,
            ),
            preserved_tokens=CompactionTelemetry._estimate_messages_tokens(
                preserved_tail,
            ),
            preserved_head_message_id=(
                preserved_tail[0].info.id
                if preserved_tail else None
            ),
            preserved_tail_message_id=(
                preserved_tail[-1].info.id
                if preserved_tail else None
            ),
        )

    @staticmethod
    def log_execution_plan(
            *,
            session_id: str,
            plan: CompactionExecutionPlan,
    ) -> None:
        logger.info(
            "[compaction] plan session={} total_messages={} summarize={} summarize_tokens~{} "
            "preserve={} preserve_tokens~{} preserved_head={} preserved_tail={}",
            session_id,
            plan.total_messages,
            plan.summarized_messages,
            plan.summarized_tokens,
            plan.preserved_messages,
            plan.preserved_tokens,
            plan.preserved_head_message_id or "-",
            plan.preserved_tail_message_id or "-",
        )

    @staticmethod
    def log_restore_result(
            *,
            session_id: str,
            result: "PostCompactionRestoreBuilder.BuildResult",
    ) -> None:
        logger.info(
            "[compaction] restore session={} budget~{}/{} selected(files={}, tasks={}, plan={}, plan_mode={}) "
            "skipped(files={}, tasks={}, plan={}, plan_mode={})",
            session_id,
            result.used_tokens,
            result.budget_limit,
            result.selected_recent_files,
            result.selected_task_statuses,
            result.selected_plan,
            result.selected_plan_mode,
            result.skipped_recent_files,
            result.skipped_task_statuses,
            result.skipped_plan,
            result.skipped_plan_mode,
        )

    @staticmethod
    def build_outcome(
            *,
            true_post_compact_token_count: int,
            usable_context: int | None,
            retry_attempts: int,
            auto: bool,
    ) -> CompactionOutcome:
        return CompactionOutcome(
            true_post_compact_token_count=true_post_compact_token_count,
            usable_context=usable_context,
            will_retrigger_next_turn=(
                usable_context is not None
                and true_post_compact_token_count >= usable_context
            ),
            retry_attempts=retry_attempts,
            auto=auto,
        )

    @staticmethod
    def log_outcome(
            *,
            session_id: str,
            outcome: CompactionOutcome,
    ) -> None:
        logger.info(
            "[compaction] outcome session={} true_post~{} usable_context={} will_retrigger={} retries={} auto={}",
            session_id,
            outcome.true_post_compact_token_count,
            outcome.usable_context if outcome.usable_context is not None else -1,
            outcome.will_retrigger_next_turn,
            outcome.retry_attempts,
            outcome.auto,
        )

    @staticmethod
    def _estimate_messages_tokens(
            messages: "List[MessageWithParts]",
    ) -> int:
        estimated = 0
        for message in messages:
            for part in message.parts:
                if isinstance(part, TextPart):
                    if part.ignored or part.display_only:
                        continue
                    estimated += _estimate_payload_tokens(part.text)
                    continue
                estimated += _estimate_payload_tokens(
                    part.model_dump(mode="json", exclude_none=True)
                )
        return estimated


# ---------------------------------------------------------------------------
# SessionCompaction
# ---------------------------------------------------------------------------

class SessionCompaction:
    @staticmethod
    async def _append_post_compact_restore(
            session_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
            session_messages: "List[MessageWithParts]",
    ) -> None:
        from we0_agent.core.session.session import Session

        session = await Session.get(session_id)
        if session is None:
            return

        restore_result = PostCompactionRestoreBuilder.build_result(
            session_id=session_id,
            message_id=parent_message.info.id,
            session=session,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        for part in restore_result.parts:
            await Session.update_part(part)
            parent_message.parts.append(part)
        async_restore_result = await PostCompactionAsyncRestoreBuilder.build_result(
            session_id=session_id,
            message_id=parent_message.info.id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
            session_messages=session_messages,
            budget_limit=restore_result.budget_limit,
            used_tokens=restore_result.used_tokens,
        )
        for part in async_restore_result.parts:
            await Session.update_part(part)
            parent_message.parts.append(part)
        CompactionTelemetry.log_restore_result(
            session_id=session_id,
            result=restore_result,
        )

    @staticmethod
    def _tracked_input_usage_baseline(
            session_messages: Optional[List["MessageWithParts"]] = None,
    ) -> Optional[int]:
        if not session_messages:
            return None

        for message in reversed(session_messages):
            info = message.info
            if not isinstance(info, AssistantMessage):
                continue
            if info.error is not None or not info.finish:
                continue

            tokens = info.tokens
            if int(tokens.input or 0) <= 0:
                continue

            return (
                int(tokens.input or 0)
                + int(tokens.output or 0)
                + int(tokens.cache.read or 0)
                + int(tokens.cache.write or 0)
            )
        return None

    @staticmethod
    def _token_count_with_estimation(
            *,
            session_messages: Optional[List["MessageWithParts"]] = None,
            estimated_payload: List[Any],
            fallback_payload: List[Any],
    ) -> int:
        baseline = SessionCompaction._tracked_input_usage_baseline(session_messages)
        if baseline is None:
            return sum(_estimate_payload_tokens(item) for item in fallback_payload)
        return baseline + sum(_estimate_payload_tokens(item) for item in estimated_payload)

    @staticmethod
    def _model_context_window(model_card: Any) -> int | None:
        if hasattr(model_card, "get_context_window"):
            return model_card.get_context_window()
        return getattr(model_card, "context_window", None)

    @staticmethod
    def _model_max_tokens(model_card: Any) -> int | None:
        if hasattr(model_card, "get_max_tokens"):
            return model_card.get_max_tokens()
        return getattr(model_card, "max_tokens", None)

    @staticmethod
    def _usable_context(provider_id: str, model_id: str) -> Optional[int]:
        try:
            model_card = model_card_manager.find_model_with_fallback(model_id, provider_id)
        except KeyError:
            return None

        context = SessionCompaction._model_context_window(model_card) or 0
        if context == 0:
            return None

        max_output = SessionCompaction._model_max_tokens(model_card) or COMPACTION_BUFFER
        compaction = _compaction_settings()
        if compaction.reserved is not None:
            reserved_fraction = SessionCompaction._reserved_fraction(compaction.reserved)
            return max(0, int(context * (1.0 - reserved_fraction)))
        reserved = min(COMPACTION_BUFFER, max_output)
        return context - reserved

    @staticmethod
    def _reserved_fraction(reserved: float) -> float:
        normalized = reserved / 100.0 if reserved >= 1.0 else reserved
        return max(0.0, min(normalized, 1.0))

    @staticmethod
    def _auto_compaction_threshold(provider_id: str, model_id: str) -> Optional[int]:
        usable = SessionCompaction._usable_context(provider_id, model_id)
        if usable is None:
            return None

        threshold = usable - max(_compaction_settings().auto_buffer_tokens, 0)
        percent_override = os.getenv("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
        if percent_override:
            try:
                parsed = float(percent_override)
            except ValueError:
                parsed = None
            if parsed is not None and 0 < parsed <= 100:
                threshold = min(threshold, int(usable * (parsed / 100.0)))
        return max(threshold, 0)

    @staticmethod
    async def is_overflow(tokens: Tokens, provider_id: str, model_id: str) -> bool:
        """Check if token usage exceeds the autocompact trigger threshold."""
        if _compaction_settings().auto is False:
            return False

        threshold = SessionCompaction._auto_compaction_threshold(provider_id, model_id)
        if threshold is None:
            return False

        count = (
                tokens.total
                or tokens.input + tokens.output
                + (tokens.cache.read if tokens.cache else 0)
                + (tokens.cache.write if tokens.cache else 0)
        )
        return count >= threshold

    @staticmethod
    async def is_input_overflow(
            messages: List[dict[str, Any]],
            provider_id: str,
            model_id: str,
            system: Optional[List[Any]] = None,
            tools: Optional[List[Any]] = None,
            session_messages: Optional[List["MessageWithParts"]] = None,
    ) -> bool:
        """Estimate whether the next model request would exceed the autocompact threshold."""
        if _compaction_settings().auto is False:
            return False

        threshold = SessionCompaction._auto_compaction_threshold(provider_id, model_id)
        if threshold is None:
            return False

        estimated = SessionCompaction._token_count_with_estimation(
            session_messages=session_messages,
            estimated_payload=list(messages),
            fallback_payload=[
                *(system or []),
                *messages,
                *(tools or []),
            ],
        )
        return estimated >= threshold

    @staticmethod
    async def prune(session_id: str) -> bool:
        """Request-time microcompact for cold-cache turns."""
        return await TimeBasedMicrocompact.maybe_run(session_id)

    @staticmethod
    async def process(
            messages: "List[MessageWithParts]",
            parent_id: str,
            session_id: str,
            abort,
            auto: bool,
            prompt: str | None = None,
    ) -> str:
        """Generate summary via LLM and return "stop" or "continue"."""
        from we0_agent.core.session.session import Session
        from we0_agent.core.session.helper.loop_helper import messages_to_model

        parent_mwp = next((m for m in reversed(messages) if m.info.id == parent_id), None)
        if parent_mwp is None or not isinstance(parent_mwp.info, UserMessage):
            logger.error("[compaction] parent UserMessage not found id={}", parent_id)
            return "stop"
        user_message = parent_mwp.info
        preserved_tail = CompactionPreservedTailPlanner.build(
            messages,
            parent_id=parent_id,
        )
        messages_to_summarize = CompactionPreservedTailPlanner.summarize_prefix(
            messages,
            parent_id=parent_id,
            preserved_tail=preserved_tail,
        )
        execution_plan = CompactionTelemetry.build_execution_plan(
            messages=messages,
            messages_to_summarize=messages_to_summarize,
            preserved_tail=preserved_tail,
        )
        CompactionTelemetry.log_execution_plan(
            session_id=session_id,
            plan=execution_plan,
        )

        agent = await Agent.get("compaction")
        if agent and agent.model:
            provider_id = agent.model.provider_id
            model_id = agent.model.model_id
        else:
            provider_id = user_message.model.provider_id
            model_id = user_message.model.model_id

        compacting = await PluginManager.trigger(
            "experimental.session.compacting",
            ExperimentalSessionCompactingHookInput(sessionID=session_id),
            ExperimentalSessionCompactingHookOutput(context=[], prompt=None),
        )
        if compacting.prompt:
            base_prompt_text = compacting.prompt
        elif preserved_tail:
            base_prompt_text = _build_partial_compaction_prompt(prompt)
        else:
            base_prompt_text = _build_compaction_prompt(prompt)
        if compacting.prompt is None and compacting.context:
            base_prompt_text = "\n\n".join([base_prompt_text, *compacting.context])

        retry_attempt = 0
        incomplete_retry_attempt = 0
        current_messages_to_summarize = list(messages_to_summarize)
        processor: SessionProcessor | None = None
        result = "stop"
        while True:
            assistant_msg = AssistantMessage(
                id=ascending_id("message"),
                session_id=session_id,
                parent_id=parent_id,
                provider_id=provider_id,
                model_id=model_id,
                agent="compaction",
                mode="compaction",
                summary=True,
                variant=user_message.variant,
                path=MessagePath(cwd=Instance.directory(), root=Instance.worktree()),
                time=TimeCreatedCompleted(created=_now()),
                cost=0.0,
                tokens=Tokens(),
                metadata=None,
            )
            assistant_msg.metadata = CompactionBoundaryMetadataBuilder.metadata_for_summary(
                preserved_tail=preserved_tail,
                anchor_message_id=assistant_msg.id,
                messages=messages,
                messages_summarized=len(current_messages_to_summarize),
            )
            await Session.update_message(assistant_msg)

            processor = SessionProcessor(
                assistant_message=assistant_msg,
                session_id=session_id,
                abort=abort,
            )

            transformed_history = await PluginManager.trigger(
                "experimental.chat.messages.transform",
                ExperimentalChatMessagesTransformHookInput(),
                ExperimentalChatMessagesTransformHookOutput(
                    messages=copy.deepcopy(current_messages_to_summarize),
                ),
            )
            sanitized_history = CompactionHistorySanitizer.sanitize_history(
                transformed_history.messages
            )
            model_messages = messages_to_model(
                sanitized_history,
                include_tool_references=False,
                include_skill_content=False,
            )
            model_messages = CompactionHistorySanitizer.sanitize_model_messages(model_messages)
            prompt_text = CompactionRetryPlanner.build_prompt(
                base_prompt_text,
                attempt=retry_attempt,
            )
            request_prompt = {"role": "user", "content": [{"type": "text", "text": prompt_text}]}
            if CompactionCacheSharingSupport.supports(provider_id, model_id):
                cached_history = transform_message(
                    model_messages,
                    provider_id,
                    model_id,
                    cache_strategy="last_user_only",
                )
                request_messages = cached_history + [request_prompt]
                cache_strategy = "off"
            else:
                request_messages = model_messages + [request_prompt]
                cache_strategy = "default"

            stream_input = StreamInput(
                provider_id=provider_id,
                model_id=model_id,
                messages=request_messages,
                session_id=session_id,
                abort=abort,
                # Anthropic rejects histories containing tool blocks when the request
                # omits the `tools` param entirely. Compaction replays full history,
                # so pass an explicit empty tools list.
                tools=[],
                cache_strategy=cache_strategy,
            )

            with RuntimeLaneRegistry.enter(label=RuntimeLabel.COMPACTION):
                result = await processor.process(stream_input)

            if isinstance(processor.message.error, ContextOverflowError):
                if retry_attempt >= COMPACTION_MAX_PTL_RETRIES:
                    break

                truncated_messages = CompactionRetryPlanner.truncate_head(
                    current_messages_to_summarize,
                    error=processor.message.error,
                )
                if not truncated_messages:
                    break

                logger.info(
                    "[compaction] prompt-too-long retry attempt={} session={} dropped_groups={} token_gap={}",
                    retry_attempt + 1,
                    session_id,
                    truncated_messages.dropped_groups,
                    CompactionRetryPlanner._prompt_too_long_token_gap(processor.message.error),
                )
                await Session.remove_message(session_id, assistant_msg.id)
                current_messages_to_summarize = truncated_messages.messages
                retry_attempt += 1
                continue

            if processor.message.error:
                break

            rewrite_success = await CompactionSummaryEnvelopeBuilder.rewrite_message(
                session_id=session_id,
                message_id=processor.message.id,
                auto=auto,
                recent_messages_preserved=bool(preserved_tail),
            )
            if result == "continue" and rewrite_success is False:
                if incomplete_retry_attempt >= COMPACTION_MAX_INCOMPLETE_RETRIES:
                    logger.error(
                        "[compaction] empty summary after retries session={} attempts={}",
                        session_id,
                        incomplete_retry_attempt + 1,
                    )
                    return "stop"
                logger.warning(
                    "[compaction] empty summary retry attempt={} session={}",
                    incomplete_retry_attempt + 1,
                    session_id,
                )
                await Session.remove_message(session_id, processor.message.id)
                incomplete_retry_attempt += 1
                continue
            if rewrite_success:
                summary_metadata = None
                if isinstance(processor.message.metadata, dict):
                    try:
                        summary_metadata = CompactionSummaryMetadata.model_validate(processor.message.metadata)
                    except Exception:
                        summary_metadata = None
                await CompactionSummaryEnvelopeBuilder.persist_to_parent_message(
                    session_id=session_id,
                    message_id=processor.message.id,
                    parent_message=parent_mwp,
                    summary_metadata=summary_metadata,
                )
            break

        if processor is None or processor.message.error:
            return "stop"

        if result == "continue" and auto:
            continue_msg_id = ascending_id("message")
            continue_msg = UserMessage(
                id=continue_msg_id,
                session_id=session_id,
                time=TimeCreated(created=_now()),
                agent=user_message.agent,
                model=user_message.model,
            )
            await Session.update_message(continue_msg)
            now = _now()
            await Session.update_part(TextPart(
                id=ascending_id("part"),
                message_id=continue_msg_id,
                session_id=session_id,
                text="Continue if you have next steps, or stop and ask for clarification if you are unsure how to proceed.",
                synthetic=True,
                time=TimeStart(start=now, end=now),
                metadata={"source": "post_compact_continue"},
            ))

        await SessionCompaction._append_post_compact_restore(
            session_id=session_id,
            parent_message=parent_mwp,
            preserved_messages=preserved_tail,
            session_messages=messages,
        )
        metadata = dict(processor.message.metadata or {})
        true_post_compact_token_count = await (
            CompactionBoundaryMetadataBuilder.estimate_true_post_compact_token_count(
                summary_message=processor.message,
                parent_message=parent_mwp,
                session_messages=messages,
            )
        )
        metadata["true_post_compact_token_count"] = true_post_compact_token_count
        processor.message.metadata = metadata
        await Session.update_message(processor.message)
        SessionCompaction.clear_prompt_side_caches(session_id)

        CompactionTelemetry.log_outcome(
            session_id=session_id,
            outcome=CompactionTelemetry.build_outcome(
                true_post_compact_token_count=true_post_compact_token_count,
                usable_context=SessionCompaction._auto_compaction_threshold(provider_id, model_id),
                retry_attempts=retry_attempt + incomplete_retry_attempt,
                auto=auto,
            ),
        )
        await Bus.publish(BusEvents.SessionCompacted, SessionCompactedPayload(session_id=session_id))
        logger.info("[compaction] compacted session={}", session_id)
        return "continue"

    @staticmethod
    async def create(
            session_id: str,
            agent: str,
            model: MessageModel,
            auto: bool,
    ) -> None:
        """Write UserMessage + CompactionPart for next loop iteration."""
        from we0_agent.core.session.session import Session

        msg_id = ascending_id("message")
        msg = UserMessage(
            id=msg_id,
            session_id=session_id,
            time=TimeCreated(created=_now()),
            agent=agent,
            model=model,
        )
        await Session.update_message(msg)
        await Session.update_part(CompactionPart(
            id=ascending_id("part"),
            message_id=msg_id,
            session_id=session_id,
            auto=auto,
        ))

    @staticmethod
    def clear_prompt_side_caches(session_id: str) -> None:
        """Clear prompt-side caches invalidated by compaction."""
        system_prompt_cache.clear()
        user_context_cache.clear_session(session_id)
        im_stable_file_cache.clear_session(session_id)


class PostCompactionRestoreBuilder:
    """Restore a small amount of working-set state after compaction."""

    class Candidate(BaseModel):
        part: TextPart
        estimated_tokens: int

    class BudgetState(BaseModel):
        limit: int
        used_tokens: int = 0

    class BuildResult(BaseModel):
        parts: List[TextPart] = Field(default_factory=list)
        budget_limit: int
        used_tokens: int = 0
        selected_recent_files: int = 0
        selected_task_statuses: int = 0
        selected_plan: bool = False
        selected_plan_mode: bool = False
        skipped_recent_files: int = 0
        skipped_task_statuses: int = 0
        skipped_plan: bool = False
        skipped_plan_mode: bool = False

    @staticmethod
    def build_parts(
            *,
            session_id: str,
            message_id: str,
            session: Any,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> List[TextPart]:
        return PostCompactionRestoreBuilder.build_result(
            session_id=session_id,
            message_id=message_id,
            session=session,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        ).parts

    @staticmethod
    def build_result(
            *,
            session_id: str,
            message_id: str,
            session: Any,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> BuildResult:
        recent_file_candidates = PostCompactionRestoreBuilder._build_recent_file_candidates(
            session_id=session_id,
            message_id=message_id,
            session=session,
            preserved_messages=preserved_messages,
        )
        task_status_candidates = PostCompactionRestoreBuilder._build_task_status_candidates(
            session_id=session_id,
            message_id=message_id,
            preserved_messages=preserved_messages,
        )

        plan_candidate = PostCompactionRestoreBuilder._build_plan_candidate(
            session_id=session_id,
            message_id=message_id,
            session=session,
            preserved_messages=preserved_messages,
        )
        plan_mode_candidate = PostCompactionRestoreBuilder._build_plan_mode_candidate(
            session_id=session_id,
            message_id=message_id,
            session=session,
            parent_message=parent_message,
        )

        budget_state = PostCompactionRestoreBuilder.BudgetState(
            limit=POST_COMPACT_TOKEN_BUDGET,
        )

        # Prefer behaviorally critical restore state first so opportunistic
        # recent-file replay cannot crowd out plan/task continuity.
        selected_plan_mode = PostCompactionRestoreBuilder._take_candidate(
            candidate=plan_mode_candidate,
            budget_state=budget_state,
        )
        selected_plan = PostCompactionRestoreBuilder._take_candidate(
            candidate=plan_candidate,
            budget_state=budget_state,
        )
        selected_task_statuses = PostCompactionRestoreBuilder._take_candidates(
            candidates=task_status_candidates,
            budget_state=budget_state,
        )
        selected_recent_files = PostCompactionRestoreBuilder._take_candidates(
            candidates=recent_file_candidates,
            budget_state=budget_state,
        )

        return PostCompactionRestoreBuilder.BuildResult(
            parts=[
                *selected_recent_files,
                *selected_task_statuses,
                *([selected_plan.part] if selected_plan is not None else []),
                *([selected_plan_mode.part] if selected_plan_mode is not None else []),
            ],
            budget_limit=budget_state.limit,
            used_tokens=budget_state.used_tokens,
            selected_recent_files=len(selected_recent_files),
            selected_task_statuses=len(selected_task_statuses),
            selected_plan=selected_plan is not None,
            selected_plan_mode=selected_plan_mode is not None,
            skipped_recent_files=max(0, len(recent_file_candidates) - len(selected_recent_files)),
            skipped_task_statuses=max(0, len(task_status_candidates) - len(selected_task_statuses)),
            skipped_plan=plan_candidate is not None and selected_plan is None,
            skipped_plan_mode=plan_mode_candidate is not None and selected_plan_mode is None,
        )

    @staticmethod
    def _build_plan_candidate(
            *,
            session_id: str,
            message_id: str,
            session: Any,
            preserved_messages: "List[MessageWithParts]",
    ) -> Candidate | None:
        from we0_agent.core.session.session import Session

        plan_path = Path(Session.plan(session))
        if not plan_path.exists():
            return None

        try:
            plan_content = plan_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None

        if not plan_content:
            return None
        if not PostCompactionRestoreDiff.should_restore_plan(
                plan_path=plan_path.as_posix(),
                preserved_messages=preserved_messages,
        ):
            return None

        truncated_content = PostCompactionRestoreBuilder._truncate_text_to_tokens(
            plan_content,
            POST_COMPACT_PLAN_TOKEN_LIMIT,
        )
        display_path = Instance.display_path(plan_path.as_posix())
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text="\n".join([
                "<system-reminder>",
                "Post-compact restore: current plan file",
                f"Path: {display_path}",
                "",
                truncated_content,
                "</system-reminder>",
            ]),
            synthetic=True,
            metadata={"source": "post_compact_plan", "path": display_path},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    def _build_task_status_candidates(
            *,
            session_id: str,
            message_id: str,
            preserved_messages: "List[MessageWithParts]",
    ) -> List[Candidate]:
        task_infos = get_agent_manager().list_by_parent(
            session_id,
            include_hidden=True,
        )
        task_infos = PostCompactionRestoreDiff.filter_task_statuses(
            task_infos=task_infos,
            preserved_messages=preserved_messages,
        )
        parts: List[PostCompactionRestoreBuilder.Candidate] = []
        for task_info in task_infos[:POST_COMPACT_MAX_TASK_STATUS_CANDIDATES]:
            part = PostCompactionRestoreBuilder._build_task_status_part(
                session_id=session_id,
                message_id=message_id,
                task_info=task_info,
            )
            if part is not None:
                parts.append(PostCompactionRestoreBuilder.Candidate(
                    part=part,
                    estimated_tokens=_estimate_tokens(part.text),
                ))
        return parts

    @staticmethod
    def _build_task_status_part(
            *,
            session_id: str,
            message_id: str,
            task_info: BackgroundAgentInfo,
    ) -> TextPart | None:
        if task_info.status == "cancelled":
            return None
        if task_info.session_id == session_id:
            return None

        output_file = task_info.output_file.strip()
        display_output_file = Instance.display_path(output_file) if output_file else None
        detail = PostCompactionRestoreBuilder._build_task_status_detail(task_info)
        truncated_detail = PostCompactionRestoreBuilder._truncate_text_to_tokens(
            detail,
            POST_COMPACT_TASK_STATUS_TOKEN_LIMIT,
        )
        lines = [
            "<system-reminder>",
            "Post-compact restore: background task status",
            f"Description: {task_info.description}",
            f"Task ID: {task_info.id}",
            f"Type: {task_info.agent_type}",
            f"Status: {task_info.status}",
        ]
        if task_info.team_name:
            lines.append(f"Team: {task_info.team_name}")
        if task_info.teammate_name:
            lines.append(f"Teammate: {task_info.teammate_name}")
        if display_output_file:
            lines.append(f"Output file: {display_output_file}")
        if truncated_detail:
            lines.extend(["", truncated_detail])
        lines.append("</system-reminder>")
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text="\n".join(lines),
            synthetic=True,
            metadata=PostCompactTaskStatusMetadata(
                task_id=task_info.id,
                agent_type=task_info.agent_type,
                status=task_info.status,
                output_file=display_output_file,
                team_name=task_info.team_name,
                teammate_name=task_info.teammate_name,
            ).model_dump(exclude_none=True),
        )
        return part

    @staticmethod
    def _build_recent_file_candidates(
            *,
            session_id: str,
            message_id: str,
            session: Any,
            preserved_messages: "List[MessageWithParts]",
    ) -> List[Candidate]:
        recent_files = FileTime.recent_reads(
            session_id,
            limit=POST_COMPACT_CANDIDATE_RECENT_FILES,
        )
        recent_files = PostCompactionRestoreDiff.filter_recent_files(
            recent_files=recent_files,
            preserved_messages=preserved_messages,
        )
        candidates: List[PostCompactionRestoreBuilder.Candidate] = []
        for index, filepath in enumerate(recent_files[:POST_COMPACT_MAX_RECENT_FILES]):
            if PostCompactionRestoreBuilder._should_exclude_recent_file(
                    filepath=filepath,
                    session=session,
            ):
                continue
            candidate = PostCompactionRestoreBuilder._build_recent_file_candidate(
                session_id=session_id,
                message_id=message_id,
                filepath=filepath,
            )
            if candidate is None:
                continue
            candidates.append(candidate)
        return candidates

    @staticmethod
    def _build_recent_file_candidate(
            *,
            session_id: str,
            message_id: str,
            filepath: str,
    ) -> Candidate | None:
        from we0_agent.core.session.helper.loop_helper import build_read_tool_call_input

        path = Path(filepath)
        if not path.exists():
            return None

        file_body = PostCompactionRestoreBuilder._read_recent_file_body(path)
        if file_body is None:
            return None

        truncated_body = PostCompactionRestoreBuilder._truncate_text_to_tokens(
            file_body,
            POST_COMPACT_FILE_TOKEN_LIMIT,
        )
        display_path = Instance.display_path(path.as_posix())
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text="\n".join([
                "<system-reminder>",
                "Post-compact restore: recently read file before compaction",
                f"Path: {display_path}",
                "",
                build_read_tool_call_input(path),
                "",
                truncated_body,
                "</system-reminder>",
            ]),
            synthetic=True,
            metadata={
                "source": "post_compact_recent_file",
                "path": display_path,
            },
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    def _build_plan_mode_candidate(
            *,
            session_id: str,
            message_id: str,
            session: Any,
            parent_message: "MessageWithParts",
    ) -> Candidate | None:
        from we0_agent.core.session.session import Session

        if not isinstance(parent_message.info, UserMessage) or parent_message.info.agent != "plan":
            return None

        plan_path = Instance.display_path(Session.plan(session))
        reminder = PostCompactionRestoreBuilder._truncate_text_to_tokens(
            "\n".join([
                "Plan mode is still active after compaction.",
                "Do not implement yet. Keep working on the plan and avoid non-readonly actions.",
                f"Plan file: {plan_path}",
            ]),
            POST_COMPACT_PLAN_MODE_TOKEN_LIMIT,
        )
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text="\n".join([
                "<system-reminder>",
                "Post-compact restore: active plan mode",
                reminder,
                "</system-reminder>",
            ]),
            synthetic=True,
            metadata={"source": "post_compact_plan_mode", "path": plan_path},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    def _build_task_status_detail(task_info: BackgroundAgentInfo) -> str:
        lines: List[str] = []
        if task_info.status == "running":
            lines.append(
                "Progress: "
                f"{task_info.progress.tool_use_count} tool uses, "
                f"{task_info.progress.token_count} tokens emitted"
            )
            return "\n".join(lines)

        if task_info.status == "failed" and task_info.error:
            lines.extend(["Error:", task_info.error.strip()])
            return "\n".join(lines)

        if task_info.status == "completed" and task_info.result:
            lines.extend(["Result:", task_info.result.strip()])
            return "\n".join(lines)

        if task_info.status == "completed":
            return "Completed in the background. Review the output file if you need the full result."
        if task_info.status == "failed":
            return "The task failed in the background."
        return ""

    @staticmethod
    def _take_candidates(
            *,
            candidates: List[Candidate],
            budget_state: "BudgetState",
    ) -> List[TextPart]:
        selected: List[TextPart] = []
        for candidate in candidates:
            accepted = PostCompactionRestoreBuilder._take_candidate(
                candidate=candidate,
                budget_state=budget_state,
            )
            if accepted is not None:
                selected.append(accepted.part)
        return selected

    @staticmethod
    def _take_candidate(
            *,
            candidate: Candidate | None,
            budget_state: "BudgetState",
    ) -> Candidate | None:
        if candidate is None or candidate.estimated_tokens <= 0:
            return None
        if budget_state.used_tokens + candidate.estimated_tokens > budget_state.limit:
            return None
        budget_state.used_tokens += candidate.estimated_tokens
        return candidate

    @staticmethod
    def _read_recent_file_body(path: Path) -> str | None:
        if path.is_dir():
            try:
                entries: List[str] = []
                for name in sorted(os.listdir(path)):
                    full = path / name
                    entries.append(f"{name}/" if full.is_dir() else name)
                listing = "\n".join(entries[:300]) if entries else "[empty directory]"
                if len(entries) > 300:
                    listing += f"\n... and {len(entries) - 300} more entries"
                return f"Directory listing for {path}:\n{listing}"
            except OSError:
                return None

        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return None
        except OSError:
            return None

    @staticmethod
    def _truncate_text_to_tokens(text: str, limit: int) -> str:
        if _estimate_tokens(text) <= limit:
            return text
        suffix = "\n\n[truncated]"
        budget = max(limit - _estimate_tokens(suffix), 1)
        clipped = text
        while clipped and _estimate_tokens(clipped) > budget:
            target_length = max(int(len(clipped) * 0.8), len(clipped) - 512, 1)
            if target_length >= len(clipped):
                target_length = len(clipped) - 1
            clipped = clipped[:target_length].rstrip()
        if not clipped:
            return "[truncated]"
        return clipped + suffix

    @staticmethod
    def _should_exclude_recent_file(
            *,
            filepath: str,
            session: Any,
    ) -> bool:
        normalized_filepath = PostCompactionRestoreDiff._normalize_path(filepath)
        if not normalized_filepath:
            return False

        for excluded_path in PostCompactionRestoreBuilder._excluded_recent_restore_paths(session):
            if normalized_filepath == excluded_path:
                return True
            if normalized_filepath.startswith(excluded_path.rstrip("/") + "/"):
                return True
        return False

    @staticmethod
    def _excluded_recent_restore_paths(session: Any) -> set[str]:
        excluded_paths: set[str] = set()

        try:
            from we0_agent.core.session.session import Session

            plan_path = Session.plan(session)
            if isinstance(plan_path, str) and plan_path.strip():
                excluded_paths.add(PostCompactionRestoreDiff._normalize_path(plan_path))
        except Exception:
            pass

        for candidate_factory in [
            lambda: Constants.PathConstants.project_namespace_dir("memory").as_posix(),
            lambda: Constants.PathConstants.we0_memory_path,
            lambda: Constants.PathConstants.we0_daily_memory_path,
        ]:
            try:
                candidate = candidate_factory()
            except Exception:
                continue
            normalized = PostCompactionRestoreDiff._normalize_path(candidate)
            if normalized:
                excluded_paths.add(normalized)

        for base_factory in [Instance.worktree, Instance.directory]:
            try:
                base = base_factory()
                normalized = PostCompactionRestoreDiff._normalize_path(
                    (Path(base) / "AGENTS.md").as_posix()
                )
            except Exception:
                continue
            if normalized:
                excluded_paths.add(normalized)

        return excluded_paths


class PostCompactionAsyncRestoreBuilder:
    class BuildResult(BaseModel):
        parts: List[TextPart] = Field(default_factory=list)
        used_tokens: int = 0
        selected_agent_md: bool = False
        selected_team_context: bool = False
        selected_teammate_mailbox: bool = False
        selected_invoked_skills: int = 0
        selected_skills: bool = False
        selected_deferred_tools: bool = False
        selected_mcp_server_instructions: bool = False

    @staticmethod
    async def build_result(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
            session_messages: "List[MessageWithParts] | None" = None,
            budget_limit: int,
            used_tokens: int,
    ) -> BuildResult:
        session_messages = list(session_messages or [])
        budget_state = PostCompactionRestoreBuilder.BudgetState(
            limit=budget_limit,
            used_tokens=used_tokens,
        )

        agent_md_candidate = await PostCompactionAsyncRestoreBuilder._build_agent_md_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        team_context_candidate = await PostCompactionAsyncRestoreBuilder._build_team_context_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        teammate_mailbox_candidate = await PostCompactionAsyncRestoreBuilder._build_teammate_mailbox_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        invoked_skill_candidates = await PostCompactionAsyncRestoreBuilder._build_invoked_skill_candidates(
            session_id=session_id,
            message_id=message_id,
            session_messages=session_messages,
            preserved_messages=preserved_messages,
        )
        skill_candidate = await PostCompactionAsyncRestoreBuilder._build_skill_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        deferred_tools_candidate = await PostCompactionAsyncRestoreBuilder._build_deferred_tools_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )
        mcp_server_instructions_candidate = await PostCompactionAsyncRestoreBuilder._build_mcp_server_instructions_candidate(
            session_id=session_id,
            message_id=message_id,
            parent_message=parent_message,
            preserved_messages=preserved_messages,
        )

        selected_agent_md = PostCompactionRestoreBuilder._take_candidate(
            candidate=agent_md_candidate,
            budget_state=budget_state,
        )
        selected_team_context = PostCompactionRestoreBuilder._take_candidate(
            candidate=team_context_candidate,
            budget_state=budget_state,
        )
        selected_teammate_mailbox = PostCompactionRestoreBuilder._take_candidate(
            candidate=teammate_mailbox_candidate,
            budget_state=budget_state,
        )
        selected_invoked_skills = PostCompactionRestoreBuilder._take_candidates(
            candidates=invoked_skill_candidates,
            budget_state=budget_state,
        )
        selected_skill = PostCompactionRestoreBuilder._take_candidate(
            candidate=skill_candidate,
            budget_state=budget_state,
        )
        selected_deferred_tools = PostCompactionRestoreBuilder._take_candidate(
            candidate=deferred_tools_candidate,
            budget_state=budget_state,
        )
        selected_mcp_server_instructions = PostCompactionRestoreBuilder._take_candidate(
            candidate=mcp_server_instructions_candidate,
            budget_state=budget_state,
        )

        return PostCompactionAsyncRestoreBuilder.BuildResult(
            parts=[
                *([selected_agent_md.part] if selected_agent_md is not None else []),
                *([selected_team_context.part] if selected_team_context is not None else []),
                *([selected_teammate_mailbox.part] if selected_teammate_mailbox is not None else []),
                *selected_invoked_skills,
                *([selected_skill.part] if selected_skill is not None else []),
                *([selected_deferred_tools.part] if selected_deferred_tools is not None else []),
                *([selected_mcp_server_instructions.part] if selected_mcp_server_instructions is not None else []),
            ],
            used_tokens=budget_state.used_tokens,
            selected_agent_md=selected_agent_md is not None,
            selected_team_context=selected_team_context is not None,
            selected_teammate_mailbox=selected_teammate_mailbox is not None,
            selected_invoked_skills=len(selected_invoked_skills),
            selected_skills=selected_skill is not None,
            selected_deferred_tools=selected_deferred_tools is not None,
            selected_mcp_server_instructions=selected_mcp_server_instructions is not None,
        )

    @staticmethod
    async def _build_agent_md_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.session.helper.loop_helper import load_agent_md_reminder

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        if mode.is_im:
            return None
        if PostCompactionRestoreDiff.has_visible_source(
                source="agent_md",
                preserved_messages=preserved_messages,
        ):
            return None

        loaded = await load_agent_md_reminder()
        if loaded is None:
            return None
        agent_path, agent_block = loaded
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=agent_block,
            synthetic=True,
            metadata={"source": "agent_md", "path": agent_path},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    async def _build_team_context_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.team.mailbox import TeamMailbox
        from we0_agent.core.team.teammate_manager import teammate_manager

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        if mode.is_im:
            return None
        if PostCompactionRestoreDiff.has_visible_source(
                source="team_context",
                preserved_messages=preserved_messages,
        ):
            return None

        team_info = teammate_manager.get_by_session(session_id)
        if team_info is None or team_info.is_lead:
            return None

        team_prompt = TeamMailbox.system_prompt(session_id)
        if not team_prompt:
            return None

        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=team_prompt,
            synthetic=True,
            metadata={"source": "team_context"},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    async def _build_teammate_mailbox_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.team.mailbox import TeamMailbox
        from we0_agent.core.team.teammate_manager import teammate_manager

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        if mode.is_im:
            return None
        if PostCompactionRestoreDiff.has_visible_source(
                source="teammate_mailbox",
                preserved_messages=preserved_messages,
        ):
            return None

        team_info = teammate_manager.get_by_session(session_id)
        if team_info is None:
            return None

        should_read_mailbox = team_info.is_lead
        if not should_read_mailbox and isinstance(parent_message.info, UserMessage):
            should_read_mailbox = parent_message.info.variant != "team_message"
        if not should_read_mailbox:
            return None

        mailbox_text = await TeamMailbox.unread_attachment(session_id)
        if not mailbox_text:
            return None

        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=mailbox_text,
            synthetic=True,
            metadata={"source": "teammate_mailbox"},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    async def _build_invoked_skill_candidates(
            *,
            session_id: str,
            message_id: str,
            session_messages: "List[MessageWithParts]",
            preserved_messages: "List[MessageWithParts]",
    ) -> List["PostCompactionRestoreBuilder.Candidate"]:
        from we0_agent.core.mcp.builtins.skills import _render_we0_skill_paths
        from we0_agent.core.skills.skills_scanner import skill_scanner
        from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser

        visible_keys = PostCompactionRestoreDiff.visible_invoked_skill_keys(preserved_messages)
        requested_names: List[str] = []
        seen_names: set[str] = set()

        for message in reversed(session_messages):
            for part in reversed(message.parts):
                if not isinstance(part, ToolPart):
                    continue
                if part.tool != Constants.ToolNames.SKILL:
                    continue
                state = part.state
                if not isinstance(state, ToolStateCompleted):
                    continue
                resolved_skill = str(state.metadata.get("resolved_skill") or "").strip()
                if not resolved_skill:
                    parsed = InvokedSkillRestoreParser.parse_output(state.output)
                    if parsed is None:
                        continue
                    resolved_skill = parsed.name
                if not resolved_skill or resolved_skill in seen_names:
                    continue
                seen_names.add(resolved_skill)
                requested_names.append(resolved_skill)
                if len(requested_names) >= POST_COMPACT_MAX_INVOKED_SKILLS:
                    break
            if len(requested_names) >= POST_COMPACT_MAX_INVOKED_SKILLS:
                break

        if not requested_names:
            return []

        try:
            await skill_scanner.scan()
        except Exception:
            return []

        candidates: List[PostCompactionRestoreBuilder.Candidate] = []
        for skill_name in requested_names:
            skill_card = await skill_scanner.resolve_skill(skill_name)
            if skill_card is None:
                continue
            identity_key = skill_card.location.strip() or skill_card.name.strip()
            if identity_key in visible_keys:
                continue
            skill_md = await skill_scanner.find_skill_md(skill_name)
            if skill_md is None:
                continue
            try:
                content = Path(skill_md).read_text(encoding="utf-8")
            except OSError:
                continue
            body = _render_we0_skill_paths(
                MarkdownFrontmatterParser.parse(content, require_frontmatter=True).body
            )
            truncated_body = PostCompactionRestoreBuilder._truncate_text_to_tokens(
                body.strip(),
                POST_COMPACT_SKILL_TOKEN_LIMIT,
            )
            text = (
                f'<skill name="{html.escape(skill_card.name, quote=True)}" '
                f'location="{html.escape(skill_card.location, quote=True)}"'
            )
            if skill_card.allowed_tools:
                text += f' allowed_tools="{html.escape(",".join(skill_card.allowed_tools), quote=True)}"'
            text += f">\n{truncated_body}\n</skill>"
            part = TextPart(
                id=ascending_id("part"),
                session_id=session_id,
                message_id=message_id,
                text=text,
                synthetic=True,
                metadata={"source": "invoked_skills", "keys": [identity_key]},
            )
            candidates.append(PostCompactionRestoreBuilder.Candidate(
                part=part,
                estimated_tokens=_estimate_tokens(part.text),
            ))
        return candidates

    @staticmethod
    async def _build_skill_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.skills.skills_scanner import skill_scanner

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        if mode.is_im:
            return None
        if PostCompactionRestoreDiff.has_visible_source(
                source="skills",
                preserved_messages=preserved_messages,
        ):
            return None

        try:
            await skill_scanner.scan()
        except Exception:
            return None

        skill_reminder = skill_scanner.to_system_reminder()
        if not skill_reminder:
            return None

        reminder_block = "\n".join([
            "<system-reminder>",
            skill_reminder,
            "</system-reminder>",
        ])
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=reminder_block,
            synthetic=True,
            metadata={"source": "skills"},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    async def _build_deferred_tools_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.mcp.mcp_manager import MCPServerManager
        from we0_agent.core.session.tool_resolver import ToolResolver

        if PostCompactionRestoreDiff.has_visible_source(
                source="available_deferred_tools",
                preserved_messages=preserved_messages,
        ):
            return None

        if not isinstance(parent_message.info, UserMessage):
            return None

        provider_id = parent_message.info.model.provider_id
        model_id = parent_message.info.model.model_id
        if not ToolResolver.supports_feature(provider_id, model_id, "defer_loading"):
            return None

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        source = parent_message.info.source

        try:
            all_tools = ToolResolver.filter_tools_for_mode(
                await MCPServerManager.get_tools(session_id=session_id),
                mode=mode,
                source=source,
            )
            lazy_names = MCPServerManager.get_lazy_tool_names(all_tools, session_id=session_id)
        except Exception:
            return None

        if not lazy_names:
            return None

        deferred_block = "\n".join([
            "<available-deferred-tools>",
            *sorted(lazy_names),
            "</available-deferred-tools>",
        ])
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=deferred_block,
            synthetic=True,
            metadata={"source": "available_deferred_tools"},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )

    @staticmethod
    async def _build_mcp_server_instructions_candidate(
            *,
            session_id: str,
            message_id: str,
            parent_message: "MessageWithParts",
            preserved_messages: "List[MessageWithParts]",
    ) -> "PostCompactionRestoreBuilder.Candidate | None":
        from we0_agent.core.mcp.mcp_manager import MCPServerManager

        raw_mode = parent_message.info.mode
        mode = raw_mode if isinstance(raw_mode, AgentMode) else AgentMode.TUI
        if mode.is_im:
            return None

        if PostCompactionRestoreDiff.has_visible_source(
                source="mcp_server_instructions",
                preserved_messages=preserved_messages,
        ):
            return None

        instructions_block = MCPServerManager.build_server_instructions_reminder()
        if not instructions_block:
            return None

        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=message_id,
            text=instructions_block,
            synthetic=True,
            metadata={"source": "mcp_server_instructions"},
        )
        return PostCompactionRestoreBuilder.Candidate(
            part=part,
            estimated_tokens=_estimate_tokens(part.text),
        )
