"""
SelectionUI — 通用多选/单选交互组件

设计：
  - SelectionUI 是抽象基类，封装状态管理、键盘处理、Rich 渲染
  - 渲染结果为 Rich RenderableType，嵌入 LiveView 的 Live 块，复用已有键盘 listener
  - 具体子类通过 isinstance(opt, XxxOption) 分发差异渲染

  子类：
    QuestionSelectionUI   → AskUserQuestion → Question.reply() / Question.reject()
    PermissionSelectionUI → 权限询问（后续扩展）

  Option 类型（isinstance 分发）：
    TextOption(label, description, preview?)  普通选项
    TypeSomethingOption                        自动加在末尾，弹出文本输入
    NextOption                                 多选页内下一题
    ReviewOption(label, is_submit)             Review 汇总页专用
"""
from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.tui.console import render_markdown
from we0_agent.tui.keyboard import KeyEvent, KeyInput
from we0_agent.tui.theme_tokens import current_palette, rich_style

TYPE_SOMETHING_PLACEHOLDER = "Type something."
TERMINAL_BLOCK_CURSOR = "█"


def blinking_terminal_cursor(*, now: float | None = None) -> str:
    current = time.monotonic() if now is None else now
    return TERMINAL_BLOCK_CURSOR if int(current * 2) % 2 == 0 else " "


def blinking_terminal_cursor_text(text: str = "", *, now: float | None = None) -> str:
    cursor = blinking_terminal_cursor(now=now)
    return f"{text}{cursor}" if text else cursor


# ---------------------------------------------------------------------------
# Option 类型（isinstance 分发）
# ---------------------------------------------------------------------------

@dataclass
class TextOption:
    """普通文本选项"""
    label: str
    description: str = ""
    preview: Optional[str] = None


@dataclass
class TypeSomethingOption:
    """用户自定义输入选项（自动加在末尾）"""
    label: str = TYPE_SOMETHING_PLACEHOLDER


@dataclass
class NextOption:
    """多选页内下一题"""
    label: str = "Next"


@dataclass
class ReviewOption:
    """Review 汇总页专用"""
    label: str
    is_submit: bool = True


Option = TextOption | TypeSomethingOption | NextOption | ReviewOption


# ---------------------------------------------------------------------------
# 单个问题的状态
# ---------------------------------------------------------------------------

@dataclass
class QuestionState:
    question: str
    header: str
    options: List[Option]
    multi_select: bool = False
    selected: List[int] = field(default_factory=list)
    focused: int = 0
    custom_answer: Optional[str] = None


# ---------------------------------------------------------------------------
# SelectionUI — 抽象基类
# ---------------------------------------------------------------------------

