import asyncio
import base64
import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse, unquote

import aiofiles
from litellm.types.llms.anthropic import AnthropicThinkingParam
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.model_card import ReasoningEffortSetting, Verbosity
from we0_agent.common.domain.entities.runtime_context import RuntimeExecutionContext, RuntimeLabel
from we0_agent.core.agent.agent import Agent, AgentInfo
from we0_agent.core.background.notification import notification_manager
from we0_agent.core.file.time import FileTime
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import ChatMessageHookInput, ChatMessageHookOutput, RuntimeUserMessage
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.context_builders.base import ContextReminderBlock, EphemeralContextBlock
from we0_agent.core.session.compaction import MICROCOMPACT_CLEARED_TOOL_RESULT
from we0_agent.core.session.deferred_tool_search import DeferredToolSearchCodec
from we0_agent.core.session.llm import StreamInput, stream as llm_stream
from we0_agent.core.session.im_turn_state import IMTurnState, IMVolatileContextPayload, im_turn_state_registry
from we0_agent.core.session.im_context_metadata import (
    IMContextMetadataFactory,
    IMContextOrdering,
    IMMemorySnippetMetadata,
)
from we0_agent.core.session.message import (
    AgentPart,
    AssistantMessage,
    CompactionPreservedSegment,
    CompactionSummaryMetadata,
    CompactionPart,
    FilePart,
    FILE_ATTACHMENT_CONTENT_SOURCE,
    FILE_ATTACHMENT_READ_CALL_SOURCE,
    MessageModel,
    Part,
    PatchPart,
    ReasoningPart,
    TextPart,
    TimeCreated,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
    ToolStatePending,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.thinking_state import get_thinking_enabled
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.skills.watcher import skill_watcher
from we0_agent.core.snapshot.snapshot import Snapshot
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.core.utils.filesystem import Filesystem


class ToolAbortedError(Exception):
    """用户取消工具执行时抛出，str() 即为写入 tool result 的标记文本。"""

    def __init__(self):
        super().__init__("[Request interrupted by user for tool use]")


from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.prompt_registry import prompts

_BUILD_SWITCH = prompts.get(Constants.PromptKeys.LOOP_BUILD_SWITCH)

PromptPartInput = Union[TextPart, FilePart, AgentPart, CompactionPart]

FILE_MENTION_REGEX = re.compile(r"(?:(?<=^)|(?<=\s))@([^\s`]+)")
LINE_SELECTOR_NUMERIC_REGEX = re.compile(r"^(?P<start>\d+)(?:-L?(?P<end>\d+))?$")
LINE_SELECTOR_FRAGMENT_REGEX = re.compile(r"^L?(?P<start>\d+)(?:-L?(?P<end>\d+))?$")

MAX_TRUNCATE_LINES: int = 2000
MAX_TRUNCATE_BYTES: int = 50 * 1024
MAX_MENTION_RANGE_LINES: int = 2000
MENTION_TRAILING_PUNCH = ".,;:!?)]}>'\"，。！？；：、）】》〉」』】”’"


class PromptInput(BaseModel):
    """Session prompt input"""
    session_id: str
    message_id: Optional[str] = None
    model: Optional[MessageModel] = None
    agent: Optional[str] = None
    no_reply: Optional[bool] = None
    tools: Optional[Dict[str, bool]] = None  # deprecated
    system: Optional[str] = None
    variant: Optional[str] = None
    parts: List[PromptPartInput] = Field(default_factory=list)
    mode: AgentMode = Field(default=AgentMode.TUI)
    source: Optional[ChannelSource] = Field(default=None)
    user_id: Optional[str] = None  # e.g. "telegram:123456" for memory isolation
    runtime_context: Optional[RuntimeExecutionContext] = Field(default=None)


class TruncateResult(BaseModel):
    content: str
    truncated: bool
    output_path: Optional[str] = None


class AgentReasoningOptions(BaseModel):
    apply_reasoning_defaults: bool = True
    thinking: AnthropicThinkingParam | None = None
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None


class IMTurnPromptInjection:
    @staticmethod
    def build_volatile_payload(
            onboarding_text: Optional[str],
            reminder_blocks: List[ContextReminderBlock],
            ephemeral_blocks: List[EphemeralContextBlock],
    ) -> IMVolatileContextPayload:
        return IMVolatileContextPayload(
            onboarding_instruction=(onboarding_text or "").strip() or None,
            context_reminder_blocks=tuple(reminder_blocks),
            ephemeral_blocks=tuple(ephemeral_blocks),
        )

    @staticmethod
    def source_priority(source: object) -> int:
        return IMContextOrdering.source_priority(source)

    @staticmethod
    def _insert_synthetic_part(anchor: MessageWithParts, part: TextPart) -> None:
        IMContextOrdering.insert_synthetic_part(
            anchor.parts,
            part,
            preserve_compaction_marker=False,
        )

    @staticmethod
    def has_source(parts: List[Any], source: str) -> bool:
        return any(
            isinstance(part, TextPart)
            and (part.metadata or {}).get("source") == source
            for part in parts
        )

    @staticmethod
    def attach_payload(
            *,
            anchor: MessageWithParts,
            session_id: str,
            turn_state: IMTurnState,
    ) -> None:
        for source, text in turn_state.volatile_payload.render_layers():
            if IMTurnPromptInjection.has_source(anchor.parts, source):
                continue
            IMTurnPromptInjection._insert_synthetic_part(anchor, TextPart(
                id=ascending_id("part"),
                session_id=session_id,
                message_id=anchor.info.id,
                text=text,
                synthetic=True,
                metadata=IMContextMetadataFactory.volatile_layer(source),
            ))

        if (
                turn_state.semantic_memory is not None
                and not IMTurnPromptInjection.has_source(anchor.parts, "semantic_memory")
        ):
            semantic_memories = [
                IMMemorySnippetMetadata(id=memory.id, content=memory.content)
                for memory in turn_state.semantic_memory.memories
            ]
            IMTurnPromptInjection._insert_synthetic_part(anchor, TextPart(
                id=ascending_id("part"),
                session_id=session_id,
                message_id=anchor.info.id,
                text=turn_state.semantic_memory.text,
                synthetic=True,
                metadata=IMContextMetadataFactory.semantic_memory(memories=semantic_memories),
            ))

        if (
                turn_state.selected_skills_payload
                and not IMTurnPromptInjection.has_source(anchor.parts, "selected_skills")
        ):
            selected_skills_metadata = [
                skill_name
                for skill_name in (turn_state.selected_skills or [])
                if isinstance(skill_name, str) and skill_name.strip()
            ]
            IMTurnPromptInjection._insert_synthetic_part(anchor, TextPart(
                id=ascending_id("part"),
                session_id=session_id,
                message_id=anchor.info.id,
                text=turn_state.selected_skills_payload,
                synthetic=True,
                metadata=IMContextMetadataFactory.selected_skills(skills=selected_skills_metadata),
            ))


class FirstMessageInjection:
    @staticmethod
    def has_source(parts: List[Any], source: str) -> bool:
        return any(
            isinstance(part, TextPart)
            and (part.metadata or {}).get("source") == source
            for part in parts
        )

    @staticmethod
    def attach_once(
            *,
            anchor: MessageWithParts | None,
            session_id: str,
            source: str,
            text: str,
            metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if anchor is None or FirstMessageInjection.has_source(anchor.parts, source):
            return False
        IMContextOrdering.insert_synthetic_part(
            anchor.parts,
            TextPart(
                id=ascending_id("part"),
                session_id=session_id,
                message_id=anchor.info.id,
                text=text,
                synthetic=True,
                metadata=metadata or {"source": source},
            ),
            preserve_compaction_marker=True,
        )
        return True

    @staticmethod
    async def persist_once(
            *,
            anchor: MessageWithParts | None,
            session_id: str,
            source: str,
            text: str,
            metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if anchor is None or FirstMessageInjection.has_source(anchor.parts, source):
            return False
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=anchor.info.id,
            text=text,
            synthetic=True,
            metadata=metadata or {"source": source},
        )
        await Session.update_part(part)
        IMContextOrdering.insert_synthetic_part(
            anchor.parts,
            part,
            preserve_compaction_marker=True,
        )
        return True


async def race_abort(coro, abort: asyncio.Event):
    """与 abort Event 竞争执行 coro。abort 先触发则取消 coro 并抛 ToolAbortedError。"""
    task = asyncio.ensure_future(coro)
    abort_task = asyncio.ensure_future(abort.wait())
    done, _ = await asyncio.wait({task, abort_task}, return_when=asyncio.FIRST_COMPLETED)
    if abort_task in done:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        abort_task.cancel()
        raise ToolAbortedError()
    abort_task.cancel()
    await asyncio.gather(abort_task, return_exceptions=True)
    return task.result()


async def record_tool_batch_patch(
        *,
        session_id: str,
        message_id: str,
        snapshot: Optional[str],
) -> None:
    if not snapshot:
        return

    patch = await Snapshot.patch(snapshot)
    if not patch.files:
        return

    await Session.update_part(PatchPart(
        id=ascending_id("part"),
        message_id=message_id,
        session_id=session_id,
        hash=patch.hash,
        files=patch.files,
    ))


def _should_restart_after_mode_switch(
        pending_calls: List[tuple[str, ToolPart]],
        raw_results: List[Any],
) -> bool:
    switch_tools = {
        Constants.ToolNames.ENTER_PLAN_MODE,
        Constants.ToolNames.EXIT_PLAN_MODE,
    }
    for (_call_id, tool_part), outcome in zip(pending_calls, raw_results):
        if isinstance(outcome, BaseException):
            continue
        if tool_part.tool in switch_tools:
            return True
    return False


def _has_tracked_input_usage(message: AssistantMessage | None) -> bool:
    if message is None or message.error is not None or not message.finish:
        return False
    return int(message.tokens.input or 0) > 0


def _last_tracked_usage_index(messages: List[MessageWithParts]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message.info, AssistantMessage) and _has_tracked_input_usage(message.info):
            return index
    return -1


def _estimated_request_message_delta(
        model_history: List[MessageWithParts],
        model_messages: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    usage_index = _last_tracked_usage_index(model_history)
    if usage_index < 0:
        return list(model_messages)

    # model_messages may carry non-persisted fork-context prefixes in front of the
    # serialized session history. Preserve that prefix, then only estimate payload
    # added after the last assistant response with tracked usage.
    serialized_history = messages_to_model(model_history)
    prefixed_messages = model_messages[:max(len(model_messages) - len(serialized_history), 0)]
    return [
        *prefixed_messages,
        *messages_to_model(model_history[usage_index + 1:]),
    ]


async def _should_compact_after_tool_results(
        *,
        session_messages: List[MessageWithParts],
        model_history: List[MessageWithParts],
        model_messages: List[Dict[str, Any]],
        appended: List[Dict[str, Any]],
        assistant_message: AssistantMessage,
        system_prompts: List[str],
        tools: Optional[List[Dict[str, Any]]] = None,
        provider_id: str,
        model_id: str,
) -> bool:
    from we0_agent.core.session.compaction import SessionCompaction

    history_with_usage = session_messages
    estimated_messages = [*_estimated_request_message_delta(model_history, model_messages), *appended]
    if _has_tracked_input_usage(assistant_message):
        history_with_usage = [
            *session_messages,
            MessageWithParts(info=assistant_message, parts=[]),
        ]
        # The latest assistant usage already includes the tool-call response itself,
        # so only estimate the tool results and any follow-up user feedback.
        estimated_messages = appended[1:] if appended and appended[0].get("role") == "assistant" else appended

    return await SessionCompaction.is_input_overflow(
        messages=estimated_messages,
        provider_id=provider_id,
        model_id=model_id,
        system=system_prompts,
        tools=tools,
        session_messages=history_with_usage,
    )


async def _should_compact_before_request(
        *,
        session_messages: List[MessageWithParts],
        model_history: List[MessageWithParts],
        model_messages: List[Dict[str, Any]],
        system_prompts: List[str],
        tools: Optional[List[Dict[str, Any]]] = None,
        provider_id: str,
        model_id: str,
) -> bool:
    from we0_agent.core.session.compaction import SessionCompaction

    return await SessionCompaction.is_input_overflow(
        messages=_estimated_request_message_delta(model_history, model_messages),
        provider_id=provider_id,
        model_id=model_id,
        system=system_prompts,
        tools=tools,
        session_messages=session_messages,
    )


async def resolve_stream_reasoning_options(
        *,
        agent: AgentInfo | None,
        provider_id: str,
        session_id: str | None = None,
) -> Dict[str, Any]:
    del provider_id
    options = dict(agent.options or {}) if agent is not None else {}
    if any(
            key in options
            for key in ("apply_reasoning_defaults", "thinking", "reasoning_effort", "verbosity")
    ):
        payload = {
            key: options[key]
            for key in ("apply_reasoning_defaults", "thinking", "reasoning_effort", "verbosity")
            if key in options
        }
        try:
            parsed = AgentReasoningOptions.model_validate(payload)
        except ValidationError as exc:
            logger.warning(
                "invalid reasoning options on agent name={}: {}",
                agent.name if agent is not None else "",
                exc,
            )
        else:
            return parsed.model_dump(exclude_none=True)

    thinking_enabled = bool(
        (await Session.get_config(session_id)).thinking_enabled
        if session_id
        else get_thinking_enabled()
    )
    return {"apply_reasoning_defaults": thinking_enabled}


def resolve_mention_candidate(candidate: str) -> Optional[Path]:
    token = candidate.strip()
    if not token:
        return None
    try:
        if token.startswith("~/"):
            return (Path.home() / token[2:]).resolve()
        if os.path.isabs(token):
            return Path(token).resolve()
        return (Path(Instance.worktree()) / token).resolve()
    except Exception:
        return None


def normalize_line_range(start_raw: str, end_raw: Optional[str]) -> Optional[tuple[int, int]]:
    try:
        start = int(start_raw)
        end = int(end_raw) if end_raw is not None else start
    except (TypeError, ValueError):
        return None
    if start <= 0 or end <= 0:
        return None
    if end < start:
        return None
    return start, end


def format_line_range(line_range: tuple[int, int]) -> str:
    start, end = line_range
    if start == end:
        return f"L{start}"
    return f"L{start}-{end}"


def parse_line_selector_fragment(fragment: str) -> Optional[tuple[int, int]]:
    token = (fragment or "").strip()
    if not token:
        return None
    match = LINE_SELECTOR_FRAGMENT_REGEX.fullmatch(token)
    if not match:
        return None
    return normalize_line_range(match.group("start"), match.group("end"))


def split_mention_line_selector(token: str) -> tuple[str, Optional[tuple[int, int]]]:
    hash_pos = token.rfind("#")
    colon_pos = token.rfind(":")
    split_pos = max(hash_pos, colon_pos)
    if split_pos <= 0:
        return token, None

    path_token = token[:split_pos].strip()
    selector = token[split_pos + 1:].strip()
    if selector.startswith("L"):
        selector = selector[1:]
    match = LINE_SELECTOR_NUMERIC_REGEX.fullmatch(selector)
    if not path_token or not match:
        return token, None

    line_range = normalize_line_range(match.group("start"), match.group("end"))
    if line_range is None:
        return token, None
    return path_token, line_range


def build_read_tool_call_input(filepath: Path, line_range: Optional[tuple[int, int]] = None) -> str:
    payload: Dict[str, Any] = {"filePath": str(filepath)}
    if line_range is not None:
        start, end = line_range
        payload["offset"] = start - 1
        payload["limit"] = min(end - start + 1, MAX_MENTION_RANGE_LINES)
    payload_json = json.dumps(payload, ensure_ascii=False)
    return f"Called the Read tool with the following input: {payload_json}"


def select_text_by_line_range(content: str, line_range: tuple[int, int]) -> str:
    start, end = line_range
    lines = content.splitlines()
    total = len(lines)
    if total == 0:
        return "(Empty file)"
    if start > total:
        if start == end:
            return f"(Requested line {start} is out of bounds. File has {total} lines.)"
        return f"(Requested line range L{start}-{end} is out of bounds. File has {total} lines.)"

    requested_count = end - start + 1
    limit_end = start + MAX_MENTION_RANGE_LINES - 1
    effective_end = min(end, limit_end, total)
    selected = "\n".join(
        f"{idx}| {lines[idx - 1]}"
        for idx in range(start, effective_end + 1)
    )

    notes: list[str] = []
    if requested_count > MAX_MENTION_RANGE_LINES:
        notes.append(
            f"(Requested {requested_count} lines. Limited to {MAX_MENTION_RANGE_LINES} lines for @file line selection.)"
        )
    if end > total:
        notes.append(f"(End of file reached at line {total}; requested through line {end}.)")

    if notes:
        selected += "\n\n" + "\n".join(notes)
    return selected


def resolve_mentioned_file(raw: str) -> Optional[tuple[str, Path, Optional[tuple[int, int]]]]:
    token = raw.strip()
    if not token:
        return None

    candidates: List[str] = []
    seen: set[str] = set()

    def _push(val: str) -> None:
        v = val.strip()
        if not v or v in seen:
            return
        seen.add(v)
        candidates.append(v)

    # 1) exact match first
    _push(token)

    # 2) remove obvious punctuation suffix
    _push(token.rstrip(MENTION_TRAILING_PUNCH))

    for name in candidates:
        filepath = resolve_mention_candidate(name)
        if filepath and filepath.exists():
            return name, filepath, None

        path_token, line_range = split_mention_line_selector(name)
        if line_range is None:
            continue

        filepath = resolve_mention_candidate(path_token)
        if not filepath or not filepath.exists():
            continue
        # Line selector is only meaningful for files.
        if filepath.is_dir():
            continue
        return name, filepath, line_range
    return None


def filter_compacted(msgs: List[MessageWithParts]) -> List[MessageWithParts]:
    """
    只保留最近一次"已完成压缩断点"之后的消息。

    逻辑：
    - 先收集所有已完成 summary assistant 的 parent_id
    - 再找到最新一个：
      UserMessage 且 id 在 completed 里，且含 CompactionPart
    - 保留该断点及其之后的消息
    - 无压缩断点时直接返回原始列表（从旧到新顺序不变）
    """
    completed = {
        info.parent_id
        for mwp in msgs
        for info in [mwp.info]
        if (
                CompactionModelHistoryBuilder.is_successful_summary_message(mwp)
                and isinstance(info, AssistantMessage)
        )
    }

    cutoff: int = -1
    for i, mwp in enumerate(msgs):
        info = mwp.info
        if (
                isinstance(info, UserMessage)
                and info.id in completed
                and any(isinstance(p, CompactionPart) for p in mwp.parts)
        ):
            cutoff = i
    if cutoff >= 0:
        return msgs[cutoff:]
    return msgs


class CompactionModelHistoryBuilder:
    @staticmethod
    def is_successful_summary_message(message: MessageWithParts) -> bool:
        return (
            isinstance(message.info, AssistantMessage)
            and bool(message.info.summary)
            and bool(message.info.finish)
            and message.info.error is None
        )

    @staticmethod
    def build(
            *,
            current_messages: List[MessageWithParts],
            session_messages: List[MessageWithParts],
    ) -> List[MessageWithParts]:
        boundary = CompactionModelHistoryBuilder._latest_boundary(current_messages)
        if boundary is None:
            return current_messages

        current_ids = {message.info.id for message in current_messages}
        preserved_messages = CompactionModelHistoryBuilder._resolve_preserved_messages(
            summary_message=current_messages[boundary.summary_index],
            session_messages=session_messages,
            current_ids=current_ids,
        )
        if not preserved_messages:
            return current_messages

        return [
            *current_messages[:boundary.summary_index + 1],
            *preserved_messages,
            *current_messages[boundary.summary_index + 1:],
        ]

    @staticmethod
    def _latest_boundary(messages: List[MessageWithParts]) -> "CompactionBoundaryState | None":
        latest: CompactionBoundaryState | None = None
        for index, message in enumerate(messages):
            if not isinstance(message.info, UserMessage):
                continue
            if not any(isinstance(part, CompactionPart) for part in message.parts):
                continue

            summary_index = next(
                (
                    candidate_index
                    for candidate_index in range(index + 1, len(messages))
                    if CompactionModelHistoryBuilder._is_completed_summary(
                        messages[candidate_index],
                        parent_id=message.info.id,
                    )
                ),
                -1,
            )
            if summary_index < 0:
                continue

            preserved_tail_ids = CompactionModelHistoryBuilder._preserved_tail_ids(
                messages[summary_index]
            )
            latest = CompactionBoundaryState(
                summary_index=summary_index,
                preserved_tail_ids=preserved_tail_ids,
            )
        return latest

    @staticmethod
    def _is_completed_summary(
            message: MessageWithParts,
            *,
            parent_id: str,
    ) -> bool:
        if not isinstance(message.info, AssistantMessage):
            return False
        return (
            CompactionModelHistoryBuilder.is_successful_summary_message(message)
            and message.info.parent_id == parent_id
        )

    @staticmethod
    def _preserved_tail_ids(message: MessageWithParts) -> List[str]:
        parsed = CompactionModelHistoryBuilder._parse_summary_metadata(message)
        if parsed is None:
            return []
        segment = parsed.preserved_segment
        if segment is not None and segment.message_ids:
            return [
                message_id
                for message_id in segment.message_ids
                if isinstance(message_id, str) and message_id
            ]
        preserved_tail = parsed.preserved_tail
        if preserved_tail is None:
            return []
        return [
            message_id
            for message_id in preserved_tail.message_ids
            if isinstance(message_id, str) and message_id
        ]

    @staticmethod
    def _parse_summary_metadata(
            message: MessageWithParts,
    ) -> CompactionSummaryMetadata | None:
        if not isinstance(message.info, AssistantMessage):
            return None
        metadata = message.info.metadata or {}
        if not isinstance(metadata, dict):
            return None
        try:
            return CompactionSummaryMetadata.model_validate(metadata)
        except ValidationError:
            return None

    @staticmethod
    def _resolve_preserved_messages(
            *,
            summary_message: MessageWithParts,
            session_messages: List[MessageWithParts],
            current_ids: set[str],
    ) -> List[MessageWithParts]:
        parsed = CompactionModelHistoryBuilder._parse_summary_metadata(summary_message)
        if parsed is None:
            return []

        preserved_segment = parsed.preserved_segment
        if preserved_segment is not None:
            segment_messages = CompactionModelHistoryBuilder._segment_messages(
                session_messages=session_messages,
                segment=preserved_segment,
                current_ids=current_ids,
            )
            if segment_messages:
                return segment_messages

        preserved_ids = CompactionModelHistoryBuilder._preserved_tail_ids(summary_message)
        if not preserved_ids:
            return []

        source_by_id = {
            message.info.id: message
            for message in session_messages
        }
        resolved: List[MessageWithParts] = []
        for message_id in preserved_ids:
            source = source_by_id.get(message_id)
            if source is None or message_id in current_ids:
                continue
            resolved.append(copy.deepcopy(source))
        return resolved

    @staticmethod
    def _segment_messages(
            *,
            session_messages: List[MessageWithParts],
            segment: CompactionPreservedSegment,
            current_ids: set[str],
    ) -> List[MessageWithParts]:
        if segment.anchor_message_id and segment.anchor_message_id in current_ids:
            pass
        source_by_id = {
            message.info.id: index
            for index, message in enumerate(session_messages)
        }
        head_index = source_by_id.get(segment.head_message_id)
        tail_index = source_by_id.get(segment.tail_message_id)
        if head_index is None or tail_index is None or tail_index < head_index:
            return []

        resolved: List[MessageWithParts] = []
        for message in session_messages[head_index: tail_index + 1]:
            if message.info.id in current_ids:
                continue
            resolved.append(copy.deepcopy(message))
        return resolved


class CompactionBoundaryState(BaseModel):
    summary_index: int
    preserved_tail_ids: List[str] = Field(default_factory=list)


class AssistantContextSerializationStrategy:
    @staticmethod
    def collect_text(parts: List[Part]) -> str:
        text_chunks: list[str] = []
        for part in parts:
            if isinstance(part, TextPart):
                text_chunks.append(part.text)
        return "".join(text_chunks)

    @staticmethod
    def collect_reasoning(parts: List[Part]) -> str:
        reasoning_chunks: list[str] = []
        for part in parts:
            if isinstance(part, ReasoningPart) and part.text:
                reasoning_chunks.append(part.text)
        return "".join(reasoning_chunks)

    @staticmethod
    def build_assistant_message(
            *,
            parts: List[Part],
            tool_calls: List[Dict[str, Any]] | None = None,
    ) -> Dict[str, Any] | None:
        text_content = AssistantContextSerializationStrategy.collect_text(parts)
        if tool_calls:
            return {
                "role": "assistant",
                "content": text_content or "",
                "tool_calls": tool_calls,
            }

        if text_content.strip():
            return {"role": "assistant", "content": text_content}

        return None


class DeepSeekAssistantContextSerializationStrategy(AssistantContextSerializationStrategy):
    @staticmethod
    def build_assistant_message(
            *,
            parts: List[Part],
            tool_calls: List[Dict[str, Any]] | None = None,
    ) -> Dict[str, Any] | None:
        assistant_message = AssistantContextSerializationStrategy.build_assistant_message(
            parts=parts,
            tool_calls=tool_calls,
        )
        if not tool_calls or assistant_message is None:
            return assistant_message

        reasoning_content = AssistantContextSerializationStrategy.collect_reasoning(parts)
        if reasoning_content:
            assistant_message["reasoning_content"] = reasoning_content
        return assistant_message


class AssistantContextSerializer:
    _STRATEGIES_BY_FAMILY: dict[str, type[AssistantContextSerializationStrategy]] = {
        "deepseek": DeepSeekAssistantContextSerializationStrategy,
    }

    @staticmethod
    def strategy_for_family(provider_family: str | None) -> type[AssistantContextSerializationStrategy]:
        normalized_family = (provider_family or "").strip().lower()
        return AssistantContextSerializer._STRATEGIES_BY_FAMILY.get(
            normalized_family,
            AssistantContextSerializationStrategy,
        )

    @staticmethod
    def build_assistant_message(
            *,
            parts: List[Part],
            tool_calls: List[Dict[str, Any]] | None = None,
            provider_family: str | None = None,
    ) -> Dict[str, Any] | None:
        strategy = AssistantContextSerializer.strategy_for_family(provider_family)
        return strategy.build_assistant_message(
            parts=parts,
            tool_calls=tool_calls,
        )


def messages_to_model(
        msgs: List[MessageWithParts],
        *,
        include_tool_references: bool = True,
        include_skill_content: bool = True,
        provider_family: str | None = None,
) -> List[Dict[str, Any]]:
    """
    将 MessageWithParts 列表转换为 litellm 格式的 messages。
    """
    result: List[Dict[str, Any]] = []
    normalized_provider_family = (provider_family or "").strip().lower()
    for mwp in _order_messages_for_model(msgs):
        msg = mwp.info
        if isinstance(msg, UserMessage):
            content = build_user_model_content(mwp.parts)
            if content is None:
                continue
            result.append({"role": "user", "content": content})
        elif isinstance(msg, AssistantMessage):
            tool_calls = []
            tool_results = []

            for p in mwp.parts:
                if isinstance(p, ToolPart):
                    state = p.state
                    call_id = p.call_id or p.id
                    tool_name = p.tool
                    # Handle pending/running tools to prevent dangling tool_use blocks
                    if isinstance(state, (ToolStatePending, ToolStateRunning)):
                        inp = state.input or {}
                        tool_call_payload = {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": tool_name, "arguments": json.dumps(inp)},
                        }
                        tool_calls.append(tool_call_payload)
                        tool_results.append({
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": "[Tool execution was interrupted]",
                        })
                    elif isinstance(state, (ToolStateCompleted, ToolStateError)):
                        inp = state.input or {}
                        tool_call_payload = {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": tool_name, "arguments": json.dumps(inp)},
                        }
                        render_openai_tool_search = (
                            normalized_provider_family == "openai"
                            and include_tool_references
                            and isinstance(state, ToolStateCompleted)
                            and state.time.compacted is None
                            and DeferredToolSearchCodec.is_openai_native_tool_search_result(
                                tool_name=tool_name,
                                metadata=state.metadata,
                            )
                        )
                        if render_openai_tool_search:
                            tool_call_payload = DeferredToolSearchCodec.mark_tool_call(tool_call_payload)
                        tool_calls.append(tool_call_payload)
                        if isinstance(state, ToolStateCompleted):
                            # Replace compacted parts with placeholder text
                            if state.time.compacted is not None:
                                tool_content: Any = MICROCOMPACT_CLEARED_TOOL_RESULT
                            elif not include_skill_content and tool_name == Constants.ToolNames.SKILL:
                                tool_content = _skill_content_for_compaction(state)
                            elif state.metadata and state.metadata.get("tool_references"):
                                refs = [
                                    str(name).strip()
                                    for name in state.metadata["tool_references"]
                                    if str(name).strip()
                                ]
                                if include_tool_references:
                                    if render_openai_tool_search:
                                        loaded_tools = DeferredToolSearchCodec.loaded_tools_from_metadata(
                                            state.metadata,
                                        ) or []
                                        tool_content = [
                                            DeferredToolSearchCodec.build_output_block(
                                                tools=loaded_tools,
                                            )
                                        ]
                                        if state.output:
                                            tool_content.append({"type": "text", "text": state.output})
                                    elif normalized_provider_family == "anthropic":
                                        # ToolSearch: 从 metadata 重建 tool_reference 块
                                        tool_content = [
                                            {"type": "tool_reference", "tool_name": n}
                                            for n in refs
                                        ]
                                    else:
                                        summary_lines = [
                                            DeferredToolSearchCodec.build_activated_summary(
                                                references=refs,
                                                loaded_tools=DeferredToolSearchCodec.loaded_tools_from_metadata(
                                                    state.metadata,
                                                ),
                                            )
                                        ]
                                        if state.output:
                                            summary_lines.append(state.output)
                                        tool_content = "\n\n".join(
                                            line for line in summary_lines if line
                                        )
                                else:
                                    summary_lines: List[str] = []
                                    summary = DeferredToolSearchCodec.build_activated_summary(
                                        references=refs,
                                        loaded_tools=DeferredToolSearchCodec.loaded_tools_from_metadata(
                                            state.metadata,
                                        ),
                                    )
                                    if summary:
                                        summary_lines.append(summary)
                                    if state.output:
                                        summary_lines.append(state.output)
                                    tool_content = "\n\n".join(summary_lines)
                            else:
                                tool_content = state.output or ""
                            tool_results.append({
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": tool_content,
                            })
                        else:
                            tool_results.append({
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": f"Error: {state.error or 'unknown error'}",
                            })

            assistant_msg = AssistantContextSerializer.build_assistant_message(
                parts=mwp.parts,
                tool_calls=tool_calls or None,
                provider_family=provider_family,
            )
            if tool_calls and assistant_msg is not None:
                result.append(assistant_msg)
                result.extend(tool_results)
            elif assistant_msg is not None:
                result.append(assistant_msg)

    return result


def _skill_content_for_compaction(state: ToolStateCompleted) -> str:
    metadata = state.metadata or {}
    tool_input = state.input or {}
    skill_name = str(metadata.get("resolved_skill") or tool_input.get("skill") or "").strip()
    args = str(tool_input.get("args") or "").strip()
    lines = []
    if skill_name:
        lines.append(f"Invoked skill: {skill_name}")
    else:
        lines.append("Invoked skill")
    if args:
        lines.append(f"Arguments: {args}")
    lines.append("[Skill content omitted for compaction]")
    return "\n".join(lines)


def _order_messages_for_model(msgs: List[MessageWithParts]) -> List[MessageWithParts]:
    """
    Reorder persisted history for model serialization.

    Queued user messages can land in storage before an in-flight assistant finishes
    replying to an earlier user. Persisted time order then becomes:

      user(old) -> assistant(tool_calls) -> user(new) -> assistant(reply to old)

    Some providers reject this because the serialized conversation ends with an
    assistant while the newest logical turn is still the newer user. Group each
    assistant with its parent user when building model history so the effective
    order stays conversational.
    """
    user_ids = {
        mwp.info.id
        for mwp in msgs
        if isinstance(mwp.info, UserMessage)
    }
    assistant_children: Dict[str, List[MessageWithParts]] = {}
    for mwp in msgs:
        if not isinstance(mwp.info, AssistantMessage):
            continue
        parent_id = mwp.info.parent_id
        if not parent_id or parent_id not in user_ids:
            continue
        assistant_children.setdefault(parent_id, []).append(mwp)

    ordered: List[MessageWithParts] = []
    emitted_assistant_ids: set[str] = set()
    for mwp in msgs:
        if isinstance(mwp.info, UserMessage):
            ordered.append(mwp)
            for child in assistant_children.get(mwp.info.id, []):
                if child.info.id in emitted_assistant_ids:
                    continue
                ordered.append(child)
                emitted_assistant_ids.add(child.info.id)
            continue

        if isinstance(mwp.info, AssistantMessage):
            parent_id = mwp.info.parent_id
            if parent_id and parent_id in user_ids:
                continue

        ordered.append(mwp)

    return ordered


def _file_part_to_user_content_block(part: FilePart) -> Optional[Dict[str, Any]]:
    if part.mime not in {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}:
        return None
    if not part.url:
        return None

    return {
        "type": "image_url",
        "image_url": {
            "url": part.url,
        },
    }


def build_user_model_content(parts: List[Any]) -> Optional[Union[str, List[Dict[str, Any]]]]:
    # Persisted parts are loaded by part id order, so synthetic reminders created
    # after the user's text can appear later in history. Reorder here so synthetic
    # context blocks are always presented before real user-provided content.
    # We0 priority is:
    #   1. Ye core reminder
    #   2. se  (semantic memory)
    #   3. ephemeral continuity overlays
    #   4. selected_skills (turn-local available_skills payload)
    #   5. other synthetic reminders
    #   6. real user-provided content
    def _synthetic_priority(part: TextPart) -> int:
        return IMTurnPromptInjection.source_priority((part.metadata or {}).get("source"))

    synthetic_blocks: List[tuple[int, int, Dict[str, Any]]] = []
    user_blocks: List[Dict[str, Any]] = []
    for idx, part in enumerate(parts):
        if isinstance(part, TextPart):
            if part.ignored or part.display_only or not part.text:
                continue
            block = {"type": "text", "text": part.text}
            if part.synthetic:
                synthetic_blocks.append((_synthetic_priority(part), idx, block))
            else:
                user_blocks.append(block)
            continue
        if isinstance(part, FilePart):
            block = _file_part_to_user_content_block(part)
            if block is not None:
                user_blocks.append(block)

    synthetic_blocks.sort(key=lambda item: (item[0], item[1]))
    content_blocks = [*(block for _, _, block in synthetic_blocks), *user_blocks]
    if not content_blocks:
        return None
    if len(content_blocks) == 1 and content_blocks[0].get("type") == "text":
        return content_blocks[0]["text"]
    return content_blocks


async def drain_new_user_messages_for_model(
        session_id: str,
        seen_user_ids: set[str],
) -> List[Dict[str, Any]]:
    """
    运行中增量拉取新写入的 UserMessage，并转成 request-only model messages。

    这些消息是“已落库的新 user turn”，不是 notification 那类纯内存 reminder。
    调用方可以选择：
    - 作为 request-only 追加到当前链路
    - 或保留 fresh outer-turn 语义，回到外层循环按真实 parent 关系处理

    当前主 loop 走的是第二条语义：
    - 这里只负责探测/提取“新写入的 queued user turn”
    - prompt.py 会把它当成 restart outer-loop 的信号
    - 不会在 continuation 里直接消费这些 returned model messages

    这么做是为了保住真实的 DB parent/turn 关系。若把已落库的新
    UserMessage 直接当作 mid-turn attachment 追加到当前 continuation，
    下一条 assistant 仍会挂旧 parent_id，后续 outer-loop 再重读历史时
    容易把同一 persisted follow-up 再处理一次。
    """
    new_msgs: List[Dict[str, Any]] = []
    all_msgs = await Session.stream_messages(session_id)
    reminder_block = {
        "type": "text",
        "text": "\n".join([
            "<system-reminder>",
            "A new queued user message arrived while you were working.",
            "Address it and continue your tasks.",
            "</system-reminder>",
        ]),
    }

    for mwp in all_msgs:
        if not isinstance(mwp.info, UserMessage):
            continue
        if mwp.info.id in seen_user_ids:
            continue
        seen_user_ids.add(mwp.info.id)
        content = build_user_model_content(mwp.parts)
        if content is None:
            continue
        if isinstance(content, str):
            content_blocks: List[Dict[str, str]] = [reminder_block, {"type": "text", "text": content}]
        else:
            content_blocks = [reminder_block, *content]
        new_msgs.append({"role": "user", "content": content_blocks})

    return new_msgs


def extract_markers(msgs: List[MessageWithParts]):
    """
    Extract markers from message history.
    Scans backwards to find lastUser/lastAssistant/lastFinished and pending tasks.
    Returns indices for exit checks.
    """
    last_user: Optional[UserMessage] = None
    last_user_idx: int = -1
    last_assistant: Optional[AssistantMessage] = None
    last_assistant_idx: int = -1
    last_finished: Optional[AssistantMessage] = None
    tasks: List[Any] = []  # CompactionPart only (SubtaskPart 已移除，不实现 /command @agent)

    for i in range(len(msgs) - 1, -1, -1):
        mwp = msgs[i]
        info = mwp.info
        if last_user is None and isinstance(info, UserMessage):
            last_user = info
            last_user_idx = i
        if last_assistant is None and isinstance(info, AssistantMessage):
            last_assistant = info
            last_assistant_idx = i
        if last_finished is None and isinstance(info, AssistantMessage) and info.finish:
            last_finished = info
        if last_user and last_finished:
            break
        # 收集 compaction parts（在 lastFinished 之前）
        if not last_finished:
            for p in mwp.parts:
                if isinstance(p, CompactionPart):
                    tasks.append(p)

    return last_user, last_user_idx, last_assistant, last_assistant_idx, last_finished, tasks


def infer_step_seed(msgs: List[MessageWithParts], last_user_id: str) -> int:
    """
    根据历史为当前 last_user 估算 step 初值。

    每轮都会创建一条 assistant message，且 parent_id 指向当前 user。
    因此可通过同 parent_id 的 assistant 数量恢复中断前的 step。
    """
    if not last_user_id:
        return 0
    return sum(
        1
        for mwp in msgs
        if isinstance(mwp.info, AssistantMessage) and mwp.info.parent_id == last_user_id
    )


def infer_next_step(msgs: List[MessageWithParts], last_user_id: str) -> int:
    """Infer the next assistant request number for the current user turn from history."""
    return infer_step_seed(msgs, last_user_id) + 1


def has_real_user_payload(message: MessageWithParts) -> bool:
    """Return True when a user message contains real non-control payload."""
    for part in message.parts:
        if isinstance(part, CompactionPart):
            continue
        if isinstance(part, TextPart):
            if not part.synthetic and not part.display_only and part.text.strip():
                return True
            continue
        return True
    return False


def is_first_real_user_turn(msgs: List[MessageWithParts], message_id: str) -> bool:
    """Return True when the target message is the first user turn with real payload."""
    if not message_id:
        return False
    first_real_user_id = next(
        (
            mwp.info.id
            for mwp in msgs
            if isinstance(mwp.info, UserMessage)
            and has_real_user_payload(mwp)
        ),
        None,
    )
    return first_real_user_id == message_id


def has_synthetic_text(msgs: List[MessageWithParts], target_text: str) -> bool:
    normalized = (target_text or "").strip()
    if not normalized:
        return False
    for mwp in msgs:
        for part in mwp.parts:
            if (
                    isinstance(part, TextPart)
                    and part.synthetic
                    and (part.text or "").strip() == normalized
                ):
                return True
    return False


def latest_synthetic_text_for_source(
        msgs: List[MessageWithParts],
        source: str,
) -> Optional[str]:
    for mwp in reversed(msgs):
        for part in reversed(mwp.parts):
            if not isinstance(part, TextPart) or not part.synthetic:
                continue
            if (part.metadata or {}).get("source") != source:
                continue
            normalized = (part.text or "").strip()
            if normalized:
                return normalized
    return None


def parse_available_deferred_tools_snapshot(text: str | None) -> Optional[List[str]]:
    normalized = (text or "").strip()
    if not normalized:
        return None
    lines = normalized.splitlines()
    if len(lines) < 2:
        return None
    if lines[0].strip() != "<available-deferred-tools>":
        return None
    if lines[-1].strip() != "</available-deferred-tools>":
        return None
    return [line.strip() for line in lines[1:-1] if line.strip()]


def parse_mcp_server_instructions_snapshot(
        text: str | None,
) -> Optional[List[Dict[str, str]]]:
    normalized = (text or "").strip()
    if not normalized:
        return None
    lines = normalized.splitlines()
    if len(lines) < 6:
        return None
    if lines[0].strip() != "<system-reminder>" or lines[-1].strip() != "</system-reminder>":
        return None
    if lines[1].strip() != "# MCP Server Instructions":
        return None

    body = "\n".join(lines[5:-1]).strip()
    if not body:
        return []

    chunks = body.split("\n\n## ")
    parsed: List[Dict[str, str]] = []
    for index, chunk in enumerate(chunks):
        current = chunk.strip()
        if not current:
            continue
        if index == 0:
            if not current.startswith("## "):
                return None
            current = current[3:]
        name, sep, instructions = current.partition("\n")
        if not sep:
            return None
        parsed.append({
            "display_name": name.strip(),
            "instructions": instructions.strip(),
        })
    return parsed


async def load_agent_md_reminder() -> Optional[tuple[str, str]]:
    candidates: List[Path] = []
    seen_paths: set[str] = set()

    for base in (Instance.worktree(), Instance.directory()):
        try:
            candidate = (Path(base) / "AGENTS.md").resolve()
        except Exception:
            continue
        candidate_path = candidate.as_posix()
        if candidate_path in seen_paths:
            continue
        seen_paths.add(candidate_path)
        candidates.append(candidate)

    for candidate in candidates:
        candidate_path = candidate.as_posix()
        if not await Filesystem.exists(candidate_path):
            continue
        try:
            content = (await Filesystem.read_text(candidate_path)).strip()
        except Exception as e:
            logger.warning("[inject] failed to read AGENTS.md from {}: {}", candidate_path, e)
            continue
        if not content:
            return None
        reminder = "\n".join([
            "<system-reminder>",
            f"Additional instructions were loaded from {candidate_path}.",
            "",
            content,
            "</system-reminder>",
        ])
        return candidate_path, reminder

    return None


def _is_known_teammate_mention(raw: str, *, session_id: str | None) -> bool:
    normalized = (raw or "").strip().lstrip("@")
    if not normalized or not session_id:
        return False
    info = teammate_manager.get_by_session(session_id)
    if info is None:
        return False
    if normalized == info.agent_name.strip():
        return True
    lead = teammate_manager.get_lead(info.team_name)
    if lead is not None and normalized == lead.agent_name.strip():
        return True
    return any(
        normalized == teammate.agent_name.strip()
        for teammate in teammate_manager.list_team(info.team_name)
    )


async def resolve_prompt_parts(template: str, *, session_id: str | None = None) -> List[PromptPartInput]:
    """
    - 保留原始 text part
    - 解析 @path，存在的文件/目录追加为 FilePart
    """
    parts: List[PromptPartInput] = [
        TextPart(id="", message_id="", session_id="", text=template),
    ]
    seen: set[str] = set()
    seen_files: set[str] = set()

    for m in FILE_MENTION_REGEX.finditer(template):
        raw = (m.group(1) or "").strip()
        if not raw or raw in seen:
            continue
        if _is_known_teammate_mention(raw, session_id=session_id):
            continue
        seen.add(raw)

        resolved = resolve_mentioned_file(raw)
        if not resolved:
            continue
        mention_name, filepath, line_range = resolved
        line_fragment = f"#{format_line_range(line_range)}" if line_range else ""
        file_key = f"{filepath.as_posix()}{line_fragment}"
        if file_key in seen_files:
            continue
        seen_files.add(file_key)

        mime = "application/x-directory" if filepath.is_dir() else "text/plain"
        parts.append(
            FilePart(
                id="",
                message_id="",
                session_id="",
                mime=mime,
                filename=mention_name,
                url=f"{filepath.as_uri()}{line_fragment}",
            )
        )

    return parts


async def expand_file_part(part: FilePart) -> List[Part]:
    parsed = urlparse(part.url)
    if parsed.scheme != "file":
        return [part]

    filepath = Path(unquote(parsed.path))
    line_range = parse_line_selector_fragment(parsed.fragment)
    if not filepath.exists():
        return [
            TextPart(
                id=ascending_id("part"),
                message_id=part.message_id,
                session_id=part.session_id,
                text=f"Read tool failed to read {filepath} with the following error: file not found",
                synthetic=True,
            ),
            part,
        ]

    if filepath.is_dir() or part.mime == "application/x-directory":
        try:
            entries: List[str] = []
            for name in sorted(os.listdir(filepath)):
                full = filepath / name
                entries.append(f"{name}/" if full.is_dir() else name)
            max_entries = 300
            shown = entries[:max_entries]
            suffix = ""
            if len(entries) > max_entries:
                suffix = f"\n... and {len(entries) - max_entries} more entries"
            listing = "\n".join(shown) if shown else "[empty directory]"
            output = f"Directory listing for {filepath}:\n{listing}{suffix}"
        except Exception as e:
            output = f"Read tool failed to read directory {filepath}: {e}"

        return [
            TextPart(
                id=ascending_id("part"),
                message_id=part.message_id,
                session_id=part.session_id,
                text=build_read_tool_call_input(filepath),
                synthetic=True,
                metadata={
                    "source": FILE_ATTACHMENT_READ_CALL_SOURCE,
                    "path": filepath.as_posix(),
                },
            ),
            TextPart(
                id=ascending_id("part"),
                message_id=part.message_id,
                session_id=part.session_id,
                text=output,
                synthetic=True,
                metadata={
                    "source": FILE_ATTACHMENT_CONTENT_SOURCE,
                    "path": filepath.as_posix(),
                    "kind": "directory_listing",
                },
            ),
            part.model_copy(update={"mime": "application/x-directory"}),
        ]

    if part.mime == "text/plain":
        try:
            async with aiofiles.open(filepath, mode="r", encoding="utf-8") as f:
                content = await f.read()
            if line_range is not None:
                content = select_text_by_line_range(content, line_range)
            FileTime.read(part.session_id, filepath.as_posix())
            return [
                TextPart(
                    id=ascending_id("part"),
                    message_id=part.message_id,
                    session_id=part.session_id,
                    text=build_read_tool_call_input(filepath, line_range),
                    synthetic=True,
                    metadata={
                        "source": FILE_ATTACHMENT_READ_CALL_SOURCE,
                        "path": filepath.as_posix(),
                    },
                ),
                TextPart(
                    id=ascending_id("part"),
                    message_id=part.message_id,
                    session_id=part.session_id,
                    text=content,
                    synthetic=True,
                    metadata={
                        "source": FILE_ATTACHMENT_CONTENT_SOURCE,
                        "path": filepath.as_posix(),
                        "kind": "text_content",
                    },
                ),
                part,
            ]
        except UnicodeDecodeError:
            data = base64.b64encode(filepath.read_bytes()).decode("ascii")
            return [
                TextPart(
                    id=ascending_id("part"),
                    message_id=part.message_id,
                    session_id=part.session_id,
                    text=f"File {filepath} is not UTF-8 text. Attached as binary content.",
                    synthetic=True,
                ),
                part.model_copy(
                    update={"mime": "application/octet-stream", "url": f"data:application/octet-stream;base64,{data}"}),
            ]
        except Exception as e:
            return [
                TextPart(
                    id=ascending_id("part"),
                    message_id=part.message_id,
                    session_id=part.session_id,
                    text=f"Read tool failed to read {filepath} with the following error: {e}",
                    synthetic=True,
                ),
                part,
            ]

    try:
        FileTime.read(part.session_id, filepath.as_posix())
        data = base64.b64encode(filepath.read_bytes()).decode("ascii")
        return [
            TextPart(
                id=ascending_id("part"),
                message_id=part.message_id,
                session_id=part.session_id,
                text=build_read_tool_call_input(filepath),
                synthetic=True,
            ),
            part.model_copy(update={"url": f"data:{part.mime};base64,{data}"}),
        ]
    except Exception as e:
        return [
            TextPart(
                id=ascending_id("part"),
                message_id=part.message_id,
                session_id=part.session_id,
                text=f"Failed to attach file {filepath}: {e}",
                synthetic=True,
            ),
            part,
        ]


async def create_user_message(_input: PromptInput) -> MessageWithParts:
    """Create user message from prompt input"""
    # Parse agent
    agent_name = _input.agent or await Agent.default_agent()
    agent = await Agent.get(agent_name)

    # Parse model
    model: Optional[MessageModel] = _input.model
    if model is None and agent and agent.model:
        model = MessageModel(
            provider_id=agent.model.provider_id,
            model_id=agent.model.model_id,
        )
    if model is None:
        model = await Session.get_last_model(_input.session_id)

    # Create UserMessage
    msg_id = _input.message_id or ascending_id("message")
    info = UserMessage(
        id=msg_id,
        session_id=_input.session_id,
        time=TimeCreated(created=_now()),
        agent=agent_name,
        model=model,
        system=_input.system,
        tools=_input.tools,
        variant=_input.variant,
        mode=_input.mode,
        source=_input.source,
        user_id=_input.user_id,
    )

    # Process parts
    # Expand FilePart to synthetic text so model sees actual file content
    parts: List[Part] = []
    for p in _input.parts:
        part_id = p.id or ascending_id("part")
        assigned = p.model_copy(update={
            "id": part_id,
            "message_id": msg_id,
            "session_id": _input.session_id,
        })
        if isinstance(assigned, FilePart):
            parts.extend(await expand_file_part(assigned))
        else:
            parts.append(assigned)

    hooked_message = await PluginManager.trigger(
        "chat.message",
        ChatMessageHookInput(
            sessionID=_input.session_id,
            agent=agent_name,
            model=RuntimeUserMessage.from_user_message(info).model,
            messageID=_input.message_id,
            variant=_input.variant,
        ),
        ChatMessageHookOutput(
            message=RuntimeUserMessage.from_user_message(info),
            parts=copy.deepcopy(parts),
        ),
    )
    info = hooked_message.message.to_user_message(info)
    parts = hooked_message.parts

    # Write to database
    await Session.update_message(info)
    for part in parts:
        await Session.update_part(part)

    return MessageWithParts(info=info, parts=parts)


async def _truncate_has_task_tool(agent: Optional[Any]) -> bool:
    resolved = agent
    if isinstance(agent, str):
        resolved = await Agent.get(agent)
    ruleset = getattr(resolved, "permission", None)
    if not ruleset:
        return False

    from we0_agent.core.permission.permission import PermissionNext

    rule = PermissionNext.evaluate(Constants.PermissionNames.TASK, "*", ruleset)
    return rule.action != "deny"


async def truncate_output(
        text: str,
        agent: Optional[Any] = None,
        session_id: Optional[str] = None,
        tool_id: Optional[str] = None,
) -> TruncateResult:
    lines = text.split("\n")
    total_bytes = len(text.encode("utf-8"))
    if len(lines) <= MAX_TRUNCATE_LINES and total_bytes <= MAX_TRUNCATE_BYTES:
        return TruncateResult(content=text, truncated=False)

    preview_lines: List[str] = []
    preview_bytes = 0
    hit_bytes = False

    for index, line in enumerate(lines):
        if len(preview_lines) >= MAX_TRUNCATE_LINES:
            break
        line_bytes = len(line.encode("utf-8")) + (1 if index > 0 else 0)
        if preview_bytes + line_bytes > MAX_TRUNCATE_BYTES:
            hit_bytes = True
            break
        preview_lines.append(line)
        preview_bytes += line_bytes

    removed = (total_bytes - preview_bytes) if hit_bytes else (len(lines) - len(preview_lines))
    unit = "bytes" if hit_bytes else "lines"
    preview = "\n".join(preview_lines)

    output_path: Optional[str] = None
    if session_id and tool_id:
        from we0_agent.core.storage.tool_output_storage import ToolOutputStorageState

        output_path = (await ToolOutputStorageState.write_output(session_id, tool_id, text)).as_posix()

    hint_lines: List[str] = []
    if output_path:
        hint_lines.append(f"The tool call succeeded but the output was truncated. Full output saved to: {output_path}")
        if await _truncate_has_task_tool(agent):
            hint_lines.append(
                "Use the Task tool to have an explore agent process this file with Grep and Read "
                "(with offset/limit). Do NOT read the full file yourself - delegate to save context."
            )
        else:
            hint_lines.append(
                "Use Grep to search the full content or Read with offset/limit to view specific sections."
            )

    content_parts: List[str] = []
    if preview:
        content_parts.append(preview)
    content_parts.append(f"...{removed} {unit} truncated...")
    if hint_lines:
        content_parts.append("\n".join(hint_lines))

    return TruncateResult(
        content="\n\n".join(content_parts),
        truncated=True,
        output_path=output_path,
    )


async def inject_system_reminders(
        msgs: List[MessageWithParts],
        session_id: str,
        step: int,
        last_finished: Optional[AssistantMessage],
        provider_id: str,
        model_id: str,
        mode: AgentMode = AgentMode.TUI,
        source: Optional["ChannelSource"] = None,
        user_id: Optional[str] = None,
) -> tuple[List[MessageWithParts], Optional[List[str]]]:
    def _first_user() -> Optional[MessageWithParts]:
        return next((m for m in msgs if isinstance(m.info, UserMessage)), None)

    def _last_user() -> Optional[MessageWithParts]:
        return next((m for m in reversed(msgs) if isinstance(m.info, UserMessage)), None)

    def _compaction_anchor() -> Optional[MessageWithParts]:
        first_user = _first_user()
        if first_user is None:
            return None
        if any(isinstance(part, CompactionPart) for part in first_user.parts):
            return first_user
        return None

    def _persistent_anchor() -> Optional[MessageWithParts]:
        return _compaction_anchor() or _first_user()

    def _current_user_anchor() -> Optional[MessageWithParts]:
        return _compaction_anchor() or _last_user()

    def _insert_persistent_part(mwp: MessageWithParts, part: TextPart) -> None:
        IMContextOrdering.insert_synthetic_part(
            mwp.parts,
            part,
            preserve_compaction_marker=True,
        )

    # --- (0) AGENTS.md 注入（头部 messages[0] 缺失时持久化到首条 user message）---
    persistent_anchor = _persistent_anchor()
    if (
            persistent_anchor is not None
            and not FirstMessageInjection.has_source(persistent_anchor.parts, "agent_md")
    ):
        loaded = await load_agent_md_reminder()
        if loaded is not None:
            agent_path, agent_block = loaded
            inserted = await FirstMessageInjection.persist_once(
                anchor=persistent_anchor,
                session_id=session_id,
                source="agent_md",
                text=agent_block,
                metadata={"source": "agent_md", "path": agent_path},
            )
            if inserted:
                logger.info("[inject] AGENTS.md persisted from {}", agent_path)

    # --- (1) durable user-context prefix 注入（头部 messages[0]，attach-once，不写 DB）---
    if not mode.is_im:
        durable_anchor = _persistent_anchor()
        if durable_anchor is not None and not FirstMessageInjection.has_source(
                durable_anchor.parts,
                "durable_memory_prefix",
        ):
            from we0_agent.core.session.context_builder import ContextBuilder

            ctx_builder = ContextBuilder(
                session_id=session_id,
                provider_id=provider_id,
                model_id=model_id,
                mode=mode,
                source=source,
                user_id=user_id,
            )
            durable_prefix = await ctx_builder.build_user_context_prefix()
            if durable_prefix and FirstMessageInjection.attach_once(
                    anchor=durable_anchor,
                    session_id=session_id,
                    source="durable_memory_prefix",
                    text=durable_prefix,
            ):
                logger.info("[inject] durable memory prefix appended to persistent anchor")

    from we0_agent.core.session.tool_resolver import ToolResolver
    from we0_agent.core.mcp.mcp_manager import MCPServerManager
    if ToolResolver.supports_feature(provider_id, model_id, "defer_loading"):
        all_tools = ToolResolver.filter_tools_for_mode(
            await MCPServerManager.get_tools(session_id=session_id),
            mode=mode,
            source=source,
        )
        lazy_names = MCPServerManager.get_lazy_tool_names(all_tools, session_id=session_id)
        if lazy_names:
            deferred_names = sorted(lazy_names)
            deferred_block = "\n".join([
                "<available-deferred-tools>",
                *deferred_names,
                "</available-deferred-tools>",
            ])
            latest_deferred_block = latest_synthetic_text_for_source(msgs, "available_deferred_tools")
            latest_deferred_names = parse_available_deferred_tools_snapshot(latest_deferred_block)
            should_refresh_deferred = latest_deferred_names != deferred_names
            if should_refresh_deferred:
                anchor = _current_user_anchor()
                if anchor is not None:
                    deferred_part = TextPart(
                        id=ascending_id("part"),
                        session_id=session_id,
                        message_id=anchor.info.id,
                        text=deferred_block,
                        synthetic=True,
                        metadata={"source": "available_deferred_tools"},
                    )
                    await Session.update_part(deferred_part)
                    _insert_persistent_part(anchor, deferred_part)
                    logger.info("[inject] available-deferred-tools persisted, count={}", len(deferred_names))

    # --- (1b) MCP server instructions 注入（快照首见 + 变化刷新，写回 DB 持久化）---
    if not mode.is_im:
        instruction_entries = MCPServerManager.list_connected_server_instructions()
        mcp_instructions_block = MCPServerManager.build_server_instructions_reminder()
        current_mcp_entries = [
            {
                "display_name": entry.display_name,
                "instructions": entry.instructions,
            }
            for entry in instruction_entries
        ]
        latest_mcp_instructions = latest_synthetic_text_for_source(msgs, "mcp_server_instructions")
        latest_mcp_entries = parse_mcp_server_instructions_snapshot(latest_mcp_instructions)
        if (
                mcp_instructions_block
                and latest_mcp_entries != current_mcp_entries
        ):
            anchor = _current_user_anchor()
            if anchor is not None:
                mcp_part = TextPart(
                    id=ascending_id("part"),
                    session_id=session_id,
                    message_id=anchor.info.id,
                    text=mcp_instructions_block,
                    synthetic=True,
                    metadata={"source": "mcp_server_instructions"},
                )
                await Session.update_part(mcp_part)
                _insert_persistent_part(anchor, mcp_part)
                logger.info("[inject] mcp server instructions persisted")

    # --- (2) 后台任务完成通知（内存注入，一次性，不需要持久化） ---
    notifications = notification_manager.drain(session_id)
    if notifications:
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                for n in notifications:
                    mwp.parts.append(TextPart(
                        id=ascending_id("part"),
                        session_id=session_id,
                        message_id=mwp.info.id,
                        text=n.to_system_reminder(),
                        synthetic=True,
                    ))
                break
        logger.info(f"[inject] {len(notifications)} background task notifications")

    # --- (3) skill reminder — watcher 变化 / compaction fallback 驱动，写回 DB 持久化 ---
    if not mode.is_im:
        skill_reminder = skill_watcher.consume()
        if skill_reminder is None and _compaction_anchor() is not None:
            skill_reminder = skill_scanner.to_system_reminder()
        if skill_reminder:
            reminder_block = "\n".join([
                "<system-reminder>",
                skill_reminder,
                "</system-reminder>",
            ])
            latest_skill_block = latest_synthetic_text_for_source(msgs, "skills")
            if latest_skill_block == reminder_block.strip():
                logger.info("[inject] skip duplicated skill reminder")
            else:
                anchor = _current_user_anchor()
                if anchor is not None:
                    reminder_part = TextPart(
                        id=ascending_id("part"),
                        session_id=session_id,
                        message_id=anchor.info.id,
                        text=reminder_block,
                        synthetic=True,
                        metadata={"source": "skills"},
                    )
                    await Session.update_part(reminder_part)
                    _insert_persistent_part(anchor, reminder_part)
                    logger.info("[inject] skill reminder persisted to part={}", reminder_part.id)

    # --- (4) 同一 user turn 的后续 assistant 请求包装 ---
    current_user_anchor = _last_user()
    if (
            last_finished
            and current_user_anchor is not None
            and infer_step_seed(msgs, current_user_anchor.info.id) > 0
    ):
        wrapper_text = "\n".join([
            "<system-reminder>",
            "The user sent the following message.",
            "Please address this message and continue with your tasks.",
            "</system-reminder>",
        ])
        for mwp in msgs:
            if not isinstance(mwp.info, UserMessage):
                continue
            mwp_idx = msgs.index(mwp)
            finished_idx = next(
                (i for i, m in enumerate(msgs) if m.info.id == last_finished.id), -1
            )
            if mwp_idx <= finished_idx:
                continue
            if any(
                    isinstance(p, TextPart)
                    and p.synthetic
                    and (p.text or "").strip() == wrapper_text
                    for p in mwp.parts
            ):
                continue
            for idx, part in enumerate(mwp.parts):
                if (
                        not isinstance(part, TextPart)
                        or part.ignored
                        or part.display_only
                        or part.synthetic
                        or not part.text.strip()
                ):
                    continue
                mwp.parts.insert(idx, TextPart(
                    id=ascending_id("part"),
                    session_id=session_id,
                    message_id=mwp.info.id,
                    text=wrapper_text,
                    synthetic=True,
                ))
                break

    # --- (6) Context reminder (Ye) — datetime + emotion + fatigue + tasks + memory ---
    selected_skills: Optional[List[str]] = None

    if mode.is_im:
        last_user_mwp = _last_user()
        user_text = ""
        if last_user_mwp:
            for part in last_user_mwp.parts:
                if isinstance(part, TextPart) and not part.synthetic and not part.display_only and part.text.strip():
                    user_text = part.text.strip()
                    break

        anchor = _current_user_anchor()
        persistent_anchor = _persistent_anchor()
        turn_anchor = _last_user()
        if anchor:
            from we0_agent.core.session.context_builder import ContextBuilder
            ctx_builder = ContextBuilder(
                session_id=session_id,
                provider_id=provider_id,
                model_id=model_id,
                mode=mode,
                source=source,
                user_id=user_id,
            )
        else:
            ctx_builder = None

        if persistent_anchor and ctx_builder:
            durable_prefix = await ctx_builder.build_user_context_prefix()
            if durable_prefix:
                FirstMessageInjection.attach_once(
                    anchor=persistent_anchor,
                    session_id=session_id,
                    source="durable_memory_prefix",
                    text=durable_prefix,
                )
            parent_thread_payload = await ctx_builder.build_parent_thread_payload()
            if parent_thread_payload:
                await FirstMessageInjection.persist_once(
                    anchor=persistent_anchor,
                    session_id=session_id,
                    source="parent_thread",
                    text=parent_thread_payload,
                    metadata=IMContextMetadataFactory.parent_thread(),
                )

        if turn_anchor and ctx_builder:
            turn_state = im_turn_state_registry.begin_turn(
                session_id=session_id,
                user_message_id=turn_anchor.info.id,
                user_text=user_text,
            )

            if not turn_state.prompt_payload_computed or not turn_state.skills_computed:
                result_items = await asyncio.gather(
                    ctx_builder.build_onboarding_instruction()
                    if not turn_state.prompt_payload_computed
                    else asyncio.sleep(0, result=turn_state.volatile_payload.onboarding_instruction),
                    ctx_builder.build_semantic_memory(user_text)
                    if not turn_state.prompt_payload_computed
                    else asyncio.sleep(0, result=turn_state.semantic_memory),
                    ctx_builder.build_context_reminder_blocks(user_text=user_text)
                    if not turn_state.prompt_payload_computed
                    else asyncio.sleep(0, result=list(turn_state.volatile_payload.context_reminder_blocks)),
                    ctx_builder.build_ephemeral_blocks()
                    if not turn_state.prompt_payload_computed
                    else asyncio.sleep(0, result=list(turn_state.volatile_payload.ephemeral_blocks)),
                    ctx_builder.analyze_skills(user_text)
                    if not turn_state.skills_computed
                    else asyncio.sleep(0, result=turn_state.selected_skills),
                )
                onboarding_text = result_items[0]
                semantic_memory_payload = result_items[1]
                reminder_blocks = result_items[2]
                ephemeral_blocks = result_items[3]
                selected_skills = result_items[4]

                if not turn_state.prompt_payload_computed:
                    turn_state.semantic_memory = semantic_memory_payload
                    turn_state.volatile_payload = IMTurnPromptInjection.build_volatile_payload(
                        onboarding_text,
                        reminder_blocks,
                        ephemeral_blocks,
                    )
                    turn_state.prompt_payload_computed = True

                if not turn_state.skills_computed:
                    turn_state.selected_skills = selected_skills
                    turn_state.selected_skills_payload = await ctx_builder.build_selected_skills_payload(selected_skills)
                    turn_state.skills_computed = True
            else:
                selected_skills = turn_state.selected_skills

            IMTurnPromptInjection.attach_payload(
                anchor=turn_anchor,
                session_id=session_id,
                turn_state=turn_state,
            )
            if turn_state.semantic_memory is not None:
                logger.info("[inject] semantic memory (se) prepended from turn cache")
            if turn_state.volatile_payload.has_any:
                logger.info("[inject] context reminder (Ye) injected from turn cache")
            selected_skills = turn_state.selected_skills

    # --- (7) Team attachment — user-side synthetic 注入 ---
    # team_context 是长期协作规则；teammate_mailbox 是当前 unread 协作消息。
    # 两者都不进 system prompt，但挂载位置不同：
    # - team_context：当前 user anchor（条件持久化）
    # - teammate_mailbox：最近 user message（普通 loop）/ compaction head restore（恢复路径）
    if not mode.is_im:
        from we0_agent.core.team.teammate_manager import teammate_manager
        from we0_agent.core.team.mailbox import TeamMailbox

        team_info = teammate_manager.get_by_session(session_id)
        if team_info is not None:
            team_anchor = _current_user_anchor()
            if team_anchor is not None:
                # (7a) team_context — teammate-only, and only on the first turn.
                # 1:1 with CC's Ro1(): `if (!teamName || !agentId) return []`
                # and `if (H.some(A => A.type === "assistant")) return []`.
                has_assistant = any(isinstance(m.info, AssistantMessage) for m in msgs)
                already_has_team_context = any(
                    isinstance(p, TextPart) and p.metadata and p.metadata.get("source") == "team_context"
                    for p in team_anchor.parts
                )
                if not team_info.is_lead and not has_assistant and not already_has_team_context:
                    team_prompt = TeamMailbox.system_prompt(session_id)
                    if team_prompt:
                        team_context_part = TextPart(
                            id=ascending_id("part"),
                            session_id=session_id,
                            message_id=team_anchor.info.id,
                            text=team_prompt,
                            synthetic=True,
                            metadata={"source": "team_context"},
                        )
                        await Session.update_part(team_context_part)
                        team_anchor.parts.append(team_context_part)
                        logger.info("[inject] team_context persisted (first turn)")

                # (7b) teammate_mailbox — every turn, unread messages.
                # 1:1 with CC's Go1() + YH8(): d_({content: formatTeammateMessages(...), isMeta: true})
                should_read_mailbox = team_info.is_lead
                if not should_read_mailbox:
                    last_user_msg = next(
                        (m.info for m in reversed(msgs) if isinstance(m.info, UserMessage)), None
                    )
                    should_read_mailbox = (
                        last_user_msg is not None
                        and last_user_msg.variant != "team_message"
                    )

                if should_read_mailbox:
                    mailbox_anchor = _last_user()
                    if mailbox_anchor is not None:
                        already_has_mailbox = any(
                            isinstance(p, TextPart) and p.metadata and p.metadata.get("source") == "teammate_mailbox"
                            for p in mailbox_anchor.parts
                        )
                    else:
                        already_has_mailbox = False
                    if mailbox_anchor is not None and not already_has_mailbox:
                        mailbox_text = await TeamMailbox.unread_attachment(session_id)
                        if mailbox_text:
                            mailbox_anchor.parts.append(TextPart(
                                id=ascending_id("part"),
                                session_id=session_id,
                                message_id=mailbox_anchor.info.id,
                                text=mailbox_text,
                                synthetic=True,
                                metadata={"source": "teammate_mailbox"},
                            ))
                            logger.info("[inject] teammate_mailbox appended")

    return msgs, selected_skills


async def insert_reminders(
        messages: List[MessageWithParts],
        agent_name: str,
        session_id: str,
        session: Any,
) -> List[MessageWithParts]:
    """
    Insert reminders for plan/build transitions.

    - Path A (plan→build): Check plan file existence, append BUILD_SWITCH + hints
    - Path B (enter plan): Create plan directory, append system prompt with workflow
    """
    if session is None:
        return messages

    last_user_mwp = next(
        (m for m in reversed(messages) if isinstance(m.info, UserMessage)),
        None,
    )
    if last_user_mwp is None:
        return messages

    last_assistant_mwp = next(
        (m for m in reversed(messages) if isinstance(m.info, AssistantMessage)),
        None,
    )
    last_assistant_agent = last_assistant_mwp.info.agent if last_assistant_mwp else None

    plan = Session.plan(session)

    # Path A: plan → build switch
    if agent_name != "plan" and last_assistant_agent == "plan":
        build_switch_text = _BUILD_SWITCH or ""
        if os.path.exists(plan):
            build_switch_text = (
                f"{build_switch_text}\n\nA plan file exists at {plan}. "
                "You should execute on the plan defined within it"
            )
        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=last_user_mwp.info.id,
            text=build_switch_text,
            synthetic=True,
        )
        await Session.update_part(part)
        last_user_mwp.parts.append(part)
        return messages

    # Path B: enter plan mode
    if agent_name == "plan" and last_assistant_agent != "plan":
        plan_exists = os.path.exists(plan)
        if not plan_exists:
            os.makedirs(os.path.dirname(plan), exist_ok=True)

        plan_file_info = (
            f"A plan file already exists at {plan}. You can read it and make incremental edits using the edit tool."
            if plan_exists
            else f"No plan file exists yet. You should create your plan at {plan} using the write tool."
        )

        part = TextPart(
            id=ascending_id("part"),
            session_id=session_id,
            message_id=last_user_mwp.info.id,
            text=f"""<system-reminder>
Plan mode is active. The user indicated that they do not want you to execute yet -- you MUST NOT make any edits (with the exception of the plan file mentioned below), run any non-readonly tools (including changing configs or making commits), or otherwise make any changes to the system. This supersedes any other instructions you have received.

## Plan File Info:
{plan_file_info}
You should build your plan incrementally by writing to or editing this file. NOTE that this is the only file you are allowed to edit - other than this you are only allowed to take READ-ONLY actions.

## Plan Workflow

### Phase 1: Initial Understanding
Goal: Gain a comprehensive understanding of the user's request by reading through code and asking them questions. Critical: In this phase you should only use the explore subagent type.

1. Focus on understanding the user's request and the code associated with their request

2. **Launch up to 3 explore agents IN PARALLEL** (single message, multiple tool calls) to efficiently explore the codebase.
   - Use 1 agent when the task is isolated to known files, the user provided specific file paths, or you're making a small targeted change.
   - Use multiple agents when: the scope is uncertain, multiple areas of the codebase are involved, or you need to understand existing patterns before planning.
   - Quality over quantity - 3 agents maximum, but you should try to use the minimum number of agents necessary (usually just 1)
   - If using multiple agents: Provide each agent with a specific search focus or area to explore. Example: One agent searches for existing implementations, another explores related components, a third investigates testing patterns

3. After exploring the code, use the question tool to clarify ambiguities in the user request up front.

### Phase 2: Design
Goal: Design an implementation approach.

Launch general agent(s) to design the implementation based on the user's intent and your exploration results from Phase 1.

You can launch up to 1 agent(s) in parallel.

**Guidelines:**
- **Default**: Launch at least 1 Plan agent for most tasks - it helps validate your understanding and consider alternatives
- **Skip agents**: Only for truly trivial tasks (typo fixes, single-line changes, simple renames)

Examples of when to use multiple agents:
- The task touches multiple parts of the codebase
- It's a large refactor or architectural change
- There are many edge cases to consider
- You'd benefit from exploring different approaches

Example perspectives by task type:
- New feature: simplicity vs performance vs maintainability
- Bug fix: root cause vs workaround vs prevention
- Refactoring: minimal change vs clean architecture

In the agent prompt:
- Provide comprehensive background context from Phase 1 exploration including filenames and code path traces
- Describe requirements and constraints
- Request a detailed implementation plan

### Phase 3: Review
Goal: Review the plan(s) from Phase 2 and ensure alignment with the user's intentions.
1. Read the critical files identified by agents to deepen your understanding
2. Ensure that the plans align with the user's original request
3. Use question tool to clarify any remaining questions with the user

### Phase 4: Final Plan
Goal: Write your final plan to the plan file (the only file you can edit).
- Include only your recommended approach, not all alternatives
- Ensure that the plan file is concise enough to scan quickly, but detailed enough to execute effectively
- Include the paths of critical files to be modified
- Include a verification section describing how to test the changes end-to-end (run the code, use MCP tools, run tests)

### Phase 5: Call plan_exit tool
At the very end of your turn, once you have asked the user questions and are happy with your final plan file - you should always call plan_exit to indicate to the user that you are done planning.
This is critical - your turn should only end with either asking the user a question or calling plan_exit. Do not stop unless it's for these 2 reasons.

**Important:** Use question tool to clarify requirements/approach, use plan_exit to request plan approval. Do NOT use question tool to ask "Is this plan okay?" - that's what plan_exit does.

NOTE: At any point in time through this workflow you should feel free to ask the user questions or clarifications. Don't make large assumptions about user intent. The goal is to present a well researched plan to the user, and tie any loose ends before implementation begins.
</system-reminder>""",
            synthetic=True,
        )
        await Session.update_part(part)
        last_user_mwp.parts.append(part)
        return messages

    return messages


async def ensure_title(
        session: Any,
        history: List[MessageWithParts],
        provider_id: str,
        model_id: str,
) -> None:
    """
    Generate title for conversation on first step.
    """
    if session is None:
        return
    session_id = session.id
    if not session_id:
        return
    decision = await RuntimeGate.main_agent_only_decision(
        session_id,
        action="Conversation title generation",
    )
    if decision is not None:
        return

    # Skip subtasks
    if session.parent_id:
        return

    # Skip if not default title
    if not Session.is_default_title(session.title):
        return

    # Find first real user message (non-synthetic parts)
    first_real_user_idx = -1
    for i, mwp in enumerate(history):
        if not isinstance(mwp.info, UserMessage):
            continue
        all_synthetic = all(isinstance(p, TextPart) and p.synthetic for p in mwp.parts)
        if not all_synthetic:
            first_real_user_idx = i
            break
    if first_real_user_idx == -1:
        return

    # Only generate if exactly one real user message
    real_user_count = sum(
        1 for mwp in history
        if isinstance(mwp.info, UserMessage)
        and not all(isinstance(p, TextPart) and p.synthetic for p in mwp.parts)
    )
    if real_user_count != 1:
        return

    # Get title agent
    agent = await Agent.get("title")
    if agent is None:
        return

    # Build context messages (all messages up to first real user)
    context_messages = history[:first_real_user_idx + 1]
    first_real_user_mwp = history[first_real_user_idx]

    # Subtask-only path preserved for compatibility
    has_only_subtask = False
    if has_only_subtask:
        context_model_msgs = []

    else:
        context_model_msgs = messages_to_model(context_messages)

    messages = [
        {"role": "user", "content": "Generate a title for this conversation:\n"},
        *context_model_msgs,
    ]

    # Use agent's system prompt with fast tier model
    system_msgs: List[Dict[str, Any]] = []
    if agent.prompt:
        system_msgs = [{"role": "system", "content": agent.prompt}]

    all_messages = system_msgs + messages

    # Use fast tier model if available, fallback to current model
    try:
        title_provider_id, title_model_id = model_card_manager.get_tier_model_ids("fast")
    except Exception:
        title_provider_id, title_model_id = provider_id, model_id

    abort = asyncio.Event()
    stream_input = StreamInput(
        provider_id=title_provider_id,
        model_id=title_model_id,
        messages=all_messages,
        session_id=session_id,
        abort=abort,
        temperature=agent.temperature,
        top_p=agent.top_p,
    )

    text = ""
    try:
        with RuntimeLaneRegistry.enter(label=RuntimeLabel.TITLE):
            async for chunk in llm_stream(stream_input):
                delta = chunk.choices[0].delta
                if delta.content:
                    text += delta.content
    except Exception as e:
        logger.error(f"failed to generate title error={e}")
        return

    if not text:
        return

    # Clean think tags, get first non-empty line, truncate to 100 chars
    cleaned_text = re.sub(r"<think>[\s\S]*?</think>\s*", "", text)
    first_line = next(
        (line.strip() for line in cleaned_text.split("\n") if line.strip()),
        None,
    )
    if not first_line:
        return

    final_title = first_line[:97] + "..." if len(first_line) > 100 else first_line
    await Session.set_title(session_id, final_title)
