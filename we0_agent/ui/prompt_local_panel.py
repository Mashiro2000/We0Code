from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.theme_tokens import remap_prompt_toolkit_style, style as themed_style

PanelChromeMode = Literal["legacy", "prompt_local"]


@dataclass(slots=True, frozen=True)
class PromptLocalPanelSpec:
    width: int
    height: int
    lines: list[tuple[str, str]]
    hint: str
    focus_line: int | None = None
    pinned_top_line_count: int = 0


class PromptLocalPanelFormatter:
    _LEGACY_BODY_HARD_CAP = 18
    _LEGACY_VERTICAL_CHROME = 6
    _PROMPT_LOCAL_VERTICAL_CHROME = 4

    @staticmethod
    def compose(
            *,
            spec: PromptLocalPanelSpec,
            input_frame: InputFrameRenderer,
    ) -> FormattedText:
        chrome_mode: PanelChromeMode = (
            "prompt_local"
            if isinstance(input_frame, PromptLocalInputFrameRenderer)
            else "legacy"
        )
        if chrome_mode == "prompt_local":
            return PromptLocalPanelFormatter._compose_prompt_local(spec)
        return PromptLocalPanelFormatter._compose_legacy(spec, input_frame=input_frame)

    @staticmethod
    def _compose_legacy(
            spec: PromptLocalPanelSpec,
            *,
            input_frame: InputFrameRenderer,
    ) -> FormattedText:
        themed_lines = PromptLocalPanelFormatter._themed_lines(spec.lines)
        visible_lines = PromptLocalPanelFormatter._scroll_lines(
            lines=themed_lines,
            max_lines=PromptLocalPanelFormatter._legacy_body_window_size(spec.height),
            focus_line=spec.focus_line,
            pinned_top_line_count=spec.pinned_top_line_count,
        )
        parts: list[tuple[str, str]] = []
        parts.extend((fragment[0], fragment[1]) for fragment in input_frame.render_top_border_formatted(spec.width))
        if visible_lines:
            parts.append(("", "\n\n"))
            for index, (style, line) in enumerate(visible_lines):
                parts.append((style, PromptLocalPanelFormatter._truncate(line, spec.width)))
                if index != len(visible_lines) - 1:
                    parts.append(("", "\n"))
        parts.append(("", "\n\n\n"))
        parts.append((themed_style("subtle"), PromptLocalPanelFormatter._truncate(f"  {spec.hint}", spec.width)))
        return FormattedText(parts)

    @staticmethod
    def _compose_prompt_local(spec: PromptLocalPanelSpec) -> FormattedText:
        palette = TuiThemeCatalog.palette()
        themed_lines = PromptLocalPanelFormatter._themed_lines(spec.lines)
        visible_lines = PromptLocalPanelFormatter._scroll_lines(
            lines=themed_lines,
            max_lines=PromptLocalPanelFormatter._prompt_local_body_window_size(spec.height),
            focus_line=spec.focus_line,
            pinned_top_line_count=spec.pinned_top_line_count,
        )
        divider_style = f"fg:{palette.prompt_border}"
        hint_style = f"fg:{palette.inactive}"

        parts: list[tuple[str, str]] = [
            (divider_style, "─" * max(spec.width, 1)),
        ]
        if visible_lines:
            parts.append(("", "\n\n"))
            for index, (style, line) in enumerate(visible_lines):
                parts.append((style, PromptLocalPanelFormatter._truncate(line, spec.width)))
                if index != len(visible_lines) - 1:
                    parts.append(("", "\n"))
        if spec.hint.strip():
            parts.append(("", "\n\n"))
            parts.append((hint_style, PromptLocalPanelFormatter._truncate(f"  {spec.hint}", spec.width)))
        return FormattedText(parts)

    @staticmethod
    def _legacy_body_window_size(height: int) -> int:
        return min(
            PromptLocalPanelFormatter._LEGACY_BODY_HARD_CAP,
            max(height - PromptLocalPanelFormatter._LEGACY_VERTICAL_CHROME, 3),
        )

    @staticmethod
    def _prompt_local_body_window_size(height: int) -> int:
        return max(height - PromptLocalPanelFormatter._PROMPT_LOCAL_VERTICAL_CHROME, 1)

    @staticmethod
    def _scroll_lines(
            *,
            lines: list[tuple[str, str]],
            max_lines: int,
            focus_line: int | None,
            pinned_top_line_count: int = 0,
    ) -> list[tuple[str, str]]:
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
            visible[0] = (themed_style("subtle"), "  ↑")
        if end < len(lines) and visible:
            visible[-1] = (themed_style("subtle"), "  ↓")
        return visible

    @staticmethod
    def _themed_lines(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
        return [
            (remap_prompt_toolkit_style(style), text)
            for style, text in lines
        ]

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        limit = max(width, 1)
        if len(text) <= limit:
            return text
        if limit <= 1:
            return text[:1]
        return text[: limit - 1] + "…"


class PromptLocalInputFrameRenderer(InputFrameRenderer):
    pass