class SelectionUI(ABC):
    """
    通用交互选择 UI，渲染为 Rich RenderableType 嵌入 LiveView。

    子类需实现：
      build_states() → List[QuestionState]
      on_submit(states) → None
      on_cancel() → None
    """

    def __init__(self) -> None:
        self._states: List[QuestionState] = []
        self._page: int = 0
        self._done: bool = False
        self._future: asyncio.Future[None] | None = None
        self._review_error: Optional[str] = None
        self._editing_type_focus: tuple[int, int] | None = None

        # Review 页（最后一页）
        self._review_state = QuestionState(
            question="Review your answers",
            header="Submit",
            options=[
                ReviewOption("Submit answers", is_submit=True),
                ReviewOption("Cancel", is_submit=False),
            ],
            focused=0,
        )

    # ------------------------------------------------------------------
    # 子类接口
    # ------------------------------------------------------------------

    @abstractmethod
    def build_states(self) -> List[QuestionState]:
        """构建每页 QuestionState"""

    @abstractmethod
    async def on_submit(self, states: List[QuestionState]) -> None:
        """提交时回调"""

    @abstractmethod
    async def on_cancel(self) -> None:
        """取消时回调"""

    # ------------------------------------------------------------------
    # 初始化 & 等待完成
    # ------------------------------------------------------------------

    def setup(self) -> None:
        """在 asyncio loop 里调用，完成初始化"""
        self._states = self.build_states()
        loop = asyncio.get_running_loop()
        self._future = loop.create_future()

    async def wait(self) -> None:
        """等待用户完成（提交或取消）"""
        if self._future is not None:
            await self._future

    def _resolve(self) -> None:
        if self._future and not self._future.done():
            self._future.set_result(None)

    # ------------------------------------------------------------------
    # 键盘处理（由 LiveView.keyboard_handler 调用）
    # ------------------------------------------------------------------

    @staticmethod
    def _is_type_something_option(opt: Option) -> bool:
        return isinstance(opt, TypeSomethingOption)

    @staticmethod
    def _is_next_option(opt: Option) -> bool:
        return isinstance(opt, NextOption)

    def begin_focused_type_text_edit(self) -> bool:
        if self._done or self._page >= len(self._states):
            return False
        state = self._states[self._page]
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            self._editing_type_focus = None
            return False
        self._editing_type_focus = (self._page, idx)
        return True

    def end_focused_type_text_edit(self) -> None:
        self._editing_type_focus = None

    def is_editing_type_option(self) -> bool:
        if self._done or self._page >= len(self._states):
            return False
        state = self._states[self._page]
        idx = state.focused
        return self._editing_type_focus == (self._page, idx) and self._is_type_something_option(state.options[idx])

    def _append_type_char(self, state: QuestionState, ch: str) -> None:
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return
        current = state.custom_answer or ""
        self.update_focused_type_text(current + ch)

    def _pop_type_char(self, state: QuestionState) -> None:
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return
        current = state.custom_answer or ""
        self.update_focused_type_text(current[:-1])

    def focused_type_text(self) -> str:
        if self._page >= len(self._states):
            return ""
        state = self._states[self._page]
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return ""
        return state.custom_answer or ""

    def is_type_option_focused(self) -> bool:
        if self._done or self._page >= len(self._states):
            return False
        state = self._states[self._page]
        return self._is_type_something_option(state.options[state.focused])

    def needs_external_text_prompt(self, key: KeyInput) -> bool:
        if self._done or self._page >= len(self._states):
            return False
        state = self._states[self._page]
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return False
        return key == KeyEvent.CTRL_E

    def update_focused_type_text(self, value: str) -> None:
        if self._page >= len(self._states):
            return
        state = self._states[self._page]
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return

        normalized = value.rstrip("\r\n")
        state.custom_answer = normalized or None
        state.options[idx] = TypeSomethingOption(label=normalized or TYPE_SOMETHING_PLACEHOLDER)

        has_answer = bool(normalized.strip())
        if not has_answer:
            if idx in state.selected:
                state.selected.remove(idx)
            return

        if state.multi_select and idx in state.selected:
            return

    def commit_focused_type_text(self) -> None:
        if self._page >= len(self._states):
            return
        state = self._states[self._page]
        idx = state.focused
        if not self._is_type_something_option(state.options[idx]):
            return
        self.end_focused_type_text_edit()
        answer = (state.custom_answer or "").strip()
        if not answer:
            return
        if state.multi_select:
            if idx not in state.selected:
                state.selected.append(idx)
            return
        state.selected = [idx]
        self._page += 1

    def apply_focused_type_text(self, value: str) -> None:
        self.update_focused_type_text(value)
        self.end_focused_type_text_edit()
        self.commit_focused_type_text()

    def _go_next_page(self) -> None:
        if self._page < len(self._states):
            self.end_focused_type_text_edit()
            self._page += 1

    def _first_unanswered_index(self) -> Optional[int]:
        for i, st in enumerate(self._states):
            if not st.selected:
                return i
        return None

    def handle_key(self, key: KeyInput) -> bool:
        """
        处理一个键盘事件。
        返回 True 表示已消费，False 表示 UI 已结束（不再处理）。
        注意：on_submit / on_cancel 是 async，这里只做同步状态变更 + 触发 asyncio.Task。
        """
        if self._done:
            return False

        is_review = self._page >= len(self._states)
        state = self._review_state if is_review else self._states[self._page]
        focused_opt = state.options[state.focused]

        if not is_review and self._review_error:
            self._review_error = None

        if not is_review and self._is_type_something_option(focused_opt) and self.is_editing_type_option():
            if isinstance(key, str):
                self._append_type_char(state, key)
                return True
            if key == KeyEvent.BACKSPACE:
                self._pop_type_char(state)
                return True
            if key == KeyEvent.SPACE:
                self._append_type_char(state, " ")
                return True
            if isinstance(key, KeyEvent) and key in (
                    KeyEvent.NUM_1,
                    KeyEvent.NUM_2,
                    KeyEvent.NUM_3,
                    KeyEvent.NUM_4,
                    KeyEvent.NUM_5,
            ):
                num_chars = {
                    KeyEvent.NUM_1: "1",
                    KeyEvent.NUM_2: "2",
                    KeyEvent.NUM_3: "3",
                    KeyEvent.NUM_4: "4",
                    KeyEvent.NUM_5: "5",
                }
                self._append_type_char(state, num_chars[key])
                return True
            if key == KeyEvent.ENTER:
                answer = (state.custom_answer or "").strip()
                if answer:
                    self.end_focused_type_text_edit()
                    if state.multi_select:
                        if state.focused not in state.selected:
                            state.selected.append(state.focused)
                    else:
                        state.selected = [state.focused]
                        self._page += 1
                return True
            if key == KeyEvent.ESCAPE:
                self.end_focused_type_text_edit()
                return True
            if key == KeyEvent.TAB:
                return True
            return True

        if key == KeyEvent.ESCAPE:
            self._done = True
            asyncio.ensure_future(self._do_cancel())
            return False

        elif key == KeyEvent.LEFT:
            # 切换到上一个 tab（问题页），不能往前超出第 0 页
            if self._page > 0:
                self.end_focused_type_text_edit()
                self._page -= 1

        elif key == KeyEvent.RIGHT:
            # 切换到下一个 tab（允许未作答时也继续浏览）
            if self._page < len(self._states):
                self.end_focused_type_text_edit()
                self._page += 1

        elif key == KeyEvent.UP:
            self.end_focused_type_text_edit()
            state.focused = max(0, state.focused - 1)

        elif key == KeyEvent.DOWN:
            self.end_focused_type_text_edit()
            state.focused = min(len(state.options) - 1, state.focused + 1)

        elif key == KeyEvent.TAB:
            if not is_review and self._is_type_something_option(focused_opt):
                self.begin_focused_type_text_edit()
            else:
                self.end_focused_type_text_edit()
                state.focused = min(len(state.options) - 1, state.focused + 1)

        elif key == KeyEvent.SPACE:
            if isinstance(focused_opt, TextOption):
                idx = state.focused
                if state.multi_select:
                    # 多选：切换当前项
                    if idx in state.selected:
                        state.selected.remove(idx)
                    else:
                        state.selected.append(idx)
                else:
                    # 单选：SPACE 等同 ENTER，选中并翻页
                    state.selected = [idx]
                    self._page += 1

        elif key == KeyEvent.ENTER:
            opt = state.options[state.focused]
            if is_review:
                if isinstance(opt, ReviewOption) and opt.is_submit:
                    missing = self._first_unanswered_index()
                    if missing is not None:
                        self._review_error = "Please answer all questions before submit."
                        return True
                    self._done = True
                    asyncio.ensure_future(self._do_submit())
                    return False
                self._done = True
                asyncio.ensure_future(self._do_cancel())
                return False
            elif isinstance(opt, TypeSomethingOption):
                answer = (state.custom_answer or "").strip()
                if not self.is_editing_type_option() and not answer:
                    self.begin_focused_type_text_edit()
                    return True
                if answer:
                    if state.multi_select:
                        if state.focused in state.selected:
                            state.selected.remove(state.focused)
                        else:
                            state.selected.append(state.focused)
                    else:
                        state.selected = [state.focused]
                        self._page += 1
                return True
            elif isinstance(opt, NextOption):
                self._go_next_page()
            elif isinstance(opt, TextOption):
                if state.multi_select:
                    idx = state.focused
                    if idx in state.selected:
                        state.selected.remove(idx)
                    else:
                        state.selected.append(idx)
                else:
                    state.selected = [state.focused]
                    self._page += 1

        elif isinstance(key, KeyEvent) and key in (
                KeyEvent.NUM_1,
                KeyEvent.NUM_2,
                KeyEvent.NUM_3,
                KeyEvent.NUM_4,
                KeyEvent.NUM_5,
        ):
            _num_map = {
                KeyEvent.NUM_1: 0,
                KeyEvent.NUM_2: 1,
                KeyEvent.NUM_3: 2,
                KeyEvent.NUM_4: 3,
                KeyEvent.NUM_5: 4,
            }
            idx = _num_map[key]
            if idx < len(state.options):
                state.focused = idx
                opt = state.options[idx]
                if not is_review and isinstance(opt, TextOption):
                    if state.multi_select:
                        if idx in state.selected:
                            state.selected.remove(idx)
                        else:
                            state.selected.append(idx)
                    else:
                        state.selected = [idx]
                        self._page += 1
                elif not is_review and isinstance(opt, TypeSomethingOption):
                    return True
                elif not is_review and isinstance(opt, NextOption):
                    self._go_next_page()
                elif is_review and isinstance(opt, ReviewOption):
                    if opt.is_submit:
                        missing = self._first_unanswered_index()
                        if missing is not None:
                            self._review_error = "Please answer all questions before submit."
                            return True
                        self._done = True
                        asyncio.ensure_future(self._do_submit())
                    else:
                        self._done = True
                        asyncio.ensure_future(self._do_cancel())
                    return False

        return True

    async def _do_submit(self) -> None:
        await self.on_submit(self._states)
        self._resolve()

    async def _do_cancel(self) -> None:
        await self.on_cancel()
        self._resolve()

    # ------------------------------------------------------------------
    # 渲染（返回 Rich RenderableType，由 LiveView 嵌入 Live 块）
    # ------------------------------------------------------------------

    def render(self) -> RenderableType:
        is_review = self._page >= len(self._states)
        state = self._review_state if is_review else self._states[self._page]

        lines: List[RenderableType] = []

        # Tab 导航栏
        lines.append(self._render_tab_bar())
        lines.append(Text(""))

        # 问题文本
        lines.append(Text.from_markup(f"[bold]{state.question}[/bold]"))
        lines.append(Text(""))

        # Review 页：摘要
        if is_review:
            for st in self._states:
                review_line = Text()
                review_line.append(" ● ", style=rich_style("inactive"))
                review_line.append(st.question)
                lines.append(review_line)
                if st.selected:
                    lines.append(Text(f"   → {self._format_answers(st)}", style=rich_style("success")))
                else:
                    lines.append(Text("   → Required", style=rich_style("error")))
            if self._review_error:
                lines.append(Text(""))
                lines.append(Text(self._review_error, style=rich_style("error", bold=True)))
            lines.append(Text(""))

        # 选项列表 / Preview 双栏
        option_lines: List[RenderableType] = []
        for i, opt in enumerate(state.options):
            focused = (i == state.focused)
            selected = (i in state.selected)
            option_lines.append(self._render_option(i, opt, focused, selected, state.multi_select))

        if not is_review and (not state.multi_select) and self._state_has_preview(state):
            table = Table.grid(expand=True)
            table.add_column(ratio=3, min_width=24)
            table.add_column(ratio=5, min_width=40)
            table.add_row(Group(*option_lines), self._render_preview_panel(state))
            lines.append(table)
        else:
            lines.extend(option_lines)

        lines.append(Text(""))

        # 帮助提示
        hint = self.hint_text(
            multi_select=state.multi_select,
            supports_custom_input=any(isinstance(option, TypeSomethingOption) for option in state.options),
            editing=not is_review and self.is_editing_type_option(),
            is_review=is_review,
        )
        lines.append(Text(hint, style=rich_style("inactive")))

        return Panel(
            Group(*lines),
            border_style=rich_style("accent"),
            title=self._panel_title(),
            title_align="left",
            padding=(0, 1),
        )

    def _panel_title(self) -> str:
        return f"[{current_palette().suggestion} bold]Question[/]"

    @staticmethod
    def _state_has_preview(state: QuestionState) -> bool:
        for opt in state.options:
            if isinstance(opt, TextOption) and opt.preview:
                return True
        return False

    @staticmethod
    def _render_preview_panel(state: QuestionState) -> RenderableType:
        opt = state.options[state.focused]
        preview = opt.preview if isinstance(opt, TextOption) else None
        if preview:
            body = Padding(render_markdown(preview), (0, 0, 0, 0))
        else:
            body = Text("No preview for this option.", style=rich_style("subtle"))
        return Panel(
            body,
            border_style=rich_style("subtle"),
            title=f"[{current_palette().text} bold]Preview[/]",
            title_align="left",
            padding=(0, 1),
        )

    def _render_tab_bar(self) -> Text:
        parts: List[tuple[str, str]] = [("", "← ")]
        for i, st in enumerate(self._states):
            if i < self._page:
                parts.append((rich_style("subtle"), f"☒ {st.header}  "))
            elif i == self._page:
                parts.append((rich_style("text", bold=True), f"☐ {st.header}  "))
            else:
                parts.append((rich_style("subtle"), f"☐ {st.header}  "))
        if self._page >= len(self._states):
            parts.append((rich_style("success", bold=True), "✔ Submit"))
        else:
            parts.append((rich_style("subtle"), "✔ Submit"))
        parts.append(("", " →"))

        t = Text()
        for style, text in parts:
            t.append(text, style=style)
        return t

    def _render_option(
            self,
            idx: int,
            opt: Option,
            focused: bool,
            selected: bool,
            multi_select: bool,
    ) -> Text:
        cursor = "❯" if focused else " "

        if isinstance(opt, ReviewOption):
            style = rich_style("text", bold=True) if focused else rich_style("subtle")
            t = Text()
            t.append(f" {cursor} {idx + 1}. ", style="")
            t.append(opt.label, style=style)
            return t

        if isinstance(opt, TypeSomethingOption):
            t = Text()
            display_label = opt.label
            label_style = rich_style("subtle")
            editing = focused and self.is_editing_type_option()
            if editing:
                if display_label == TYPE_SOMETHING_PLACEHOLDER:
                    display_label = blinking_terminal_cursor_text()
                else:
                    display_label = blinking_terminal_cursor_text(display_label)
                label_style = rich_style("text", bold=True)
            elif focused:
                label_style = (
                    rich_style("text", bold=True)
                    if display_label != TYPE_SOMETHING_PLACEHOLDER
                    else rich_style("subtle")
                )
            elif display_label != TYPE_SOMETHING_PLACEHOLDER:
                label_style = rich_style("text", bold=True) if selected else ""
            if multi_select:
                check = "[✔]" if selected else "[ ]"
                t.append(f" {cursor} {idx + 1}. {check} ", style="")
                t.append(display_label, style=label_style)
            else:
                check_mark = " ✔" if selected and not focused else ""
                t.append(f" {cursor} {idx + 1}. ", style="")
                t.append(f"{display_label}{check_mark}", style=label_style)
            return t

        if isinstance(opt, NextOption):
            t = Text()
            style = rich_style("text", bold=True) if focused else rich_style("subtle")
            t.append(f" {cursor} {idx + 1}. ", style="")
            t.append(opt.label, style=style)
            return t

        # TextOption
        assert isinstance(opt, TextOption)
        t = Text()
        if multi_select:
            check = "[✔]" if selected else "[ ]"
            label_style = rich_style("success") if selected else (
                rich_style("text", bold=True) if focused else ""
            )
            t.append(f" {cursor} {idx + 1}. {check} ", style="")
            t.append(opt.label, style=label_style)
        else:
            check_mark = " ✔" if selected else ""
            label_style = rich_style("text", bold=True) if focused else ""
            t.append(f" {cursor} {idx + 1}. ", style="")
            t.append(f"{opt.label}{check_mark}", style=label_style)

        if opt.description and focused:
            t.append(f"\n     {opt.description}", style=rich_style("subtle"))

        return t

    def _format_answers(self, state: QuestionState) -> str:
        labels = []
        for idx in state.selected:
            opt = state.options[idx]
            if isinstance(opt, (TextOption, TypeSomethingOption)):
                labels.append(opt.label)
        return ", ".join(labels)

    @staticmethod
    def hint_text(
            *,
            multi_select: bool,
            supports_custom_input: bool,
            editing: bool,
            is_review: bool,
    ) -> str:
        if editing:
            return "Type answer · Enter to finish · Esc to cancel"
        if is_review:
            return "Enter to select · ←/→ switch tab · ↑/↓ navigate · Esc to cancel"
        if multi_select:
            base = "Enter to toggle"
            if supports_custom_input:
                base = f"{base} · Tab edit Other"
            return f"{base} · Next goes to next page · ←/→ switch tab · ↑/↓ navigate · Esc to cancel"
        if supports_custom_input:
            return "Enter to select · Tab edit Other · ←/→ switch tab · ↑/↓ navigate · Esc to cancel"
        return "Enter to select · ←/→ switch tab · ↑/↓ navigate · Esc to cancel"


