from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias, TypeGuard, cast

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import style as themed_style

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


class PromptLocalPanelFormatter:
    _PROMPT_LOCAL_VERTICAL_CHROME = 4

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
        chrome_height = 4 if hint.strip() else 2
        return max(1, min(body_visual_lines + chrome_height, max_height))

    @staticmethod
    def compose(
            *,
            spec: PromptLocalPanelSpec,
            input_frame: InputFrameRenderer | None = None,
    ) -> FormattedText:
        del input_frame
        palette = TuiThemeCatalog.palette()
        themed_lines = PromptLocalPanelFormatter._themed_lines(spec.lines)
        visible_lines = PromptLocalPanelFormatter._scroll_lines(
            lines=themed_lines,
            max_lines=PromptLocalPanelFormatter._prompt_local_body_window_size(spec.height),
            focus_line=spec.focus_line,
            pinned_top_line_count=spec.pinned_top_line_count,
        )
        divider_style = f"fg:{palette.suggestion}"
        hint_style = f"fg:{palette.inactive}"

        parts: list[tuple[str, str]] = [
            (divider_style, "─" * max(spec.width, 1)),
        ]
        if visible_lines:
            parts.append(("", "\n\n"))
            for index, line_fragments in enumerate(visible_lines):
                parts.extend(PromptLocalPanelFormatter._truncate_fragments(line_fragments, spec.width))
                if index != len(visible_lines) - 1:
                    parts.append(("", "\n"))
        if spec.hint.strip():
            parts.append(("", "\n\n"))
            parts.append((hint_style, PromptLocalPanelFormatter._truncate(f"  {spec.hint}", spec.width)))
        return FormattedText(parts)

    @staticmethod
    def _prompt_local_body_window_size(height: int) -> int:
        return max(height - PromptLocalPanelFormatter._PROMPT_LOCAL_VERTICAL_CHROME, 1)

    @staticmethod
    def _scroll_lines(
            *,
            lines: list[list[PromptLocalPanelFragment]],
            max_lines: int,
            focus_line: int | None,
            pinned_top_line_count: int = 0,
    ) -> list[list[PromptLocalPanelFragment]]:
        if len(lines) <= max_lines:
            return lines

        if 0 < pinned_top_line_count < max_lines:
            pinned = lines[:pinned_top_line_count]
            body_lines = lines[pinned_top_line_count:]
            if not body_lines:
                return pinned[:max_lines]

            body_window = max_lines - pinned_top_line_count
            body_focus = None
            if focus_line is not None and focus_line >= pinned_top_line_count:
                body_focus = focus_line - pinned_top_line_count
            body_visible = PromptLocalPanelFormatter._scroll_lines(
                lines=body_lines,
                max_lines=body_window,
                focus_line=body_focus,
                pinned_top_line_count=0,
            )
            return list(pinned) + body_visible

        target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
        start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
        end = start + max_lines

        visible = list(lines[start:end])
        if start > 0 and visible:
            visible[0] = [(themed_style("subtle"), "  ↑")]
        if end < len(lines) and visible:
            visible[-1] = [(themed_style("subtle"), "  ↓")]
        return visible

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
        limit = max(width, 1)
        if not fragments:
            return 1
        plain = "".join(text for _style, text in fragments)
        display_width = max(get_cwidth(plain), 0)
        return max((display_width + limit - 1) // limit, 1)


class PromptLocalInputFrameRenderer(InputFrameRenderer):
    pass
