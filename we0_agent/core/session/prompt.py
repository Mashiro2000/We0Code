import asyncio
import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol, Sequence, cast

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.common.domain.entities.permission import PermissionName, PermissionRule
from we0_agent.common.domain.entities.runtime_context import RuntimeExecutionContext
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.common.exceptions.exceptions import (
    PermissionCorrectedError,
    PermissionRejectedError,
    QuestionRejectedError,
)
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.cron_dispatcher import cron_dispatcher
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.background.notification import notification_manager
from we0_agent.core.log.log import bind_log_session
from we0_agent.core.we0.memory.cleanup import MemoryCleanup
from we0_agent.core.we0.memory.extraction import (
    MemoryExtraction,
)
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ExperimentalChatMessagesTransformHookInput,
    ExperimentalChatMessagesTransformHookOutput,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.memory.dream_runner import DreamRunner
from we0_agent.core.memory.extract_runner import ExtractMemoriesRunner
from we0_agent.core.we0.im.owner_onboarding import OwnerProfileUpdateRegistry
from we0_agent.core.we0.im.stable_file_cache import im_stable_file_cache
from we0_agent.core.memory.user_context_cache import user_context_cache
from we0_agent.core.session.compaction import SessionCompaction
from we0_agent.core.session.context_builder import ContextBuilder
from we0_agent.core.session.context_builders.base import SelectionCandidate
from we0_agent.core.session.deferred_tool_search import DeferredToolSearchCodec
from we0_agent.core.memory.session_gate import AutoMemorySessionGate
from we0_agent.core.session.im_turn_state import im_turn_state_registry
from we0_agent.core.session.helper.loop_helper import (
    AssistantContextSerializer,
    CompactionModelHistoryBuilder,
    create_user_message,
    PromptInput,
    filter_compacted,
    has_real_user_payload,
    infer_step_seed,
    infer_next_step,
    is_first_real_user_turn,
    ensure_title,
    insert_reminders,
    inject_system_reminders,
    messages_to_model,
    ToolAbortedError,
    drain_new_user_messages_for_model,
    extract_markers,
    record_tool_batch_patch,
    resolve_stream_reasoning_options,
    _should_compact_before_request,
    _should_compact_after_tool_results,
    _should_restart_after_mode_switch,
)
from we0_agent.core.session.llm import StreamInput
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    ContextOverflowError,
    MessagePath,
    TextPart,
    TimeCreatedCompleted,
    ToolPart,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.message_access import ToolStateReader
from we0_agent.core.session.processor import SessionProcessor, ascending_id, _now
from we0_agent.core.session.prompt_suggestion import (
    begin_prompt_suggestion_request,
    cancel_prompt_suggestion_request,
    clear_prompt_suggestion,
    init_prompt_suggestion_enabled,
    trigger_prompt_suggestion,
)
from we0_agent.core.session.revert import SessionRevert
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.status import SessionStatus, StatusBusy, StatusIdle
from we0_agent.core.session.task import TaskSession
from we0_agent.core.session.tool_activation import ToolActivationManager
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.core.snapshot.snapshot import Snapshot
from we0_agent.core.storage.cron_storage import CronStorageState
from we0_agent.core.team.dispatcher import team_message_dispatcher
from we0_agent.core.utils.defer import defer


