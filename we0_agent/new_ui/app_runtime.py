from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.core.background.agent_manager import BackgroundAgentInfo
from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.background.shell_manager import ShellInfo
from we0_agent.core.background.shell_manager import get_shell_manager
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.helper.loop_helper import PromptInput, resolve_prompt_parts
from we0_agent.core.session.message import (
    AssistantMessage,
    FilePart,
    MessageModel,
    ReasoningPart,
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
    UserMessage,
)
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import MessageWithParts, Session, SessionHistoryStats
from we0_agent.core.session.status import SessionStatus
from we0_agent.ui.tool_labels import fallback_tool_label, format_tool_header
from we0_agent.ui.tool_result_preview import ToolResultPreviewFormatter
from we0_agent.ui.transcript import visible_messages

RuntimeStatusKind = Literal["idle", "busy", "retry"]
ToolProgressStatus = Literal["running", "completed", "error"]


@dataclass(frozen=True, slots=True)
class AppRuntimeLine:
    line_id: str
    source: str
    text: str


@dataclass(frozen=True, slots=True)
class AppTaskItem:
    job_id: str
    kind: str
    title: str
    status: str
    description: str = ""
    duration_seconds: float = 0.0
    command: str = ""
    output_file: str = ""
    agent_type: str = ""
    token_count: int = 0
    tool_use_count: int = 0
    result: str = ""
    error: str = ""
    output_lines: tuple[str, ...] = ()
    output_line_count: int = 0
    prompt_lines: tuple[str, ...] = ()
    recent_tools: tuple["AppAgentToolProgress", ...] = ()


@dataclass(frozen=True, slots=True)
class AppAgentToolProgress:
    title: str
    status: ToolProgressStatus


@dataclass(frozen=True, slots=True)
class AppRuntimeSnapshot:
    session_id: str | None
    status_kind: RuntimeStatusKind
    model_label: str = ""
    transcript: tuple[AppRuntimeLine, ...] = ()
    task_items: tuple[AppTaskItem, ...] = ()


@dataclass(frozen=True, slots=True)
class AppSessionChoice:
    session_id: str
    title: str
    updated_at_ms: int = 0


