from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.models import OverlayItem
from we0_agent.tui.prompt_local_panel import (
    PromptLocalInputFrameRenderer,
    PromptLocalPanelFormatter,
    PromptLocalPanelLine,
    PromptLocalPanelSpec,
)
from we0_agent.tui.theme_tokens import style as themed_style

_REWIND_DIFF_SUMMARY_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<added>\+\d+)\s+(?P<removed>-\d+)(?P<rest>(?:\s+·\s+\+\d+\s+more)?)$"
)
_REWIND_MORE_RE = re.compile(r"^(?P<prefix>\s+·\s+)(?P<added>\+\d+)(?P<suffix>\s+more)$")


@dataclass(slots=True)
class RewindPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class RewindPanelSnapshot:
    items: tuple[OverlayItem, ...] = ()
    body: str = ""
    loading: bool = False


class RewindPanel:
    _MAX_VISIBLE_ITEMS = 3

    def __init__(
        self,
        controller: RewindPanelController,
        *,
        notify: Callable[[str], None],
        input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._snapshot = RewindPanelSnapshot()
        self._selected_index = 0
        self._window_start = 0

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def current_value(self) -> str | None:
        item = self.current_item()
        if item is None:
            return None
        value = (item.value or "").strip()
        return value or None

    def open(self) -> None:
        self._controller.open()
        self._snapshot = RewindPanelSnapshot()
        self._selected_index = 0
        self._window_start = 0

    def close(self) -> None:
        self._controller.close()
        self._snapshot = RewindPanelSnapshot()
        self._selected_index = 0
        self._window_start = 0

    def set_loading(self, message: str = "Loading rewind points...") -> None:
        self._snapshot = RewindPanelSnapshot(
            items=(),
            body=(message or "").strip(),
            loading=True,
        )
        self._selected_index = 0
        self._window_start = 0

    def set_items(
        self,
        items: list[OverlayItem],
        *,
        selected_index: int = 0,
    ) -> None:
        self._snapshot = RewindPanelSnapshot(
            items=tuple(items),
            body="",
            loading=False,
        )
        self._selected_index = max(0, min(selected_index, len(items) - 1)) if items else 0
        self._window_start = self._initial_window_start(len(items))

    def set_message(self, message: str) -> None:
        self._snapshot = RewindPanelSnapshot(
            items=(),
            body=(message or "").strip(),
            loading=False,
        )
        self._selected_index = 0
        self._window_start = 0

    def move(self, delta: int) -> None:
        items = self._snapshot.items
        if not items:
            return
        self._selected_index = max(0, min(len(items) - 1, self._selected_index + delta))
        window_end = self._window_start + self._MAX_VISIBLE_ITEMS
        if self._selected_index < self._window_start:
            self._window_start = self._selected_index
        elif self._selected_index >= window_end:
            self._window_start = self._selected_index - self._MAX_VISIBLE_ITEMS + 1

    def current_item(self) -> OverlayItem | None:
        items = self._snapshot.items
        if not items:
            return None
        return items[max(0, min(self._selected_index, len(items) - 1))]

    def preferred_height(self, *, width: int, max_height: int, toast_text: str = "") -> int:
        spec = self._build_spec(width=width, height=max_height, toast_text=toast_text)
        return PromptLocalPanelFormatter.preferred_height(
            lines=spec.lines,
            width=width,
            max_height=max_height,
            hint=spec.hint,
        )

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        spec = self._build_spec(width=width, height=height, toast_text=toast_text)
        return PromptLocalPanelFormatter.compose(
            spec=spec,
            input_frame=self._input_frame,
        )

    def _build_spec(self, *, width: int, height: int, toast_text: str) -> PromptLocalPanelSpec:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None

        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))

        lines.append((themed_style("accent", bold=True), "  Rewind"))
        lines.append(("", ""))

        if self._snapshot.body:
            style = themed_style("subtle") if self._snapshot.loading else themed_style("text")
            for body_line in self._snapshot.body.splitlines():
                lines.append((style, f"  {body_line}"))
        elif not self._snapshot.items:
            lines.append((themed_style("subtle"), "  Nothing to rewind to yet."))
        else:
            window_end = min(self._window_start + self._MAX_VISIBLE_ITEMS, len(self._snapshot.items))
            visible_items = self._snapshot.items[self._window_start:window_end]
            for offset, item in enumerate(visible_items):
                index = self._window_start + offset
                selected = index == self._selected_index
                prefix = "❯" if selected else " "
                title_style = themed_style("accent", bold=True) if selected else themed_style("text", bold=True)
                meta_style = themed_style("inactive")
                lines.append((title_style, f"  {prefix} {item.label}"))
                if selected:
                    focus_line = len(lines) - 1
                lines.extend(self._metadata_render_lines(item, meta_style=meta_style))
                if offset != len(visible_items) - 1:
                    lines.append(("", ""))

        return PromptLocalPanelSpec(
            width=width,
            height=height,
            lines=lines,
            hint="↑↓ to navigate · Enter to inspect · Esc to cancel",
            focus_line=focus_line,
        )

    @staticmethod
    def _metadata_lines(item: OverlayItem) -> tuple[str, ...]:
        lines: list[str] = []
        preview_lines = [line.strip() for line in (item.preview or "").splitlines() if line.strip()]
        label = (item.label or "").strip()
        for preview_line in preview_lines:
            if preview_line == label:
                continue
            if preview_line.startswith("Files: "):
                continue
            lines.append(preview_line)
            if len(lines) >= 2:
                break
        description = (item.description or "").strip()
        if description and description not in lines:
            lines.append(description)
        return tuple(lines)

    @staticmethod
    def _metadata_render_lines(
        item: OverlayItem,
        *,
        meta_style: str,
    ) -> list[PromptLocalPanelLine]:
        lines: list[PromptLocalPanelLine] = []
        for meta_line in RewindPanel._metadata_lines(item):
            lines.append(RewindPanel._metadata_line_fragments(meta_line, meta_style=meta_style))
        return lines

    @staticmethod
    def _metadata_line_fragments(
        line: str,
        *,
        meta_style: str,
    ) -> PromptLocalPanelLine:
        match = _REWIND_DIFF_SUMMARY_RE.fullmatch(line.strip())
        if match is None:
            return [(meta_style, f"    {line}")]

        fragments: list[tuple[str, str]] = [
            (meta_style, "    "),
            (meta_style, f"{match.group('name')} "),
            (themed_style("success", bold=True), match.group("added")),
            (meta_style, " "),
            (themed_style("error", bold=True), match.group("removed")),
        ]
        rest = match.group("rest")
        if rest:
            more_match = _REWIND_MORE_RE.fullmatch(rest)
            if more_match is not None:
                fragments.extend([
                    (meta_style, more_match.group("prefix")),
                    (themed_style("success", bold=True), more_match.group("added")),
                    (meta_style, more_match.group("suffix")),
                ])
            else:
                fragments.append((meta_style, rest))
        return fragments

    def _initial_window_start(self, item_count: int) -> int:
        if item_count <= self._MAX_VISIBLE_ITEMS:
            return 0
        return max(item_count - self._MAX_VISIBLE_ITEMS, 0)
