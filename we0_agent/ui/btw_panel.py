"""
/btw panel — UI 层

盒子模型（与 layout.py 的 BoxModel 思想对齐）：

  ╭──────────────────────────────────────────────────╮
  │ /btw <question>                                  │
  │                                                  │
  │   · Answering...                                 │
  │                                                  │
  ╰──────────────────────────────────────────────────╯

答案到达后：

  ╭──────────────────────────────────────────────────╮
  │ /btw <question>                                  │
  │                                                  │
  │   This is the answer...                          │
  │                                                  │
  │   Press Space, Enter, or Escape to dismiss       │
  ╰──────────────────────────────────────────────────╯

面板状态机：
  answering → answered → dismissed（not visible）
"""
from __future__ import annotations

import time
from enum import Enum, auto

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.text import Text

from we0_agent.ui.console import console


class BtwPanelState(Enum):
    ANSWERING = auto()  # 正在请求中，显示 spinner
    ANSWERED = auto()  # 回答已到达，等待用户 dismiss
    DISMISSED = auto()  # 已关闭，不渲染


_DISMISS_HINT = "Press Space, Enter, or Escape to dismiss"
_SPINNER_FRAMES = ("·", "✢", "✶", "✽", "✶", "✢", "·")


class BtwPanel:
    """
    /btw 面板，生命周期：answering → answered → dismissed。

    调用方负责：
    - 构造时传入 question
    - 流式收到 token 时调用 append_text()
    - 完成时调用 finish()
    - 用户按键时调用 handle_dismiss() → 返回 True 表示已关闭
    - 渲染时调用 render()
    - 通过 is_visible 判断是否需要渲染
    """

    def __init__(self, question: str) -> None:
        self._question = question.strip()
        self._answer = ""
        self._state = BtwPanelState.ANSWERING
        self._started_at = time.monotonic()
        self._scroll_offset = 0
        self._last_panel_height: int | None = None

    # ── 状态查询 ──────────────────────────────────────────────────────────────

    @property
    def is_visible(self) -> bool:
        return self._state != BtwPanelState.DISMISSED

    @property
    def is_answering(self) -> bool:
        return self._state == BtwPanelState.ANSWERING

    @property
    def is_answered(self) -> bool:
        return self._state == BtwPanelState.ANSWERED

    # ── 数据写入 ──────────────────────────────────────────────────────────────

    def append_text(self, delta: str) -> None:
        """流式追加回答 token。"""
        if self._state == BtwPanelState.ANSWERING:
            self._answer += delta

    def finish(self, answer: str | None = None) -> None:
        """标记回答完成。answer=None 表示沿用已追加的流式文本。"""
        if answer is not None:
            self._answer = answer
        self._state = BtwPanelState.ANSWERED
        self._scroll_offset = 0

    def finish_error(self, message: str = "Failed to get answer.") -> None:
        """标记请求失败，直接以错误信息作为答案。"""
        self._answer = message
        self._state = BtwPanelState.ANSWERED
        self._scroll_offset = 0

    # ── 键盘交互 ──────────────────────────────────────────────────────────────

    def handle_dismiss(self) -> bool:
        """
        用户按 Space / Enter / Escape 时调用。
        若当前已是 answered，关闭面板并返回 True。
        若仍在 answering，忽略（返回 False）。
        """
        if self._state == BtwPanelState.ANSWERED:
            self._state = BtwPanelState.DISMISSED
            return True
        return False

    def scroll_up(self, step: int = 1) -> bool:
        if self._state != BtwPanelState.ANSWERED:
            return False
        next_offset = max(self._scroll_offset - max(step, 1), 0)
        changed = next_offset != self._scroll_offset
        self._scroll_offset = next_offset
        return changed

    def scroll_down(self, *, viewport_height: int, step: int = 1) -> bool:
        if self._state != BtwPanelState.ANSWERED:
            return False
        lines = self._answer_lines()
        max_offset = max(len(lines) - max(viewport_height, 1), 0)
        next_offset = min(self._scroll_offset + max(step, 1), max_offset)
        changed = next_offset != self._scroll_offset
        self._scroll_offset = next_offset
        return changed

    def viewport_height_for(self, max_height: int | None) -> int:
        if max_height is None:
            return max(len(self._answer_lines()), 1)
        return max(max_height - 6, 1)

    @property
    def last_viewport_height(self) -> int:
        return self.viewport_height_for(self._last_panel_height)

    def _answer_lines(self) -> list[str]:
        lines = self._answer.splitlines()
        return lines or ["(no response)"]

    def _preferred_height(self, max_height: int | None) -> int | None:
        if max_height is None:
            return None
        chrome_height = 6
        if self._state == BtwPanelState.ANSWERING:
            return min(max_height, chrome_height)
        return min(max_height, max(len(self._answer_lines()) + chrome_height, chrome_height))

    # ── 渲染 ──────────────────────────────────────────────────────────────────

    def render(self, *, max_height: int | None = None) -> RenderableType:
        width = max(console.width - 4, 20)
        panel_height = self._preferred_height(max_height)
        self._last_panel_height = panel_height

        # 标题行：/btw <question>
        title_line = Text()
        title_line.append("/btw", style="bold yellow")
        if self._question:
            title_line.append(f" {self._question}", style="white")

        if self._state == BtwPanelState.ANSWERING:
            frame = _SPINNER_FRAMES[int((time.monotonic() - self._started_at) * 8) % len(_SPINNER_FRAMES)]
            spinner = Text(f"  {frame} ", style="yellow")
            spinner.append("Answering...", style="yellow")
            body = Group(
                Text(""),
                spinner,
                Text(""),
            )
        else:
            # ANSWERED
            answer_lines = self._answer_lines()
            viewport_height = self.viewport_height_for(panel_height)
            max_offset = max(len(answer_lines) - viewport_height, 0)
            self._scroll_offset = min(self._scroll_offset, max_offset)
            start = self._scroll_offset
            end = start + viewport_height
            visible_lines = answer_lines[start:end]

            footer_hint = _DISMISS_HINT
            if max_offset > 0:
                footer_hint = (
                    f"Up/Down scroll {start + 1}-{min(end, len(answer_lines))}/{len(answer_lines)}"
                    f" · {_DISMISS_HINT}"
                )

            rendered_lines: list[RenderableType] = [Text("")]
            for line in visible_lines:
                rendered_lines.append(Text(f"  {line}", style="white"))
            rendered_lines.append(Text(""))
            rendered_lines.append(Text(f"  {footer_hint}", style="grey50 italic"))

            body = Group(*rendered_lines)

        return Panel(
            Group(title_line, body),
            border_style="yellow",
            width=width,
            height=panel_height,
            padding=(0, 1),
        )
