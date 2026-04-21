from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Coroutine, cast

from loguru import logger
from prompt_toolkit import PromptSession
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Group, RenderableType
from rich.live import Live
from rich.padding import Padding
from rich.panel import Panel
from rich.text import Text

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import Reply
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.permission.web_permission_scope import WebPermissionScope
from we0_agent.core.session.message import (
    AssistantMessage,
    ReasoningPart, StepFinishPart, StepStartPart, TextPart, Tokens,
    ToolPart, ToolStateCompleted, ToolStateError, ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.message_access import TokenUsageReader
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.team.message_visibility import TeamMessageVisibility
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.activity_animation import scan_activity_rich_text
from we0_agent.ui.activity_status import (
    ACTIVITY_STATUS_INTERRUPT_HINT,
    ActivityStatus,
    activity_status_label,
    activity_status_frame,
    format_activity_status_head,
    format_activity_status_suffix,
    format_activity_status_text,
    resolve_activity_status,
    task_aware_activity_status,
)
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.console import console, render_assistant_text
from we0_agent.ui.inline_completer import CompletionItem, InlineCompleter
from we0_agent.ui.keyboard import KeyboardListener, KeyEvent, KeyInput
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.prompt import (
    PROMPT_SYMBOL,
    _footer_status_box_fragments,
    _render_footer_box_row,
    _render_footer_status_row,
    format_input_footer_status,
    get_processing_snapshot,
    format_thinking_token_status,
    get_current_prompt_badge,
    get_current_prompt_hint_rich,
    get_thinking_stream_enabled,
    set_processing_paused,
    set_processing_response_tokens,
    set_context_tokens,
    set_thinking_stream_enabled,
)
from we0_agent.ui.question_ui import (
    QuestionSelectionUI,
    TERMINAL_BLOCK_CURSOR,
    blinking_terminal_cursor_text,
)
from we0_agent.ui.tasks.live_preview import has_live_tool_preview, render_live_tool_preview
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot, SessionTaskSummaryStore
from we0_agent.ui.tasks.session_summary_render import render_session_task_summary_rich
from we0_agent.ui.team_panel import TeamPanel, TeamPanelSnapshot, TeamPanelStore
from we0_agent.ui.tool_labels import fallback_tool_label, format_tool_header
from we0_agent.ui.tool_result_preview import ToolResultPreviewFormatter
from we0_agent.ui.transcript import render_teammate_messages

_REASONING_LABEL = "Reasoning…"


@dataclass(frozen=True, slots=True)
class _ContentBlockSnapshot:
    raw_text: str
    done: bool
    is_think: bool
    is_summary: bool


@dataclass(frozen=True, slots=True)
class _ToolBlockSnapshot:
    finished: bool
    result: str | None
    is_error: bool


@dataclass(frozen=True, slots=True)
class _FinalOutputBaseline:
    content: dict[str, _ContentBlockSnapshot]
    tools: dict[str, _ToolBlockSnapshot]
    queued: set[str]
    system: set[str]
    team_notices: set[str]


# ---------------------------------------------------------------------------
# _ContentBlock — LLM 流式文字 / thinking 块
# ---------------------------------------------------------------------------


def _extract_toolbar_tokens(tokens: Tokens | None) -> int:
    return TokenUsageReader.visible_total(tokens)


def _extract_response_tokens(tokens: Tokens | None) -> int:
    return TokenUsageReader.response_total(tokens)





class _ContentBlock:
    def __init__(
            self,
            *,
            message_id: str = "",
            turn_key: str = "",
            is_think: bool = False,
            is_summary: bool = False,
            status_kind: ActivityStatus = "responding",
            started_at: float | None = None,
    ) -> None:
        self.message_id = message_id
        self.turn_key = turn_key or message_id
        self.is_think = is_think
        self.is_summary = is_summary
        self.status_kind = status_kind
        self.done = False  # text-end / reasoning-end 后设为 True
        self.raw_text = ""
        self._started_at = time.monotonic() if started_at is None else started_at
        self._token_count = 0  # 近似值，step-finish 会用真实值覆盖
        self._display_token_count = 0

    def set_token_count(self, count: int) -> None:
        """step-finish 事件触发，用真实 output token 数替换估算值"""
        if count > 0:
            self._token_count = count
            self._display_token_count = max(self._display_token_count, count)

    def set_display_token_count(self, count: int) -> None:
        if count > 0:
            self._display_token_count = count

    @staticmethod
    def _compose_scanned_status(
            label: str,
            elapsed: float,
            *,
            token_direction: str | None = None,
            token_count: int | None = None,
            interrupt_hint: str | None = None,
            frame: str | None = None,
    ) -> Text:
        head = format_activity_status_head(
            label,
            frame=frame or activity_status_frame(),
        )
        suffix = format_activity_status_suffix(
            elapsed,
            token_direction=cast(Any, token_direction),
            token_count=token_count,
            interrupt_hint=interrupt_hint,
        )
        status = scan_activity_rich_text(
            head,
            band=2,
            slope=0,
        )
        if suffix:
            status.append(suffix)
        return status

    def _status_tokens(self) -> tuple[str | None, int | None]:
        snapshot = get_processing_snapshot()
        if snapshot.active and snapshot.response_tokens > 0:
            return "output", snapshot.response_tokens
        if snapshot.active and snapshot.request_tokens > 0:
            return "input", snapshot.request_tokens
        if self._display_token_count > 0:
            return "output", self._display_token_count
        return None, None

    def compose(self, *, show_status: bool = True) -> RenderableType:
        """Live 运行中：优先显示已生成文本；无文本时显示 spinner。"""
        if self.done:
            return self.compose_final()

        elapsed = max(time.monotonic() - self._started_at, 0)
        label = _REASONING_LABEL if self.is_think else activity_status_label(
            resolve_activity_status(
                "compacting" if self.is_summary else None,
                self.status_kind,
            )
        )
        frames = ("·", "✢", "✶", "✽", "✶", "✢", "·")
        frame = frames[int(time.monotonic() * 8) % len(frames)]
        token_direction, token_count = self._status_tokens()
        status_text = format_activity_status_text(
            label,
            elapsed,
            token_direction=cast(Any, token_direction),
            token_count=token_count,
            frame=frame,
        )
        status = Text(status_text, style="grey60")
        if label:
            status = self._compose_scanned_status(
                label,
                elapsed,
                token_direction=token_direction,
                token_count=token_count,
            )

        # Streaming: show partial text immediately instead of waiting for final render.
        if self.raw_text.strip():
            if self.is_think:
                if not show_status:
                    return Text("")
                prefix = Text(f"∴ {label}", style="bold grey70")
                body = Text(self.raw_text, style="grey58 italic")
                return Group(prefix, body, status)
            content = render_assistant_text(self.raw_text, prefix="⏺ ")
            if not show_status:
                return content
            return Group(content, status)

        if self.is_think:
            if not show_status:
                return Text("")
            prefix = Text(f"∴ {label}", style="bold grey70")
            return Group(prefix, status)
        if not show_status:
            return Text("")
        return self._compose_scanned_status(
            label,
            elapsed,
            token_direction=token_direction,
            token_count=token_count,
            frame=frame,
        )

    def compose_final(self) -> RenderableType:
        """完成后渲染 Markdown；think 块用淡色斜体。"""
        if not self.raw_text.strip():
            return Text("")

        if self.is_think:
            # Plain Text styling is more reliable than Markdown style across terminals.
            prefix = Text(f"∴ {_REASONING_LABEL}", style="bold grey70")
            content = Text(self.raw_text, style="grey58 italic")
            return Group(prefix, Padding(content, pad=(0, 0, 0, 0)))
        else:
            content = render_assistant_text(self.raw_text, prefix="⏺ ")

        return content

    def snapshot(self) -> _ContentBlockSnapshot:
        return _ContentBlockSnapshot(
            raw_text=self.raw_text,
            done=self.done,
            is_think=self.is_think,
            is_summary=self.is_summary,
        )


# ---------------------------------------------------------------------------
# _ToolCallBlock — 工具调用
# ---------------------------------------------------------------------------


class _ToolCallBlock:
    def __init__(self, tool_name: str, call_id: str) -> None:
        self.tool_name = tool_name
        self.call_id = call_id
        self._part: ToolPart | None = None
        self._result: str | None = None
        self._is_error = False

    @property
    def finished(self) -> bool:
        return self._result is not None

    @property
    def needs_polling(self) -> bool:
        return self._part is not None and not self.finished and has_live_tool_preview(self._part)

    def update(self, part: ToolPart) -> None:
        self._part = part

    def finish(
            self,
            result: str,
            *,
            is_error: bool = False,
    ) -> None:
        self._result = result
        self._is_error = is_error

    def _get_label(self) -> str:
        if self._part is None:
            return ""
        state = self._part.state
        # 优先用工具自身设置的 title（ctx.tool_metadata），回退到从 input 推断
        title = state.title if isinstance(state, (ToolStateRunning, ToolStateCompleted)) else ""
        return title or fallback_tool_label(self.tool_name, state.input)

    def compose(self) -> RenderableType:
        text = Text()
        label = self._get_label()
        if not self.finished:
            dot_style = "white"
        else:
            dot_style = "red" if self._is_error else "green"
        text.append("⏺ ", style=dot_style)
        text.append(format_tool_header(self.tool_name, label), style="bold white")
        if not self.finished:
            if self._part is not None:
                preview = render_live_tool_preview(
                    self._part,
                    label=label,
                    width=max(console.width - 6, 24),
                )
                if preview is not None:
                    return Group(text, Padding(preview, pad=(0, 0, 0, 2)))
            return text

        output = (self._result or "").strip()
        preview = ToolResultPreviewFormatter.build_preview(self.tool_name, output)
        if not preview.lines:
            return Group(text, Text("  ⎿ Done", style="grey50"))
        rendered: list[RenderableType] = [text]
        for line in preview.lines:
            line_style = "red" if self._is_error else line.style
            rendered.append(Text(f"  ⎿ {line.text}", style=line_style))
        if preview.overflow_count > 0:
            rendered.append(Text(f"  ⎿ … +{preview.overflow_count} more lines", style="grey50"))
        return Group(*rendered)

    def snapshot(self) -> _ToolBlockSnapshot:
        return _ToolBlockSnapshot(
            finished=self.finished,
            result=self._result,
            is_error=self._is_error,
        )


# ---------------------------------------------------------------------------
# _PermissionPanel — 权限确认
# ---------------------------------------------------------------------------


class _PermissionPanel:
    OPTIONS: list[tuple[str, str]] = [
        ("Yes", "once"),
        ("Yes for session", "always"),
        ("No", "reject"),
    ]

    def __init__(
            self,
            call_id: str,
            permission: str,
            patterns: list[str],
            always: list[str] | None = None,
            metadata: dict[str, Any] | None = None,
            message: str | None = None,
    ) -> None:
        self.call_id = call_id
        self.permission = permission
        self.patterns = patterns
        self.always = list(always or patterns)
        self.metadata = metadata or {}
        metadata_message = self.metadata.get("message")
        if isinstance(metadata_message, str) and metadata_message.strip():
            self.message = message or metadata_message
        else:
            self.message = message
        self.selected = 0
        self._inputs: dict[int, str] = {0: "", 2: ""}
        self._editing_input_idx: int | None = None

    def _target_label(self) -> str:
        filepath = self.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            return Path(filepath).name
        if self.patterns:
            first = self.patterns[0].strip()
            if first and first != "*":
                return Path(first).name
        return "this target"

    def _scope_label(self) -> str:
        web_scope = WebPermissionScope.scope_label(self.always)
        if web_scope:
            return web_scope

        filepath = self.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            parent = Path(filepath).parent.name
            if parent:
                return f"{parent}/"

        if self.patterns:
            first = self.patterns[0].strip()
            first = first.lstrip("./")
            if first and first != "*":
                if "/" in first:
                    return f"{first.split('/', 1)[0]}/"
        return "this workspace"

    def _permission_noun(self) -> str:
        noun_map = {
            Constants.PermissionNames.EDIT: "edits",
            Constants.PermissionNames.WRITE: "edits",
            Constants.PermissionNames.READ: "reads",
            Constants.PermissionNames.BASH: "commands",
            Constants.PermissionNames.GLOB: "glob lookups",
            Constants.PermissionNames.GREP: "grep searches",
            Constants.PermissionNames.LSP: "lsp requests",
        }
        return noun_map.get(self.permission, f"{self.permission} requests")

    def _question_line(self) -> str:
        if self.permission in (
                Constants.PermissionNames.EDIT,
                Constants.PermissionNames.WRITE,
        ):
            return f"Do you want to make this edit to {self._target_label()}?"
        if self.permission == Constants.PermissionNames.READ:
            return f"Do you want to allow reading {self._target_label()}?"
        if self.permission == Constants.PermissionNames.BASH:
            return "Do you want to run this command?"
        joined_patterns = ", ".join(self.patterns) if self.patterns else "*"
        return f"Allow {self.permission} for {joined_patterns}?"

    def _requester_line(self) -> str | None:
        requesting_agent_name = self.metadata.get("requesting_agent_name")
        if not isinstance(requesting_agent_name, str) or not requesting_agent_name.strip():
            return None

        requesting_agent_name = requesting_agent_name.strip()
        team_name = self.metadata.get("team_name")
        if isinstance(team_name, str) and team_name.strip():
            return f'Teammate "{requesting_agent_name}" in team "{team_name.strip()}" is requesting permission.'
        return f'Teammate "{requesting_agent_name}" is requesting permission.'

    def _option_labels(self) -> list[str]:
        scope = self._scope_label()
        noun = self._permission_noun()
        allow_all = f"Yes, allow all {noun} in {scope} during this session"
        return [
            self.OPTIONS[0][0],
            allow_all,
            self.OPTIONS[2][0],
        ]

    def _supports_inline_input(self, idx: int) -> bool:
        return idx in self._inputs

    def _option_input(self, idx: int) -> str:
        return self._inputs.get(idx, "")

    def supports_selected_input(self) -> bool:
        return self._supports_inline_input(self.selected)

    def _render_inline_input(self, idx: int, *, focused: bool) -> str:
        typed = self._option_input(idx)
        if focused and self._editing_input_idx == idx:
            return blinking_terminal_cursor_text(f", {typed}")
        if typed:
            return f", {typed}"
        return ""

    def _hint_text(self) -> str:
        if self.is_editing_selected_input():
            return "Type note · Enter finish editing · Esc back"
        if self.supports_selected_input():
            return "↑/↓ navigate · Tab edit note · Enter confirm · Esc reject"
        return "↑/↓ navigate · Enter confirm · Esc reject"

    def _panel_title(self) -> str:
        origin_session_id = self.metadata.get(PermissionScopeResolver.ORIGIN_SESSION_ID_KEY)
        if isinstance(origin_session_id, str) and origin_session_id.strip():
            teammate = teammate_manager.get_teammate(origin_session_id.strip())
            if teammate is not None:
                agent_name = getattr(teammate, "agent_name", None)
                if not isinstance(agent_name, str) or not agent_name.strip():
                    metadata_name = self.metadata.get("requesting_agent_name")
                    if isinstance(metadata_name, str) and metadata_name.strip():
                        agent_name = metadata_name.strip()
                if isinstance(agent_name, str) and agent_name.strip():
                    return f"[cyan]@{agent_name.strip()}[/cyan]"
        return "[cyan]Permission[/cyan]"

    def render(self) -> RenderableType:
        lines: list[RenderableType] = []

        requester_line = self._requester_line()
        if requester_line:
            lines.append(Text(requester_line, style="bold medium_purple1"))
            lines.append(Text(""))

        if self.message:
            lines.append(Text(self.message, style="bold deep_sky_blue1"))
            lines.append(Text(""))

        lines.append(Text(self._question_line()))
        lines.append(Text(""))

        for i, label in enumerate(self._option_labels()):
            focused = i == self.selected
            pointer = "❯" if focused else " "
            label_style = "bold cyan" if focused else "white"
            t = Text()
            t.append(f"{pointer} ", style=label_style)
            t.append(label, style=label_style)
            if self._supports_inline_input(i):
                rendered_inline = self._render_inline_input(i, focused=focused)
                if rendered_inline:
                    t.append(rendered_inline, style="grey50")
            lines.append(t)

        lines.append(Text(""))
        lines.append(Text(self._hint_text(), style="dim"))

        return Panel(
            Group(*lines),
            border_style="grey35",
            title=self._panel_title(),
            title_align="left",
            padding=(0, 1),
        )

    def move_up(self) -> None:
        self._editing_input_idx = None
        self.selected = (self.selected - 1) % len(self.OPTIONS)

    def move_down(self) -> None:
        self._editing_input_idx = None
        self.selected = (self.selected + 1) % len(self.OPTIONS)

    def selected_input(self) -> str:
        return self._inputs.get(self.selected, "")

    def set_selected_input(self, value: str) -> None:
        if not self._supports_inline_input(self.selected):
            return
        self._inputs[self.selected] = value.rstrip("\r\n")

    def begin_selected_input_edit(self) -> None:
        if not self._supports_inline_input(self.selected):
            self._editing_input_idx = None
            return
        self._editing_input_idx = self.selected

    def end_selected_input_edit(self) -> None:
        self._editing_input_idx = None

    def is_editing_selected_input(self) -> bool:
        return self._editing_input_idx == self.selected and self._supports_inline_input(self.selected)

    def append_selected_input_text(self, text: str) -> None:
        if not self.is_editing_selected_input():
            return
        clean = "".join(ch for ch in text if ch.isprintable())
        if not clean:
            return
        self._inputs[self.selected] = self._inputs.get(self.selected, "") + clean

    def pop_selected_input_char(self) -> None:
        if not self.is_editing_selected_input():
            return
        current = self._inputs.get(self.selected, "")
        self._inputs[self.selected] = current[:-1]

    def _selected_message(self, idx: int) -> str | None:
        if not self._supports_inline_input(idx):
            return None
        text = self._inputs.get(idx, "").strip()
        return text or None

    def resolve(self, idx: int | None = None, message: str | None = None) -> tuple[str, str | None]:
        if idx is None:
            idx = self.selected
        _, kind = self.OPTIONS[idx]
        inline_message = self._selected_message(idx)
        if message and message.strip():
            return kind, message.strip()
        return kind, inline_message


# ---------------------------------------------------------------------------
# _QuestionPanel — 问题确认（预留）
# ---------------------------------------------------------------------------


class _QuestionPanel:
    def __init__(self, question: str, choices: list[str]) -> None:
        self.question = question
        self.choices = choices
        self.selected = 0
        self._future: asyncio.Future[str] | None = None

    def _ensure_future(self) -> asyncio.Future[str]:
        if self._future is None:
            self._future = asyncio.get_running_loop().create_future()
        return self._future

    def render(self) -> RenderableType:
        lines: list[RenderableType] = [
            Text.from_markup(f"[cyan]? {self.question}[/cyan]"),
            Text(""),
        ]
        for i, choice in enumerate(self.choices):
            if i == self.selected:
                lines.append(Text(f"→ [{i + 1}] {choice}", style="cyan"))
            else:
                lines.append(Text(f"  [{i + 1}] {choice}", style="grey50"))
        lines.append(Text(""))
        lines.append(Text("  ▲/▼ select  1-9 choose  ↵ confirm", style="dim"))
        return Panel(Group(*lines), border_style="cyan", title="[cyan]Question[/cyan]", title_align="left",
                     padding=(0, 1))

    def move_up(self) -> None:
        self.selected = (self.selected - 1) % len(self.choices)

    def move_down(self) -> None:
        self.selected = (self.selected + 1) % len(self.choices)

    def resolve(self, idx: int | None = None) -> None:
        if idx is None:
            idx = self.selected
        if 0 <= idx < len(self.choices):
            fut = self._ensure_future()
            if not fut.done():
                fut.set_result(self.choices[idx])

    async def wait(self) -> str:
        return await self._ensure_future()


# ---------------------------------------------------------------------------
# 键盘监听上下文管理器
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _keyboard_listener(
        handler: Callable[[KeyboardListener, KeyInput], Awaitable[None]],
):
    listener = KeyboardListener()
    await listener.start()

    async def _loop() -> None:
        while True:
            event = await listener.get()
            try:
                await handler(listener, event)
            except Exception:
                logger.exception("[ui] keyboard handler crashed")

    task = asyncio.create_task(_loop())
    try:
        yield listener
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await listener.stop()


# ---------------------------------------------------------------------------
# LiveView 主类
# ---------------------------------------------------------------------------


class LiveView:
    def __init__(
            self,
            session_id: str,
            cancel_event: asyncio.Event | None = None,
            *,
            interactive_keyboard: bool = True,
            streaming_updates: bool = True,
            queue_user_message_cb: Callable[[str], Awaitable[None]] | None = None,
            command_handler: Callable[[str], Awaitable[str | None]] | None = None,
            btw_handler: Callable[[str, "BtwPanel"], Coroutine[Any, Any, None]] | None = None,
            draft_provider: Callable[[], str] = lambda: "",
            draft_setter: Callable[[str], None] = lambda _text: None,
            session_queue_user_message_cb: Callable[[str, str], Awaitable[None]] | None = None,
            session_command_handler: Callable[[str, str], Awaitable[str | None]] | None = None,
            session_btw_handler: Callable[[str, str, "BtwPanel"], Coroutine[Any, Any, None]] | None = None,
            session_draft_provider: Callable[[str], str] | None = None,
            session_draft_setter: Callable[[str, str], None] | None = None,
            session_switch_cb: Callable[[str], Awaitable[None]] | None = None,
            task_summary_store: SessionTaskSummaryStore | None = None,
            idle_status: ActivityStatus | None = None,
            default_content_status: ActivityStatus = "responding",
            show_thinking_footer: bool = True,
            slash_completions: list[CompletionItem] | None = None,
            file_root: Path | None = None,
            initial_team_notices: list[tuple[str, str]] | None = None,
            auto_exit_on_idle: bool = False,
            delta_final_output: bool = False,
            print_final_render: bool = True,
    ) -> None:
        self._session_id = session_id
        self._cancel_event = cancel_event
        self._auto_exit_on_idle = auto_exit_on_idle
        self._interactive_keyboard = interactive_keyboard
        self._streaming_updates = streaming_updates
        self._queue_user_message_cb = queue_user_message_cb
        self._command_handler = command_handler
        self._btw_handler = btw_handler
        self._session_queue_user_message_cb = session_queue_user_message_cb
        self._session_command_handler = session_command_handler
        self._session_btw_handler = session_btw_handler
        self._session_draft_provider = session_draft_provider
        self._session_draft_setter = session_draft_setter
        self._session_switch_cb = session_switch_cb
        self._draft_provider = draft_provider
        self._draft_setter = draft_setter
        self._input_buffer: str = self._load_draft_for_session(session_id) if interactive_keyboard else ""
        self._input_cursor: int = len(self._input_buffer)
        self._task_summary_store = task_summary_store or SessionTaskSummaryStore()
        self._task_summary_snapshot = SessionTaskSummarySnapshot()
        self._team_panel_store = TeamPanelStore()
        self._team_panel_snapshot = TeamPanelSnapshot()
        self._team_panel_selection_active = False
        self._team_panel_selected_name: str | None = None
        self._queued_blocks: dict[str, str] = {}
        self._system_blocks: dict[str, str] = {}
        self._team_notice_blocks: dict[str, str] = {}

        # 按 part_id 追踪 content blocks（text/reasoning），保持插入顺序
        self._content_blocks: dict[str, _ContentBlock] = {}
        # 当前正在流式写入的 content block id
        self._active_content_id: str | None = None
        self._tool_blocks: dict[str, _ToolCallBlock] = {}
        # 渲染顺序表：元素为
        # ("content", part_id) / ("tool", call_id) / ("queued", queue_id)
        # / ("system", id) / ("team_notice", id)
        self._render_order: list[tuple[str, str]] = []
        # 当前 assistant message id（用于过滤 user message 的 TextPart）
        self._assistant_message_ids: set[str] = set()
        self._summary_message_ids: set[str] = set()
        self._assistant_parent_ids: dict[str, str | None] = {}
        self._team_message_turn_ids: set[str] = set()
        self._assistant_turn_started_at: dict[str, float] = {}
        self._assistant_message_total_tokens: dict[str, int] = {}
        self._assistant_message_response_tokens: dict[str, int] = {}
        self._replay_finished_history = False

        self._permission_panel: _PermissionPanel | None = None
        self._permission_queue: deque[_PermissionPanel] = deque()
        self._question_panel: QuestionSelectionUI | None = None
        self._question_input_buffer: str = ""
        self._btw_panel: BtwPanel | None = None
        self._completer = InlineCompleter(
            slash_items=slash_completions or [],
            file_root=file_root,
        ) if interactive_keyboard else None
        self._idle_status = idle_status
        self._default_content_status = default_content_status
        self._show_thinking_footer = show_thinking_footer
        self._idle_started_at = time.monotonic()
        self._input_frame = InputFrameRenderer(border_style="fg:#9ca3af")

        self._need_recompose = False
        self._pending_idle_exit = False
        self._text_prompt_open = False
        self._un_subs: list[Callable[[], None]] = []
        self._thinking_enabled = get_thinking_stream_enabled()
        self._hydrating_history = False
        self._last_thinking_toggle = 0.0
        self._last_tool_preview_refresh_at = 0.0
        self._last_task_summary_refresh_at = 0.0
        self._last_team_panel_refresh_at = 0.0
        self._delta_final_output = delta_final_output
        self._print_final_render = print_final_render
        self._final_output_baseline: _FinalOutputBaseline | None = None

        for notice_id, text in initial_team_notices or []:
            self._append_team_notice_message(text, notice_id=notice_id)

    def show_btw(self, question: str) -> BtwPanel:
        """
        创建并挂载一个新的 /btw panel。
        返回 BtwPanel 实例，调用方通过它 append_text() / finish() 驱动内容更新。
        """
        panel = BtwPanel(question)
        self._btw_panel = panel
        self._need_recompose = True
        return panel

    def _assistant_turn_start(self, parent_id: str | None) -> float:
        key = (parent_id or "").strip()
        if not key:
            return time.monotonic()
        started_at = self._assistant_turn_started_at.get(key)
        if started_at is None:
            started_at = time.monotonic()
            self._assistant_turn_started_at[key] = started_at
        return started_at

    def _assistant_turn_start_for_message(self, message_id: str) -> float:
        return self._assistant_turn_start(self._assistant_parent_ids.get(message_id))

    @staticmethod
    def _assistant_turn_key(parent_id: str | None, message_id: str | None = None) -> str:
        parent_key = (parent_id or "").strip()
        if parent_key:
            return parent_key
        return (message_id or "").strip()

    def _assistant_turn_key_for_message(self, message_id: str) -> str:
        return self._assistant_turn_key(self._assistant_parent_ids.get(message_id), message_id)

    def _sync_context_tokens(self) -> None:
        set_context_tokens(sum(self._assistant_message_total_tokens.values()))

    def _estimate_message_response_tokens(self, message_id: str) -> int:
        return sum(
            block._token_count
            for block in self._content_blocks.values()
            if block.message_id == message_id
        )

    def _refresh_turn_response_tokens(self, message_id: str, *, publish: bool = True) -> None:
        turn_key = self._assistant_turn_key_for_message(message_id)
        if not turn_key:
            return

        message_ids = [
            candidate_id
            for candidate_id in self._assistant_message_ids
            if self._assistant_turn_key_for_message(candidate_id) == turn_key
        ]
        total = 0
        for candidate_id in message_ids:
            total += self._assistant_message_response_tokens.get(
                candidate_id,
                self._estimate_message_response_tokens(candidate_id),
            )

        for block in self._content_blocks.values():
            if block.turn_key == turn_key:
                block.set_display_token_count(total)

        if publish:
            set_processing_response_tokens(total)

    def _sync_input_draft(self) -> None:
        if self._interactive_keyboard:
            self._store_draft_for_session(self._session_id, self._input_buffer)

    def _sync_question_input_from_panel(self) -> None:
        if self._question_panel is None or not self._question_panel.is_type_option_focused():
            self._question_input_buffer = ""
            return
        self._question_input_buffer = self._question_panel.focused_type_text()

    def _sync_processing_pause_state(self) -> None:
        set_processing_paused(self._question_panel is not None or self._permission_panel is not None)

    @staticmethod
    def _rich_style(style: str) -> str:
        tokens: list[str] = []
        for token in (style or "").split():
            if token.startswith("fg:#"):
                tokens.append(token.replace("fg:#", "#", 1))
            elif token.startswith("bg:#"):
                tokens.append(token.replace("bg:#", "on #", 1))
            elif token == "noreverse":
                continue
            else:
                tokens.append(token)
        return " ".join(tokens)

    @classmethod
    def _formatted_text_to_rich_lines(cls, value: FormattedText) -> list[Text]:
        lines: list[Text] = [Text()]
        for style, fragment, *_ in value:
            parts = str(fragment).split("\n")
            for index, part in enumerate(parts):
                if part:
                    lines[-1].append(part, style=cls._rich_style(style))
                if index != len(parts) - 1:
                    lines.append(Text())
        return lines

    @classmethod
    def _formatted_text_to_renderable(cls, value: FormattedText) -> RenderableType:
        lines = cls._formatted_text_to_rich_lines(value)
        if not lines:
            return Text("")
        if len(lines) == 1:
            return lines[0]
        return Group(*lines)

    def _load_draft_for_session(self, session_id: str) -> str:
        if self._session_draft_provider is not None:
            return self._session_draft_provider(session_id)
        return self._draft_provider()

    def _store_draft_for_session(self, session_id: str, text: str) -> None:
        if self._session_draft_setter is not None:
            self._session_draft_setter(session_id, text)
            return
        self._draft_setter(text)

    async def _prompt_text_input(
            self,
            live: Live,
            listener: KeyboardListener,
            *,
            message: str,
            default: str = "",
            placeholder: str = "",
    ) -> str | None:
        session = PromptSession()

        self._text_prompt_open = True
        await listener.pause()
        live.stop()
        try:
            with patch_stdout(raw=True):
                return await session.prompt_async(
                    message=message,
                    default=Document(text=default, cursor_position=len(default)),
                    placeholder=placeholder or None,
                )
        except (EOFError, KeyboardInterrupt):
            return None
        finally:
            console.clear(home=True)
            live.start(refresh=False)
            live.update(self.compose(), refresh=True)
            await listener.resume()
            self._text_prompt_open = False

    async def _edit_question_input(self, live: Live, listener: KeyboardListener) -> None:
        panel = self._question_panel
        if panel is None or not panel.is_type_option_focused():
            return
        text = await self._prompt_text_input(
            live,
            listener,
            message="Answer: ",
            default=panel.focused_type_text(),
            placeholder="Type something",
        )
        if text is None:
            return
        panel.apply_focused_type_text(text)
        self._sync_question_input_from_panel()
        self._sync_processing_pause_state()
        self._need_recompose = True

    def _set_input_buffer(self, text: str) -> None:
        self._input_buffer = text
        self._input_cursor = len(text)
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

    def _append_input_text(self, text: str) -> None:
        pos = self._input_cursor
        self._input_buffer = self._input_buffer[:pos] + text + self._input_buffer[pos:]
        self._input_cursor = pos + len(text)
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

    def _pop_input_char(self) -> None:
        pos = self._input_cursor
        if pos <= 0 or not self._input_buffer:
            return
        self._input_buffer = self._input_buffer[:pos - 1] + self._input_buffer[pos:]
        self._input_cursor = pos - 1
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

    def _move_input_cursor_left(self) -> None:
        if self._input_cursor > 0:
            self._input_cursor -= 1

    def _move_input_cursor_right(self) -> None:
        if self._input_cursor < len(self._input_buffer):
            self._input_cursor += 1

    def _move_input_cursor_home(self) -> None:
        self._input_cursor = 0

    def _move_input_cursor_end(self) -> None:
        self._input_cursor = len(self._input_buffer)

    def _set_question_input_buffer(self, text: str) -> None:
        self._question_input_buffer = text
        if self._question_panel is not None and self._question_panel.is_type_option_focused():
            self._question_panel.update_focused_type_text(text)

    def _append_question_input_text(self, text: str) -> None:
        self._set_question_input_buffer(self._question_input_buffer + text)

    def _pop_question_input_char(self) -> None:
        if not self._question_input_buffer:
            return
        self._set_question_input_buffer(self._question_input_buffer[:-1])

    def _active_block(self) -> _ContentBlock | None:
        """返回当前正在流式写入的 content block，或最后一个 block"""
        if self._active_content_id and self._active_content_id in self._content_blocks:
            return self._content_blocks[self._active_content_id]
        if self._content_blocks:
            return next(reversed(self._content_blocks.values()))
        return None

    def _build_content_block(
            self,
            *,
            message_id: str,
            is_think: bool,
            is_summary: bool,
            status_kind: ActivityStatus,
            started_at: float | None = None,
    ) -> _ContentBlock:
        return _ContentBlock(
            message_id=message_id,
            turn_key=self._assistant_turn_key_for_message(message_id),
            is_think=is_think,
            is_summary=is_summary,
            status_kind=status_kind,
            started_at=started_at,
        )

    # ── Bus 订阅 ──

    def subscribe(self) -> None:
        self._un_subs.append(
            Bus.subscribe(BusEvents.MessageUpdated, self._on_message_updated)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.MessagePartUpdated, self._on_part_updated)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.MessagePartDelta, self._on_part_delta)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.PermissionAsked, self._on_permission_asked)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.PermissionReplied, self._on_permission_replied)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.QuestionAsked, self._on_question_asked)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.SessionStatus, self._on_session_status)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.SessionError, self._on_session_error)
        )

    def unsubscribe(self) -> None:
        for unsub in self._un_subs:
            unsub()
        self._un_subs.clear()

    # ── Bus 回调 ──

    def _on_message_updated(self, msg: Any) -> None:
        """跟踪 assistant message id，用于过滤 user TextPart；同步 context token 计数"""
        info = msg.payload.info
        if info.session_id != self._session_id:
            return
        if isinstance(info, UserMessage) and info.variant == "team_message":
            self._team_message_turn_ids.add(info.id)
        if isinstance(info, AssistantMessage):
            self._assistant_message_ids.add(info.id)
            self._assistant_parent_ids[info.id] = info.parent_id
            if info.summary or info.mode == "compaction" or info.agent in {"compaction", "summary"}:
                self._summary_message_ids.add(info.id)
            if info.tokens:
                preview_tokens = _extract_toolbar_tokens(info.tokens)
                if preview_tokens > 0:
                    self._assistant_message_total_tokens[info.id] = preview_tokens
                    self._sync_context_tokens()
                response_tokens = _extract_response_tokens(info.tokens)
                if response_tokens > 0:
                    self._assistant_message_response_tokens[info.id] = response_tokens
                    self._refresh_turn_response_tokens(
                        info.id,
                        publish=info.finish is None and not self._hydrating_history,
                    )
            if info.finish is None and not self._should_suppress_assistant_text(info.id):
                placeholder_id = f"__pending__{info.id}"
                if placeholder_id not in self._content_blocks:
                    self._content_blocks[placeholder_id] = self._build_content_block(
                        message_id=info.id,
                        is_think=False,
                        is_summary=info.id in self._summary_message_ids,
                        status_kind=self._default_content_status,
                        started_at=self._assistant_turn_start(info.parent_id),
                    )
                    self._render_order.append(("content", placeholder_id))
                    self._active_content_id = placeholder_id
                    self._need_recompose = True

    @staticmethod
    def _is_team_message_part(part: Any) -> bool:
        return TeamMessageVisibility.is_team_message_part(part)

    def _should_suppress_assistant_text(self, message_id: str) -> bool:
        del message_id
        return False

    def _on_part_updated(self, msg: Any) -> None:
        part = msg.payload.part
        if part.session_id != self._session_id:
            return

        part_id: str = part.id
        message_id: str = part.message_id

        if self._is_team_message_part(part):
            self._team_message_turn_ids.add(message_id)
            if not self._should_render_synthetic_team_message_part():
                return
            self._append_team_notice_message(
                part.text.strip(),
                notice_id=f"team-message-part:{part_id}",
            )
            self._need_recompose = True
            return

        # text/reasoning 只处理 assistant message 的 parts
        if isinstance(part, (TextPart, ReasoningPart)):
            if message_id not in self._assistant_message_ids:
                return
            if self._should_suppress_assistant_text(message_id):
                return

        if isinstance(part, TextPart):
            if part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=False,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    cb._display_token_count = placeholder._display_token_count
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=False,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind=self._default_content_status,
                        started_at=self._assistant_turn_start_for_message(message_id),
                    )
                    self._render_order.append(("content", part_id))
                self._content_blocks[part_id] = cb
                self._active_content_id = part_id
            if part_id in self._content_blocks:
                cb2 = self._content_blocks[part_id]
                if part.text:
                    cb2.raw_text = part.text
                    cb2._token_count = max(1, len(part.text) // 4)
                    cb2.set_display_token_count(cb2._token_count)
                    cb2.done = True
                    self._active_content_id = None
                    self._refresh_turn_response_tokens(
                        message_id,
                        publish=not self._hydrating_history,
                    )
            self._need_recompose = True

        elif isinstance(part, ReasoningPart):
            if part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=True,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    cb._display_token_count = placeholder._display_token_count
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=True,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind="responding",
                        started_at=self._assistant_turn_start_for_message(message_id),
                    )
                    self._render_order.append(("content", part_id))
                self._content_blocks[part_id] = cb
                self._active_content_id = part_id
            if part_id in self._content_blocks:
                cb2 = self._content_blocks[part_id]
                if part.text:
                    cb2.raw_text = part.text
                    cb2._token_count = max(1, len(part.text) // 4)
                    cb2.set_display_token_count(cb2._token_count)
                    cb2.done = True
                    self._active_content_id = None
                    self._refresh_turn_response_tokens(
                        message_id,
                        publish=not self._hydrating_history,
                    )
            self._need_recompose = True

        elif isinstance(part, ToolPart):
            state = part.state
            call_id = part.call_id

            if isinstance(state, ToolStateRunning):
                if call_id not in self._tool_blocks:
                    self._tool_blocks[call_id] = _ToolCallBlock(part.tool, call_id)
                    placeholder_id = f"__pending__{message_id}"
                    inserted = False
                    for i, (kind, key) in enumerate(self._render_order):
                        if kind == "content" and key == placeholder_id:
                            # Keep tool calls before the pending assistant content placeholder.
                            self._render_order.insert(i, ("tool", call_id))
                            inserted = True
                            break
                    if not inserted:
                        self._render_order.append(("tool", call_id))
                self._tool_blocks[call_id].update(part)
                block = self._active_block()
                if block is not None and not block.done and not block.is_think and not block.is_summary:
                    block.status_kind = "processing"
                self._need_recompose = True

            elif isinstance(state, ToolStateCompleted):
                if call_id in self._tool_blocks:
                    self._tool_blocks[call_id].update(part)
                    self._tool_blocks[call_id].finish(state.output or "")
                    self._need_recompose = True

            elif isinstance(state, ToolStateError):
                if call_id in self._tool_blocks:
                    self._tool_blocks[call_id].update(part)
                    self._tool_blocks[call_id].finish(state.error or "", is_error=True)
                    self._need_recompose = True

        elif isinstance(part, StepStartPart):
            self._need_recompose = True

        elif isinstance(part, StepFinishPart):
            response_tokens = _extract_response_tokens(part.tokens)
            block = self._active_block()
            if block is not None:
                if response_tokens:
                    block.set_token_count(response_tokens)
                block.done = True
            self._active_content_id = None
            if part.tokens:
                final_tokens = _extract_toolbar_tokens(part.tokens)
                if final_tokens > 0:
                    self._assistant_message_total_tokens[message_id] = final_tokens
                    self._sync_context_tokens()
                if response_tokens > 0:
                    self._assistant_message_response_tokens[message_id] = response_tokens
            self._refresh_turn_response_tokens(
                message_id,
                publish=not self._hydrating_history,
            )
            self._need_recompose = True

    def _should_render_synthetic_team_message_part(self) -> bool:
        # `team_message` synthetic parts are already session-scoped.
        # Render them consistently for both lead and teammate views.
        return True

    def _on_team_message_sent(self, msg: Any) -> None:
        del msg
        # LiveView renders teammate traffic from injected synthetic `team_message`
        # parts to keep realtime and replayed history on the same code path.
        return

    def _on_team_message_received(self, msg: Any) -> None:
        del msg
        return

    def _on_part_delta(self, msg: Any) -> None:
        # payload: MessagePartDeltaPayload — 所有字段强类型
        p = msg.payload
        if p.session_id != self._session_id:
            return

        field: str = p.field
        delta: str = p.delta
        part_id: str = p.part_id
        message_id: str = p.message_id

        # 只处理 assistant message 的 delta
        if message_id not in self._assistant_message_ids:
            return
        if self._should_suppress_assistant_text(message_id):
            return

        # text / reasoning 增量 → 追加到对应的 content block（只更新文本，不累积 token）
        if field == "text" and delta:
            if self._interactive_keyboard:
                return
            if part_id and part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=False,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    cb._display_token_count = placeholder._display_token_count
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=False,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind=self._default_content_status,
                        started_at=self._assistant_turn_start_for_message(message_id),
                    )
                    self._render_order.append(("content", part_id))
                self._content_blocks[part_id] = cb
            self._active_content_id = part_id or None
            block = self._active_block()
            if block is not None:
                block.raw_text += delta
                block._token_count = max(block._token_count, len(block.raw_text) // 4)
                block.set_display_token_count(block._token_count)
            self._refresh_turn_response_tokens(
                message_id,
                publish=not self._hydrating_history,
            )
            self._need_recompose = True

        elif field == "reasoning" and delta:
            if part_id and part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=True,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    cb._display_token_count = placeholder._display_token_count
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = self._build_content_block(
                        message_id=message_id,
                        is_think=True,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind="responding",
                        started_at=self._assistant_turn_start_for_message(message_id),
                    )
                    self._render_order.append(("content", part_id))
                self._content_blocks[part_id] = cb
            self._active_content_id = part_id or None
            block = self._active_block()
            if block is not None:
                block.raw_text += delta
                block._token_count = max(block._token_count, len(block.raw_text) // 4)
                block.set_display_token_count(block._token_count)
            self._refresh_turn_response_tokens(
                message_id,
                publish=not self._hydrating_history,
            )
            self._need_recompose = True

    def _on_permission_asked(self, msg: Any) -> None:
        # payload: PermissionAskedPayload
        p = msg.payload
        overlay_session_id = self._overlay_target_session_id(self._session_id)
        if p.session_id and self._overlay_target_session_id(p.session_id) != overlay_session_id:
            return
        panel = _PermissionPanel(
            call_id=p.id,
            permission=p.permission,
            patterns=list(p.patterns),
            always=list(p.always),
            metadata=dict(p.metadata or {}),
            message=p.message,
        )
        self._permission_queue.append(panel)
        if self._permission_panel is None:
            self._show_next_permission()
        self._sync_processing_pause_state()

    def _on_permission_replied(self, msg: Any) -> None:
        # payload: PermissionRepliedPayload — cascade 或外部 reply 已解决的请求
        request_id = msg.payload.request_id
        # 从队列中移除
        self._permission_queue = deque(
            panel for panel in self._permission_queue
            if panel.call_id != request_id
        )
        # 如果当前正在显示的 panel 就是被 resolve 的那个，切到下一个
        if self._permission_panel is not None and self._permission_panel.call_id == request_id:
            self._show_next_permission()
        self._sync_processing_pause_state()

    def _on_session_error(self, msg: Any) -> None:
        p = msg.payload
        if p.session_id and p.session_id != self._session_id:
            return
        error = p.error if isinstance(p.error, dict) else {}
        message = error.get("message", "")
        if not isinstance(message, str) or not message.strip():
            message = str(error)
        self._append_error_message(message.strip())
        self._need_recompose = True

    def _on_question_asked(self, msg: Any) -> None:
        # payload: QuestionAskedPayload
        p = msg.payload
        overlay_session_id = self._overlay_target_session_id(self._session_id)
        if p.session_id and self._overlay_target_session_id(p.session_id) != overlay_session_id:
            return

        for q in p.questions:
            logger.debug(f"[question_ui] question={q.question!r} multiSelect={q.multiSelect!r}")
        ui = QuestionSelectionUI(p)
        ui.setup()
        self._question_panel = ui
        self._sync_question_input_from_panel()
        self._sync_processing_pause_state()
        self._need_recompose = True

    def _on_session_status(self, msg: Any) -> None:
        # payload: SessionStatusPayload
        # 监听 session.status，当 status.type == "idle" 时结束
        p = msg.payload
        if p.session_id != self._session_id:
            return
        status: dict = p.status
        if status.get("type") != "idle":
            self._pending_idle_exit = False
            return
        if status.get("type") == "idle" and self._cancel_event is not None:
            # Interactive LiveView may immediately continue into a queued follow-up turn.
            # Defer closing until the owner flow decides the foreground run is truly done.
            if self._interactive_keyboard and not self._auto_exit_on_idle:
                self._pending_idle_exit = True
                self._need_recompose = True
                return
            # btw 面板存在时延迟退出，等用户主动 dismiss 后再结束
            if self._btw_panel is not None and self._btw_panel.is_visible:
                self._pending_idle_exit = True
                self._need_recompose = True
                return
            self._cancel_event.set()

    # ── 渲染 ──

    def _btw_suppresses_content(self) -> bool:
        """btw 面板存在时，抑制已完成 content blocks 的渲染，避免长文本把 btw 挤走。"""
        return self._btw_panel is not None and self._btw_panel.is_visible

    def _should_stream_interactive_reasoning(self) -> bool:
        if not self._interactive_keyboard:
            return True
        info = teammate_manager.get_by_session(self._session_id)
        return info is not None and not info.is_lead

    def _iter_render_blocks(self) -> list[RenderableType]:
        """Streaming 期间渲染工具调用(静态) + 内容块（推理/正文）。"""
        result: list[RenderableType] = []
        seen_content: set[str] = set()
        seen_tools: set[str] = set()
        seen_queued: set[str] = set()
        seen_system: set[str] = set()
        seen_team_notices: set[str] = set()
        suppress_done_content = self._btw_suppresses_content()
        stream_interactive_reasoning = self._should_stream_interactive_reasoning()
        last_block_kind: str | None = None

        def _show_inline_content_status(block: _ContentBlock) -> bool:
            # Interactive mode already has a global footer banner. Showing the
            # inline status for normal assistant text causes duplicated
            # "Responding…" rows before any text arrives.
            return not (self._interactive_keyboard and not block.is_think)

        def _hide_completed_content(block: _ContentBlock) -> bool:
            # When shell owns the final transcript print, keep completed
            # assistant content out of the transient live region so long
            # responses do not appear once in Live and once again in the
            # final scrollback print.
            return self._interactive_keyboard and not self._print_final_render and block.done

        def _append_block(block: RenderableType, *, kind: str) -> None:
            nonlocal last_block_kind
            if result:
                result.append(Text(""))
                if last_block_kind == "tool" and kind != "tool":
                    result.append(Text(""))
                if kind == "team_notice":
                    result.append(Text(""))
            result.append(block)
            last_block_kind = kind

        for kind, key in self._render_order:
            if kind == "tool" and key in self._tool_blocks and key not in seen_tools:
                seen_tools.add(key)
                _append_block(self._tool_blocks[key].compose(), kind="tool")
            elif kind == "content" and key in self._content_blocks and key not in seen_content:
                block = self._content_blocks[key]
                if self._interactive_keyboard and block.is_think and not block.done and not stream_interactive_reasoning:
                    seen_content.add(key)
                    continue
                if block.is_think and not self._thinking_enabled:
                    seen_content.add(key)
                    continue
                if _hide_completed_content(block):
                    seen_content.add(key)
                    continue
                # btw 存在时跳过已完成的 content blocks
                if suppress_done_content and block.done:
                    seen_content.add(key)
                    continue
                seen_content.add(key)
                renderable = self._content_blocks[key].compose(
                    show_status=_show_inline_content_status(block),
                )
                if isinstance(renderable, Text) and not renderable.plain:
                    continue
                _append_block(renderable, kind="content")
            elif kind == "queued" and key in self._queued_blocks and key not in seen_queued:
                seen_queued.add(key)
                _append_block(self._compose_queued_message(self._queued_blocks[key]), kind="queued")
            elif kind == "system" and key in self._system_blocks and key not in seen_system:
                seen_system.add(key)
                _append_block(self._compose_system_message(self._system_blocks[key]), kind="system")
            elif kind == "team_notice" and key in self._team_notice_blocks and key not in seen_team_notices:
                seen_team_notices.add(key)
                _append_block(render_teammate_messages(self._team_notice_blocks[key]), kind="team_notice")

        for part_id, block in self._content_blocks.items():
            if part_id not in seen_content:
                if self._interactive_keyboard and block.is_think and not block.done and not stream_interactive_reasoning:
                    continue
                if block.is_think and not self._thinking_enabled:
                    continue
                if _hide_completed_content(block):
                    continue
                if suppress_done_content and block.done:
                    continue
                renderable = block.compose(show_status=_show_inline_content_status(block))
                if isinstance(renderable, Text) and not renderable.plain:
                    continue
                _append_block(renderable, kind="content")

        for call_id, block in self._tool_blocks.items():
            if call_id not in seen_tools:
                _append_block(block.compose(), kind="tool")

        for queue_id, text in self._queued_blocks.items():
            if queue_id not in seen_queued:
                _append_block(self._compose_queued_message(text), kind="queued")

        for system_id, text in self._system_blocks.items():
            if system_id not in seen_system:
                _append_block(self._compose_system_message(text), kind="system")
        for notice_id, text in self._team_notice_blocks.items():
            if notice_id not in seen_team_notices:
                _append_block(render_teammate_messages(text), kind="team_notice")

        return result

    def _capture_final_output_baseline(self) -> None:
        if not self._delta_final_output:
            self._final_output_baseline = None
            return
        self._final_output_baseline = _FinalOutputBaseline(
            content={key: block.snapshot() for key, block in self._content_blocks.items()},
            tools={key: block.snapshot() for key, block in self._tool_blocks.items()},
            queued=set(self._queued_blocks),
            system=set(self._system_blocks),
            team_notices=set(self._team_notice_blocks),
        )

    def _should_include_content_in_final(self, key: str, block: _ContentBlock) -> bool:
        baseline = self._final_output_baseline
        if baseline is None:
            return True
        previous = baseline.content.get(key)
        if previous is None:
            return True
        return previous != block.snapshot()

    def _should_include_tool_in_final(self, key: str, block: _ToolCallBlock) -> bool:
        baseline = self._final_output_baseline
        if baseline is None:
            return True
        previous = baseline.tools.get(key)
        if previous is None:
            return True
        return previous != block.snapshot()

    def _should_include_simple_block_in_final(self, key: str, *, kind: str) -> bool:
        baseline = self._final_output_baseline
        if baseline is None:
            return True
        if kind == "queued":
            return key not in baseline.queued
        if kind == "system":
            return key not in baseline.system
        return key not in baseline.team_notices

    def _iter_final_blocks(self) -> list[RenderableType]:
        """compose_final 用：渲染内容块 + 静态工具调用结果（非流式）。"""
        result: list[RenderableType] = []
        seen_content: set[str] = set()
        seen_tools: set[str] = set()
        seen_queued: set[str] = set()
        seen_system: set[str] = set()
        seen_team_notices: set[str] = set()
        last_block_kind: str | None = None

        def _append_block(block: RenderableType, *, kind: str) -> None:
            nonlocal last_block_kind
            if result:
                result.append(Text(""))
                if last_block_kind == "tool" and kind != "tool":
                    result.append(Text(""))
                if kind == "team_notice":
                    result.append(Text(""))
            result.append(block)
            last_block_kind = kind

        for kind, key in self._render_order:
            if kind == "content" and key in self._content_blocks and key not in seen_content:
                block = self._content_blocks[key]
                if block.is_think and not self._thinking_enabled:
                    continue
                if not self._should_include_content_in_final(key, block):
                    seen_content.add(key)
                    continue
                seen_content.add(key)
                final = self._content_blocks[key].compose_final()
                if isinstance(final, Text) and not str(final):
                    continue
                _append_block(final, kind="content")
            elif kind == "tool" and key in self._tool_blocks and key not in seen_tools:
                seen_tools.add(key)
                block = self._tool_blocks[key]
                if block.finished and self._should_include_tool_in_final(key, block):
                    _append_block(block.compose(), kind="tool")
            elif kind == "queued" and key in self._queued_blocks and key not in seen_queued:
                if not self._should_include_simple_block_in_final(key, kind="queued"):
                    seen_queued.add(key)
                    continue
                seen_queued.add(key)
                _append_block(self._compose_queued_message(self._queued_blocks[key]), kind="queued")
            elif kind == "system" and key in self._system_blocks and key not in seen_system:
                if not self._should_include_simple_block_in_final(key, kind="system"):
                    seen_system.add(key)
                    continue
                seen_system.add(key)
                _append_block(self._compose_system_message(self._system_blocks[key]), kind="system")
            elif kind == "team_notice" and key in self._team_notice_blocks and key not in seen_team_notices:
                if not self._should_include_simple_block_in_final(key, kind="team_notice"):
                    seen_team_notices.add(key)
                    continue
                seen_team_notices.add(key)
                _append_block(render_teammate_messages(self._team_notice_blocks[key]), kind="team_notice")

        for call_id, block in self._tool_blocks.items():
            if (
                    call_id not in seen_tools
                    and block.finished
                    and self._should_include_tool_in_final(call_id, block)
            ):
                _append_block(block.compose(), kind="tool")

        for queue_id, text in self._queued_blocks.items():
            if queue_id not in seen_queued and self._should_include_simple_block_in_final(queue_id, kind="queued"):
                _append_block(self._compose_queued_message(text), kind="queued")

        for system_id, text in self._system_blocks.items():
            if system_id not in seen_system and self._should_include_simple_block_in_final(system_id, kind="system"):
                _append_block(self._compose_system_message(text), kind="system")
        for notice_id, text in self._team_notice_blocks.items():
            if (
                    notice_id not in seen_team_notices
                    and self._should_include_simple_block_in_final(notice_id, kind="team_notice")
            ):
                _append_block(render_teammate_messages(text), kind="team_notice")

        return result

    def _current_team_session_badge(self) -> tuple[str, str] | None:
        if self._team_panel_snapshot.available:
            badge = TeamPanel.active_session_badge(
                self._team_panel_snapshot,
                active_session_id=self._session_id,
            )
            if badge is not None:
                return badge

        info = teammate_manager.get_by_session(self._session_id)
        if info is None:
            return None
        return (
            f"@{'main' if info.is_lead else info.agent_name}",
            TeamPanel.identity_style(
                info.agent_name,
                color=info.color,
                is_lead=info.is_lead,
                bold=True,
            ),
        )

    def _current_prompt_symbol_style(self) -> str:
        badge = self._current_team_session_badge()
        if badge is not None:
            return self._rich_style(badge[1])
        return "bold #ffffff"

    def _is_team_session(self) -> bool:
        # 用 teammate_manager 内存查询，不依赖异步刷新的 _team_panel_snapshot，避免竞态
        return teammate_manager.get_by_session(self._session_id) is not None

    def _input_frame_renderer(self) -> InputFrameRenderer:
        badge = self._current_team_session_badge()
        if badge is None:
            return self._input_frame
        accent_style = badge[1].replace("bold ", "")
        return InputFrameRenderer(
            border_style=accent_style,
            left_style=self._input_frame._left_style,
            right_style=self._input_frame._right_style,
        )

    def _should_render_team_panel(self) -> bool:
        return (
                self._interactive_keyboard
                and self._question_panel is None
                and self._permission_panel is None
                and TeamPanel.has_expandable_teammates(self._team_panel_snapshot)
                and self._team_panel_selection_active
        )

    def _render_team_panel(self) -> RenderableType:
        if not self._should_render_team_panel():
            return Text("")
        return self._formatted_text_to_renderable(TeamPanel.render(
            self._team_panel_snapshot,
            width=max(console.width - 1, 1),
            selection_active=self._team_panel_selection_active,
            selected_agent_name=self._team_panel_selected_name,
            active_session_id=self._session_id,
        ))

    def _render_team_compact_toolbar(self) -> FormattedText:
        if (
                not self._interactive_keyboard
                or self._question_panel is not None
                or self._permission_panel is not None
                or not TeamPanel.has_expandable_teammates(self._team_panel_snapshot)
                or self._team_panel_selection_active
        ):
            return FormattedText([])
        return TeamPanel.render_compact_content(
            self._team_panel_snapshot,
            active_session_id=self._session_id,
        )

    @staticmethod
    def _overlay_target_session_id(session_id: str | None) -> str | None:
        session_id = (session_id or "").strip()
        if not session_id:
            return None
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is not None and teammate.lead_session_id:
            return teammate.lead_session_id
        return session_id

    def _compose_input_top_block(self, width: int) -> RenderableType:
        team_panel = self._render_team_panel()
        input_top = self._compose_default_input_top_line(width)
        if isinstance(team_panel, Text) and not team_panel.plain:
            return input_top
        return Group(team_panel, input_top)

    def _compose_default_input_top_line(self, width: int) -> RenderableType:
        input_frame = self._input_frame_renderer()
        badge = self._current_team_session_badge()
        if badge is not None:
            return self._formatted_text_to_renderable(input_frame.render_header_line(
                width=width,
                right_text=badge[0],
                right_style=badge[1],
            ))
        return self._formatted_text_to_renderable(input_frame.render_top_border_formatted(width))

    def _compose_input_bottom_toolbar(self, width: int) -> RenderableType:
        input_frame = self._input_frame_renderer()
        badge_style, badge_text = get_current_prompt_badge()
        compact_team_toolbar = self._render_team_compact_toolbar()
        processing_active = get_processing_snapshot().active
        parts: list[RenderableType] = []
        parts.append(self._formatted_text_to_renderable(input_frame.render_top_border_formatted(width)))
        if compact_team_toolbar and not processing_active:
            parts.append(Text(""))
        status_fragments = _footer_status_box_fragments(format_input_footer_status())
        footer_rows: list[tuple[FormattedText, bool]] = []
        if compact_team_toolbar:
            footer_rows.append((compact_team_toolbar, False))
        if badge_text:
            footer_rows.append((FormattedText([(self._rich_style(badge_style), badge_text)]), False))

        if footer_rows:
            first_row, first_box_left = footer_rows[0]
            parts.append(self._formatted_text_to_renderable(_render_footer_status_row(
                width=width,
                left_fragments=first_row,
                right_fragments=status_fragments,
                box_left=first_box_left,
            )))
            for row_fragments, box_left in footer_rows[1:]:
                if box_left:
                    parts.append(self._formatted_text_to_renderable(_render_footer_box_row(
                        width=width,
                        left_fragments=row_fragments,
                    )))
                else:
                    parts.append(self._formatted_text_to_renderable(row_fragments))
        else:
            parts.append(self._formatted_text_to_renderable(_render_footer_status_row(
                width=width,
                right_fragments=status_fragments,
            )))
        return Group(*parts)

    def _compose_input_frame(self, *, active: bool = True) -> RenderableType:
        width = max(console.width - 1, 1)
        prompt = Text(f"{PROMPT_SYMBOL} ", style=self._current_prompt_symbol_style())
        if self._interactive_keyboard:
            buf = self._input_buffer
            pos = min(self._input_cursor, len(buf))
            if buf:
                before = buf[:pos]
                after = buf[pos:]
                if before:
                    prompt.append(before, style="white")
                if active:
                    if after:
                        prompt.append(after[0], style="black on white")
                        if after[1:]:
                            prompt.append(after[1:], style="white")
                    else:
                        prompt.append(TERMINAL_BLOCK_CURSOR, style="grey50")
                else:
                    if after:
                        prompt.append(after, style="white")
            elif active:
                prompt.append(TERMINAL_BLOCK_CURSOR, style="grey50")
        bottom_toolbar = self._compose_input_bottom_toolbar(width)
        return Group(
            self._compose_input_top_block(width),
            prompt,
            bottom_toolbar,
        )

    def _compose_waiting_hint(self, *, align_under_status_text: bool = False) -> RenderableType:
        if self._question_panel is not None or self._permission_panel is not None:
            return Text("")
        style, text = get_current_prompt_hint_rich()
        if not text:
            return Text("")
        prefix = "  " if align_under_status_text else ""
        return Text(f"{prefix}⎿  {text}", style=style or "grey50")

    def _compose_processing_banner(self) -> RenderableType:
        if self._question_panel is not None or self._permission_panel is not None:
            return Text("")
        snapshot = get_processing_snapshot()
        has_task_summary = (
                self._interactive_keyboard
                and self._task_summary_snapshot.total_count > 0
        )
        if not snapshot.active:
            return Text("")
        label = activity_status_label(
            task_aware_activity_status(snapshot.status, has_task_summary=has_task_summary)
        )
        if not label:
            return Text("")

        elapsed = snapshot.elapsed
        token_direction = None
        token_count = None
        if snapshot.response_tokens > 0:
            token_direction = "output"
            token_count = snapshot.response_tokens
        elif snapshot.request_tokens > 0:
            token_direction = "input"
            token_count = snapshot.request_tokens

        return _ContentBlock._compose_scanned_status(
            label,
            elapsed,
            token_direction=token_direction,
            token_count=token_count,
            interrupt_hint=ACTIVITY_STATUS_INTERRUPT_HINT if self._interactive_keyboard else None,
        )

    def _compose_task_summary(self) -> RenderableType:
        if (
                not self._interactive_keyboard
                or self._task_summary_snapshot.total_count <= 0
                or not get_processing_snapshot().active
                or self._permission_panel is not None
                or self._question_panel is not None
        ):
            return Text("")
        return render_session_task_summary_rich(
            self._task_summary_snapshot,
            width=max(console.width - 1, 1),
        )

    def _compose_footer(self, *, has_body_content: bool = False) -> RenderableType:
        parts: list[RenderableType] = []
        summary = self._compose_task_summary()
        has_summary = not (isinstance(summary, Text) and not summary.plain)
        status = self._compose_processing_banner()
        has_status = not (isinstance(status, Text) and not status.plain)
        hint = (
            self._compose_waiting_hint(align_under_status_text=has_status)
            if self._should_render_input_frame() and not has_summary
            else Text("")
        )
        has_hint = not (isinstance(hint, Text) and not hint.plain)
        if has_status or has_summary or has_hint:
            parts.append(Text(""))
        if has_status:
            parts.append(status)
        if has_summary:
            parts.append(summary)
            parts.append(Text(""))
        elif has_hint:
            parts.append(hint)
            parts.append(Text(""))

        if self._should_render_input_frame():
            needs_gap_before_input = has_body_content or has_summary or has_hint
            if (
                    needs_gap_before_input
                    and (not parts or not (isinstance(parts[-1], Text) and not parts[-1].plain))
            ):
                parts.append(Text(""))
            if self._btw_panel is not None and self._btw_panel.is_visible:
                options = console.options.update(width=max(console.width - 1, 1), height=None)
                reserved = Group(*parts) if parts else Text("")
                reserved_height = len(
                    console.render_lines(reserved, options=options, pad=False, new_lines=False)
                )
                panel_height = max(console.height - reserved_height, 4)
                parts.append(self._btw_panel.render(max_height=panel_height))
            elif self._question_panel is not None:
                parts.append(self._question_panel.render())
            elif self._permission_panel is not None:
                parts.append(self._permission_panel.render())
            elif self._should_render_live_input_frame():
                parts.append(
                    self._compose_input_frame(active=True)
                )
                if self._completer is not None:
                    completions = self._completer.render()
                    if completions is not None:
                        parts.append(completions)
            else:
                parts.append(Text(""))
        else:
            parts.append(self._thinking_footer())
        return Group(*parts)

    async def _refresh_task_summary(self) -> None:
        if not self._interactive_keyboard:
            self._task_summary_snapshot = SessionTaskSummarySnapshot()
            return
        self._task_summary_snapshot = await self._task_summary_store.refresh(self._session_id)

    async def _refresh_team_panel(self) -> None:
        if not self._interactive_keyboard:
            self._clear_team_panel()
            return
        self._team_panel_snapshot = await self._team_panel_store.refresh(self._session_id)
        if not self._team_panel_snapshot.available:
            self._clear_team_panel()
            return
        self._ensure_team_panel_selection()

    def _clear_team_panel(self) -> None:
        self._team_panel_snapshot = TeamPanelSnapshot()
        self._team_panel_selection_active = False
        self._team_panel_selected_name = None

    async def _deleted_teammate_fallback_session_id(
            self,
            previous_snapshot: TeamPanelSnapshot,
    ) -> str | None:
        session_id = (self._session_id or "").strip()
        if not session_id:
            return None
        current_active = TeamPanel.active_member(self._team_panel_snapshot, session_id)
        if current_active is not None and current_active.session_id == session_id:
            return None

        previous_active = TeamPanel.active_member(previous_snapshot, session_id)
        if previous_active is None or previous_active.session_id != session_id or previous_active.is_lead:
            return None

        for member in previous_snapshot.members:
            if member.is_lead and member.session_id and member.session_id != session_id:
                return member.session_id

        row = await Session.get(session_id)
        parent_id = str(row.parent_id or "").strip() if row is not None else ""
        return parent_id or None

    async def _maybe_switch_from_deleted_teammate(
            self,
            previous_snapshot: TeamPanelSnapshot,
    ) -> bool:
        target_session_id = await self._deleted_teammate_fallback_session_id(previous_snapshot)
        if not target_session_id:
            return False
        await self._switch_live_session(target_session_id)
        return True

    def _ensure_team_panel_selection(self) -> None:
        if not self._team_panel_snapshot.available:
            self._team_panel_selected_name = None
            return
        selection_keys = TeamPanel.selection_keys(
            self._team_panel_snapshot,
            active_session_id=self._session_id,
        )
        if self._team_panel_selected_name not in selection_keys:
            self._team_panel_selected_name = TeamPanel.default_selection_key(
                self._team_panel_snapshot,
                active_session_id=self._session_id,
            )

    def _can_expand_team_panel_with_down(self) -> bool:
        return (
                self._interactive_keyboard
                and TeamPanel.has_expandable_teammates(self._team_panel_snapshot)
                and not self._team_panel_selection_active
                and self._permission_panel is None
                and not self._input_buffer
                and not (self._completer is not None and self._completer.is_active)
        )

    def _open_team_panel_selection(self) -> bool:
        if not self._team_panel_snapshot.available:
            return False
        if self._team_panel_selection_active:
            return False
        self._team_panel_selection_active = True
        self._ensure_team_panel_selection()
        return True

    def _move_team_panel_selection(self, delta: int) -> None:
        selection_keys = TeamPanel.selection_keys(
            self._team_panel_snapshot,
            active_session_id=self._session_id,
        )
        if not selection_keys:
            return
        current = self._team_panel_selected_name or selection_keys[0]
        try:
            current_index = selection_keys.index(current)
        except ValueError:
            current_index = 0
        next_index = max(0, min(len(selection_keys) - 1, current_index + delta))
        self._team_panel_selected_name = selection_keys[next_index]

    def _selected_team_panel_member(self):
        return TeamPanel.selected_member(self._team_panel_snapshot, self._team_panel_selected_name)

    def _reset_session_view_state(self) -> None:
        self._flush_content()
        self._flush_finished_tools()
        self._queued_blocks.clear()
        self._system_blocks.clear()
        self._team_notice_blocks.clear()
        self._render_order.clear()
        self._assistant_message_ids.clear()
        self._summary_message_ids.clear()
        self._assistant_message_total_tokens.clear()
        self._team_panel_selection_active = False
        self._team_panel_selected_name = None
        self._permission_queue.clear()
        self._permission_panel = None
        self._question_panel = None
        self._question_input_buffer = ""
        self._pending_idle_exit = False
        self._idle_started_at = time.monotonic()
        self._final_output_baseline = None
        self._sync_context_tokens()
        self._sync_processing_pause_state()

    async def _switch_live_session(self, session_id: str) -> bool:
        target_session_id = (session_id or "").strip()
        if not target_session_id:
            return False

        if target_session_id == self._session_id:
            self._team_panel_selection_active = False
            self._team_panel_selected_name = None
            self._need_recompose = True
            return True

        self._sync_input_draft()
        self._session_id = target_session_id
        self._set_input_buffer(self._load_draft_for_session(target_session_id))
        self._reset_session_view_state()
        if self._session_switch_cb is not None:
            await self._session_switch_cb(target_session_id)
        previous_replay_finished = self._replay_finished_history
        self._replay_finished_history = True
        try:
            await self._hydrate_history()
        finally:
            self._replay_finished_history = previous_replay_finished
        await self._refresh_task_summary()
        await self._refresh_team_panel()
        self._capture_final_output_baseline()
        self._need_recompose = True
        return True

    async def _activate_team_panel_selection(self) -> bool:
        if self._team_panel_selected_name == TeamPanel.HIDE_SELECTION:
            self._team_panel_selection_active = False
            self._team_panel_selected_name = None
            self._need_recompose = True
            return True

        member = self._selected_team_panel_member()
        if member is None or not member.session_id:
            return False

        await self._switch_live_session(member.session_id)
        return True

    def _should_render_input_frame(self) -> bool:
        return self._interactive_keyboard

    def _should_render_live_input_frame(self) -> bool:
        return (
                self._interactive_keyboard
                and self._permission_panel is None
                and self._question_panel is None
        )

    @staticmethod
    def _compose_queued_message(text: str) -> RenderableType:
        lines = text.splitlines() or [""]
        if len(lines) == 1:
            return Text(f"› {lines[0]}", style="grey85 on grey35")
        chunks: list[RenderableType] = []
        for idx, line in enumerate(lines):
            prefix = "› " if idx == 0 else "  "
            chunks.append(Text(prefix + line, style="grey85 on grey35"))
        return Group(*chunks)

    @staticmethod
    def _compose_system_message(text: str) -> RenderableType:
        if text.startswith("\x00error\x00"):
            error_text = text[len("\x00error\x00"):]
            return Text(f"Error: {error_text}", style="bold red")
        lines = text.splitlines() or [""]
        if len(lines) == 1:
            return Text(f"Note: {lines[0]}", style="grey60")
        chunks: list[RenderableType] = []
        for idx, line in enumerate(lines):
            prefix = "Note: " if idx == 0 else "      "
            chunks.append(Text(prefix + line, style="grey60"))
        return Group(*chunks)

    def _append_system_message(self, text: str) -> None:
        value = text.strip()
        if not value:
            return
        block_id = f"system:{time.monotonic_ns()}"
        self._system_blocks[block_id] = value
        self._render_order.append(("system", block_id))

    def _append_error_message(self, text: str) -> None:
        value = text.strip()
        if not value:
            return
        # 复用 system_blocks 通道，但用特殊前缀标记为 error
        block_id = f"system:error:{time.monotonic_ns()}"
        self._system_blocks[block_id] = f"\x00error\x00{value}"
        self._render_order.append(("system", block_id))

    def _append_team_notice_message(self, text: str, *, notice_id: str | None = None) -> None:
        value = text.strip()
        if not value:
            return
        block_id = notice_id or f"team-notice:{time.monotonic_ns()}"
        self._team_notice_blocks[block_id] = value
        if ("team_notice", block_id) not in self._render_order:
            self._render_order.append(("team_notice", block_id))

    def rendered_team_notice_part_ids(self) -> list[str]:
        part_ids: list[str] = []
        for notice_id in self._team_notice_blocks:
            if notice_id.startswith("team-message-part:"):
                normalized = notice_id.removeprefix("team-message-part:").strip()
                if normalized:
                    part_ids.append(normalized)
        return part_ids

    def _request_interrupt(self, event: KeyInput) -> bool:
        if self._cancel_event is None:
            return False
        if event == "CtrlC":
            SessionPrompt.cancel(self._session_id)
            # Keep interactive LiveView open until the processor persists the
            # interrupted-turn marker, otherwise the final frame can miss it.
            if not self._interactive_keyboard:
                self._cancel_event.set()
            return True
        if event != KeyEvent.ESCAPE:
            return False
        # ESC 优先清除 input buffer，buffer 空时才中断
        if self._interactive_keyboard and (
                self._session_queue_user_message_cb is not None
                or self._queue_user_message_cb is not None
        ) and self._input_buffer:
            self._set_input_buffer("")
            self._need_recompose = True
            return True
        # auto_exit_on_idle 模式（team watch）：idle 时 ESC 直接退出 view
        if self._auto_exit_on_idle and self._pending_idle_exit:
            self._cancel_event.set()
            return True
        SessionPrompt.cancel(self._session_id)
        if not self._interactive_keyboard:
            self._cancel_event.set()
        return True

    def _compose_idle_status(self) -> RenderableType:
        if self._idle_status is None:
            return Text("")
        label = activity_status_label(self._idle_status)
        if not label:
            return Text("")
        elapsed = max(time.monotonic() - self._idle_started_at, 0)
        snapshot = get_processing_snapshot()
        token_direction = None
        token_count = None
        if snapshot.active and snapshot.response_tokens > 0:
            token_direction = "output"
            token_count = snapshot.response_tokens
        elif snapshot.active and snapshot.request_tokens > 0:
            token_direction = "input"
            token_count = snapshot.request_tokens
        return _ContentBlock._compose_scanned_status(
            label,
            elapsed,
            token_direction=token_direction,
            token_count=token_count,
        )

    def compose(self) -> RenderableType:
        blocks = self._iter_render_blocks()

        if blocks:
            body = Group(Text(""), *blocks)
        elif not self._interactive_keyboard:
            body = self._compose_idle_status()
        else:
            body = Text("")

        if not self._interactive_keyboard:
            if self._show_thinking_footer:
                return Group(body, Text(""), self._thinking_footer())
            return Group(body)

        return Group(body, self._compose_footer(has_body_content=bool(blocks)))

    def compose_final(self) -> RenderableType:
        """Live 退出前调用，用最终内容替换 spinner"""
        blocks = self._iter_final_blocks()
        if blocks:
            blocks.insert(0, Text(""))
            blocks.append(Text(""))
        if not blocks:
            blocks.append(Text(""))

        if not self._interactive_keyboard and self._show_thinking_footer:
            blocks.append(Text(""))
            blocks.append(self._thinking_footer())

        return Group(*blocks)

    def _thinking_footer(self) -> RenderableType:
        return Text(format_thinking_token_status(), style="grey50")

    def _flush_content(self) -> None:
        self._content_blocks.clear()
        self._active_content_id = None
        self._assistant_parent_ids.clear()
        self._team_message_turn_ids.clear()
        self._assistant_turn_started_at.clear()
        self._assistant_message_response_tokens.clear()

    def _flush_finished_tools(self) -> None:
        self._tool_blocks.clear()

    def cleanup(self) -> None:
        self._flush_content()
        self._flush_finished_tools()
        self._queued_blocks.clear()
        self._system_blocks.clear()
        self._team_notice_blocks.clear()
        self._render_order.clear()
        self._assistant_message_ids.clear()
        self._summary_message_ids.clear()
        self._assistant_message_total_tokens.clear()

    # ── 权限面板管理 ──

    def _show_next_permission(self) -> None:
        if not self._permission_queue:
            self._permission_panel = None
            self._sync_processing_pause_state()
            self._need_recompose = True
            return
        self._permission_panel = self._permission_queue.popleft()
        self._sync_processing_pause_state()
        self._need_recompose = True

    async def submit_permission(self, idx: int | None = None, *, message: str | None = None) -> None:
        if self._permission_panel is None:
            return
        panel = self._permission_panel
        reply, feedback = panel.resolve(idx, message=message)
        await PermissionNext.reply(
            request_id=panel.call_id,
            reply=cast(Reply, reply),
            message=feedback,
        )
        if reply == "reject":
            self._permission_queue.clear()
            self._permission_panel = None
            self._sync_processing_pause_state()
            self._need_recompose = True
            return
        if self._permission_panel is panel:
            self._show_next_permission()

    async def _handle_permission_panel_key(self, event: KeyInput) -> None:
        panel = self._permission_panel
        if panel is None:
            return

        match event:
            case KeyEvent.UP:
                panel.move_up()
                self._need_recompose = True
            case KeyEvent.DOWN:
                panel.move_down()
                self._need_recompose = True
            case KeyEvent.ENTER:
                if panel.is_editing_selected_input():
                    panel.end_selected_input_edit()
                    self._need_recompose = True
                else:
                    await self.submit_permission()
            case KeyEvent.TAB:
                if panel.supports_selected_input():
                    panel.begin_selected_input_edit()
                    self._need_recompose = True
            case KeyEvent.ESCAPE:
                if panel.is_editing_selected_input():
                    panel.end_selected_input_edit()
                    self._need_recompose = True
                else:
                    await self.submit_permission(2)
            case KeyEvent.BACKSPACE if panel.is_editing_selected_input():
                panel.pop_selected_input_char()
                self._need_recompose = True
            case KeyEvent.SPACE if panel.is_editing_selected_input():
                panel.append_selected_input_text(" ")
                self._need_recompose = True
            case KeyEvent.NUM_1 if panel.is_editing_selected_input():
                panel.append_selected_input_text("1")
                self._need_recompose = True
            case KeyEvent.NUM_2 if panel.is_editing_selected_input():
                panel.append_selected_input_text("2")
                self._need_recompose = True
            case KeyEvent.NUM_3 if panel.is_editing_selected_input():
                panel.append_selected_input_text("3")
                self._need_recompose = True
            case KeyEvent.NUM_4 if panel.is_editing_selected_input():
                panel.append_selected_input_text("4")
                self._need_recompose = True
            case KeyEvent.NUM_5 if panel.is_editing_selected_input():
                panel.append_selected_input_text("5")
                self._need_recompose = True
            case _ if (
                    panel.is_editing_selected_input()
                    and isinstance(event, str)
                    and not event.startswith("Ctrl")
                    and event.isprintable()
            ):
                panel.append_selected_input_text(event)
                self._need_recompose = True
            case _:
                return

    async def _handle_question_panel_key(
            self,
            live: Live,
            listener: KeyboardListener,
            event: KeyInput,
    ) -> bool:
        panel = self._question_panel
        if panel is None:
            return False

        if panel.needs_external_text_prompt(event):
            await self._edit_question_input(live, listener)
            if self._question_panel is not None:
                self._sync_question_input_from_panel()
            self._sync_processing_pause_state()
            self._need_recompose = True
            return True

        still_active = panel.handle_key(event)
        if not still_active:
            self._question_panel = None
            self._question_input_buffer = ""
        else:
            self._sync_question_input_from_panel()
        self._sync_processing_pause_state()
        self._need_recompose = True
        return True

    def submit_question(self, idx: int | None = None) -> None:
        if self._question_panel is None:
            return
        _ = idx
        still_active = self._question_panel.handle_key(KeyEvent.ENTER)
        if not still_active:
            self._question_panel = None
            self._question_input_buffer = ""
        else:
            self._sync_question_input_from_panel()
        self._sync_processing_pause_state()
        self._need_recompose = True

    # ── 主循环 ──

    async def _render_loop(self, live: Live, listener: KeyboardListener | None = None) -> None:
        while self._cancel_event is None or not self._cancel_event.is_set():
            await asyncio.sleep(0.05)
            if self._text_prompt_open:
                continue
            self._sync_processing_pause_state()
            if self._interactive_keyboard:
                now = time.monotonic()
                if now - self._last_task_summary_refresh_at >= 0.25:
                    self._last_task_summary_refresh_at = now
                    previous = self._task_summary_snapshot
                    await self._refresh_task_summary()
                    if self._task_summary_snapshot != previous:
                        self._need_recompose = True
                if now - self._last_team_panel_refresh_at >= 0.25:
                    self._last_team_panel_refresh_at = now
                    previous_team = self._team_panel_snapshot
                    previous_selected = self._team_panel_selected_name
                    previous_active = self._team_panel_selection_active
                    await self._refresh_team_panel()
                    if await self._maybe_switch_from_deleted_teammate(previous_team):
                        self._need_recompose = True
                        continue
                    # team 刚上线时立即刷新 task summary（消除注册时序延迟）
                    if (
                            self._team_panel_snapshot.available
                            and not previous_team.available
                            and self._task_summary_snapshot.total_count <= 0
                    ):
                        await self._refresh_task_summary()
                    if (
                            self._team_panel_snapshot != previous_team
                            or self._team_panel_selected_name != previous_selected
                            or self._team_panel_selection_active != previous_active
                    ):
                        self._need_recompose = True
            should_refresh = self._need_recompose
            # Interactive mode keeps animated spinner smooth (content blocks + processing banner).
            if self._interactive_keyboard and (
                    self._has_active_content_animation() or get_processing_snapshot().active
            ):
                should_refresh = True
            if not self._interactive_keyboard and (
                    self._idle_status is not None
                    or self._has_active_content_animation()
            ):
                should_refresh = True
            # question / permission / btw panel 需要持续刷新（等待用户交互或 spinner 动画）
            if self._question_panel is not None or self._permission_panel is not None:
                should_refresh = True
            if self._btw_panel is not None and self._btw_panel.is_visible:
                should_refresh = True
            if self._has_live_tool_preview():
                now = time.monotonic()
                if now - self._last_tool_preview_refresh_at >= 0.25:
                    should_refresh = True
                    self._last_tool_preview_refresh_at = now
            if should_refresh:
                live.update(self.compose(), refresh=True)
                self._need_recompose = False

    def _has_live_tool_preview(self) -> bool:
        return any(block.needs_polling for block in self._tool_blocks.values())

    def _has_active_content_animation(self) -> bool:
        if self._active_content_id is not None:
            return True
        return any(not block.done for block in self._content_blocks.values())

    async def _hydrate_history(self) -> None:
        history = await Session.stream_messages(self._session_id)
        unfinished_message_ids: list[str] = []
        unfinished_parent_ids = {
            item.info.parent_id
            for item in history
            if (
                    isinstance(item.info, AssistantMessage)
                    and item.info.finish is None
                    and bool(item.info.parent_id)
            )
        }
        self._hydrating_history = True
        try:
            for item in history:
                self._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=item.info)))
                replayed_team_part_ids: set[str] = set()
                should_replay_team_parts = (
                        self._replay_finished_history
                        or item.info.id in unfinished_parent_ids
                )
                if should_replay_team_parts:
                    for part in item.parts:
                        if not self._is_team_message_part(part):
                            continue
                        replayed_team_part_ids.add(part.id)
                        self._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=part)))
                if not isinstance(item.info, AssistantMessage):
                    continue
                if item.info.finish is not None and not self._replay_finished_history:
                    continue
                if item.info.finish is None:
                    unfinished_message_ids.append(item.info.id)
                for part in item.parts:
                    if part.id in replayed_team_part_ids:
                        continue
                    self._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=part)))
        finally:
            self._hydrating_history = False
        if unfinished_message_ids:
            self._refresh_turn_response_tokens(unfinished_message_ids[-1], publish=True)
        if history:
            self._need_recompose = True

    async def _load_initial_view_state(self) -> None:
        await self._hydrate_history()
        await self._refresh_task_summary()
        await self._refresh_team_panel()
        self._capture_final_output_baseline()

    async def run(self) -> None:
        self.subscribe()
        try:
            if not self._streaming_updates:
                await self._load_initial_view_state()
                while self._cancel_event is None or not self._cancel_event.is_set():
                    await asyncio.sleep(0.05)
                console.print(self.compose_final())
                return

            refresh_rate = 6 if (self._interactive_keyboard or self._idle_status is not None) else 3
            final_render: RenderableType | None = None
            with Live(
                    self.compose(),
                    console=console,
                    refresh_per_second=refresh_rate,
                    transient=True,
                    # "visible" leaks old frames once the renderable grows past the
                    # terminal viewport, which shows up as duplicated tool/result
                    # blocks after the run finishes. Crop during live updates and
                    # rely on the explicit final print below for the full transcript.
                    vertical_overflow="crop",
            ) as live:
                await self._load_initial_view_state()
                if self._need_recompose:
                    live.update(self.compose(), refresh=True)
                    self._need_recompose = False

                async def keyboard_handler(_listener: KeyboardListener, event: KeyInput) -> None:
                    # /btw panel：ESC 优先 dismiss btw，不影响主流程
                    if self._btw_panel is not None and self._btw_panel.is_visible:
                        if self._btw_panel.is_answered:
                            if event == KeyEvent.UP:
                                if self._btw_panel.scroll_up():
                                    live.update(self.compose(), refresh=True)
                                return
                            if event == KeyEvent.DOWN:
                                if self._btw_panel.scroll_down(
                                        viewport_height=self._btw_panel.last_viewport_height
                                ):
                                    live.update(self.compose(), refresh=True)
                                return
                            # answered 状态：Space / Enter / Escape 都可关闭
                            if event in (KeyEvent.SPACE, KeyEvent.ENTER, KeyEvent.ESCAPE):
                                self._btw_panel.handle_dismiss()
                                self._btw_panel = None
                                # 主流程已结束但因 btw 延迟了退出，现在补发
                                if self._pending_idle_exit and self._cancel_event is not None:
                                    self._cancel_event.set()
                                    return
                                live.update(self.compose(), refresh=True)
                                return
                        elif event == KeyEvent.ESCAPE:
                            # answering 状态：ESC 取消 btw（不取消主流程）
                            self._btw_panel = None
                            if self._pending_idle_exit and self._cancel_event is not None:
                                self._cancel_event.set()
                                return
                            live.update(self.compose(), refresh=True)
                            return

                    if self._question_panel is not None:
                        await self._handle_question_panel_key(live, _listener, event)
                        if self._need_recompose:
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                        return

                    # 权限面板
                    if self._permission_panel is not None:
                        await self._handle_permission_panel_key(event)
                        if self._need_recompose:
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                        return

                    # 运行中用户消息队列：直接将输入写入当前 session（no_reply 路径）
                    if event == "CtrlT":
                        self._thinking_enabled = not self._thinking_enabled
                        set_thinking_stream_enabled(self._thinking_enabled)
                        await Session.set_thinking_enabled(self._session_id, self._thinking_enabled)
                        self._need_recompose = True
                        live.update(self.compose(), refresh=True)
                        return

                    if self._team_panel_selection_active:
                        if event == KeyEvent.UP:
                            self._move_team_panel_selection(-1)
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.DOWN:
                            self._move_team_panel_selection(1)
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.ENTER:
                            await self._activate_team_panel_selection()
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.ESCAPE:
                            self._team_panel_selection_active = False
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return

                    if self._team_panel_snapshot.available:
                        if event == KeyEvent.DOWN and self._can_expand_team_panel_with_down():
                            if self._open_team_panel_selection():
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                        if event == KeyEvent.SHIFT_DOWN:
                            if not self._open_team_panel_selection():
                                self._move_team_panel_selection(1)
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.SHIFT_UP and self._team_panel_selection_active:
                            self._move_team_panel_selection(-1)
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return

                    # inline 补全激活时拦截方向键/Tab/Esc
                    if self._completer is not None and self._completer.is_active:
                        if event == KeyEvent.UP:
                            self._completer.move_up()
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.DOWN:
                            self._completer.move_down()
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.TAB:
                            accepted = self._completer.accept()
                            if accepted is not None:
                                self._set_input_buffer(accepted)
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return
                        if event == KeyEvent.ESCAPE:
                            self._completer.dismiss()
                            self._need_recompose = True
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                            return

                    if self._interactive_keyboard and (
                            self._session_queue_user_message_cb is not None
                            or self._queue_user_message_cb is not None
                    ):
                        match event:
                            case KeyEvent.ENTER:
                                draft = self._input_buffer
                                text = draft.strip()
                                if text:
                                    # /btw 拦截：不走 queue，直接发起旁路提问
                                    if (
                                            (self._session_btw_handler is not None or self._btw_handler is not None)
                                            and text.lower().startswith("/btw")
                                    ):
                                        question = text[4:].strip()
                                        self._set_input_buffer("")
                                        panel = self.show_btw(question)
                                        live.update(self.compose(), refresh=True)
                                        if self._session_btw_handler is not None:
                                            asyncio.create_task(
                                                self._session_btw_handler(self._session_id, question, panel))
                                        elif self._btw_handler is not None:
                                            asyncio.create_task(self._btw_handler(question, panel))
                                        return
                                    if self._session_command_handler is not None:
                                        message = await self._session_command_handler(self._session_id, text)
                                        if message is not None:
                                            self._set_input_buffer("")
                                            self._append_system_message(message)
                                            self._need_recompose = True
                                            live.update(self.compose(), refresh=True)
                                            self._need_recompose = False
                                            return
                                    elif self._command_handler is not None:
                                        message = await self._command_handler(text)
                                        if message is not None:
                                            self._set_input_buffer("")
                                            self._append_system_message(message)
                                            self._need_recompose = True
                                            live.update(self.compose(), refresh=True)
                                            self._need_recompose = False
                                            return
                                    self._set_input_buffer("")
                                    queue_id = f"queued:{time.monotonic_ns()}"
                                    self._queued_blocks[queue_id] = text
                                    self._render_order.append(("queued", queue_id))
                                    try:
                                        if self._session_queue_user_message_cb is not None:
                                            await self._session_queue_user_message_cb(self._session_id, text)
                                        elif self._queue_user_message_cb is not None:
                                            await self._queue_user_message_cb(text)
                                    except Exception:
                                        self._queued_blocks.pop(queue_id, None)
                                        self._render_order = [
                                            item for item in self._render_order
                                            if item != ("queued", queue_id)
                                        ]
                                        self._set_input_buffer(draft)
                                        self._need_recompose = True
                                        live.update(self.compose(), refresh=True)
                                        self._need_recompose = False
                                        raise
                                    self._need_recompose = True
                                    live.update(self.compose(), refresh=True)
                                    self._need_recompose = False
                                    return
                            case KeyEvent.LEFT:
                                self._move_input_cursor_left()
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.RIGHT:
                                self._move_input_cursor_right()
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.CTRL_A:
                                self._move_input_cursor_home()
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.CTRL_E:
                                self._move_input_cursor_end()
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.BACKSPACE:
                                if self._input_buffer:
                                    self._pop_input_char()
                                    self._need_recompose = True
                                    live.update(self.compose(), refresh=True)
                                    self._need_recompose = False
                                    return
                            case KeyEvent.SPACE:
                                self._append_input_text(" ")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.NUM_1:
                                self._append_input_text("1")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.NUM_2:
                                self._append_input_text("2")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.NUM_3:
                                self._append_input_text("3")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.NUM_4:
                                self._append_input_text("4")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case KeyEvent.NUM_5:
                                self._append_input_text("5")
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return
                            case _ if isinstance(event, str):
                                self._append_input_text(event)
                                self._need_recompose = True
                                live.update(self.compose(), refresh=True)
                                self._need_recompose = False
                                return

                    if self._request_interrupt(event):
                        return

                    if self._need_recompose:
                        live.update(self.compose(), refresh=True)
                        self._need_recompose = False

                if self._interactive_keyboard:
                    async with _keyboard_listener(keyboard_handler) as listener:
                        await self._render_loop(live, listener)
                else:
                    await self._render_loop(live)

                # Leave the live region transient, then print the final frame as
                # normal terminal output after exit. This prevents stale live
                # banners from lingering above the restored prompt UI.
                final_render = self.compose_final()

            if final_render is not None and self._print_final_render:
                console.print(final_render)

        finally:
            self.unsubscribe()
            self.cleanup()


async def live_session(session_id: str, cancel_event: asyncio.Event) -> None:
    view = LiveView(session_id=session_id, cancel_event=cancel_event)
    await view.run()