class SessionCallback(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    resolve: Any
    reject: Any


class AutomaticCompactionState(BaseModel):
    consecutive_failures: int = 0


class SessionEntry(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    abort: asyncio.Event = Field(default_factory=asyncio.Event)
    callbacks: List[SessionCallback] = Field(default_factory=list)


class SessionState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessions: Dict[str, SessionEntry] = Field(default_factory=dict)
    tool_activation: ToolActivationManager = Field(default_factory=ToolActivationManager)
    automatic_compaction: Dict[str, AutomaticCompactionState] = Field(default_factory=dict)


class ToolSelectionAnalyzer(Protocol):
    async def analyze_tools(
            self,
            user_text: str,
            available_tools: List[SelectionCandidate],
    ) -> Optional[List[str]]:
        ...


class TurnToolSelectionResult(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    resolved: Any
    selected_tools: Optional[List[str]]


class TurnToolSelector:
    @staticmethod
    def apply_selected_tools(
            *,
            session_id: str,
            resolved: Any,
            selected_tools: Optional[List[str]],
    ) -> Any:
        if selected_tools is None:
            return resolved

        selected_set = {
            name.strip()
            for name in selected_tools
            if isinstance(name, str) and name.strip()
        }
        if not selected_set:
            return resolved.model_copy(update={"litellm_tools": None})

        current_tool_names = {
            tool["function"]["name"]
            for tool in (resolved.litellm_tools or [])
            if isinstance(tool, dict) and tool.get("function", {}).get("name")
        }
        filtered_tools = [
            tool for tool in (resolved.litellm_tools or [])
            if tool.get("function", {}).get("name") in selected_set
        ]
        if filtered_tools:
            return resolved.model_copy(update={"litellm_tools": filtered_tools})

        logger.warning(
            "[ToolAnalysis] selected tools unavailable in resolved tool set session={} selected={} resolved={}",
            session_id,
            sorted(selected_set),
            sorted(current_tool_names),
        )
        return resolved

    @staticmethod
    async def resolve_for_turn(
            *,
            session_id: str,
            ctx_builder: ToolSelectionAnalyzer,
            resolved: Any,
            user_text: str,
            mode: AgentMode,
            source: ChannelSource | None,
            selected_skills: Optional[List[str]] = None,
    ) -> TurnToolSelectionResult:
        if mode.is_im and selected_skills:
            normalized_skills = [
                name.strip()
                for name in selected_skills
                if isinstance(name, str) and name.strip()
            ]
            if normalized_skills:
                logger.info(
                    "[ToolAnalysis] selected skills present in IM session={} skills={} -> keeping all built-in tools active (Alma-style)",
                    session_id,
                    normalized_skills,
                )
            return TurnToolSelectionResult(
                resolved=resolved,
                selected_tools=None,
            )

        available_tools = await ToolResolver.list_available_tools(
            session_id=session_id,
            mode=mode,
            source=source,
        )
        candidates = [
            SelectionCandidate(
                name=str(getattr(tool, "name", "") or "").strip(),
                description=ToolResolver.selection_description(tool),
            )
            for tool in available_tools
            if str(getattr(tool, "name", "") or "").strip()
        ]
        if not candidates:
            return TurnToolSelectionResult(
                resolved=resolved,
                selected_tools=None,
            )

        selected_tools = await ctx_builder.analyze_tools(user_text, candidates)
        filtered = TurnToolSelector.apply_selected_tools(
            session_id=session_id,
            resolved=resolved,
            selected_tools=selected_tools,
        )
        return TurnToolSelectionResult(
            resolved=filtered,
            selected_tools=selected_tools,
        )


class ReactiveCompactionRecovery:
    class State(BaseModel):
        attempted_chain_keys: set[str] = Field(default_factory=set)

    @staticmethod
    async def maybe_schedule(
            *,
            session_id: str,
            last_user: UserMessage,
            chain_key: str,
            state: "ReactiveCompactionRecovery.State",
            processor: SessionProcessor,
    ) -> bool:
        if not isinstance(processor.message.error, ContextOverflowError):
            return False
        if chain_key in state.attempted_chain_keys:
            logger.info(
                "[compaction] skip repeated reactive recovery session={} chain={}",
                session_id,
                chain_key,
            )
            return False

        decision = await RuntimeGate.main_agent_only_decision(
            session_id,
            action="Reactive compaction",
        )
        if decision is not None:
            logger.info(
                "[compaction] skip reactive recovery session={} reason={}",
                session_id,
                decision.code,
            )
            return False

        state.attempted_chain_keys.add(chain_key)
        await Session.remove_message(session_id, processor.message.id)
        await SessionCompaction.create(
            session_id=session_id,
            agent=last_user.agent,
            model=last_user.model,
            auto=True,
        )
        logger.info(
            "[compaction] scheduled reactive recovery session={} failed_message={}",
            session_id,
            processor.message.id,
        )
        return True

    @staticmethod
    def chain_key(
            *,
            session_messages: List[MessageWithParts],
            last_user: UserMessage,
    ) -> str:
        seen_last_user = False
        for candidate in reversed(session_messages):
            if candidate.info.id == last_user.id:
                seen_last_user = True
            if not seen_last_user:
                continue
            if not isinstance(candidate.info, UserMessage):
                continue
            if has_real_user_payload(candidate):
                return candidate.info.id
        return last_user.id


class AutomaticCompactionScheduler:
    MAX_CONSECUTIVE_FAILURES = 3

    @staticmethod
    async def maybe_schedule(
            *,
            session_id: str,
            last_user: UserMessage,
            reason: str,
    ) -> bool:
        failures = AutomaticCompactionScheduler.consecutive_failures(session_id)
        if failures >= AutomaticCompactionScheduler.MAX_CONSECUTIVE_FAILURES:
            logger.info(
                "[compaction] skip auto schedule session={} reason={} gate=circuit_breaker failures={}",
                session_id,
                reason,
                failures,
            )
            return False

        decision = await RuntimeGate.main_agent_only_decision(
            session_id,
            action="Automatic compaction",
        )
        if decision is not None:
            logger.info(
                "[compaction] skip auto schedule session={} reason={} gate={}",
                session_id,
                reason,
                decision.code,
            )
            return False

        await SessionCompaction.create(
            session_id=session_id,
            agent=last_user.agent,
            model=last_user.model,
            auto=True,
        )
        logger.info(
            "[compaction] scheduled auto compaction session={} reason={}",
            session_id,
            reason,
        )
        return True

    @staticmethod
    def consecutive_failures(session_id: str) -> int:
        state = _state().automatic_compaction.get(session_id)
        if state is None:
            return 0
        return state.consecutive_failures

    @staticmethod
    def record_auto_failure(session_id: str) -> int:
        runtime = _state()
        state = runtime.automatic_compaction.setdefault(
            session_id,
            AutomaticCompactionState(),
        )
        state.consecutive_failures += 1
        failures = state.consecutive_failures
        if failures >= AutomaticCompactionScheduler.MAX_CONSECUTIVE_FAILURES:
            logger.warning(
                "[compaction] auto circuit breaker tripped session={} failures={}",
                session_id,
                failures,
            )
        else:
            logger.info(
                "[compaction] auto compaction failed session={} failures={}",
                session_id,
                failures,
            )
        return failures

    @staticmethod
    def reset_failures(session_id: str) -> None:
        runtime = _state()
        state = runtime.automatic_compaction.get(session_id)
        if state is None:
            return
        failures = state.consecutive_failures
        if failures <= 0:
            return
        runtime.automatic_compaction.pop(session_id, None)
        logger.info(
            "[compaction] reset auto failure streak session={} previous_failures={}",
            session_id,
            failures,
        )


class AutomaticCompactionChainGuard:
    class State(BaseModel):
        attempted_chain_keys: set[str] = Field(default_factory=set)

    @staticmethod
    async def maybe_schedule(
            *,
            session_id: str,
            last_user: UserMessage,
            chain_key: str,
            state: "AutomaticCompactionChainGuard.State",
            reason: str,
    ) -> bool:
        if chain_key in state.attempted_chain_keys:
            logger.info(
                "[compaction] skip repeated auto schedule session={} chain={} reason={}",
                session_id,
                chain_key,
                reason,
            )
            return False

        scheduled = await AutomaticCompactionScheduler.maybe_schedule(
            session_id=session_id,
            last_user=last_user,
            reason=reason,
        )
        if scheduled:
            state.attempted_chain_keys.add(chain_key)
        return scheduled


async def _dispose(current: SessionState) -> None:
    for entry in current.sessions.values():
        entry.abort.set()


_state = Instance.state(
    init=SessionState,
    dispose=_dispose,
)


def _build_memory_extraction_messages(
        msgs: List[MessageWithParts],
        *,
        is_group: bool,
) -> List[Dict[str, str]]:
    """Serialize recent conversation messages for memory extraction.

    Keep real user/assistant text, drop persisted synthetic reminders, and
    preserve group-speaker attribution in the We0-style ``[From: name]`` form.
    """
    extracted: List[Dict[str, str]] = []
    sender_name_re = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
    sender_username_re = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)

    for mwp in msgs:
        if isinstance(mwp.info, UserMessage):
            sender_name: Optional[str] = None
            texts: List[str] = []
            for part in mwp.parts:
                if not isinstance(part, TextPart):
                    continue
                text = part.text.strip()
                if not text:
                    continue
                if part.synthetic:
                    if text.startswith("[IM Context]"):
                        match = sender_name_re.search(text)
                        if match:
                            sender_name = match.group(1).strip()
                        elif username_match := sender_username_re.search(text):
                            sender_name = username_match.group(1).strip()
                    continue
                if part.display_only:
                    continue
                texts.append(text)
            if not texts:
                continue
            content = "\n".join(texts)
            if is_group and sender_name and not content.lstrip().startswith("[From:"):
                content = f"[From: {sender_name}] {content}"
            extracted.append({"role": "user", "content": content})
            continue

        if isinstance(mwp.info, AssistantMessage):
            texts = [
                part.text.strip()
                for part in mwp.parts
                if isinstance(part, TextPart) and part.text.strip()
            ]
            if texts:
                extracted.append({"role": "assistant", "content": "\n\n".join(texts)})

    return extracted


class _MemoryMetadataRecord(Protocol):
    id: str
    content: str


def _memory_metadata_entries(
        records: Sequence[_MemoryMetadataRecord],
        *,
        entry_type: str,
) -> List[Dict[str, str]]:
    return [
        {"id": record.id, "content": record.content, "type": entry_type}
        for record in records
    ]


def _merge_memory_metadata_entries(
        existing: Any,
        additions: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    merged: List[Dict[str, str]] = []
    seen_ids: set[str] = set()

    for item in (existing if isinstance(existing, list) else []) + additions:
        if not isinstance(item, dict):
            continue
        memory_id = str(item.get("id") or "").strip()
        content = str(item.get("content") or "").strip()
        entry_type = str(item.get("type") or "").strip()
        if not memory_id or not content or memory_id in seen_ids:
            continue
        payload = {"id": memory_id, "content": content}
        if entry_type:
            payload["type"] = entry_type
        merged.append(payload)
        seen_ids.add(memory_id)

    return merged


def _build_memory_cleanup_context(messages: List[Dict[str, str]]) -> str:
    return "\n\n".join(
        f"{message.get('role', 'unknown')}: {str(message.get('content', '')).strip()}"
        for message in messages
        if str(message.get("content", "")).strip()
    )


def _assistant_turn_updated_owner_profile(
        messages: List[MessageWithParts],
        *,
        session_id: str | None = None,
) -> bool:
    if session_id and OwnerProfileUpdateRegistry.consume_updated(session_id):
        return True
    last_assistant: MessageWithParts | None = None
    for mwp in reversed(messages):
        if isinstance(mwp.info, AssistantMessage):
            last_assistant = mwp
            break
    if last_assistant is None:
        return False

    for part in last_assistant.parts:
        if not isinstance(part, ToolPart) or not ToolStateReader.is_completed(part.state):
            continue
        tool_name = str(part.tool or "").strip().lower()
        tool_input = ToolStateReader.input_dict(part.state)
        if tool_name == Constants.ToolNames.BASH.lower():
            command = str(tool_input.get("command") or tool_input.get("cmd") or "").strip()
            normalized = command.lower()
            if "we0 user set" in normalized or "user.md" in normalized:
                return True
            continue
        if tool_name in {Constants.ToolNames.WRITE.lower(), Constants.ToolNames.EDIT.lower()}:
            path = str(
                tool_input.get("file_path")
                or tool_input.get("path")
                or tool_input.get("target_file")
                or ""
            ).strip()
            normalized_path = path.replace("\\", "/").lower()
            if normalized_path.endswith("/user.md") or normalized_path == "user.md":
                return True
    return False


def _collect_used_memories(parts: List[Any]) -> List[Dict[str, str]]:
    used: List[Dict[str, str]] = []
    seen_ids: set[str] = set()

    for part in parts:
        metadata: Dict[str, Any] | None = None
        if isinstance(part, TextPart) and (part.metadata or {}).get("source") == "semantic_memory":
            metadata = part.metadata or {}
        elif isinstance(part, ToolPart) and part.tool == Constants.ToolNames.RECALL:
            if not ToolStateReader.is_completed(part.state):
                continue
            metadata = ToolStateReader.metadata_dict(part.state)
        else:
            continue

        memories = metadata.get("memories")
        if not isinstance(memories, list):
            continue
        for memory in memories:
            if not isinstance(memory, dict):
                continue
            memory_id = str(memory.get("id") or "").strip()
            content = str(memory.get("content") or "").strip()
            if not memory_id or not content or memory_id in seen_ids:
                continue
            used.append({"id": memory_id, "content": content, "type": "used"})
            seen_ids.add(memory_id)

    return used


def _collect_message_used_memories(
        messages: List[MessageWithParts],
        assistant_message: MessageWithParts,
) -> List[Dict[str, str]]:
    parts: List[Any] = []

    if isinstance(assistant_message.info, AssistantMessage):
        parent_id = assistant_message.info.parent_id
        for message in messages:
            if (
                    isinstance(message.info, UserMessage)
                    and message.info.id == parent_id
            ):
                parts.extend(message.parts)
                break

    parts.extend(assistant_message.parts)
    return _collect_used_memories(parts)


async def _extract_memories_safe(session_id: str, *, is_group: bool = False, user_id: str | None = None) -> None:
    """Fire-and-forget memory extraction + cleanup after conversation ends.

    Checks memoryExtracted flag on the last assistant message to avoid
    duplicate extraction (1:1 with We0's dedup logic).
    """
    try:
        # Incognito check (We0 L32018/L32145)
        row = await Session.get(session_id)
        if row and row.is_incognito:
            logger.debug("[Memory] skipping — session {} is incognito", session_id)
            return

        msgs = await Session.stream_messages(session_id)

        # Dedup: check if last assistant message already extracted
        for mwp in reversed(msgs):
            if isinstance(mwp.info, AssistantMessage):
                metadata = mwp.info.metadata or {}
                if isinstance(metadata, dict) and metadata.get("memoryExtracted"):
                    logger.debug("[Memory] already extracted for session={}", session_id)
                    return
                break

        extraction_messages = _build_memory_extraction_messages(msgs, is_group=is_group)
        extraction_result = await MemoryExtraction.extract_detailed(
            extraction_messages,
            session_id=session_id,
            user_id=user_id,
            is_group=is_group,
            skip_owner_profile_facts=_assistant_turn_updated_owner_profile(
                msgs,
                session_id=session_id,
            ),
        )
        cleanup_context = _build_memory_cleanup_context(extraction_messages)
        cleanup_result = await MemoryCleanup.run_detailed(
            context=cleanup_context,
            session_id=session_id,
            user_id=user_id,
        )

        # Mark memoryExtracted=true on last assistant message (We0 L34448-34462)
        extracted_at = datetime.now(timezone.utc).isoformat()
        for mwp in reversed(msgs):
            if isinstance(mwp.info, AssistantMessage):
                metadata = dict(mwp.info.metadata or {})
                metadata["memoryExtracted"] = True
                metadata["memoryExtractedAt"] = extracted_at
                if extraction_result.created:
                    metadata["createdMemories"] = _merge_memory_metadata_entries(
                        metadata.get("createdMemories"),
                        _memory_metadata_entries(extraction_result.created, entry_type="created"),
                    )
                if extraction_result.deleted:
                    metadata["deletedMemories"] = _merge_memory_metadata_entries(
                        metadata.get("deletedMemories"),
                        _memory_metadata_entries(extraction_result.deleted, entry_type="deleted"),
                    )
                if cleanup_result.deleted:
                    metadata["deletedMemories"] = _merge_memory_metadata_entries(
                        metadata.get("deletedMemories"),
                        _memory_metadata_entries(cleanup_result.deleted, entry_type="deleted"),
                    )
                mwp.info.metadata = metadata
                await Session.update_message(mwp.info)
                break
    except Exception as e:
        logger.warning(f"[Memory] extraction/cleanup failed: {e}")


class _AutoMemoryScheduler:
    """Per-loop auto-memory scheduler holding stateful runners.

    Created once at loop start, called after each assistant turn.
    1:1 with CC's ``Zi1()`` (extract) and ``P19()`` (dream) — both are
    per-loop singletons so that ``_turn_count``, ``_last_scan_time``,
    and ``_last_uuid`` survive across turns.
    """

    def __init__(self, session_id: str, *, mode: AgentMode, enabled: bool = True) -> None:
        self._session_id = session_id
        self._extract_runner = ExtractMemoriesRunner()
        self._dream_runner = DreamRunner()

        cfg = SettingsStore.current().code.memory
        self._enabled = cfg.enabled and enabled and not mode.is_im
        self._extract_enabled = cfg.extract_mode
        self._auto_dream = cfg.auto_dream
        self._dream_min_hours = cfg.dream_min_hours
        self._dream_min_sessions = cfg.dream_min_sessions
        self._memory_dir = (
            Constants.PathConstants.project_namespace_dir("memory").as_posix()
            if self._enabled else ""
        )
        self._sessions_dir = (
            Constants.PathConstants.project_sessions_dir().as_posix()
            if self._enabled else ""
        )

    def schedule(self) -> None:
        """Fire-and-forget extract + dream for the current turn."""
        if not self._enabled:
            return

        session_id = self._session_id
        memory_dir = self._memory_dir
        extract_runner = self._extract_runner
        dream_runner = self._dream_runner

        async def _run_extract() -> None:
            try:
                msgs = filter_compacted(await Session.stream_messages(session_id))
                await extract_runner.execute(session_id, msgs, memory_dir)
            except Exception as exc:
                logger.warning("[AutoMemory] extract failed: {}", exc)

        async def _run_dream() -> None:
            try:
                await dream_runner.check_and_run(
                    session_id,
                    memory_dir,
                    self._sessions_dir,
                    auto_dream_enabled=self._auto_dream,
                    min_hours=self._dream_min_hours,
                    min_sessions=self._dream_min_sessions,
                )
            except Exception as exc:
                logger.warning("[AutoMemory] dream failed: {}", exc)

        if self._extract_enabled:
            asyncio.ensure_future(_run_extract())
        if self._auto_dream:
            asyncio.ensure_future(_run_dream())

    def maybe_schedule(self, message: AssistantMessage | None) -> None:
        if _is_completed_assistant_reply(message):
            self.schedule()


async def _select_tools_for_turn(
        *,
        session_id: str,
        ctx_builder: ToolSelectionAnalyzer,
        resolved: Any,
        user_text: str,
        mode: AgentMode,
        source: ChannelSource | None,
) -> Any:
    """Filter the currently resolved tool payload using IM tool analysis.

    Candidate tools come from the mode/source-filtered tool definitions.
    The final payload is still limited to the tools resolved for this turn.
    """
    result = await TurnToolSelector.resolve_for_turn(
        session_id=session_id,
        ctx_builder=ctx_builder,
        resolved=resolved,
        user_text=user_text,
        mode=mode,
        source=source,
    )
    return result.resolved


def _is_completed_assistant_reply(message: AssistantMessage | None) -> bool:
    return bool(
        message
        and message.finish
        and message.finish not in ("tool-calls", "unknown")
    )


def _has_completed_reply_for_last_user(
        msgs: list[MessageWithParts],
        *,
        last_user: UserMessage | None,
        last_user_idx: int,
) -> bool:
    if last_user is None:
        return False
    return any(
        isinstance(mwp.info, AssistantMessage)
        and mwp.info.parent_id == last_user.id
        and _is_completed_assistant_reply(mwp.info)
        for mwp in msgs[last_user_idx + 1:]
    )


def _queue_prompt_suggestion_if_enabled(
        session_id: str,
        *,
        last_user_id: str,
        last_user_variant: str | None = None,
        mode: AgentMode,
        source: ChannelSource | None,
        msgs: list[MessageWithParts],
) -> None:
    if not RuntimeLaneRegistry.is_main():
        return
    if mode != AgentMode.TUI:
        return
    if source == ChannelSource.ACP:
        return
    if not init_prompt_suggestion_enabled():
        return
    if last_user_variant == "team_message":
        return
    suggestion_abort = begin_prompt_suggestion_request(
        session_id,
        prompt_id=last_user_id,
    )
    if suggestion_abort is None:
        return
    asyncio.create_task(
        trigger_prompt_suggestion(
            session_id,
            msgs,
            abort=suggestion_abort,
            prompt_id=last_user_id,
        )
    )


class SessionPrompt:
    @staticmethod
    def _wait_for_active_session(session_id: str) -> asyncio.Future[Any] | None:
        entry = _state().sessions.get(session_id)
        if entry is None:
            return None
        future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        entry.callbacks.append(
            SessionCallback(resolve=future.set_result, reject=future.set_exception)
        )
        return future

    @staticmethod
    def is_active(session_id: str) -> bool:
        return session_id in _state().sessions

    @staticmethod
    def _close(session_id: str, *, cancel_suggestion: bool) -> None:
        s = _state()
        entry = s.sessions.pop(session_id, None)
        if entry is None:
            return
        if cancel_suggestion:
            cancel_prompt_suggestion_request(session_id, clear_state=True)
        entry.abort.set()
        s.tool_activation.clear(session_id)
        im_turn_state_registry.clear(session_id)
        user_context_cache.clear_session(session_id)
        im_stable_file_cache.clear_session(session_id)
        SessionStatus.set(session_id, StatusIdle())
        asyncio.ensure_future(TaskSession.cleanup_completed_list_for_idle_session(session_id))
        # session 变 idle 后，排干 pending 通知（处理 busy→idle 竞态）
        if notification_manager.has_pending(session_id):
            asyncio.ensure_future(
                notification_manager.drain_to_session(session_id)
            )
        if team_message_dispatcher.has_pending(session_id):
            asyncio.ensure_future(
                team_message_dispatcher.drain_to_session(session_id)
            )
        else:
            team_message_dispatcher.ensure_lead_idle_watch(session_id)
        # 排干 pending cron prompts
        if cron_dispatcher.has_pending(session_id):
            asyncio.ensure_future(
                cron_dispatcher.drain_to_session(session_id)
            )

    @staticmethod
    def start(session_id: str) -> Optional[asyncio.Event]:
        s = _state()
        if session_id in s.sessions:
            return None
        entry = SessionEntry()
        s.sessions[session_id] = entry
        return entry.abort

    @staticmethod
    def resume(session_id: str) -> Optional[asyncio.Event]:
        s = _state()
        entry = s.sessions.get(session_id)
        if entry is None:
            return None
        return entry.abort

    @staticmethod
    def cancel(session_id: str) -> None:
        cancel_prompt_suggestion_request(session_id, clear_state=True)
        entry = _state().sessions.get(session_id)
        if entry is None:
            return
        # Keep the session entry alive until the running loop finishes cleanup.
        # This prevents a second loop from starting against half-written history.
        entry.abort.set()

    @staticmethod
    def finish(session_id: str) -> None:
        SessionPrompt._close(session_id, cancel_suggestion=False)

    @staticmethod
    def _normalize_runtime_context(
            runtime_context: RuntimeExecutionContext | None,
    ) -> RuntimeExecutionContext:
        return RuntimeLaneRegistry.resolve(runtime_context)

    @staticmethod
    def _normalize_prompt_input(prompt_input: PromptInput) -> PromptInput:
        runtime_context = SessionPrompt._normalize_runtime_context(prompt_input.runtime_context)
        if runtime_context == prompt_input.runtime_context:
            return prompt_input
        return prompt_input.model_copy(update={"runtime_context": runtime_context})

    @staticmethod
    async def prompt(
            prompt_input: PromptInput,
    ) -> Optional[MessageWithParts]:
        """Entry point — create UserMessage, then call loop()."""
        prompt_input = SessionPrompt._normalize_prompt_input(prompt_input)
        with RuntimeLaneRegistry.enter(prompt_input.runtime_context):
            with bind_log_session(prompt_input.session_id):
                cancel_prompt_suggestion_request(prompt_input.session_id)
                clear_prompt_suggestion(prompt_input.session_id)
                row = await Session.get(prompt_input.session_id)
                if row is not None:
                    session_info = Session.from_row(row)
                    if session_info.revert:
                        await SessionRevert.cleanup(session_info)

                await create_user_message(prompt_input)
                await Session.touch(prompt_input.session_id)

                # Convert tools dict -> runtime permission rules for this session
                if prompt_input.tools:
                    permissions = []
                    for tool, enabled in prompt_input.tools.items():
                        permission_name = Constants.ToolPermissionMap.canonical_permission_name(tool)
                        if permission_name not in Constants.ToolPermissionMap.PERMISSION_VALUES:
                            continue
                        permissions.append(PermissionRule(
                            permission=cast(PermissionName, permission_name),
                            action="allow" if enabled else "deny",
                            pattern="*",
                        ))
                    if permissions:
                        await Session.set_runtime_permission(prompt_input.session_id, permissions)

                if prompt_input.no_reply:
                    return None

                return await SessionPrompt.loop(
                    LoopInput(
                        session_id=prompt_input.session_id,
                        mode=prompt_input.mode,
                        source=prompt_input.source,
                        user_id=prompt_input.user_id,
                        runtime_context=prompt_input.runtime_context,
                    ),
                )

    @staticmethod
    async def _normalize_loop_input(loop_input: LoopInput) -> LoopInput:
        updates: dict[str, Any] = {}
        if loop_input.runtime_context is None:
            updates["runtime_context"] = RuntimeLaneRegistry.current()
        if loop_input.mode is None:
            updates["mode"] = await Session.get_last_user_mode(loop_input.session_id)
        effective_mode = cast(AgentMode, updates.get("mode", loop_input.mode) or AgentMode.TUI)
        if loop_input.source is None:
            source = await Session.get_last_user_source(loop_input.session_id)
            if source is None and effective_mode == AgentMode.TUI:
                source = ChannelSource.TUI
            updates["source"] = source
        if loop_input.user_id is None:
            updates["user_id"] = await Session.get_last_user_user_id(loop_input.session_id)
        if not updates:
            return loop_input
        return loop_input.model_copy(update=updates)

    @staticmethod
    async def _prepare_retry_target(
            *,
            session_id: str,
            retry_of_message_id: str | None,
    ) -> bool:
        target_id = str(retry_of_message_id or "").strip()
        if not target_id:
            return False
        try:
            messages = await Session.stream_messages(session_id)
        except Exception:
            logger.opt(exception=True).warning(
                "[retry] failed to inspect session history before retry session={}",
                session_id,
            )
            return False

        latest_assistant_id: str | None = None
        target_found = False
        for message in reversed(messages):
            if not isinstance(message.info, AssistantMessage):
                continue
            message_id = str(message.info.id or "").strip()
            if latest_assistant_id is None and message_id:
                latest_assistant_id = message_id
            if message_id == target_id:
                target_found = True
                break

        if not target_found:
            logger.info(
                "[retry] target assistant already absent session={} message={}",
                session_id,
                target_id,
            )
            return False
        if latest_assistant_id != target_id:
            logger.warning(
                "[retry] skip non-latest retry target session={} target={} latest={}",
                session_id,
                target_id,
                latest_assistant_id or "<none>",
            )
            return False

        try:
            await Session.remove_message(session_id, target_id)
        except Exception:
            logger.opt(exception=True).warning(
                "[retry] failed to remove retry target session={} message={}",
                session_id,
                target_id,
            )
            return False

        logger.info(
            "[retry] removed failed assistant turn before retry session={} message={}",
            session_id,
            target_id,
        )
        return True

    @staticmethod
    async def loop(
            loop_input: LoopInput,
    ) -> Optional[MessageWithParts]:
        loop_input = await SessionPrompt._normalize_loop_input(loop_input)
        session_id = loop_input.session_id
        with RuntimeLaneRegistry.enter(loop_input.runtime_context):
            with bind_log_session(session_id):
                resume_existing = bool(loop_input.resume_existing)
                started_new_entry = False

                if resume_existing:
                    wait_future = SessionPrompt._wait_for_active_session(session_id)
                    if wait_future is not None:
                        return await wait_future
                    abort = SessionPrompt.start(session_id)
                    started_new_entry = abort is not None
                else:
                    abort = SessionPrompt.start(session_id)
                    started_new_entry = abort is not None

                if abort is None:
                    wait_future = SessionPrompt._wait_for_active_session(session_id)
                    if wait_future is not None:
                        return await wait_future
                    raise RuntimeError(f"Failed to attach to active session loop: {session_id}")

                _entry = _state().sessions.get(session_id)
                _callbacks = _entry.callbacks if _entry else []

                async with defer(lambda: SessionPrompt.finish(session_id)):
                    # Fresh in-memory loop entry: restore persisted cron tasks.
                    if started_new_entry:
                        persisted_tasks = await CronStorageState.get_all_tasks(session_id)
                        if persisted_tasks:
                            CronSchedulerManager.get_or_create(session_id).start()

                    step = 0
                    session = await Session.get(session_id)
                    activation_restore_pending = started_new_entry
                    auto_memory = _AutoMemoryScheduler(
                        session_id,
                        mode=loop_input.mode or AgentMode.TUI,
                        enabled=AutoMemorySessionGate.is_enabled(session_id, session),
                    )
                    reactive_compaction_state = ReactiveCompactionRecovery.State()
                    automatic_compaction_chain_state = AutomaticCompactionChainGuard.State()
                    retry_cleanup_pending = bool(loop_input.retry_of_message_id)

                    while True:
                        SessionStatus.set(session_id, StatusBusy())
                        if abort.is_set():
                            break

                        if retry_cleanup_pending:
                            await SessionPrompt._prepare_retry_target(
                                session_id=session_id,
                                retry_of_message_id=loop_input.retry_of_message_id,
                            )
                            retry_cleanup_pending = False

                        # --- 1. Query message history ---
                        session_messages = await Session.stream_messages(session_id)
                        msgs = filter_compacted(session_messages)

                        # --- 2. Extract markers ---
                        last_user, last_user_idx, last_assistant, last_assistant_idx, last_finished, tasks = extract_markers(
                            msgs)
    
                        if last_user is None:
                            raise RuntimeError("No user message found in stream. This should never happen.")
    
                        # --- 3. Check if should exit ---
                        should_exit = _has_completed_reply_for_last_user(
                            msgs,
                            last_user=last_user,
                            last_user_idx=last_user_idx,
                        )
                        if should_exit:
                            _queue_prompt_suggestion_if_enabled(
                                session_id,
                                last_user_id=last_user.id,
                                last_user_variant=last_user.variant,
                                mode=last_user.mode,
                                source=last_user.source,
                                msgs=msgs,
                            )
                            logger.info(f"exiting loop session_id={session_id}")
                            break
    
                        # Step tracks assistant request count for the current last_user turn.
                        # Recompute from persisted history on every outer-loop restart so
                        # mode switches and pre-request restarts do not consume a step.
                        step = infer_next_step(msgs, last_user.id)
                        logger.info(f"loop step={step} session_id={session_id}")
    
                        # --- 3b. ensureTitle (triggered on the first assistant request
                        #         for the first real user turn) ---
                        if infer_step_seed(msgs, last_user.id) == 0 and is_first_real_user_turn(msgs, last_user.id):
                            asyncio.ensure_future(
                                ensure_title(
                                    session=session,
                                    history=msgs,
                                    provider_id=last_user.model.provider_id,
                                    model_id=last_user.model.model_id)
                            )
    
                        # --- 5. Handle compaction task ---
                        task = tasks[-1] if tasks else None
                        if isinstance(task, CompactionPart):
                            try:
                                result = await SessionCompaction.process(
                                    messages=CompactionModelHistoryBuilder.build(
                                        current_messages=msgs,
                                        session_messages=session_messages,
                                    ),
                                    parent_id=last_user.id,
                                    session_id=session_id,
                                    abort=abort,
                                    auto=task.auto,
                                    prompt=task.prompt,
                                )
                            except Exception:
                                if task.auto:
                                    AutomaticCompactionScheduler.record_auto_failure(session_id)
                                raise
                            if result == "stop":
                                if task.auto:
                                    AutomaticCompactionScheduler.record_auto_failure(session_id)
                                break
                            AutomaticCompactionScheduler.reset_failures(session_id)
                            continue
    
                        # --- 6. Auto compaction check ---
                        if (
                                last_finished
                                and not last_finished.summary
                                and await SessionCompaction.is_overflow(
                            last_finished.tokens,
                            last_finished.provider_id,
                            last_finished.model_id,
                        )
                        ):
                            post_turn_chain_key = ReactiveCompactionRecovery.chain_key(
                                session_messages=session_messages,
                                last_user=last_user,
                            )
                            if await AutomaticCompactionChainGuard.maybe_schedule(
                                    session_id=session_id,
                                    last_user=last_user,
                                    chain_key=post_turn_chain_key,
                                    state=automatic_compaction_chain_state,
                                    reason="post_turn_overflow",
                            ):
                                continue
    
                        # --- 7. Normal AI processing ---
                        provider_id = last_user.model.provider_id
                        model_id = last_user.model.model_id
                        agent_name = last_user.agent
    
                        # Agent settings
                        agent = await Agent.get(agent_name)

                        # Insert reminders if agent exists
                        if agent:
                            msgs = await insert_reminders(msgs, agent.name, session_id, session)
    
                        # Inject system reminders (notifications + skills + step>1 wrapping + Ye context)
                        msgs, selected_skills = await inject_system_reminders(
                            msgs, session_id, step, last_finished, provider_id, model_id,
                            mode=loop_input.mode or AgentMode.TUI,
                            source=loop_input.source,
                            user_id=loop_input.user_id,
                        )
                        tool_history = CompactionModelHistoryBuilder.build(
                            current_messages=msgs,
                            session_messages=session_messages,
                        )
    
                        # TODO: Add model fetch error → Bus.publish logic when Provider.getModel() is fully implemented
    
                        # Create AssistantMessage
                        assistant_msg = AssistantMessage(
                            id=ascending_id("message"),
                            session_id=session_id,
                            parent_id=last_user.id,
                            model_id=model_id,
                            provider_id=provider_id,
                            agent=last_user.agent,
                            path=MessagePath(
                                cwd=Instance.directory(),
                                root=Instance.worktree(),
                            ),
                            time=TimeCreatedCompleted(created=_now()),
                            variant=last_user.variant,
                            metadata=(
                                {"retry_of_message_id": loop_input.retry_of_message_id}
                                if loop_input.retry_of_message_id
                                else None
                            ),
                        )
                        await Session.update_message(assistant_msg)
    
                        processor = SessionProcessor(
                            assistant_message=assistant_msg,
                            session_id=session_id,
                            abort=abort,
                        )
    
                        async def _resolve_tools(
                                current_processor: SessionProcessor,
                                *,
                                current_tool_history: list[MessageWithParts],
                                current_is_first_step: bool,
                        ):
                            return await ToolResolver.resolve(
                                session_id=session_id,
                                message_id=assistant_msg.id,
                                abort=abort,
                                agent_name=agent_name,
                                messages=current_tool_history,
                                parent_session_id=session.parent_id if session else None,
                                processor=current_processor,
                                provider_id=provider_id,
                                model_id=model_id,
                                mode=loop_input.mode or AgentMode.TUI,
                                activation=_state().tool_activation,
                                source=loop_input.source,
                                user_id=loop_input.user_id,
                                is_first_step=current_is_first_step,
                            )
    
                        # Build tool list
                        resolved = await _resolve_tools(
                            processor,
                            current_tool_history=tool_history,
                            current_is_first_step=activation_restore_pending,
                        )
                        activation_restore_pending = False
    
                        user_text = ""
                        last_user_mwp = msgs[last_user_idx]
                        for part in last_user_mwp.parts:
                            if isinstance(part, TextPart) and not part.synthetic and not part.display_only and part.text.strip():
                                user_text = part.text.strip()
                                break
    
                        ctx_builder = ContextBuilder(
                            session_id=session_id,
                            provider_id=provider_id,
                            model_id=model_id,
                            mode=loop_input.mode or AgentMode.TUI,
                            source=loop_input.source,
                            user_id=loop_input.user_id,
                            parent_session_id=session.parent_id if session else None,
                        )
                        turn_state = (
                            im_turn_state_registry.begin_turn(
                                session_id=session_id,
                                user_message_id=last_user.id,
                                user_text=user_text,
                            )
                            if (loop_input.mode or AgentMode.TUI).is_im
                            else None
                        )
    
                        if (
                                resolved.litellm_tools
                                and (loop_input.mode or AgentMode.TUI).is_im
                                and turn_state is not None
                        ):
                            if turn_state.tools_computed:
                                resolved = TurnToolSelector.apply_selected_tools(
                                    session_id=session_id,
                                    resolved=resolved,
                                    selected_tools=turn_state.selected_tools,
                                )
                            else:
                                tool_selection = await TurnToolSelector.resolve_for_turn(
                                    session_id=session_id,
                                    ctx_builder=ctx_builder,
                                    resolved=resolved,
                                    user_text=user_text,
                                    mode=loop_input.mode or AgentMode.TUI,
                                    source=loop_input.source,
                                    selected_skills=selected_skills,
                                )
                                resolved = tool_selection.resolved
                                turn_state.selected_tools = tool_selection.selected_tools
                                turn_state.tools_computed = True

                        if await SessionCompaction.prune(session_id):
                            session_messages = await Session.stream_messages(session_id)
                            msgs = filter_compacted(session_messages)

                        reactive_chain_key = ReactiveCompactionRecovery.chain_key(
                            session_messages=session_messages,
                            last_user=last_user,
                        )

                        # Build message history
                        transformed_history = await PluginManager.trigger(
                            "experimental.chat.messages.transform",
                            ExperimentalChatMessagesTransformHookInput(),
                            ExperimentalChatMessagesTransformHookOutput(
                                messages=copy.deepcopy(msgs),
                            ),
                        )
                        model_history = CompactionModelHistoryBuilder.build(
                            current_messages=transformed_history.messages,
                            session_messages=session_messages,
                        )
                        provider_family = ToolResolver.get_provider_family(provider_id)
                        deferred_tool_transport = ToolResolver.deferred_tool_transport(
                            provider_id,
                            model_id,
                        )
                        model_messages = messages_to_model(
                            model_history,
                            provider_family=provider_family,
                        )
    
                        # CC LG() forkContextMessages: prepend parent session history
                        # to give fork agents (extract/dream) visibility into the
                        # parent conversation without DB writes or system prompt changes.
                        if loop_input.fork_context_messages:
                            model_messages = [*loop_input.fork_context_messages, *model_messages]
    
                        seen_user_ids: set[str] = {
                            m.info.id for m in msgs if isinstance(m.info, UserMessage)
                        }
    
                        # Build system prompts via ContextBuilder (dual-track: TUI vs IM).
                        # IM skills are injected into ze, not persisted on the user message.
                        system_prompts = await ctx_builder.build_system(selected_skills=selected_skills)
                        # Project AGENTS.md reminders stay on the first user message; ze remains We0-centric here.

                        active_tools = resolved.litellm_tools
                        if await _should_compact_before_request(
                                session_messages=session_messages,
                                model_history=model_history,
                                model_messages=model_messages,
                                system_prompts=system_prompts,
                                tools=active_tools,
                                provider_id=provider_id,
                                model_id=model_id,
                        ):
                            if await AutomaticCompactionChainGuard.maybe_schedule(
                                    session_id=session_id,
                                    last_user=last_user,
                                    chain_key=reactive_chain_key,
                                    state=automatic_compaction_chain_state,
                                    reason="pre_request_overflow",
                            ):
                                await Session.remove_message(session_id, assistant_msg.id)
                                continue

                        stream_input = StreamInput(
                            provider_id=provider_id,
                            model_id=model_id,
                            system=system_prompts,
                            messages=model_messages,
                            session_id=session_id,
                            abort=abort,
                            agent=last_user.agent,
                            user_message=last_user,
                            tools=active_tools,
                            temperature=agent.temperature if agent else None,
                            top_p=agent.top_p if agent else None,
                            **(await resolve_stream_reasoning_options(
                                agent=agent,
                                provider_id=provider_id,
                                session_id=session_id,
                            )),
                        )
    
                        # --- 8. Execute processor + tool loop ---
                        # Architecture difference: litellm doesn't execute tools, loop handles the rotation
                        result = await processor.process(stream_input)
                        if await ReactiveCompactionRecovery.maybe_schedule(
                                session_id=session_id,
                                last_user=last_user,
                                chain_key=reactive_chain_key,
                                state=reactive_compaction_state,
                                processor=processor,
                        ):
                            continue

                        async def _run_one(
                                call_id: str, name: str, tool_input: dict
                        ) -> Dict[str, Any]:
                            """Execute single tool, return tool_result message dict on success, raise exception on failure."""
                            exec_result = await resolved.execute(call_id, name, tool_input)
                            output_for_model = exec_result.output
                            feedbacks = [t.strip() for t in (exec_result.permission_feedbacks or []) if
                                         isinstance(t, str) and t.strip()]
                            if feedbacks:
                                notes = "\n".join(f"- {t}" for t in feedbacks)
                                output_for_model = (
                                    f"{output_for_model}\n\n"
                                    "<permission_feedback>\n"
                                    "User note from permission approval:\n"
                                    f"{notes}\n"
                                    "</permission_feedback>"
                                )
                            # Store tool_references in metadata for history reconstruction
                            result_metadata = exec_result.metadata or {}
                            if exec_result.tool_references:
                                result_metadata = {**result_metadata, "tool_references": exec_result.tool_references}
                            await processor.handle_tool_result(
                                call_id,
                                output=output_for_model,
                                title=exec_result.title,
                                metadata=result_metadata,
                                attachments=exec_result.attachments,
                            )
                            # ToolSearch: build provider-native deferred-tool payloads when available
                            if exec_result.tool_references and ToolResolver.supports_feature(
                                    provider_id, model_id, "defer_loading"
                            ):
                                content = DeferredToolSearchCodec.build_provider_tool_result_content(
                                    transport=deferred_tool_transport,
                                    references=exec_result.tool_references,
                                    output_text=output_for_model,
                                    loaded_tools=DeferredToolSearchCodec.loaded_tools_from_metadata(
                                        result_metadata,
                                    ),
                                )
                            else:
                                content = output_for_model
                            return {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": content,
                            }
    
                        # Tool execution loop: processor stops on tool-call,
                        # outer loop concurrently executes all tools, appends results, calls process again
                        scheduled_reactive_compaction = False
                        while processor.tool_calls and result == "continue":
                            pending_calls = [
                                (call_id, tool_part)
                                for call_id, tool_part in list(processor.tool_calls.items())
                                if isinstance(tool_part.state, ToolStateRunning)
                            ]
    
                            # Build assistant tool_calls (maintain original order)
                            assistant_tool_calls = []
                            for call_id, tool_part in pending_calls:
                                tool_call: Dict[str, Any] = {
                                    "id": call_id,
                                    "type": "function",
                                    "function": {
                                        "name": tool_part.tool,
                                        "arguments": json.dumps(tool_part.state.input or {}),
                                    },
                                }
                                if (
                                        deferred_tool_transport == "openai"
                                        and tool_part.tool == Constants.ToolNames.TOOL_SEARCH
                                ):
                                    tool_call = DeferredToolSearchCodec.mark_tool_call(tool_call)
                                assistant_tool_calls.append(tool_call)
    
                            tool_snapshot = await Snapshot.track()
                            tool_message_id = assistant_msg.id
    
                            # Concurrently execute all tools, return_exceptions=True ensures one failure doesn't affect others
                            raw_results = await asyncio.gather(
                                *[_run_one(cid, tp.tool or "", tp.state.input or {}) for cid, tp in pending_calls],
                                return_exceptions=True,
                            )
    
                            # Process results in order
                            # ToolAbortedError → [Request interrupted by user for tool use]
                            # Other exceptions → Error: <msg>
                            tool_results_msgs: List[Dict[str, Any]] = []
                            corrected_feedbacks: List[str] = []
                            stop_after_rejection = False
                            for (call_id, tool_part), outcome in zip(pending_calls, raw_results):
                                if isinstance(outcome, BaseException):
                                    if not isinstance(outcome, ToolAbortedError):
                                        logger.error(f"tool execution failed tool={tool_part.tool} error={outcome}")
                                    await processor.handle_tool_error(
                                        call_id,
                                        outcome if isinstance(outcome, Exception) else Exception(str(outcome)),
                                    )
                                    if isinstance(outcome, PermissionCorrectedError) and outcome.feedback:
                                        corrected_feedbacks.append(outcome.feedback)
                                    if isinstance(
                                            outcome,
                                            (PermissionRejectedError, QuestionRejectedError),
                                    ):
                                        stop_after_rejection = True
                                    tool_results_msgs.append({
                                        "role": "tool",
                                        "tool_call_id": call_id,
                                        "content": str(outcome),
                                    })
                                else:
                                    tool_results_msgs.append(outcome)
    
                            if stop_after_rejection:
                                logger.info("[tui] stop loop after permission/question rejection")
                                result = "stop"
                                break
    
                            await record_tool_batch_patch(
                                session_id=session_id,
                                message_id=tool_message_id,
                                snapshot=tool_snapshot,
                            )
    
                            if _should_restart_after_mode_switch(pending_calls, raw_results):
                                # Mode-switch tools create a new synthetic user message.
                                # Stop the current agent's continuation so the next outer-loop
                                # iteration re-reads history, picks up the new last_user, and
                                # injects the corresponding system reminders immediately.
                                logger.info("[mode-switch] restart loop after plan/build handoff")
                                break
    
                            if not tool_results_msgs or abort.is_set():
                                break

                            assistant_parts = await Session.parts(assistant_msg.id)
                            assistant_tool_call_message = AssistantContextSerializer.build_assistant_message(
                                parts=assistant_parts,
                                tool_calls=assistant_tool_calls,
                                provider_family=provider_family,
                            ) or {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": assistant_tool_calls,
                            }

                            # Append assistant tool_calls + tool results, continue process
                            # NOTE: Always use OpenAI-compatible message structure to avoid litellm validation failures
                            appended: list[dict] = [
                                assistant_tool_call_message,
                                *tool_results_msgs,
                            ]
                            for text in corrected_feedbacks:
                                appended.append({"role": "user", "content": text})
    
                            if await _should_compact_after_tool_results(
                                    session_messages=session_messages,
                                    model_history=model_history,
                                    model_messages=model_messages,
                                    appended=appended,
                                    assistant_message=assistant_msg,
                                    system_prompts=system_prompts,
                                    tools=active_tools,
                                    provider_id=provider_id,
                                    model_id=model_id,
                            ):
                                # Tool results can expand the next request before the previous
                                # assistant token usage reflects it. Compact before continuing.
                                if await AutomaticCompactionChainGuard.maybe_schedule(
                                        session_id=session_id,
                                        last_user=last_user,
                                        chain_key=reactive_chain_key,
                                        state=automatic_compaction_chain_state,
                                        reason="tool_result_overflow",
                                ):
                                    logger.info("[compaction] restart loop before oversized tool continuation")
                                break
    
                            # Busy-time notification injection: append to last tool result so LLM sees background task completion this turn
                            if pending := notification_manager.drain(session_id):
                                notif_blocks = [{"type": "text", "text": n.to_system_reminder()} for n in pending]
                                appended.append({"role": "user", "content": notif_blocks})
                                logger.info(f"[notify] injected {len(pending)} notifications as user content blocks")
    
                            # Persisted queued user turns are not the same as in-memory busy
                            # notifications. Keep them as fresh outer-loop turns so the next
                            # assistant reply is parented to the real last_user in DB.
                            # Appending them mid-turn would preserve the old assistant parent_id
                            # and can double-handle the same persisted follow-up once the outer
                            # loop re-reads history.
                            queued_msgs = await drain_new_user_messages_for_model(session_id, seen_user_ids)
                            if queued_msgs:
                                logger.info(
                                    "[queue] detected {} queued user message(s); restart outer loop on latest turn",
                                    len(queued_msgs),
                                )
                                break
    
                            model_messages = model_messages + appended

                            # Tool continuations are additional assistant requests under the
                            # same user turn, so they advance step in-memory immediately.
                            step += 1
                            logger.info(f"loop step={step} session_id={session_id} continuation=true")

                            # Next round: each process call uses new AssistantMessage (new processor)
                            assistant_msg = AssistantMessage(
                                id=ascending_id("message"),
                                session_id=session_id,
                                parent_id=last_user.id,
                                model_id=model_id,
                                provider_id=provider_id,
                                agent=last_user.agent,
                                path=MessagePath(
                                    cwd=Instance.directory(),
                                    root=Instance.worktree(),
                                ),
                                time=TimeCreatedCompleted(created=_now()),
                                variant=last_user.variant,
                                metadata=(
                                    {"retry_of_message_id": loop_input.retry_of_message_id}
                                    if loop_input.retry_of_message_id
                                    else None
                                ),
                            )
                            await Session.update_message(assistant_msg)
                            processor = SessionProcessor(
                                assistant_message=assistant_msg,
                                session_id=session_id,
                                abort=abort,
                            )
    
                            # Re-resolve on each continuation so newly activated deferred tools
                            # are included immediately and tool metadata updates target
                            # the current processor's ToolParts.
                            session_messages = await Session.stream_messages(session_id)
                            continuation_tool_history = CompactionModelHistoryBuilder.build(
                                current_messages=filter_compacted(session_messages),
                                session_messages=session_messages,
                            )
                            resolved = await _resolve_tools(
                                processor,
                                current_tool_history=continuation_tool_history,
                                current_is_first_step=False,
                            )
                            if (
                                    turn_state is not None
                                    and (loop_input.mode or AgentMode.TUI).is_im
                            ):
                                resolved = TurnToolSelector.apply_selected_tools(
                                    session_id=session_id,
                                    resolved=resolved,
                                    selected_tools=turn_state.selected_tools,
                                )
    
                            stream_input = StreamInput(
                                provider_id=provider_id,
                                model_id=model_id,
                                system=system_prompts,
                                messages=model_messages,
                                session_id=session_id,
                                abort=abort,
                                agent=last_user.agent,
                                user_message=last_user,
                                tools=resolved.litellm_tools,
                                **(await resolve_stream_reasoning_options(
                                    agent=agent,
                                    provider_id=provider_id,
                                    session_id=session_id,
                                )),
                            )
                            result = await processor.process(stream_input)
                            if await ReactiveCompactionRecovery.maybe_schedule(
                                    session_id=session_id,
                                    last_user=last_user,
                                    chain_key=reactive_chain_key,
                                    state=reactive_compaction_state,
                                    processor=processor,
                            ):
                                scheduled_reactive_compaction = True
                                break

                        if scheduled_reactive_compaction:
                            continue

                        auto_memory.maybe_schedule(processor.message)
    
                        # --- 9. Decide flow based on result ---
                        if result == "stop":
                            break
                        if result == "compact":
                            if not await AutomaticCompactionChainGuard.maybe_schedule(
                                    session_id=session_id,
                                    last_user=last_user,
                                    chain_key=reactive_chain_key,
                                    state=automatic_compaction_chain_state,
                                    reason="processor_finish_overflow",
                            ):
                                break

                        if (
                                result == "continue"
                                and not processor.tool_calls
                                and _is_completed_assistant_reply(processor.message)
                        ):
                            final_msgs = filter_compacted(await Session.stream_messages(session_id))
                            final_last_user, final_last_user_idx, _final_last_assistant, _final_last_assistant_idx, _final_last_finished, _final_tasks = extract_markers(
                                final_msgs
                            )
                            if _has_completed_reply_for_last_user(
                                    final_msgs,
                                    last_user=final_last_user,
                                    last_user_idx=final_last_user_idx,
                            ):
                                _queue_prompt_suggestion_if_enabled(
                                    session_id,
                                    last_user_id=final_last_user.id,
                                    last_user_variant=final_last_user.variant,
                                    mode=final_last_user.mode,
                                    source=final_last_user.source,
                                    msgs=final_msgs,
                                )
                                logger.info(f"exiting loop session_id={session_id}")
                                break
    
                        continue  # result == "continue" → next iteration

            # Memory extraction (IM only, fire-and-forget) — legacy We0 path
            mode = loop_input.mode or AgentMode.TUI
            if mode.is_im:
                asyncio.ensure_future(
                    _extract_memories_safe(
                        session_id,
                        is_group=(loop_input.source == ChannelSource.TELEGRAM_GROUP),
                        user_id=loop_input.user_id,
                    )
                )
    
            final_msgs = await Session.stream_messages(session_id)
            for mwp in reversed(final_msgs):
                if isinstance(mwp.info, UserMessage):
                    continue
                if isinstance(mwp.info, AssistantMessage):
                    used_memories = _collect_message_used_memories(final_msgs, mwp)
                    if used_memories:
                        metadata = dict(mwp.info.metadata or {})
                        merged = _merge_memory_metadata_entries(
                            metadata.get("usedMemories"),
                            used_memories,
                        )
                        if merged != metadata.get("usedMemories"):
                            metadata["usedMemories"] = merged
                            mwp.info.metadata = metadata
                            await Session.update_message(mwp.info)
                for cb in _callbacks:
                    try:
                        cb.resolve(mwp)
                    except Exception as e:
                        logger.error(f"{type(e).__name__}: {e}")
                return mwp
    
            return None