class RuntimeTranscriptMapper:
    @staticmethod
    def from_messages(messages: list[MessageWithParts]) -> tuple[AppRuntimeLine, ...]:
        lines: list[AppRuntimeLine] = []
        for message in messages:
            info = message.info
            if isinstance(info, UserMessage):
                lines.extend(RuntimeTranscriptMapper._user_lines(message_id=info.id, parts=message.parts))
                continue
            if isinstance(info, AssistantMessage):
                lines.extend(RuntimeTranscriptMapper._assistant_lines(message_id=info.id, parts=message.parts))
        return tuple(lines)

    @staticmethod
    def _user_lines(
            *,
            message_id: str,
            parts: Sequence[object],
    ) -> list[AppRuntimeLine]:
        results: list[AppRuntimeLine] = []
        index = 0
        for part in parts:
            if not (
                    isinstance(part, TextPart)
                    and part.synthetic
                    and not part.ignored
                    and part.text.strip()
                    and (part.metadata or {}).get("source") == "team_message"
            ):
                continue
            results.append(
                AppRuntimeLine(
                    line_id=f"{message_id}:team:{index}",
                    source="team",
                    text=part.text.strip(),
                )
            )
            index += 1

        user_text = "\n".join(
            part.text.strip()
            for part in parts
            if (
                    isinstance(part, TextPart)
                    and not part.synthetic
                    and not part.ignored
                    and part.text.strip()
            )
        ).strip()
        for segment in RuntimeTranscriptMapper._message_segments(user_text):
            results.append(
                AppRuntimeLine(
                    line_id=f"{message_id}:user:{index}",
                    source="user",
                    text=segment,
                )
            )
            index += 1

        image_index = 1
        for part in parts:
            if not isinstance(part, FilePart) or not part.mime.startswith("image/"):
                continue
            results.append(
                AppRuntimeLine(
                    line_id=f"{message_id}:image:{image_index}",
                    source="tool",
                    text=RuntimeTranscriptMapper._image_label(part, image_index),
                )
            )
            image_index += 1
        return results

    @staticmethod
    def _assistant_lines(
            *,
            message_id: str,
            parts: Sequence[object],
    ) -> list[AppRuntimeLine]:
        results: list[AppRuntimeLine] = []
        index = 0
        for part in parts:
            if isinstance(part, ReasoningPart) and part.text.strip():
                for segment in RuntimeTranscriptMapper._message_segments(part.text.strip()):
                    results.append(
                        AppRuntimeLine(
                            line_id=f"{message_id}:reasoning:{index}",
                            source="reasoning",
                            text=segment,
                        )
                    )
                    index += 1
                continue
            if isinstance(part, TextPart) and not part.ignored and part.text.strip():
                for segment in RuntimeTranscriptMapper._message_segments(part.text.strip()):
                    results.append(
                        AppRuntimeLine(
                            line_id=f"{message_id}:assistant:{index}",
                            source="assistant",
                            text=segment,
                        )
                    )
                    index += 1
                continue
            if not isinstance(part, ToolPart):
                continue
            for line in RuntimeTranscriptMapper._tool_lines(message_id=message_id, part=part, start_index=index):
                results.append(line)
                index += 1
        return results

    @staticmethod
    def _tool_lines(
            *,
            message_id: str,
            part: ToolPart,
            start_index: int,
    ) -> list[AppRuntimeLine]:
        state = part.state
        if not isinstance(state, (ToolStateCompleted, ToolStateError)):
            return []

        label = ""
        if isinstance(state, ToolStateCompleted):
            label = (state.title or "").strip()
        elif isinstance(state, ToolStateError):
            label = ((state.metadata or {}).get("title") or "").strip()
        label = label or fallback_tool_label(part.tool, state.input)
        header = format_tool_header(part.tool, label)

        results = [
            AppRuntimeLine(
                line_id=f"{message_id}:tool:{start_index}:header",
                source="assistant",
                text=header,
            )
        ]
        if isinstance(state, ToolStateCompleted):
            preview = ToolResultPreviewFormatter.build_preview(part.tool, state.output or "")
            if not preview.lines:
                results.append(
                    AppRuntimeLine(
                        line_id=f"{message_id}:tool:{start_index}:done",
                        source="tool",
                        text="Done",
                    )
                )
                return results
            for preview_index, line in enumerate(preview.lines, start=1):
                results.append(
                    AppRuntimeLine(
                        line_id=f"{message_id}:tool:{start_index}:preview:{preview_index}",
                        source="tool",
                        text=line.text,
                    )
                )
            if preview.overflow_count > 0:
                results.append(
                    AppRuntimeLine(
                        line_id=f"{message_id}:tool:{start_index}:overflow",
                        source="tool",
                        text=f"… +{preview.overflow_count} more lines",
                    )
                )
            return results

        results.append(
            AppRuntimeLine(
                line_id=f"{message_id}:tool:{start_index}:error",
                source="tool",
                text=state.error.strip() or "Tool execution failed",
            )
        )
        return results

    @staticmethod
    def _split_segments(text: str) -> tuple[str, ...]:
        segments = tuple(segment.rstrip() for segment in text.splitlines() if segment.strip())
        if segments:
            return segments
        stripped = text.strip()
        return (stripped,) if stripped else ()

    @staticmethod
    def _message_segments(text: str) -> tuple[str, ...]:
        stripped = text.strip()
        return (stripped,) if stripped else ()

    @staticmethod
    def _image_label(part: FilePart, index: int) -> str:
        filename = (part.filename or "").strip()
        if filename.startswith("pasted-image-"):
            suffix = filename.removeprefix("pasted-image-").split(".", 1)[0].strip()
            if suffix.isdigit():
                return f"[Image #{suffix}]"
        return f"[Image #{index}]"


