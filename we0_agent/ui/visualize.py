from __future__ import annotations

import asyncio
import json
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Coroutine, cast

from loguru import logger
from prompt_toolkit import PromptSession
from prompt_toolkit.document import Document
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Group, RenderableType
from rich.live import Live
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.segment import Segment, Segments
from rich.text import Text

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import Reply
from we0_agent.ui.tool_labels import fallback_tool_label
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.session.message import (
    AssistantMessage,
    ReasoningPart, StepFinishPart, StepStartPart, TextPart,
    ToolPart, ToolStateCompleted, ToolStateError, ToolStateRunning,
)
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.ui.activity_status import (
    ActivityStatus,
    activity_status_label,
    resolve_activity_status,
)
from we0_agent.ui.console import console
from we0_agent.ui.keyboard import KeyboardListener, KeyEvent, KeyInput
from we0_agent.ui.prompt import (
    PROMPT_SYMBOL,
    format_thinking_token_status,
    get_current_prompt_badge,
    get_current_prompt_hint_rich,
    get_current_model_label,
    get_thinking_stream_enabled,
    set_context_tokens,
    set_thinking_stream_enabled,
)
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.inline_completer import CompletionItem, InlineCompleter
from we0_agent.ui.question_ui import (
    QuestionSelectionUI,
    TERMINAL_BLOCK_CURSOR,
)
from we0_agent.ui.tasks.live_preview import has_live_tool_preview, render_live_tool_preview
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot, SessionTaskSummaryStore
from we0_agent.ui.tasks.session_summary_render import render_session_task_summary_rich


# ---------------------------------------------------------------------------
# _ContentBlock — LLM 流式文字 / thinking 块
# ---------------------------------------------------------------------------


def _extract_toolbar_tokens(tokens: Any) -> int:
    if tokens is None:
        return 0
    total = getattr(tokens, "total", None)
    if isinstance(total, (int, float)) and total > 0:
        return int(total)

    input_tokens = int(getattr(tokens, "input", 0) or 0)
    output_tokens = int(getattr(tokens, "output", 0) or 0)
    reasoning_tokens = int(getattr(tokens, "reasoning", 0) or 0)
    cache = getattr(tokens, "cache", None)
    cache_read = int(getattr(cache, "read", 0) or 0) if cache is not None else 0
    cache_write = int(getattr(cache, "write", 0) or 0) if cache is not None else 0
    return input_tokens + output_tokens + reasoning_tokens + cache_read + cache_write


def _render_with_sticky_footer(
        body: RenderableType,
        footer: RenderableType,
        *,
        width: int,
        height: int,
        render_console: Any,
) -> RenderableType:
    options = render_console.options.update(width=max(width, 1), height=None)
    footer_lines = render_console.render_lines(footer, options=options, pad=False, new_lines=False)
    body_lines = render_console.render_lines(body, options=options, pad=False, new_lines=False)

    available_body_height = max(height - len(footer_lines), 0)
    if available_body_height > 0:
        body_lines = body_lines[-available_body_height:]
    else:
        body_lines = []

    merged_lines = [*body_lines, *footer_lines]
    if not merged_lines:
        return Text("")

    segments: list[Segment] = []
    for idx, line in enumerate(merged_lines):
        segments.extend(line)
        if idx != len(merged_lines) - 1:
            segments.append(Segment.line())
    return Segments(segments)


