import asyncio
import json
import time
from typing import Any, Dict, List, Literal, Optional

from loguru import logger

from we0_agent.common.domain.entities.bus_message import SessionErrorPayload
from we0_agent.common.exceptions.exceptions import (
    InferenceAbortedError,
    PermissionRejectedError,
    QuestionRejectedError,
)
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import ExperimentalTextCompleteHookInput, ExperimentalTextCompleteHookOutput
from we0_agent.core.session import llm
from we0_agent.core.session.llm import (
    EventError,
    EventFinish,
    EventFinishStep,
    EventReasoningDelta,
    EventReasoningEnd,
    EventReasoningStart,
    EventStart,
    EventStartStep,
    EventTextDelta,
    EventTextEnd,
    EventTextStart,
    EventToolCall,
    EventToolError,
    EventToolInputDelta,
    EventToolInputEnd,
    EventToolInputStart,
    EventToolResult,
    StreamInput,
)
from we0_agent.core.session.message import (
    AbortedError,
    APIError,
    AssistantMessage,
    FilePart,
    FileDiff,
    PatchPart,
    ReasoningPart,
    StepFinishPart,
    StepStartPart,
    TextPart,
    TimeRange,
    TimeRangeCompacted,
    TimeStart,
    TimeStartOnly,
    Tokens,
    ToolPart,
    ToolStatePending,
    ToolStateRunning,
    ToolStateCompleted,
    ToolStateError,
    UnknownError,
    UserMessage,
    UserSummary,
    from_error,
)
from we0_agent.core.session.message_access import TokenUsageReader
from we0_agent.core.session.retry import SessionRetry
from we0_agent.core.session.runtime_lane import RuntimeLaneRegistry
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.status import SessionStatus, StatusBusy, StatusIdle, StatusRetry
from we0_agent.core.snapshot.snapshot import Snapshot

DOOM_LOOP_THRESHOLD = 3
EMPTY_STREAM_MAX_RETRIES = 3
EMPTY_STREAM_RETRY_DELAY_MS = 500


class _EmptyStreamError(RuntimeError):
    pass


def _continue_loop_on_deny() -> bool:
    return SettingsStore.current().code.runtime.experimental.continue_loop_on_deny is True


def _now() -> float:
    return time.time() * 1000  # ms, same as Date.now()


def ascending_id(prefix: str) -> str:
    """Generate ascending IDs, placeholder for Identifier.ascending()"""
    import uuid
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _safe_metadata_dict(metadata: Any) -> dict[str, Any]:
    if isinstance(metadata, dict):
        return metadata
    return {}


def _token_score(tokens: Tokens | None) -> int:
    return TokenUsageReader.score(tokens)