# ---------------------------------------------------------------------------
# QuestionSelectionUI — 对接 AskUserQuestion
# ---------------------------------------------------------------------------

class QuestionSelectionUI(SelectionUI):
    """对接 Question.ask() / Question.reply() 的具体实现"""

    def __init__(self, payload: QuestionAskedPayload) -> None:
        super().__init__()
        self._payload = payload
        if self._is_teammate_plan_approval():
            self._review_state = QuestionState(
                question="Review your decision",
                header="Submit",
                options=[
                    ReviewOption("Submit decision", is_submit=True),
                    ReviewOption("Cancel", is_submit=False),
                ],
                focused=0,
            )

    def _allows_custom_answer(self) -> bool:
        return not self._is_teammate_plan_approval()

    def _is_teammate_plan_approval(self) -> bool:
        value = self._payload.metadata.get("plan_request_kind")
        return isinstance(value, str) and value.strip() == "teammate_plan_approval"

    def build_states(self) -> List[QuestionState]:
        states = []
        for q in self._payload.questions:
            options: List[Option] = []
            for opt in q.options:
                options.append(TextOption(
                    label=opt.label,
                    description=opt.description,
                    preview=opt.preview,
                ))
            if self._allows_custom_answer():
                options.append(TypeSomethingOption())
            if bool(q.multiSelect):
                options.append(NextOption())
            states.append(QuestionState(
                question=q.question,
                header=q.header,
                options=options,
                multi_select=bool(q.multiSelect),
            ))
        return states

    async def on_submit(self, states: List[QuestionState]) -> None:
        from we0_agent.core.question.question import Question
        answers = []
        for st in states:
            labels = []
            for idx in st.selected:
                opt = st.options[idx]
                if isinstance(opt, (TextOption, TypeSomethingOption)):
                    labels.append(opt.label)
            answers.append(labels)
        await Question.reply(request_id=self._payload.id, answers=answers)

    async def on_cancel(self) -> None:
        from we0_agent.core.question.question import Question
        await Question.reject(request_id=self._payload.id)

    def _panel_title(self) -> str:
        return f"[{current_palette().suggestion} bold]AskUserQuestion[/]"
