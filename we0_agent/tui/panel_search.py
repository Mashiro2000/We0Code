from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from prompt_toolkit.utils import get_cwidth

from we0_agent.tui.theme_tokens import style as themed_style

if TYPE_CHECKING:
    from we0_agent.tui.prompt_local_panel import PromptLocalPanelLine

SEARCH_CURSOR = "█"
SEARCH_BOX_LINE_COUNT = 6


@dataclass(slots=True)
class PanelSearchState:
    query: str = ""
    active: bool = False

    @property
    def normalized_query(self) -> str:
        return " ".join(self.query.lower().split())

    @property
    def has_query(self) -> bool:
        return bool(self.normalized_query)

    def reset(self) -> None:
        self.query = ""
        self.active = False

    def activate(self) -> None:
        self.active = True

    def deactivate(self) -> None:
        self.active = False

    def clear(self) -> None:
        self.query = ""

    def input(self, char: str) -> None:
        self.query += char

    def backspace(self) -> None:
        self.query = self.query[:-1]

    def matches(self, *values: str | None) -> bool:
        query = self.normalized_query
        if not query:
            return True
        haystack = " ".join(
            str(value).lower()
            for value in values
            if value is not None and str(value).strip()
        )
        return all(token in haystack for token in query.split())


class PanelSearchRenderer:
    @staticmethod
    def search_content(
        state: PanelSearchState,
        *,
        placeholder: str,
    ) -> tuple[str, bool]:
        content = state.query.strip()
        placeholder_text = placeholder.strip()
        if state.active and not content:
            return SEARCH_CURSOR, False
        if not content:
            if not placeholder_text:
                return "Search...", True
            return f"Search {placeholder_text}...", True
        if state.active:
            return f"{content}{SEARCH_CURSOR}", False
        return content, False

    @staticmethod
    def instruction_text(state: PanelSearchState) -> str:
        if state.active:
            return "Type to filter · Enter/↓ to select · Esc to clear"
        if state.has_query:
            return "Backspace or / to edit · Enter/↓ to select · Esc to clear"
        return "/ to search · Enter/↓ to select"

    @staticmethod
    def append_search_box(
        lines: list[PromptLocalPanelLine],
        *,
        width: int,
        state: PanelSearchState,
        placeholder: str,
    ) -> None:
        inner_width = max(width - 6, 16)
        content, is_placeholder = PanelSearchRenderer.search_content(
            state,
            placeholder=placeholder,
        )
        visible = PanelSearchRenderer._fit(content, inner_width - 4)
        padding = max(inner_width - 4 - PanelSearchRenderer._display_width(visible), 0)
        border_style = themed_style("subtle")
        content_style = themed_style("subtle") if is_placeholder else themed_style("inactive")
        visible_fragments = PanelSearchRenderer._visible_fragments(
            visible,
            active=state.active and not is_placeholder,
            style=content_style,
        )
        line_fragments: "PromptLocalPanelLine" = [
            (border_style, "  │ "),
            (content_style, "⌕ "),
            *visible_fragments,
            (content_style, " " * padding),
            (border_style, " │"),
        ]

        lines.append((border_style, f"  ╭{'─' * inner_width}╮"))
        lines.append(line_fragments)
        lines.append((border_style, f"  ╰{'─' * inner_width}╯"))
        lines.append(("", ""))
        lines.append((themed_style("subtle"), f"  {PanelSearchRenderer.instruction_text(state)}"))
        lines.append(("", ""))

    @staticmethod
    def _fit(text: str, limit: int) -> str:
        if limit <= 0:
            return ""
        if PanelSearchRenderer._display_width(text) <= limit:
            return text
        if limit == 1:
            return "…"
        kept_chars: list[str] = []
        used = 0
        for character in text:
            char_width = max(get_cwidth(character), 0)
            if used + char_width > limit - 1:
                break
            kept_chars.append(character)
            used += char_width
        return "".join(kept_chars) + "…"

    @staticmethod
    def _display_width(text: str) -> int:
        return sum(max(get_cwidth(character), 0) for character in text)

    @staticmethod
    def _visible_fragments(
        visible: str,
        *,
        active: bool,
        style: str,
    ) -> list[tuple[str, str]]:
        if not active:
            return [(style, visible)]
        cursor_index = visible.find(SEARCH_CURSOR)
        if cursor_index < 0:
            cursor_index = len(visible)
        left = visible[:cursor_index]
        right = visible[cursor_index:]
        fragments: list[tuple[str, str]] = []
        if left:
            fragments.append((style, left))
        fragments.append(("[SetCursorPosition]", ""))
        if right:
            fragments.append((style, right))
        return fragments
