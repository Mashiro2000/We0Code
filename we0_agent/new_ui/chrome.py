from __future__ import annotations

from dataclasses import dataclass

from we0_agent.new_ui.layout_engine import SurfaceFrame
from we0_agent.new_ui.theme import ChromeTheme


@dataclass(frozen=True, slots=True)
class ChromeTitle:
    text: str


class ChromePainter:
    def __init__(self, theme: ChromeTheme | None = None) -> None:
        self._theme = theme or ChromeTheme()

    @property
    def theme(self) -> ChromeTheme:
        return self._theme

    def top_border(self, width: int, *, title: str = "") -> str:
        if width <= 1:
            return self._theme.horizontal[: max(width, 0)]
        line = self._theme.top_left + (self._theme.horizontal * max(width - 2, 0)) + self._theme.top_right
        if not title:
            return line
        title_text = f"{' ' * self._theme.panel_title_padding}{title}{' ' * self._theme.panel_title_padding}"
        return self._replace_inside(line, title_text)

    def bottom_border(self, width: int) -> str:
        if width <= 1:
            return self._theme.horizontal[: max(width, 0)]
        return self._theme.bottom_left + (self._theme.horizontal * max(width - 2, 0)) + self._theme.bottom_right

    def empty_line(self, width: int) -> str:
        if width <= 1:
            return " " * max(width, 0)
        return self._theme.vertical + (" " * max(width - 2, 0)) + self._theme.vertical

    def content_line(self, width: int, text: str) -> str:
        if width <= 0:
            return ""
        if width == 1:
            return text[:1]
        truncated = self._truncate(text, width - 2)
        return self._theme.vertical + truncated.ljust(width - 2) + self._theme.vertical

    def draw_surface_box(self, frame: SurfaceFrame, *, title: str = "") -> tuple[str, str]:
        return self.top_border(frame.rect.width, title=title), self.bottom_border(frame.rect.width)

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return text[:1]
        return text[: width - 1] + "…"

    @staticmethod
    def _replace_inside(line: str, replacement: str) -> str:
        if len(line) <= 2:
            return line[: len(replacement)]
        inner_width = len(line) - 2
        content = replacement[:inner_width]
        return line[0] + content + line[1 + len(content):]