class _ContentBlock:
    def __init__(
            self,
            *,
            is_think: bool = False,
            is_summary: bool = False,
            status_kind: ActivityStatus = "responding",
            started_at: float | None = None,
    ) -> None:
        self.is_think = is_think
        self.is_summary = is_summary
        self.status_kind = status_kind
        self.done = False  # text-end / reasoning-end 后设为 True
        self.raw_text = ""
        self._started_at = time.monotonic() if started_at is None else started_at
        self._token_count = 0  # 近似值，step-finish 会用真实值覆盖

    def set_token_count(self, count: int) -> None:
        """step-finish 事件触发，用真实 output token 数替换估算值"""
        if count > 0:
            self._token_count = count

    @staticmethod
    def _scan_text_with_yellow(
            text: str,
            *,
            speed: float = 18.0,
            band: int = 2,
            slope: int = 0,
    ) -> Text:
        """Red base with a yellow moving scan band."""
        lines = text.splitlines(keepends=True)
        max_width = max((len(line.rstrip("\n")) for line in lines), default=0)
        if max_width <= 0:
            return Text(text, style="bold red")

        phase = int(time.monotonic() * speed) % (max_width + band * 2 + 1)
        center_base = phase - band

        rendered = Text()
        for line_idx, line in enumerate(lines):
            has_newline = line.endswith("\n")
            core = line[:-1] if has_newline else line
            center = center_base + line_idx * slope
            for col_idx, ch in enumerate(core):
                dist = abs(col_idx - center)
                if dist <= 0.5:
                    style = "bold bright_yellow"
                elif dist <= 1.5:
                    style = "bold yellow"
                elif dist <= band:
                    style = "bold bright_red"
                else:
                    style = "bold red"
                rendered.append(ch, style=style)
            if has_newline:
                rendered.append("\n")
        return rendered

    @staticmethod
    def _compose_scanned_label_status(frame: str, label: str, elapsed: int) -> Text:
        status = Text()
        status.append(f"{frame} ", style="grey60")
        status.append_text(_ContentBlock._scan_text_with_yellow(label, speed=20.0, band=2, slope=0))
        status.append(f" ({elapsed}s)", style="grey60")
        return status

    def compose(self) -> RenderableType:
        """Live 运行中：优先显示已生成文本；无文本时显示 spinner。"""
        if self.done:
            return self.compose_final()

        elapsed = int(time.monotonic() - self._started_at)
        activity = resolve_activity_status(
            "compacting" if self.is_summary else None,
            "thinking" if self.is_think else None,
            self.status_kind,
        )
        label = activity_status_label(activity)
        frames = ("·", "✢", "✶", "✽", "✶", "✢", "·")
        frame = frames[int(time.monotonic() * 8) % len(frames)]
        status_text = f"{frame} {label} ({elapsed}s)"
        status = Text(status_text, style="grey60")
        if label:
            status = self._compose_scanned_label_status(frame, label, elapsed)

        # Streaming: show partial text immediately instead of waiting for final render.
        if self.raw_text.strip():
            if self.is_think:
                prefix = Text(f"∴ {label}", style="bold grey70")
                body = Text(self.raw_text, style="grey58 italic")
                return Group(prefix, body)
            content = Markdown("⏺ " + self.raw_text)
            return Group(content, status)

        if self.is_think:
            prefix = Text(f"∴ {label}", style="bold grey70")
            return Group(prefix, status)
        return self._scan_text_with_yellow(f" {status_text}", speed=16.0, band=2, slope=0)

    def compose_final(self) -> RenderableType:
        """完成后渲染 Markdown；think 块用淡色斜体。"""
        if not self.raw_text.strip():
            return Text("")

        if self.is_think:
            # Plain Text styling is more reliable than Markdown style across terminals.
            activity = resolve_activity_status(
                "compacting" if self.is_summary else None,
                "thinking" if self.is_think else None,
                self.status_kind,
            )
            prefix = Text(f"∴ {activity_status_label(activity)}", style="bold grey70")
            content = Text(self.raw_text, style="grey58 italic")
            return Group(prefix, Padding(content, pad=(0, 0, 0, 0)))
        else:
            # Add ⏺ symbol before markdown text
            # 直接修改 markdown 文本,让 ⏺ 和内容在同一行
            prefixed_text = "⏺ " + self.raw_text
            md = Markdown(prefixed_text)
            content = md

        return content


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

    def finish(self, result: str, *, is_error: bool = False) -> None:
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
        text.append(self.tool_name, style="bold white")
        if label:
            text.append(f"({label})", style="grey50")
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
        if not output or output == "(no output)":
            return Group(text, Text("  ⎿ Done", style="grey50"))

        lines = [ln for ln in output.splitlines() if ln.strip()]
        if not lines:
            return Group(text, Text("  ⎿ Done", style="grey50"))

        max_lines = 4
        preview = lines[:max_lines]
        rendered: list[RenderableType] = [text]
        line_style = "red" if self._is_error else "grey50"
        for ln in preview:
            short = ln if len(ln) <= 120 else (ln[:119] + "…")
            rendered.append(Text(f"  ⎿ {short}", style=line_style))
        if len(lines) > max_lines:
            rendered.append(Text(f"  ⎿ … +{len(lines) - max_lines} more lines", style="grey50"))
        return Group(*rendered)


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
            metadata: dict[str, Any] | None = None,
            message: str | None = None,
    ) -> None:
        self.call_id = call_id
        self.permission = permission
        self.patterns = patterns
        self.metadata = metadata or {}
        metadata_message = self.metadata.get("message")
        if isinstance(metadata_message, str) and metadata_message.strip():
            self.message = message or metadata_message
        else:
            self.message = message
        self.selected = 0
        self._inputs: dict[int, str] = {0: "", 2: ""}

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
        filepath = self.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            parent = Path(filepath).parent.name
            if parent:
                return f"{parent}/"

        if self.patterns:
            first = self.patterns[0].strip().lstrip("./")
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
        if typed:
            return typed
        if focused:
            return "[Tab to add note]"
        return ""

    def render(self) -> RenderableType:
        lines: list[RenderableType] = []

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
            t.append(f"{pointer} {i + 1}. ", style=label_style)
            t.append(label, style=label_style)
            if self._supports_inline_input(i):
                rendered_inline = self._render_inline_input(i, focused=focused)
                if rendered_inline:
                    t.append(" ", style=label_style)
                    t.append(rendered_inline, style="grey50")
            lines.append(t)

        lines.append(Text(""))
        lines.append(Text("Tab edit note for Yes/No · Enter confirm · ↑/↓ navigate · Esc cancel", style="dim"))

        return Group(*lines)

    def move_up(self) -> None:
        self.selected = (self.selected - 1) % len(self.OPTIONS)

    def move_down(self) -> None:
        self.selected = (self.selected + 1) % len(self.OPTIONS)

    def selected_input(self) -> str:
        return self._inputs.get(self.selected, "")

    def set_selected_input(self, value: str) -> None:
        if not self._supports_inline_input(self.selected):
            return
        self._inputs[self.selected] = value.rstrip("\r\n")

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
            task_summary_store: SessionTaskSummaryStore | None = None,
            idle_status: ActivityStatus | None = None,
            default_content_status: ActivityStatus = "responding",
            show_thinking_footer: bool = True,
            slash_completions: list[CompletionItem] | None = None,
            file_root: Path | None = None,
    ) -> None:
        self._session_id = session_id
        self._cancel_event = cancel_event
        self._interactive_keyboard = interactive_keyboard
        self._streaming_updates = streaming_updates
        self._queue_user_message_cb = queue_user_message_cb
        self._command_handler = command_handler
        self._btw_handler = btw_handler
        self._draft_setter = draft_setter
        self._input_buffer: str = draft_provider() if interactive_keyboard else ""
        self._task_summary_store = task_summary_store or SessionTaskSummaryStore()
        self._task_summary_snapshot = SessionTaskSummarySnapshot()
        self._queued_blocks: dict[str, str] = {}
        self._system_blocks: dict[str, str] = {}

        # 按 part_id 追踪 content blocks（text/reasoning），保持插入顺序
        self._content_blocks: dict[str, _ContentBlock] = {}
        # 当前正在流式写入的 content block id
        self._active_content_id: str | None = None
        self._tool_blocks: dict[str, _ToolCallBlock] = {}
        # 渲染顺序表：元素为 ("content", part_id) / ("tool", call_id) / ("queued", queue_id) / ("system", id)
        self._render_order: list[tuple[str, str]] = []
        # 当前 assistant message id（用于过滤 user message 的 TextPart）
        self._assistant_message_ids: set[str] = set()
        self._summary_message_ids: set[str] = set()
        self._assistant_parent_ids: dict[str, str | None] = {}
        self._assistant_turn_started_at: dict[str, float] = {}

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

        self._need_recompose = False
        self._pending_idle_exit = False
        self._text_prompt_open = False
        self._un_subs: list[Callable[[], None]] = []
        self._thinking_enabled = get_thinking_stream_enabled()
        self._last_thinking_toggle = 0.0
        self._last_tool_preview_refresh_at = 0.0
        self._last_task_summary_refresh_at = 0.0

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

    async def _edit_permission_note(self, live: Live, listener: KeyboardListener) -> None:
        panel = self._permission_panel
        if panel is None or not panel.supports_selected_input():
            return
        text = await self._prompt_text_input(
            live,
            listener,
            message="Note: ",
            default=panel.selected_input(),
            placeholder="Optional note",
        )
        if text is None:
            return
        panel.set_selected_input(text)
        self._need_recompose = True

    def _sync_input_draft(self) -> None:
        if self._interactive_keyboard:
            self._draft_setter(self._input_buffer)

    def _sync_question_input_from_panel(self) -> None:
        if self._question_panel is None or not self._question_panel.is_type_option_focused():
            self._question_input_buffer = ""
            return
        self._question_input_buffer = self._question_panel.focused_type_text()

    def _set_input_buffer(self, text: str) -> None:
        self._input_buffer = text
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

    def _append_input_text(self, text: str) -> None:
        self._input_buffer += text
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

    def _pop_input_char(self) -> None:
        if not self._input_buffer:
            return
        self._input_buffer = self._input_buffer[:-1]
        self._sync_input_draft()
        if self._completer is not None:
            self._completer.update(self._input_buffer)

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

    # ── Bus 订阅 ──

    def subscribe(self) -> None:
        # ── DEBUG: 把所有事件原样 dump 到 JSONL，方便离线分析流结构 ──
        _dump_path = os.path.expanduser("~/.we0_bus_events.jsonl")
        _dump_file = open(_dump_path, "a", encoding="utf-8")  # noqa: SIM115

        def _make_dumper(event_type: str):
            def _dump(msg: Any) -> None:
                try:
                    payload = msg.payload
                    # pydantic model → dict；普通 dict 直接用
                    if hasattr(payload, "model_dump"):
                        data = payload.model_dump(mode="json")
                    elif hasattr(payload, "__dict__"):
                        data = payload.__dict__
                    else:
                        data = {}
                    _dump_file.write(json.dumps({"event": event_type, "data": data}, ensure_ascii=False) + "\n")
                    _dump_file.flush()
                except Exception:
                    pass

            return _dump

        _events_to_dump = [
            (BusEvents.MessageUpdated, "MessageUpdated"),
            (BusEvents.MessagePartUpdated, "MessagePartUpdated"),
            (BusEvents.MessagePartDelta, "MessagePartDelta"),
            (BusEvents.SessionStatus, "SessionStatus"),
        ]
        for ev, name in _events_to_dump:
            self._un_subs.append(Bus.subscribe(ev, _make_dumper(name)))

        def _close_dump(_msg: Any = None) -> None:
            _dump_file.close()

        self._un_subs.append(Bus.subscribe(BusEvents.SessionStatus, _close_dump))
        # ── END DEBUG ──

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
            Bus.subscribe(BusEvents.QuestionAsked, self._on_question_asked)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.SessionStatus, self._on_session_status)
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
        if isinstance(info, AssistantMessage):
            self._assistant_message_ids.add(info.id)
            self._assistant_parent_ids[info.id] = info.parent_id
            if info.summary or info.mode == "compaction" or info.agent in {"compaction", "summary"}:
                self._summary_message_ids.add(info.id)
            if info.tokens:
                preview_tokens = _extract_toolbar_tokens(info.tokens)
                if preview_tokens > 0:
                    set_context_tokens(preview_tokens)
            if info.finish is None:
                placeholder_id = f"__pending__{info.id}"
                if placeholder_id not in self._content_blocks:
                    self._content_blocks[placeholder_id] = _ContentBlock(
                        is_think=False,
                        is_summary=info.id in self._summary_message_ids,
                        status_kind=self._default_content_status,
                        started_at=self._assistant_turn_start(info.parent_id),
                    )
                    self._render_order.append(("content", placeholder_id))
                    self._active_content_id = placeholder_id
                    self._need_recompose = True

    def _on_part_updated(self, msg: Any) -> None:
        part = msg.payload.part
        if part.session_id != self._session_id:
            return

        part_id: str = part.id
        message_id: str = part.message_id

        # text/reasoning 只处理 assistant message 的 parts
        if isinstance(part, (TextPart, ReasoningPart)):
            if message_id not in self._assistant_message_ids:
                return

        if isinstance(part, TextPart):
            if part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = _ContentBlock(
                        is_think=False,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = _ContentBlock(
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
                    cb2.done = True
                    self._active_content_id = None
            self._need_recompose = True

        elif isinstance(part, ReasoningPart):
            if part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = _ContentBlock(
                        is_think=True,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = _ContentBlock(
                        is_think=True,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind="thinking",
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
                    cb2.done = True
                    self._active_content_id = None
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
            output_tokens = part.tokens.output if part.tokens else 0
            block = self._active_block()
            if block is not None:
                if output_tokens:
                    block.set_token_count(output_tokens)
                block.done = True
            self._active_content_id = None
            if part.tokens:
                final_tokens = _extract_toolbar_tokens(part.tokens)
                if final_tokens > 0:
                    set_context_tokens(final_tokens)
            self._need_recompose = True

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

        # text / reasoning 增量 → 追加到对应的 content block（只更新文本，不累积 token）
        if field == "text" and delta:
            if part_id and part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = _ContentBlock(
                        is_think=False,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = _ContentBlock(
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
            self._need_recompose = True

        elif field == "reasoning" and delta:
            if part_id and part_id not in self._content_blocks:
                placeholder_id = f"__pending__{message_id}"
                if placeholder_id in self._content_blocks:
                    placeholder = self._content_blocks.pop(placeholder_id)
                    cb = _ContentBlock(
                        is_think=True,
                        is_summary=placeholder.is_summary,
                        status_kind=placeholder.status_kind,
                    )
                    cb._started_at = placeholder._started_at
                    for i, (k, v) in enumerate(self._render_order):
                        if k == "content" and v == placeholder_id:
                            self._render_order[i] = ("content", part_id)
                            break
                else:
                    cb = _ContentBlock(
                        is_think=True,
                        is_summary=message_id in self._summary_message_ids,
                        status_kind="thinking",
                        started_at=self._assistant_turn_start_for_message(message_id),
                    )
                    self._render_order.append(("content", part_id))
                self._content_blocks[part_id] = cb
            self._active_content_id = part_id or None
            block = self._active_block()
            if block is not None:
                block.raw_text += delta
                block._token_count = max(block._token_count, len(block.raw_text) // 4)
            self._need_recompose = True

    def _on_permission_asked(self, msg: Any) -> None:
        # payload: PermissionAskedPayload
        p = msg.payload
        if p.session_id and p.session_id != self._session_id:
            return
        panel = _PermissionPanel(
            call_id=p.id,
            permission=p.permission,
            patterns=list(p.patterns),
            metadata=dict(p.metadata or {}),
            message=p.message,
        )
        self._permission_queue.append(panel)
        if self._permission_panel is None:
            self._show_next_permission()

    def _on_question_asked(self, msg: Any) -> None:
        # payload: QuestionAskedPayload
        p = msg.payload
        if p.session_id and p.session_id != self._session_id:
            return

        for q in p.questions:
            logger.debug(f"[question_ui] question={q.question!r} multiSelect={q.multiSelect!r}")
        ui = QuestionSelectionUI(p)
        ui.setup()
        self._question_panel = ui
        self._sync_question_input_from_panel()
        self._need_recompose = True

    def _on_session_status(self, msg: Any) -> None:
        # payload: SessionStatusPayload
        # 监听 session.status，当 status.type == "idle" 时结束
        p = msg.payload
        if p.session_id != self._session_id:
            return
        status: dict = p.status
        if status.get("type") == "idle" and self._cancel_event is not None:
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

    def _iter_render_blocks(self) -> list[RenderableType]:
        """Streaming 期间渲染工具调用(静态) + 内容块（推理/正文）。"""
        result: list[RenderableType] = []
        seen_content: set[str] = set()
        seen_tools: set[str] = set()
        seen_queued: set[str] = set()
        seen_system: set[str] = set()
        suppress_done_content = self._btw_suppresses_content()

        def _append_block(block: RenderableType, *, is_tool: bool) -> None:
            if result:
                result.append(Text(""))
            result.append(block)

        for kind, key in self._render_order:
            if kind == "tool" and key in self._tool_blocks and key not in seen_tools:
                seen_tools.add(key)
                _append_block(self._tool_blocks[key].compose(), is_tool=True)
            elif kind == "content" and key in self._content_blocks and key not in seen_content:
                block = self._content_blocks[key]
                if block.is_think and not self._thinking_enabled:
                    continue
                # btw 存在时跳过已完成的 content blocks
                if suppress_done_content and block.done:
                    seen_content.add(key)
                    continue
                seen_content.add(key)
                _append_block(self._content_blocks[key].compose(), is_tool=False)
            elif kind == "queued" and key in self._queued_blocks and key not in seen_queued:
                seen_queued.add(key)
                _append_block(self._compose_queued_message(self._queued_blocks[key]), is_tool=False)
            elif kind == "system" and key in self._system_blocks and key not in seen_system:
                seen_system.add(key)
                _append_block(self._compose_system_message(self._system_blocks[key]), is_tool=False)

        for part_id, block in self._content_blocks.items():
            if part_id not in seen_content:
                if suppress_done_content and block.done:
                    continue
                _append_block(block.compose(), is_tool=False)

        for call_id, block in self._tool_blocks.items():
            if call_id not in seen_tools:
                _append_block(block.compose(), is_tool=True)

        for queue_id, text in self._queued_blocks.items():
            if queue_id not in seen_queued:
                _append_block(self._compose_queued_message(text), is_tool=False)

        for system_id, text in self._system_blocks.items():
            if system_id not in seen_system:
                _append_block(self._compose_system_message(text), is_tool=False)

        return result

    def _iter_final_blocks(self) -> list[RenderableType]:
        """compose_final 用：渲染内容块 + 静态工具调用结果（非流式）。"""
        result: list[RenderableType] = []
        seen_content: set[str] = set()
        seen_tools: set[str] = set()
        seen_queued: set[str] = set()
        seen_system: set[str] = set()

        def _append_block(block: RenderableType, *, is_tool: bool) -> None:
            if result:
                result.append(Text(""))
            result.append(block)

        for kind, key in self._render_order:
            if kind == "content" and key in self._content_blocks and key not in seen_content:
                block = self._content_blocks[key]
                if block.is_think and not self._thinking_enabled:
                    continue
                seen_content.add(key)
                final = self._content_blocks[key].compose_final()
                if isinstance(final, Text) and not str(final):
                    continue
                _append_block(final, is_tool=False)
            elif kind == "tool" and key in self._tool_blocks and key not in seen_tools:
                seen_tools.add(key)
                block = self._tool_blocks[key]
                if block.finished:
                    _append_block(block.compose(), is_tool=True)
            elif kind == "queued" and key in self._queued_blocks and key not in seen_queued:
                seen_queued.add(key)
                _append_block(self._compose_queued_message(self._queued_blocks[key]), is_tool=False)
            elif kind == "system" and key in self._system_blocks and key not in seen_system:
                seen_system.add(key)
                _append_block(self._compose_system_message(self._system_blocks[key]), is_tool=False)

        for call_id, block in self._tool_blocks.items():
            if call_id not in seen_tools and block.finished:
                _append_block(block.compose(), is_tool=True)

        for queue_id, text in self._queued_blocks.items():
            if queue_id not in seen_queued:
                _append_block(self._compose_queued_message(text), is_tool=False)

        for system_id, text in self._system_blocks.items():
            if system_id not in seen_system:
                _append_block(self._compose_system_message(text), is_tool=False)

        return result

    def _compose_input_frame(self, *, active: bool = True) -> RenderableType:
        """Render a fixed input frame placeholder while generation is running."""
        width = max(console.width - 1, 1)
        token_text = format_thinking_token_status()
        badge_style, badge_text = get_current_prompt_badge()
        border = "─"
        gap = 2
        bottom_border_width = max(width - gap - len(token_text), 1)
        prompt_text = self._input_buffer
        model_text = f"model: {get_current_model_label()}" if get_current_model_label() else ""
        model_gap = 2 if model_text else 0

        top = Text(border * max(width - len(model_text) - model_gap, 1), style="grey35")
        if model_text:
            top.append(" " * model_gap)
            top.append(model_text, style="bold #7dd3fc")
        prompt = Text(f"{PROMPT_SYMBOL} ", style="bold white")
        if self._interactive_keyboard:
            if prompt_text:
                prompt.append(prompt_text, style="white")
            if active:
                prompt.append(TERMINAL_BLOCK_CURSOR, style="grey50")
        bottom = Text(border * bottom_border_width, style="grey35")
        bottom.append(" " * gap)
        bottom.append(token_text, style="grey50")
        parts: list[RenderableType] = [top, prompt, bottom]
        if badge_text:
            parts.append(Text(badge_text, style=badge_style or ""))
        return Group(*parts)

    def _compose_waiting_hint(self) -> RenderableType:
        if self._question_panel is not None or self._permission_panel is not None:
            return Text("")
        style, text = get_current_prompt_hint_rich()
        if not text:
            return Text("")
        return Text(f"⎿  {text}", style=style or "grey50")

    def _compose_task_summary(self) -> RenderableType:
        if not self._interactive_keyboard or self._task_summary_snapshot.total_count <= 0:
            return Text("")
        return render_session_task_summary_rich(
            self._task_summary_snapshot,
            width=max(console.width - 1, 1),
        )

    def _compose_footer(self) -> RenderableType:
        parts: list[RenderableType] = []
        summary = self._compose_task_summary()
        has_summary = not (isinstance(summary, Text) and not summary.plain)
        if has_summary:
            parts.append(summary)
            parts.append(Text(""))

        if self._should_render_input_frame():
            hint = self._compose_waiting_hint() if not has_summary else Text("")
            parts.append(hint)
            parts.append(Text(""))
            # btw 面板：在 tips 和输入框之间
            if self._btw_panel is not None and self._btw_panel.is_visible:
                parts.append(self._btw_panel.render())
            # 输入框
            parts.append(self._compose_input_frame(active=self._question_panel is None))
            # inline 补全候选列表：输入框下方
            if self._completer is not None:
                completions = self._completer.render()
                if completions is not None:
                    parts.append(completions)
        else:
            parts.append(self._thinking_footer())
        return Group(*parts)

    async def _refresh_task_summary(self) -> None:
        if not self._interactive_keyboard:
            self._task_summary_snapshot = SessionTaskSummarySnapshot()
            return
        self._task_summary_snapshot = await self._task_summary_store.refresh(self._session_id)

    def _should_render_input_frame(self) -> bool:
        if self._permission_panel is not None:
            return False
        return self._interactive_keyboard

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

    def _compose_idle_status(self) -> RenderableType:
        if self._idle_status is None:
            return Text("")
        label = activity_status_label(self._idle_status)
        if not label:
            return Text("")
        elapsed = int(max(time.monotonic() - self._idle_started_at, 0))
        frames = ("·", "✢", "✶", "✽", "✶", "✢", "·")
        frame = frames[int(time.monotonic() * 8) % len(frames)]
        if self._idle_status in {"thinking", "compacting"}:
            return _ContentBlock._compose_scanned_label_status(frame, label, elapsed)
        return Text(f"{frame} {label} ({elapsed}s)", style="grey60")

    def compose(self) -> RenderableType:
        blocks = self._iter_render_blocks()

        if self._question_panel is not None:
            if blocks:
                blocks.append(Text(""))
            blocks.append(self._question_panel.render())

        if self._permission_panel is not None:
            if blocks:
                blocks.append(Text(""))
            blocks.append(self._permission_panel.render())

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

        return _render_with_sticky_footer(
            body,
            self._compose_footer(),
            width=max(console.width - 1, 1),
            height=max(console.height, 1),
            render_console=console,
        )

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
        self._assistant_turn_started_at.clear()

    def _flush_finished_tools(self) -> None:
        self._tool_blocks.clear()

    def cleanup(self) -> None:
        self._flush_content()
        self._flush_finished_tools()
        self._queued_blocks.clear()
        self._system_blocks.clear()
        self._render_order.clear()

    # ── 权限面板管理 ──

    def _show_next_permission(self) -> None:
        if not self._permission_queue:
            self._permission_panel = None
            self._need_recompose = True
            return
        self._permission_panel = self._permission_queue.popleft()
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
            self._need_recompose = True
            return
        self._show_next_permission()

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
        self._need_recompose = True

    # ── 主循环 ──

    async def _render_loop(self, live: Live, listener: KeyboardListener | None = None) -> None:
        while self._cancel_event is None or not self._cancel_event.is_set():
            await asyncio.sleep(0.05)
            if self._text_prompt_open:
                continue
            if self._interactive_keyboard:
                now = time.monotonic()
                if now - self._last_task_summary_refresh_at >= 0.25:
                    self._last_task_summary_refresh_at = now
                    previous = self._task_summary_snapshot
                    await self._refresh_task_summary()
                    if self._task_summary_snapshot != previous:
                        self._need_recompose = True
            should_refresh = self._need_recompose
            # Interactive mode keeps animated spinner smooth.
            if self._interactive_keyboard and (self._active_content_id is not None or self._content_blocks):
                should_refresh = True
            if not self._interactive_keyboard and (
                self._idle_status is not None
                or self._active_content_id is not None
                or self._content_blocks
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

    async def run(self) -> None:
        self.subscribe()
        try:
            await self._refresh_task_summary()
            if not self._streaming_updates:
                while self._cancel_event is None or not self._cancel_event.is_set():
                    await asyncio.sleep(0.05)
                console.print(self.compose_final())
                return

            refresh_rate = 10 if self._interactive_keyboard else 4
            with Live(
                    self.compose(),
                    console=console,
                    refresh_per_second=refresh_rate,
                    transient=False,
                    # "visible" may accumulate old frames under frequent refreshes.
                    # Keep live region stable and avoid duplicated stacked renders.
                    vertical_overflow="crop",
            ) as live:

                async def keyboard_handler(_listener: KeyboardListener, event: KeyInput) -> None:
                    # /btw panel：ESC 优先 dismiss btw，不影响主流程
                    if self._btw_panel is not None and self._btw_panel.is_visible:
                        if self._btw_panel.is_answered:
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
                        panel = self._question_panel
                        if panel.is_type_option_focused():
                            match event:
                                case KeyEvent.ENTER:
                                    panel.commit_focused_type_text()
                                case KeyEvent.BACKSPACE:
                                    self._pop_question_input_char()
                                case KeyEvent.SPACE:
                                    self._append_question_input_text(" ")
                                case KeyEvent.NUM_1:
                                    self._append_question_input_text("1")
                                case KeyEvent.NUM_2:
                                    self._append_question_input_text("2")
                                case KeyEvent.NUM_3:
                                    self._append_question_input_text("3")
                                case KeyEvent.NUM_4:
                                    self._append_question_input_text("4")
                                case KeyEvent.NUM_5:
                                    self._append_question_input_text("5")
                                case _ if isinstance(event, str):
                                    self._append_question_input_text(event)
                                case _:
                                    still_active = panel.handle_key(event)
                                    if not still_active:
                                        self._question_panel = None
                                        self._question_input_buffer = ""
                                    else:
                                        self._sync_question_input_from_panel()
                                    live.update(self.compose(), refresh=True)
                                    return
                        else:
                            still_active = panel.handle_key(event)
                            if not still_active:
                                self._question_panel = None
                                self._question_input_buffer = ""
                            else:
                                self._sync_question_input_from_panel()
                        if self._question_panel is not None:
                            self._sync_question_input_from_panel()
                        live.update(self.compose(), refresh=True)
                        return

                    # 权限面板
                    if self._permission_panel is not None:
                        match event:
                            case KeyEvent.UP:
                                self._permission_panel.move_up()
                                self._need_recompose = True
                            case KeyEvent.DOWN:
                                self._permission_panel.move_down()
                                self._need_recompose = True
                            case KeyEvent.ENTER:
                                await self.submit_permission()
                            case KeyEvent.NUM_1:
                                await self.submit_permission(0)
                            case KeyEvent.NUM_2:
                                await self.submit_permission(1)
                            case KeyEvent.NUM_3:
                                await self.submit_permission(2)
                            case KeyEvent.TAB:
                                await self._edit_permission_note(live, _listener)
                            case KeyEvent.ESCAPE:
                                await self.submit_permission(2)

                        if self._need_recompose:
                            live.update(self.compose(), refresh=True)
                            self._need_recompose = False
                        return

                    # 运行中用户消息队列：直接将输入写入当前 session（no_reply 路径）
                    if event == "CtrlT":
                        self._thinking_enabled = not self._thinking_enabled
                        set_thinking_stream_enabled(self._thinking_enabled)
                        self._need_recompose = True
                        live.update(self.compose(), refresh=True)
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

                    if self._interactive_keyboard and self._queue_user_message_cb is not None:
                        match event:
                            case KeyEvent.ENTER:
                                draft = self._input_buffer
                                text = draft.strip()
                                if text:
                                    # /btw 拦截：不走 queue，直接发起旁路提问
                                    if (
                                        self._btw_handler is not None
                                        and text.lower().startswith("/btw")
                                    ):
                                        question = text[4:].strip()
                                        self._set_input_buffer("")
                                        panel = self.show_btw(question)
                                        live.update(self.compose(), refresh=True)
                                        asyncio.create_task(self._btw_handler(question, panel))
                                        return
                                    if self._command_handler is not None:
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

                    if event == KeyEvent.ESCAPE and self._cancel_event is not None:
                        # 输入草稿存在时忽略 Esc，避免输入法组合键误触导致内容丢失。
                        if self._interactive_keyboard and self._queue_user_message_cb is not None and self._input_buffer:
                            return
                        SessionPrompt.cancel(self._session_id)
                        self._cancel_event.set()
                        return

                    if self._need_recompose:
                        live.update(self.compose(), refresh=True)
                        self._need_recompose = False

                if self._interactive_keyboard:
                    async with _keyboard_listener(keyboard_handler) as listener:
                        await self._render_loop(live, listener)
                else:
                    await self._render_loop(live)

                # Live 退出前，把最终内容替换 spinner，由 Live 保留在终端
                live.update(self.compose_final(), refresh=True)

        finally:
            self.unsubscribe()
            self.cleanup()


async def live_session(session_id: str, cancel_event: asyncio.Event) -> None:
    view = LiveView(session_id=session_id, cancel_event=cancel_event)
    await view.run()