class RuntimeTaskMapper:
    _RECENT_TOOL_LIMIT = 5
    _SHELL_OUTPUT_LINE_LIMIT = 9

    @staticmethod
    def current_tasks() -> tuple[AppTaskItem, ...]:
        items = RuntimeTaskMapper._shell_items() + RuntimeTaskMapper._agent_items()
        running = tuple(item for item in items if item.status == "running")
        settled = tuple(item for item in items if item.status != "running")
        return running + settled

    @staticmethod
    def _shell_items() -> tuple[AppTaskItem, ...]:
        return tuple(
            RuntimeTaskMapper._shell_item(item)
            for item in reversed(get_shell_manager().list_shells())
        )

    @staticmethod
    def _agent_items() -> tuple[AppTaskItem, ...]:
        return tuple(
            RuntimeTaskMapper._agent_item(item)
            for item in reversed(get_agent_manager().list_agents())
        )

    @staticmethod
    def _shell_item(item: ShellInfo) -> AppTaskItem:
        output_lines, output_line_count = RuntimeTaskMapper._read_shell_output(item.output_file)
        return AppTaskItem(
            job_id=f"shell:{item.id}",
            kind="shell",
            title=RuntimeTaskMapper._first_command_line(item.command) or item.id,
            status=item.status,
            description=item.description or "",
            duration_seconds=item.duration,
            command=item.command,
            output_file=item.output_file,
            output_lines=output_lines,
            output_line_count=output_line_count,
        )

    @staticmethod
    def _agent_item(item: BackgroundAgentInfo) -> AppTaskItem:
        detail = RuntimeTaskMapper._read_agent_detail(item.output_file)
        return AppTaskItem(
            job_id=f"agent:{item.id}",
            kind="agent",
            title=(item.description or "").strip() or item.id,
            status=item.status,
            description=item.description or item.result or item.error or "",
            duration_seconds=max((item.end_time or time.time()) - item.start_time, 0.0),
            output_file=item.output_file,
            agent_type=item.agent_type,
            token_count=max(item.progress.token_count, detail.token_count),
            tool_use_count=max(item.progress.tool_use_count, detail.tool_use_count),
            result=item.result or "",
            error=item.error or "",
            prompt_lines=detail.prompt_lines,
            recent_tools=detail.recent_tools,
        )

    @staticmethod
    def _first_command_line(command: str) -> str:
        lines = command.strip().splitlines()
        return lines[0].strip() if lines else ""

    @staticmethod
    def _read_shell_output(output_file: str) -> tuple[tuple[str, ...], int]:
        content = RuntimeTaskMapper._read_text(output_file)
        if not content:
            return (), 0
        lines = content.splitlines()
        if not lines:
            return (), 0
        return tuple(lines[-RuntimeTaskMapper._SHELL_OUTPUT_LINE_LIMIT:]), len(lines)

    @staticmethod
    def _read_text(file_path: str) -> str:
        if not file_path:
            return ""
        try:
            return Path(file_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    @staticmethod
    def _read_agent_detail(output_file: str) -> "_AppAgentDetail":
        content = RuntimeTaskMapper._read_text(output_file)
        return RuntimeTaskMapper._parse_agent_detail(content)

    @staticmethod
    def _parse_agent_detail(content: str) -> "_AppAgentDetail":
        if not content:
            return _AppAgentDetail()

        text_parts: dict[str, list[str]] = {}
        first_user_message_id: str | None = None
        tool_order: list[str] = []
        tool_states: dict[str, AppAgentToolProgress] = {}
        token_count = 0

        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            entry_type = str(entry.get("type") or "")
            data = entry.get("data") or {}
            if entry_type == "message":
                message_id = str(data.get("id") or "")
                role = str(data.get("role") or "")
                if message_id and first_user_message_id is None and role == "user":
                    first_user_message_id = message_id
                continue

            if entry_type != "part":
                continue

            part_type = str(data.get("type") or "")
            if part_type == "text":
                if data.get("synthetic"):
                    continue
                message_id = str(data.get("message_id") or "")
                text = str(data.get("text") or "").strip()
                if message_id and text:
                    text_parts.setdefault(message_id, []).extend(
                        RuntimeTaskMapper._split_prompt_lines(text)
                    )
                continue

            if part_type == "step-finish":
                token_count += RuntimeTaskMapper._token_total_from_dict(data.get("tokens") or {})
                continue

            if part_type != "tool":
                continue

            state = data.get("state") or {}
            status_raw = str(state.get("status") or "")
            if status_raw not in {"running", "completed", "error"}:
                continue
            title = str(state.get("title") or data.get("tool") or "").strip()
            if not title:
                continue
            tool_key = str(data.get("id") or data.get("call_id") or f"tool:{len(tool_order)}")
            if tool_key not in tool_states:
                tool_order.append(tool_key)
            tool_states[tool_key] = AppAgentToolProgress(
                title=title,
                status=cast(ToolProgressStatus, status_raw),
            )

        return _AppAgentDetail(
            prompt_lines=tuple(text_parts.get(first_user_message_id or "", ())),
            recent_tools=tuple(
                tool_states[key]
                for key in tool_order[-RuntimeTaskMapper._RECENT_TOOL_LIMIT:]
                if key in tool_states
            ),
            tool_use_count=len(tool_states),
            token_count=token_count,
        )

    @staticmethod
    def _split_prompt_lines(text: str) -> list[str]:
        lines = [line.rstrip() for line in text.splitlines()]
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()

        collapsed: list[str] = []
        previous_blank = False
        for line in lines:
            is_blank = not line.strip()
            if is_blank:
                if previous_blank:
                    continue
                collapsed.append("")
            else:
                collapsed.append(line.strip())
            previous_blank = is_blank
        return collapsed

    @staticmethod
    def _safe_int(value: object) -> int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _token_total_from_dict(tokens: object) -> int:
        if not isinstance(tokens, dict):
            return 0
        token_map: dict[str, object] = {str(key): value for key, value in tokens.items()}
        total = token_map.get("total")
        if isinstance(total, (int, float)) and total > 0:
            return int(total)
        cache = token_map.get("cache")
        cache_dict: dict[str, object] = (
            {str(key): value for key, value in cache.items()}
            if isinstance(cache, dict)
            else {}
        )
        return max(
            RuntimeTaskMapper._safe_int(token_map.get("input"))
            + RuntimeTaskMapper._safe_int(token_map.get("output"))
            + RuntimeTaskMapper._safe_int(token_map.get("reasoning"))
            + RuntimeTaskMapper._safe_int(cache_dict.get("read"))
            + RuntimeTaskMapper._safe_int(cache_dict.get("write")),
            0,
        )


@dataclass(frozen=True, slots=True)
class _AppAgentDetail:
    prompt_lines: tuple[str, ...] = ()
    recent_tools: tuple[AppAgentToolProgress, ...] = ()
    tool_use_count: int = 0
    token_count: int = 0


@dataclass(slots=True)
class AppSessionRuntimeHost:
    session_id: str | None = None
    _active_run_task: asyncio.Task[None] | None = field(default=None, init=False)
    _cached_history_stats: SessionHistoryStats | None = field(default=None, init=False)
    _cached_transcript: tuple[AppRuntimeLine, ...] = field(default=(), init=False)
    _cached_model_label: str = field(default="", init=False)

    async def initialize(self) -> str | None:
        if self.session_id is None:
            return None
        row = await Session.get(self.session_id)
        if row is None:
            raise LookupError(f"session not found: {self.session_id}")
        if row.project_id != Instance.project().id:
            raise LookupError(f"session belongs to a different project: {self.session_id}")
        self._cached_history_stats = None
        self._cached_model_label = await self._resolve_model_label(row.id)
        return row.id

    async def close(self) -> None:
        if self.session_id:
            SessionPrompt.cancel(self.session_id)
        if self._active_run_task is None:
            return
        self._active_run_task.cancel()
        try:
            await self._active_run_task
        except asyncio.CancelledError:
            pass
        finally:
            self._active_run_task = None

    async def snapshot(self) -> AppRuntimeSnapshot:
        session_id = self.session_id
        if session_id is None:
            return AppRuntimeSnapshot(
                session_id=None,
                status_kind="idle",
                model_label=self._default_model_label(),
                transcript=(),
                task_items=RuntimeTaskMapper.current_tasks(),
            )
        await self._refresh_transcript_cache(session_id)
        if not self._cached_model_label:
            self._cached_model_label = await self._resolve_model_label(session_id)
        status = SessionStatus.get(session_id).type
        return AppRuntimeSnapshot(
            session_id=session_id,
            status_kind=status,
            model_label=self._cached_model_label,
            transcript=self._cached_transcript,
            task_items=RuntimeTaskMapper.current_tasks(),
        )

    async def submit_text(self, text: str) -> None:
        command = text.strip()
        if not command:
            return
        session_id = await self._ensure_session()
        prompt_input = await self._build_prompt_input(
            session_id=session_id,
            text=command,
            no_reply=SessionStatus.get(session_id).type == "busy",
        )
        if prompt_input.no_reply:
            await SessionPrompt.prompt(prompt_input)
            self._cached_history_stats = None
            return
        if self._active_run_task is not None and not self._active_run_task.done():
            return
        self._active_run_task = asyncio.create_task(self._run_prompt_flow(prompt_input))

    async def create_new_session(self) -> str:
        row = await Session.create()
        self.session_id = row.id
        self._cached_history_stats = None
        self._cached_transcript = ()
        self._cached_model_label = await self._resolve_model_label(row.id)
        return row.id

    async def switch_session(self, session_id: str) -> str:
        row = await Session.get(session_id)
        if row is None:
            raise LookupError(f"session not found: {session_id}")
        if row.project_id != Instance.project().id:
            raise LookupError(f"session belongs to a different project: {session_id}")
        self.session_id = row.id
        self._cached_history_stats = None
        self._cached_transcript = ()
        self._cached_model_label = await self._resolve_model_label(row.id)
        return row.id

    async def list_recent_sessions(self, limit: int = 20) -> tuple[AppSessionChoice, ...]:
        sessions = await Session.list(directory=Instance.directory())
        return tuple(
            AppSessionChoice(
                session_id=item.id,
                title=(item.title or "").strip() or item.id,
                updated_at_ms=int(item.time.updated or item.time.created or 0),
            )
            for item in sessions
            if item.time.archived is None
        )[:limit]

    async def _ensure_session(self) -> str:
        if self.session_id is not None:
            return self.session_id
        row = await Session.create()
        self.session_id = row.id
        self._cached_history_stats = None
        self._cached_model_label = await self._resolve_model_label(row.id)
        return row.id

    async def _build_prompt_input(
            self,
            *,
            session_id: str,
            text: str,
            no_reply: bool,
    ) -> PromptInput:
        model = await self._session_model_or_default(session_id)
        agent = await Session.get_last_user_agent(session_id)
        return PromptInput(
            session_id=session_id,
            model=model,
            agent=agent,
            no_reply=no_reply,
            parts=await resolve_prompt_parts(text),
            mode=AgentMode.TUI,
            source=ChannelSource.TUI,
        )

    async def _run_prompt_flow(self, prompt_input: PromptInput) -> None:
        try:
            await SessionPrompt.prompt(prompt_input)
            while await self._session_has_pending_followup(prompt_input.session_id):
                await SessionPrompt.loop(LoopInput(session_id=prompt_input.session_id))
        finally:
            self._cached_history_stats = None
            self._active_run_task = None

    async def _refresh_transcript_cache(self, session_id: str) -> None:
        stats = await Session.history_stats(session_id)
        if stats == self._cached_history_stats:
            return
        self._cached_history_stats = stats
        row = await Session.get(session_id)
        info = Session.from_row(row) if row is not None else None
        messages = await Session.stream_messages(session_id)
        self._cached_transcript = RuntimeTranscriptMapper.from_messages(
            visible_messages(messages, info.revert if info is not None else None)
        )

    async def _resolve_model_label(self, session_id: str) -> str:
        config = await Session.get_config(session_id)
        return f"{config.model.provider_id}/{config.model.model_id}"

    @staticmethod
    def _default_model_label() -> str:
        project_root = str(Path.cwd())
        provider_id = model_card_manager.default_provider_for_project(project_root)
        model_id = model_card_manager.default_model_for_project(project_root)
        return f"{provider_id}/{model_id}"

    @staticmethod
    async def _session_model_or_default(session_id: str) -> MessageModel:
        try:
            return await Session.get_last_model(session_id)
        except Exception:
            manager = model_card_manager
            card = manager.find_model(manager.default_model, manager.default_provider)
            return MessageModel(provider_id=card.provider_id or "", model_id=card.id)

    @staticmethod
    async def _session_has_pending_followup(session_id: str) -> bool:
        messages = await Session.stream_messages(session_id)
        last_user = None
        last_user_index = -1
        for index, message in enumerate(messages):
            if isinstance(message.info, UserMessage):
                last_user = message.info
                last_user_index = index
        if last_user is None or last_user.variant == "team_message":
            return False
        return not any(
            isinstance(message.info, AssistantMessage)
            and message.info.parent_id == last_user.id
            and bool(message.info.finish)
            and message.info.finish not in {"tool-calls", "unknown"}
            for message in messages[last_user_index + 1:]
        )