class SessionProcessor:
    """Session event processor"""

    def __init__(
            self,
            assistant_message: AssistantMessage,
            session_id: str,
            abort: asyncio.Event,
            model: Optional[Dict[str, Any]] = None,
    ):
        self._assistant_message = assistant_message
        self._session_id = session_id
        self.abort = abort
        self._model = model

        self.tool_calls: Dict[str, ToolPart] = {}
        self.snapshot: Optional[str] = None
        self._blocked = False
        self._attempt = 0
        self._needs_compaction = False

    @property
    def message(self) -> AssistantMessage:
        return self._assistant_message

    def part_from_tool_call(self, tool_call_id: str) -> Optional[ToolPart]:
        return self.tool_calls.get(tool_call_id)

    async def process(self, stream_input: StreamInput) -> Literal["compact", "stop", "continue"]:
        logger.info("process")
        self._needs_compaction = False
        should_break = not _continue_loop_on_deny()

        while True:
            # 提升到 try 外部，以便 InferenceAbortedError 分支能访问并清理半成品 parts
            current_text: Optional[TextPart] = None
            reasoning_map: Dict[str, ReasoningPart] = {}
            saw_finish_step = False

            try:
                step_usage_cost: float = 0.0
                step_usage_token_score: int = 0
                step_usage_metadata: dict[str, Any] = {}

                async for event in llm.full_stream(stream_input):
                    if self.abort.is_set():
                        raise InferenceAbortedError()

                    # case "start"
                    if isinstance(event, EventStart):
                        SessionStatus.set(self._session_id, StatusBusy())

                    # case "start-step"
                    elif isinstance(event, EventStartStep):
                        self.snapshot = await Snapshot.track()
                        await Session.update_part(StepStartPart(
                            id=ascending_id("part"),
                            message_id=self._assistant_message.id,
                            session_id=self._session_id,
                            snapshot=self.snapshot,
                        ))

                    # case "reasoning-start"
                    elif isinstance(event, EventReasoningStart):
                        if event.id in reasoning_map:
                            continue
                        reasoning_part = ReasoningPart(
                            id=ascending_id("part"),
                            message_id=self._assistant_message.id,
                            session_id=self._assistant_message.session_id,
                            text="",
                            time=TimeStart(start=_now()),
                            metadata=event.provider_metadata,
                        )
                        reasoning_map[event.id] = reasoning_part
                        await Session.update_part(reasoning_part)

                    # case "reasoning-delta"
                    elif isinstance(event, EventReasoningDelta):
                        if event.id in reasoning_map:
                            part = reasoning_map[event.id]
                            part.text += event.text
                            if event.provider_metadata:
                                part.metadata = event.provider_metadata
                            await Session.update_part_delta(
                                session_id=part.session_id,
                                message_id=part.message_id,
                                part_id=part.id,
                                field="reasoning",
                                delta=event.text,
                            )

                    # case "reasoning-end"
                    elif isinstance(event, EventReasoningEnd):
                        if event.id in reasoning_map:
                            part = reasoning_map[event.id]
                            part.text = part.text.rstrip()
                            part.time = TimeStart(start=part.time.start, end=_now())
                            if event.provider_metadata:
                                part.metadata = event.provider_metadata
                            await Session.update_part(part)
                            del reasoning_map[event.id]

                    # case "tool-input-start"
                    elif isinstance(event, EventToolInputStart):
                        tool_part = ToolPart(
                            id=self.tool_calls[event.id].id if event.id in self.tool_calls else ascending_id("part"),
                            message_id=self._assistant_message.id,
                            session_id=self._assistant_message.session_id,
                            tool=event.tool_name,
                            call_id=event.id,
                            state=ToolStatePending(input={}, raw=""),
                        )
                        self.tool_calls[event.id] = tool_part
                        await Session.update_part(tool_part)

                    # case "tool-input-delta"
                    elif isinstance(event, EventToolInputDelta):
                        match = self.tool_calls.get(event.id)
                        if match and isinstance(match.state, ToolStatePending) and event.delta:
                            match.state.raw += event.delta
                            await Session.update_part_delta(
                                session_id=match.session_id,
                                message_id=match.message_id,
                                part_id=match.id,
                                field="raw",
                                delta=event.delta,
                            )

                    # case "tool-input-end"
                    elif isinstance(event, EventToolInputEnd):
                        pass

                    # case "tool-call"
                    elif isinstance(event, EventToolCall):
                        match = self.tool_calls.get(event.tool_call_id)
                        if match:
                            match.tool = event.tool_name
                            match.state = ToolStateRunning(
                                input=event.input,
                                time=TimeStartOnly(start=_now()),
                            )
                            match.metadata = event.provider_metadata
                            await Session.update_part(match)

                            # doom loop detection
                            recent_parts = await Session.parts(self._assistant_message.id)
                            last_three = recent_parts[-DOOM_LOOP_THRESHOLD:]
                            if (
                                    len(last_three) == DOOM_LOOP_THRESHOLD
                                    and all(
                                isinstance(p, ToolPart)
                                and p.tool == event.tool_name
                                and not isinstance(p.state, ToolStatePending)
                                and json.dumps(p.state.input, sort_keys=True) == json.dumps(event.input, sort_keys=True)
                                for p in last_three
                            )
                            ):
                                # TODO: PermissionNext.ask({ permission: "doom_loop", ... })
                                logger.warning(f"doom loop detected: tool={event.tool_name}")

                    # case "tool-result"
                    elif isinstance(event, EventToolResult):
                        match = self.tool_calls.get(event.tool_call_id)
                        if match and isinstance(match.state, ToolStateRunning):
                            match.state = ToolStateCompleted(
                                input=event.input if event.input is not None else match.state.input,
                                output=event.output.output,
                                title=event.output.title,
                                metadata=event.output.metadata,
                                time=TimeRangeCompacted(
                                    start=match.state.time.start,
                                    end=_now(),
                                ),
                                attachments=event.output.attachments,
                            )
                            await Session.update_part(match)
                            del self.tool_calls[event.tool_call_id]

                    # case "tool-error"
                    elif isinstance(event, EventToolError):
                        match = self.tool_calls.get(event.tool_call_id)
                        if match and isinstance(match.state, ToolStateRunning):
                            match.state = ToolStateError(
                                input=event.input if event.input is not None else match.state.input,
                                error=str(event.error),
                                time=TimeRange(
                                    start=match.state.time.start,
                                    end=_now(),
                                ),
                            )
                            await Session.update_part(match)
                            if isinstance(event.error, (PermissionRejectedError, QuestionRejectedError)):
                                self._blocked = should_break
                            del self.tool_calls[event.tool_call_id]

                    # case "text-start"
                    elif isinstance(event, EventTextStart):
                        current_text = TextPart(
                            id=ascending_id("part"),
                            message_id=self._assistant_message.id,
                            session_id=self._assistant_message.session_id,
                            text="",
                            time=TimeStart(start=_now()),
                            metadata=event.provider_metadata,
                        )
                        await Session.update_part(current_text)

                    # case "text-delta"
                    elif isinstance(event, EventTextDelta):
                        if current_text:
                            current_text.text += event.text
                            if event.provider_metadata:
                                current_text.metadata = event.provider_metadata
                            await Session.update_part_delta(
                                session_id=current_text.session_id,
                                message_id=current_text.message_id,
                                part_id=current_text.id,
                                field="text",
                                delta=event.text,
                            )

                    # case "text-end"
                    elif isinstance(event, EventTextEnd):
                        if current_text:
                            completed_text = await PluginManager.trigger(
                                "experimental.text.complete",
                                ExperimentalTextCompleteHookInput(
                                    sessionID=current_text.session_id,
                                    messageID=current_text.message_id,
                                    partID=current_text.id,
                                ),
                                ExperimentalTextCompleteHookOutput(
                                    text=current_text.text.rstrip(),
                                ),
                            )
                            current_text.text = completed_text.text
                            now = _now()
                            current_text.time = TimeStart(start=now, end=now)
                            if event.provider_metadata:
                                current_text.metadata = event.provider_metadata
                            await Session.update_part(current_text)
                        current_text = None

                    # case "error"
                    elif isinstance(event, EventError):
                        raise event.error

                    # case "finish-step"
                    elif isinstance(event, EventFinishStep):
                        saw_finish_step = True
                        usage_metadata = _safe_metadata_dict(event.provider_metadata)
                        usage = Session.get_usage(
                            model=self._model,
                            usage=event.usage,
                            metadata=usage_metadata,
                        )
                        step_usage_cost = float(usage["cost"])
                        step_usage_token_score = _token_score(usage["tokens"])
                        step_usage_metadata = usage_metadata
                        self._assistant_message.finish = event.finish_reason
                        self._assistant_message.cost += usage["cost"]
                        self._assistant_message.tokens = usage["tokens"]
                        await Session.update_part(StepFinishPart(
                            id=ascending_id("part"),
                            message_id=self._assistant_message.id,
                            session_id=self._assistant_message.session_id,
                            reason=event.finish_reason or "",
                            snapshot=await Snapshot.track(),
                            tokens=usage["tokens"],
                            cost=usage["cost"],
                        ))
                        await Session.update_message(self._assistant_message)
                        # snapshot patch
                        if self.snapshot:
                            patch = await Snapshot.patch(self.snapshot)
                            if patch.files:
                                await Session.update_part(PatchPart(
                                    id=ascending_id("part"),
                                    message_id=self._assistant_message.id,
                                    session_id=self._session_id,
                                    hash=patch.hash,
                                    files=patch.files,
                                ))
                            self.snapshot = None
                        # TODO: SessionSummary.summarize(...)
                        # NOTE: 延迟 import — 循环依赖 processor → compaction → processor
                        from we0_agent.core.session.compaction import SessionCompaction
                        if (
                                RuntimeLaneRegistry.is_main()
                                and await SessionCompaction.is_overflow(
                                usage["tokens"],
                                self._assistant_message.provider_id,
                                self._assistant_message.model_id,
                        )
                        ):
                            self._needs_compaction = True

                    # case "finish"
                    elif isinstance(event, EventFinish):
                        if event.total_usage:
                            final_usage = Session.get_usage(
                                model=self._model,
                                usage=event.total_usage,
                                metadata=step_usage_metadata,
                            )
                            final_token_score = _token_score(final_usage["tokens"])
                            if final_token_score > step_usage_token_score:
                                self._assistant_message.tokens = final_usage["tokens"]
                                delta_cost = max(float(final_usage["cost"]) - step_usage_cost, 0.0)
                                self._assistant_message.cost += delta_cost
                                await Session.update_message(self._assistant_message)

                    else:
                        logger.info("unhandled event: {}", event)
                        continue

                    if self._needs_compaction:
                        break

                if not saw_finish_step:
                    raise _EmptyStreamError("LLM returned empty stream")

            except InferenceAbortedError:
                logger.info("process aborted by user")
                # 删除这一轮 AssistantMessage 的所有 parts，
                # 用一条 [Request interrupted by user] TextPart 替换，
                # 避免对话历史中残留截断的半成品内容。
                all_parts = await Session.parts(self._assistant_message.id)
                for p in all_parts:
                    await Session.remove_part(self._session_id, self._assistant_message.id, p.id)
                current_text = None
                reasoning_map.clear()
                self.tool_calls.clear()

                await Session.update_part(TextPart(
                    id=ascending_id("part"),
                    message_id=self._assistant_message.id,
                    session_id=self._session_id,
                    text="[Request interrupted by user]",
                    time=TimeStart(start=_now()),
                ))
                self._assistant_message.finish = "interrupted"
                self._assistant_message.error = AbortedError(message="aborted")
            except Exception as e:
                logger.exception(f"process error: {type(e).__name__}: {e}")

                if isinstance(e, _EmptyStreamError):
                    self._attempt += 1
                    if self._attempt < EMPTY_STREAM_MAX_RETRIES:
                        delay = EMPTY_STREAM_RETRY_DELAY_MS
                        SessionStatus.set(self._session_id, StatusRetry(
                            attempt=self._attempt,
                            message="LLM returned empty response",
                            next=int(time.time() * 1000 + delay),
                        ))
                        try:
                            await SessionRetry.sleep(delay, self.abort)
                        except asyncio.CancelledError:
                            pass
                        continue
                    self._assistant_message.error = UnknownError(
                        message="LLM returned empty response after multiple retries."
                    )
                    self._assistant_message.finish = "error"
                    await Bus.publish(BusEvents.SessionError, SessionErrorPayload(
                        session_id=self._session_id,
                        error=self._assistant_message.error.model_dump(mode="json"),
                    ))
                    SessionStatus.set(self._session_id, StatusIdle())
                else:

                    error = from_error(e, provider_id=self._assistant_message.provider_id)

                    retry = SessionRetry.retryable(error)
                    if retry is not None:
                        self._attempt += 1
                        api_error = error if isinstance(error, APIError) else None
                        delay = SessionRetry.delay(self._attempt, api_error)
                        SessionStatus.set(self._session_id, StatusRetry(
                            attempt=self._attempt,
                            message=retry,
                            next=int(time.time() * 1000 + delay),
                        ))
                        # Silently catch abort, don't retry
                        try:
                            await SessionRetry.sleep(delay, self.abort)
                        except asyncio.CancelledError:
                            pass
                        continue

                    self._assistant_message.error = error
                    self._assistant_message.finish = "error"

                    await Bus.publish(BusEvents.SessionError, SessionErrorPayload(
                        session_id=self._session_id,
                        error=error.model_dump(mode="json"),
                    ))
                    SessionStatus.set(self._session_id, StatusIdle())

            # --- cleanup ---

            # snapshot patch
            if self.snapshot:
                patch = await Snapshot.patch(self.snapshot)
                if patch.files:
                    await Session.update_part(PatchPart(
                        id=ascending_id("part"),
                        message_id=self._assistant_message.id,
                        session_id=self._session_id,
                        hash=patch.hash,
                        files=patch.files,
                    ))
                self.snapshot = None

            # mark incomplete tool calls as error
            # NOTE: Python 的 litellm 在外层循环执行工具，process() 返回 "continue" 时
            # tool_calls 里的 ToolPart 还是 Running——此时不能标 error，
            # 只有 tool_calls 为空（工具都已处理完）时才执行兜底清理。
            if not self.tool_calls:
                all_parts = await Session.parts(self._assistant_message.id)
                for tp in all_parts:
                    if not isinstance(tp, ToolPart):
                        continue
                    if isinstance(tp.state, (ToolStateCompleted, ToolStateError)):
                        continue
                    error_input: Dict[str, Any] = {}
                    if isinstance(tp.state, (ToolStatePending, ToolStateRunning)):
                        error_input = tp.state.input
                    tp.state = ToolStateError(
                        input=error_input,
                        error="Tool execution aborted",
                        time=TimeRange(start=_now(), end=_now()),
                    )
                    await Session.update_part(tp)

            self._assistant_message.time.completed = _now()
            await Session.update_message(self._assistant_message)
            await self._persist_parent_user_turn_summary()

            if self._needs_compaction:
                return "compact"
            if self._blocked:
                return "stop"
            if self._assistant_message.error:
                return "stop"
            return "continue"

    async def _persist_parent_user_turn_summary(self) -> None:
        parent_id = self._assistant_message.parent_id
        if not parent_id:
            return
        messages = await Session.stream_messages(self._session_id)
        parent_message: UserMessage | None = None
        for item in messages:
            if isinstance(item.info, UserMessage) and item.info.id == parent_id:
                parent_message = item.info
                break
        if parent_message is None:
            return
        summary = await SessionProcessor._build_parent_user_turn_summary(messages, parent_id=parent_id)
        if parent_message.summary == summary:
            return
        await Session.update_message(parent_message.model_copy(update={"summary": summary}))

    @staticmethod
    async def _build_parent_user_turn_summary(
            messages: list[MessageWithParts],
            *,
            parent_id: str,
    ) -> UserSummary | None:
        from_hash: str | None = None
        to_hash: str | None = None
        for message in messages:
            if not isinstance(message.info, AssistantMessage) or message.info.parent_id != parent_id:
                continue
            for part in message.parts:
                if from_hash is None and isinstance(part, StepStartPart) and part.snapshot:
                    from_hash = part.snapshot
                if isinstance(part, StepFinishPart) and part.snapshot:
                    to_hash = part.snapshot
        if not from_hash or not to_hash:
            return None
        diffs = await Snapshot.diff_full(from_hash, to_hash)
        return UserSummary(diffs=[FileDiff.model_validate(item.model_dump(mode="json")) for item in diffs])

    # --- tool-result / tool-error: 外层 loop 注入 ---
    # 外层 loop 执行完 tool 后调用这两个方法，再手动 inject EventToolResult / EventToolError

    async def handle_tool_result(
            self,
            tool_call_id: str,
            output: str,
            title: str = "",
            metadata: Optional[Dict[str, Any]] = None,
            attachments: Optional[List[FilePart]] = None,
            input_override: Optional[Dict[str, Any]] = None,
    ) -> None:
        match = self.tool_calls.get(tool_call_id)
        if match and isinstance(match.state, ToolStateRunning):
            # Use provided title or fallback to running state's title
            resolved_title = title or match.state.title or ""
            match.state = ToolStateCompleted(
                input=input_override if input_override is not None else match.state.input,
                output=output,
                title=resolved_title,
                metadata=metadata or {},
                time=TimeRangeCompacted(
                    start=match.state.time.start,
                    end=_now(),
                ),
                attachments=attachments,
            )
            await Session.update_part(match)
            del self.tool_calls[tool_call_id]

    async def handle_tool_error(
            self,
            tool_call_id: str,
            error: BaseException,
            input_override: Optional[Dict[str, Any]] = None,
    ) -> None:
        match = self.tool_calls.get(tool_call_id)
        if match and isinstance(match.state, ToolStateRunning):
            match.state = ToolStateError(
                input=input_override if input_override is not None else match.state.input,
                error=str(error),
                time=TimeRange(
                    start=match.state.time.start,
                    end=_now(),
                ),
            )
            await Session.update_part(match)
            if isinstance(error, (PermissionRejectedError, QuestionRejectedError)):
                self._blocked = not _continue_loop_on_deny()
            del self.tool_calls[tool_call_id]
