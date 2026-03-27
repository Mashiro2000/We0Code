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
from we0_agent.common.exceptions.exceptions import PermissionCorrectedError, QuestionRejectedError
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.cron_dispatcher import cron_dispatcher
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.background.notification import notification_manager
from we0_agent.core.log import bind_log_session
from we0_agent.core.memory.cleanup import MemoryCleanup
from we0_agent.core.memory.extraction import (
    MemoryExtraction,
)
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ExperimentalChatMessagesTransformHookInput,
    ExperimentalChatMessagesTransformHookOutput,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.compaction import SessionCompaction
from we0_agent.core.session.context_builder import ContextBuilder
from we0_agent.core.session.context_builders.base import SelectionCandidate
from we0_agent.core.session.helper.loop_helper import (
    create_user_message,
    PromptInput,
    filter_compacted,
    infer_step_seed,
    ensure_title,
    insert_reminders,
    inject_system_reminders,
    messages_to_model,
    _MAX_STEPS,
    ToolAbortedError,
    drain_new_user_messages_for_model,
    extract_markers,
    record_tool_batch_patch,
    resolve_stream_reasoning_options,
    _should_compact_after_tool_results,
    _should_restart_after_mode_switch,
)
from we0_agent.core.session.llm import StreamInput
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    MessagePath,
    TextPart,
    TimeCreatedCompleted,
    ToolPart,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.message_access import ToolStateReader
from we0_agent.core.session.processor import PermissionRejectedError, SessionProcessor, ascending_id, _now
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
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.core.snapshot.snapshot import Snapshot
from we0_agent.core.storage.cron_storage import CronStorageState
from we0_agent.core.team.dispatcher import team_message_dispatcher
from we0_agent.core.utils.defer import defer


