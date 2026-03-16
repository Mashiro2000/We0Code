import asyncio
import json
from typing import Any, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.common.exceptions.exceptions import PermissionCorrectedError
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.cron_dispatcher import cron_dispatcher
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.background.notification import notification_manager
from we0_agent.core.project.instance import Instance
from we0_agent.core.log import bind_log_session
from we0_agent.core.session.compaction import SessionCompaction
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
    TimeCreatedCompleted,
    ToolStateRunning,
    UserMessage,
)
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
from we0_agent.core.session.system import SystemPrompt
from we0_agent.core.session.tool_activation import ToolActivationManager
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.core.snapshot.snapshot import Snapshot
from we0_agent.core.storage.cron_storage import CronStorageState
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


async def _dispose(current: SessionState) -> None:
    for entry in current.sessions.values():
        entry.abort.set()


_state = Instance.state(
    init=SessionState,
    dispose=_dispose,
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
        # session 变 idle 后，排干 pending 通知（处理 busy→idle 竞态）
        if notification_manager.has_pending(session_id):
            asyncio.ensure_future(
                notification_manager.drain_to_session(session_id)
            )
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

            # Convert tools dict → permission rules → Session.setPermission
            if prompt_input.tools:

                permissions = []
                for tool, enabled in prompt_input.tools.items():
                    permission_name = Constants.ToolPermissionMap.canonical_permission_name(tool)
                    permissions.append(PermissionRule(
                        permission=permission_name,
                        action="allow" if enabled else "deny",
                        pattern="*",
                    ))
                if permissions:
                    await Session.set_permission(prompt_input.session_id, permissions)

            if prompt_input.no_reply:
                return None

            return await SessionPrompt.loop(
                LoopInput(session_id=prompt_input.session_id),
            )

    @staticmethod
    async def loop(
            loop_input: LoopInput,
    ) -> Optional[MessageWithParts]:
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
                    if (
                            last_assistant
                            and last_assistant.finish
                            and last_assistant.finish not in ("tool-calls", "unknown")
                            and last_user_idx < last_assistant_idx
                    ):
                        if init_prompt_suggestion_enabled():
                            suggestion_abort = begin_prompt_suggestion_request(
                                session_id,
                                prompt_id=last_user.id,
                            )
                            if suggestion_abort is not None:
                                asyncio.create_task(
                                    trigger_prompt_suggestion(
                                        session_id,
                                        msgs,
                                        abort=suggestion_abort,
                                        prompt_id=last_user.id,
                                    )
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

                    # Agent + maxSteps check
                    agent = await Agent.get(last_user.agent)
                    max_steps = agent.steps if (agent and agent.steps is not None) else float("inf")
                    is_last_step = step >= max_steps

                    # Insert reminders if agent exists
                    if agent:
                        msgs = await insert_reminders(msgs, agent.name, session_id, session)

                    # Inject system reminders (notifications + skills + step>1 wrapping)
                    msgs = await inject_system_reminders(msgs, session_id, step, last_finished, provider_id, model_id)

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
                            agent_name=last_user.agent,
                            messages=msgs,
                            parent_session_id=session.parent_id if session else None,
                            processor=current_processor,
                            provider_id=provider_id,
                            model_id=model_id,
                            activation=_state().tool_activation,
                            is_first_step=current_is_first_step,
                        )

                    # Build tool list
                    resolved = await _resolve_tools(
                        processor,
                        current_is_first_step=activation_restore_pending,
                    )
                    activation_restore_pending = False

                    # Build message history
                    model_messages = messages_to_model(msgs)
                    seen_user_ids: set[str] = {
                        m.info.id for m in msgs if isinstance(m.info, UserMessage)
                    }

                    # Inject MAX_STEPS on last step
                    if is_last_step:
                        model_messages = model_messages + [
                            {"role": "assistant", "content": _MAX_STEPS},
                        ]

                    # Build system prompts
                    system_prompts = (
                            SystemPrompt.provider(model_id, provider_id)
                            + await SystemPrompt.environment(model_id, provider_id)
                    )
                    # Project AGENT.md and skill reminders are injected into the first user message
                    # by inject_system_reminders(); keep system prompt assembly minimal here.

                    stream_input = StreamInput(
                        provider_id=provider_id,
                        model_id=model_id,
                        system=system_prompts,
                        messages=model_messages,
                        session_id=session_id,
                        abort=abort,
                        agent=last_user.agent,
                        tools=resolved.litellm_tools if not is_last_step else None,  # Disable tools on last step
                        temperature=agent.temperature if agent else None,
                        top_p=agent.top_p if agent else None,
                        **resolve_stream_reasoning_options(agent=agent, provider_id=provider_id),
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
                                tool_results_msgs.append({
                                    "role": "tool",
                                    "tool_call_id": call_id,
                                    "content": str(outcome),
                                })
                            else:
                                tool_results_msgs.append(outcome)  # type: ignore[arg-type]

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

                        # Running user queue message injection: no_reply=True messages enter current flow immediately
                        queued_msgs = await drain_new_user_messages_for_model(session_id, seen_user_ids)
                        if queued_msgs:
                            appended.extend(queued_msgs)
                            logger.info(f"[queue] injected {len(queued_msgs)} queued user message(s) during work")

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
                            tools=resolved.litellm_tools,
                            **resolve_stream_reasoning_options(agent=agent, provider_id=provider_id),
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

                    continue  # result == "continue" → next iteration

        # Prune session compaction
        asyncio.ensure_future(SessionCompaction.prune(session_id))

        final_msgs = await Session.stream_messages(session_id)
        for mwp in reversed(final_msgs):
            if isinstance(mwp.info, UserMessage):
                continue
            for cb in _callbacks:
                try:
                    cb.resolve(mwp)
                except Exception as e:
                    logger.error(f"{type(e).__name__}: {e}")
            return mwp

        return None
