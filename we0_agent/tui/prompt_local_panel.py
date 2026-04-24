from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias, TypeGuard, cast

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import style as themed_style
from we0_agent.tui.viewport_lines import ViewportLineScroller

PromptLocalPanelFragment: TypeAlias = tuple[str, str]
PromptLocalPanelLine: TypeAlias = (
    PromptLocalPanelFragment
    | list[PromptLocalPanelFragment]
    | tuple[PromptLocalPanelFragment, ...]
)


def _is_simple_fragment(line: PromptLocalPanelLine) -> TypeGuard[PromptLocalPanelFragment]:
    return (
        isinstance(line, tuple)
        and len(line) == 2
        and isinstance(line[0], str)
        and isinstance(line[1], str)
    )


@dataclass(slots=True, frozen=True)
class PromptLocalPanelSpec:
    width: int
    height: int
    lines: list[PromptLocalPanelLine]
    hint: str
    focus_line: int | None = None
    pinned_top_line_count: int = 0
    hidden_above: bool = False
    hidden_below: bool = False


@dataclass(slots=True, frozen=True)
class _PromptLocalPanelLayout:
    body_window_size: int
    show_hint: bool
    hint_gap_lines: int


class PromptLocalPanelFormatter:
    @staticmethod
    def preferred_height(
            *,
            lines: list[PromptLocalPanelLine],
            width: int,
            max_height: int,
            hint: str,
    ) -> int:
        if max_height <= 0:
            return 0
        themed_lines = PromptLocalPanelFormatter._themed_lines(lines)
        body_visual_lines = sum(
            PromptLocalPanelFormatter._line_visual_line_count(line, width)
            for line in themed_lines
        )
        chrome_height = PromptLocalPanelFormatter._preferred_chrome_height(
            body_visual_lines=body_visual_lines,
            hint=hint,
        )
        return max(1, min(body_visual_lines + chrome_height, max_height))

    @staticmethod
    def compose(
            *,
            spec: PromptLocalPanelSpec,
            input_frame: InputFrameRenderer | None = None,
    ) -> FormattedText:
        del input_frame
        themed_lines = PromptLocalPanelFormatter._themed_lines(spec.lines)
        layout = PromptLocalPanelFormatter._layout(
            height=spec.height,
            has_body_lines=bool(themed_lines),
            hint=spec.hint,
        )
        visible_lines = (
            PromptLocalPanelFormatter._scroll_lines(
                lines=themed_lines,
                max_lines=layout.body_window_size,
                focus_line=spec.focus_line,
                hidden_above=spec.hidden_above,
                hidden_below=spec.hidden_below,
                pinned_top_line_count=spec.pinned_top_line_count,
            )
            if layout.body_window_size > 0
            else []
        )
        palette = TuiThemeCatalog.palette()
        hint_style = f"fg:{palette.inactive}"

        parts: list[tuple[str, str]] = []
        if visible_lines:
            for index, line_fragments in enumerate(visible_lines):
                parts.extend(PromptLocalPanelFormatter._truncate_fragments(line_fragments, spec.width))
                if index != len(visible_lines) - 1:
                    parts.append(("", "\n"))
        if layout.show_hint:
            if visible_lines:
                parts.append(("", "\n" * (layout.hint_gap_lines + 1)))
            parts.append((hint_style, PromptLocalPanelFormatter._truncate(f"  {spec.hint}", spec.width)))
        return FormattedText(parts)

    @staticmethod
    def _layout(
            *,
            height: int,
            has_body_lines: bool,
            hint: str,
    ) -> _PromptLocalPanelLayout:
        if height <= 0:
            return _PromptLocalPanelLayout(
                body_window_size=0,
                show_hint=False,
                hint_gap_lines=0,
            )

        if not hint.strip():
            return _PromptLocalPanelLayout(
                body_window_size=max(height, 1) if has_body_lines else 0,
                show_hint=False,
                hint_gap_lines=0,
            )

        if not has_body_lines:
            return _PromptLocalPanelLayout(
                body_window_size=0,
                show_hint=True,
                hint_gap_lines=0,
            )

        if height <= 1:
            return _PromptLocalPanelLayout(
                body_window_size=1,
                show_hint=False,
                hint_gap_lines=0,
            )

        hint_gap_lines = 1 if height >= 3 else 0
        return _PromptLocalPanelLayout(
            body_window_size=max(height - (hint_gap_lines + 1), 1),
            show_hint=True,
            hint_gap_lines=hint_gap_lines,
        )

    @staticmethod
    def _preferred_chrome_height(*, body_visual_lines: int, hint: str) -> int:
        if not hint.strip():
            return 0
        return 2 if body_visual_lines > 0 else 1

    @staticmethod
    def _scroll_lines(
            *,
            lines: list[list[PromptLocalPanelFragment]],
            max_lines: int,
            focus_line: int | None,
            hidden_above: bool = False,
            hidden_below: bool = False,
            pinned_top_line_count: int = 0,
    ) -> list[list[PromptLocalPanelFragment]]:
        return ViewportLineScroller.scroll(
            lines,
            max_lines=max_lines,
            focus_line=focus_line,
            hidden_above=hidden_above,
            hidden_below=hidden_below,
            pinned_top_line_count=pinned_top_line_count,
            marker_factory=lambda direction, active: [
                (
                    themed_style("subtle"),
                    "  ↑" if active and direction == "up" else ("  ↓" if active else "   "),
                )
            ],
        )

    @staticmethod
    def _themed_lines(lines: list[PromptLocalPanelLine]) -> list[list[PromptLocalPanelFragment]]:
        return [
            PromptLocalPanelFormatter._normalize_line(line)
            for line in lines
        ]

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        limit = max(width, 1)
        if len(text) <= limit:
            return text
        if limit <= 1:
            return text[:1]
        return text[: limit - 1] + "…"

    @staticmethod
    def _normalize_line(line: PromptLocalPanelLine) -> list[PromptLocalPanelFragment]:
        if _is_simple_fragment(line):
            style, text = line
            return [(style, text)]
        return list(cast(list[PromptLocalPanelFragment] | tuple[PromptLocalPanelFragment, ...], line))

    @staticmethod
    def _truncate_fragments(
            fragments: list[PromptLocalPanelFragment],
            width: int,
    ) -> list[PromptLocalPanelFragment]:
        limit = max(width, 1)
        if not fragments:
            return []

        consumed = 0
        output: list[PromptLocalPanelFragment] = []
        for style, text in fragments:
            if consumed >= limit:
                break
            kept_chars: list[str] = []
            for character in text:
                char_width = max(get_cwidth(character), 0)
                if consumed + char_width > limit:
                    break
                kept_chars.append(character)
                consumed += char_width
            if kept_chars:
                output.append((style, "".join(kept_chars)))
            if len(kept_chars) != len(text):
                break

        plain_text = "".join(text for _style, text in fragments)
        if sum(max(get_cwidth(character), 0) for character in plain_text) <= limit:
            return output
        if limit <= 1:
            return [(output[-1][0] if output else fragments[0][0], "…")]

        current_width = sum(
            max(get_cwidth(character), 0)
            for _style, text in output
            for character in text
        )
        while output and current_width >= limit:
            style, text = output[-1]
            if not text:
                output.pop()
                continue
            trimmed = text[:-1]
            current_width -= max(get_cwidth(text[-1]), 0)
            if trimmed:
                output[-1] = (style, trimmed)
            else:
                output.pop()
        ellipsis_style = output[-1][0] if output else fragments[0][0]
        output.append((ellipsis_style, "…"))
        return output

    @staticmethod
    def _line_visual_line_count(
            fragments: list[PromptLocalPanelFragment],
            width: int,
    ) -> int:
        del fragments, width
        # Prompt-local config panels always render one logical row per entry and
        # truncate horizontally inside that row rather than wrapping.
        return 1


class PromptLocalInputFrameRenderer(InputFrameRenderer):
    pass