class SessionCallback(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    resolve: Any
    reject: Any


class SessionEntry(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    abort: asyncio.Event = Field(default_factory=asyncio.Event)
    callbacks: List[SessionCallback] = Field(default_factory=list)


class SessionState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessions: Dict[str, SessionEntry] = Field(default_factory=dict)
    tool_activation: ToolActivationManager = Field(default_factory=ToolActivationManager)


class ToolSelectionAnalyzer(Protocol):
    async def analyze_tools(
            self,
            user_text: str,
            available_tools: List[SelectionCandidate],
    ) -> Optional[List[str]]:
        ...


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
    preserve group-speaker attribution in the Alma-style ``[From: name]`` form.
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
                texts.append(text)
            if not texts:
                continue
            content = "\n".join(texts)
            if is_group and sender_name:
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
    duplicate extraction (1:1 with Alma's dedup logic).
    """
    try:
        # Incognito check (Alma L32018/L32145)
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
            extraction_messages, session_id=session_id, user_id=user_id, is_group=is_group,
        )
        cleanup_context = _build_memory_cleanup_context(extraction_messages)
        cleanup_result = await MemoryCleanup.run_detailed(
            context=cleanup_context,
            user_id=user_id,
        )

        # Mark memoryExtracted=true on last assistant message (Alma L34448-34462)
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
        return resolved

    selected_tools = await ctx_builder.analyze_tools(user_text, candidates)
    if selected_tools is None:
        return resolved

    available_tool_names = {candidate.name for candidate in candidates}
    selected_set = {
        name for name in selected_tools
        if name in available_tool_names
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
        msgs: list[MessageWithParts],
) -> None:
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
        SessionPrompt._close(session_id, cancel_suggestion=True)

    @staticmethod
    def finish(session_id: str) -> None:
        SessionPrompt._close(session_id, cancel_suggestion=False)

    @staticmethod
    async def prompt(
            prompt_input: PromptInput,
    ) -> Optional[MessageWithParts]:
        """Entry point — create UserMessage, then call loop()."""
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
                ),
            )

    @staticmethod
    async def _normalize_loop_input(loop_input: LoopInput) -> LoopInput:
        updates: dict[str, Any] = {}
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
    async def loop(
            loop_input: LoopInput,
    ) -> Optional[MessageWithParts]:
        loop_input = await SessionPrompt._normalize_loop_input(loop_input)
        session_id = loop_input.session_id
        with bind_log_session(session_id):
            resume_existing = bool(loop_input.resume_existing)
            started_new_entry = False

            if resume_existing:
                abort = SessionPrompt.resume(session_id)
                if abort is None:
                    abort = SessionPrompt.start(session_id)
                    started_new_entry = abort is not None
            else:
                abort = SessionPrompt.start(session_id)
                started_new_entry = abort is not None

            if abort is None:
                future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
                s = _state()
                s.sessions[session_id].callbacks.append(
                    SessionCallback(resolve=future.set_result, reject=future.set_exception)
                )
                return await future

            _entry = _state().sessions.get(session_id)
            _callbacks = _entry.callbacks if _entry else []

            async with defer(lambda: SessionPrompt.finish(session_id)):
                # Fresh in-memory loop entry: restore persisted cron tasks.
                if started_new_entry:
                    persisted_tasks = await CronStorageState.get_all_tasks(session_id)
                    if persisted_tasks:
                        CronSchedulerManager.get_or_create(session_id).start()

                step = 0
                seeded_step = False
                session = await Session.get(session_id)
                activation_restore_pending = started_new_entry

                while True:
                    SessionStatus.set(session_id, StatusBusy())
                    if abort.is_set():
                        break

                    # --- 1. Query message history ---
                    msgs = filter_compacted(await Session.stream_messages(session_id))

                    # --- 2. Extract markers ---
                    last_user, last_user_idx, last_assistant, last_assistant_idx, last_finished, tasks = extract_markers(
                        msgs)

                    if last_user is None:
                        raise RuntimeError("No user message found in stream. This should never happen.")

                    # Resume: infer step from history to avoid re-running first iteration
                    if not seeded_step:
                        step = infer_step_seed(msgs, last_user.id)
                        seeded_step = True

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
                            msgs=msgs,
                        )
                        logger.info(f"exiting loop session_id={session_id}")
                        break

                    step += 1
                    logger.info(f"loop step={step} session_id={session_id}")

                    # --- 3b. ensureTitle (triggered on step=1) ---
                    if step == 1:
                        asyncio.ensure_future(
                            ensure_title(
                                session=session,
                                history=msgs,
                                provider_id=last_user.model.provider_id,
                                model_id=last_user.model.model_id)
                        )

                    # ============================================================
                    # NOTE: 我们明确不实现 /command 和 @agent 方案。
                    # TS 原版 L352-526 的 subtask 路径（SubtaskPart）已删除。
                    # 子 agent 仅通过 LLM 自主 tool_call TaskTool 触发，
                    # 走标准工具执行流程，不需要 prompt loop 层面的特殊处理。
                    # ============================================================

                    # --- 5. Handle compaction task ---
                    task = tasks[-1] if tasks else None
                    if isinstance(task, CompactionPart):

                        result = await SessionCompaction.process(
                            messages=msgs,
                            parent_id=last_user.id,
                            session_id=session_id,
                            abort=abort,
                            auto=task.auto,
                            prompt=task.prompt,
                        )
                        if result == "stop":
                            break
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
                        await SessionCompaction.create(
                            session_id=session_id,
                            agent=last_user.agent,
                            model=last_user.model,
                            auto=True,
                        )
                        continue

                    # --- 7. Normal AI processing ---
                    provider_id = last_user.model.provider_id
                    model_id = last_user.model.model_id
                    agent_name = last_user.agent

                    # Agent + maxSteps check
                    agent = await Agent.get(agent_name)
                    max_steps = agent.steps if (agent and agent.steps is not None) else float("inf")
                    is_last_step = step >= max_steps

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
                            current_is_first_step: bool,
                    ):
                        return await ToolResolver.resolve(
                            session_id=session_id,
                            message_id=assistant_msg.id,
                            abort=abort,
                            agent_name=agent_name,
                            messages=msgs,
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
                        current_is_first_step=activation_restore_pending,
                    )
                    activation_restore_pending = False

                    user_text = ""
                    last_user_mwp = msgs[last_user_idx]
                    for part in last_user_mwp.parts:
                        if isinstance(part, TextPart) and not part.synthetic and part.text.strip():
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

                    if (
                            resolved.litellm_tools
                            and not is_last_step
                            and (loop_input.mode or AgentMode.TUI).is_im
                    ):
                        resolved = await _select_tools_for_turn(
                            session_id=session_id,
                            ctx_builder=ctx_builder,
                            resolved=resolved,
                            user_text=user_text,
                            mode=loop_input.mode or AgentMode.TUI,
                            source=loop_input.source,
                        )

                    # Build message history
                    transformed_history = await PluginManager.trigger(
                        "experimental.chat.messages.transform",
                        ExperimentalChatMessagesTransformHookInput(),
                        ExperimentalChatMessagesTransformHookOutput(
                            messages=copy.deepcopy(msgs),
                        ),
                    )
                    model_messages = messages_to_model(transformed_history.messages)
                    seen_user_ids: set[str] = {
                        m.info.id for m in msgs if isinstance(m.info, UserMessage)
                    }

                    # Build system prompts via ContextBuilder (dual-track: TUI vs IM).
                    # IM skills are injected into ze, not persisted on the user message.
                    system_prompts = await ctx_builder.build_system(selected_skills=selected_skills)
                    if is_last_step:
                        system_prompts = [*system_prompts, _MAX_STEPS]
                    # Project AGENTS.md reminders stay on the first user message; ze remains Alma-centric here.

                    stream_input = StreamInput(
                        provider_id=provider_id,
                        model_id=model_id,
                        system=system_prompts,
                        messages=model_messages,
                        session_id=session_id,
                        abort=abort,
                        agent=last_user.agent,
                        user_message=last_user,
                        tools=resolved.litellm_tools if not is_last_step else None,  # Disable tools on last step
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
                        )
                        # ToolSearch: build tool_reference format by provider family
                        if exec_result.tool_references and ToolResolver.supports_feature(
                                provider_id, model_id, "defer_loading"
                        ):
                            match ToolResolver.get_provider_family(provider_id):
                                case "anthropic":
                                    content: Any = [
                                        {"type": "tool_reference", "tool_name": n}
                                        for n in exec_result.tool_references
                                    ]
                                    if output_for_model:
                                        content.append({"type": "text", "text": output_for_model})
                                case _:
                                    # Other providers: fallback to plain text
                                    content = output_for_model
                        else:
                            content = output_for_model
                        return {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": content,
                        }

                    # Tool execution loop: processor stops on tool-call,
                    # outer loop concurrently executes all tools, appends results, calls process again
                    while processor.tool_calls and result == "continue":
                        pending_calls = [
                            (call_id, tool_part)
                            for call_id, tool_part in list(processor.tool_calls.items())
                            if isinstance(tool_part.state, ToolStateRunning)
                        ]

                        # Build assistant tool_calls (maintain original order)
                        assistant_tool_calls = [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": tool_part.tool,
                                    "arguments": json.dumps(tool_part.state.input or {}),
                                },
                            }
                            for call_id, tool_part in pending_calls
                        ]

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
                                if isinstance(outcome, (PermissionRejectedError, QuestionRejectedError)) and not (
                                        (loop_input.mode or AgentMode.TUI).is_im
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

                        # Append assistant tool_calls + tool results, continue process
                        # NOTE: Always use OpenAI-compatible message structure to avoid litellm validation failures
                        appended: list[dict] = [
                            {"role": "assistant", "content": "", "tool_calls": assistant_tool_calls},
                            *tool_results_msgs,
                        ]
                        for text in corrected_feedbacks:
                            appended.append({"role": "user", "content": text})

                        if await _should_compact_after_tool_results(
                                model_messages=model_messages,
                                appended=appended,
                                system_prompts=system_prompts,
                                provider_id=provider_id,
                                model_id=model_id,
                        ):
                            # Tool results can expand the next request before the previous
                            # assistant token usage reflects it. Compact before continuing.
                            await SessionCompaction.create(
                                session_id=session_id,
                                agent=last_user.agent,
                                model=last_user.model,
                                auto=True,
                            )
                            logger.info("[compaction] restart loop before oversized tool continuation")
                            break

                        # Busy-time notification injection: append to last tool result so LLM sees background task completion this turn
                        if pending := notification_manager.drain(session_id):
                            notif_blocks = [{"type": "text", "text": n.to_system_reminder()} for n in pending]
                            appended.append({"role": "user", "content": notif_blocks})
                            logger.info(f"[notify] injected {len(pending)} notifications as user content blocks")

                        # New user turns written while this loop is busy must be picked up as a
                        # fresh outer-loop turn. Appending them into the current continuation
                        # would keep the old parent_id and can double-run the same intent once
                        # the outer loop notices the pending follow-up.
                        queued_msgs = await drain_new_user_messages_for_model(session_id, seen_user_ids)
                        if queued_msgs:
                            logger.info(
                                "[queue] detected {} queued user message(s); restart outer loop on latest turn",
                                len(queued_msgs),
                            )
                            break

                        model_messages = model_messages + appended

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
                        resolved = await _resolve_tools(
                            processor,
                            current_is_first_step=False,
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

                    # --- 9. Decide flow based on result ---
                    if result == "stop":
                        break
                    if result == "compact":
                        await SessionCompaction.create(
                            session_id=session_id,
                            agent=last_user.agent,
                            model=last_user.model,
                            auto=True,
                        )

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
                                msgs=final_msgs,
                            )
                            logger.info(f"exiting loop session_id={session_id}")
                            break

                    continue  # result == "continue" → next iteration

        # Prune session compaction
        asyncio.ensure_future(SessionCompaction.prune(session_id))

        # Memory extraction (IM only, fire-and-forget)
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
