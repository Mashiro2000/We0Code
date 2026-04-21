from __future__ import annotations

from rich.segment import Segment
from rich.style import Style as RichStyle
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.ui.console import console, render_markdown
from we0_agent.ui.keyboard import KeyInput
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.theme_tokens import remap_rich_color_name, style as themed_style
from we0_agent.ui.question_ui import (
    NextOption,
    QuestionSelectionUI,
    QuestionState,
    ReviewOption,
    TextOption,
    TypeSomethingOption,
    TYPE_SOMETHING_PLACEHOLDER,
)

_Fragment = tuple[str, str]


class _MarkdownPromptFormatter:
    @staticmethod
    def render_lines(
        text: str,
        *,
        width: int,
        fallback_style: str,
    ) -> list[list[_Fragment]]:
        stripped = text.strip()
        if not stripped:
            return []
        rendered_lines = console.render_lines(
            render_markdown(stripped),
            console.options.update(width=max(width, 1)),
            pad=False,
            new_lines=False,
        )
        lines: list[list[_Fragment]] = []
        for segments in rendered_lines:
            line: list[_Fragment] = []
            for segment in segments:
                if not segment.text:
                    continue
                line.append(
                    (
                        _MarkdownPromptFormatter._to_prompt_toolkit_style(
                            segment.style,
                            fallback_style=fallback_style,
                        ),
                        segment.text,
                    )
                )
            lines.append(line or [(fallback_style, "")])
        return lines

    @staticmethod
    def _to_prompt_toolkit_style(
        style: RichStyle | None,
        *,
        fallback_style: str,
    ) -> str:
        style_parts: list[str] = [fallback_style]
        if style is None:
            return fallback_style

        foreground = _MarkdownPromptFormatter._color_token(style.color, prefix="fg")
        if foreground:
            style_parts.append(foreground)

        background = _MarkdownPromptFormatter._color_token(style.bgcolor, prefix="bg")
        if background:
            style_parts.append(background)

        if style.bold:
            style_parts.append("bold")
        if style.italic:
            style_parts.append("italic")
        if style.underline:
            style_parts.append("underline")
        if style.strike:
            style_parts.append("strike")
        if style.dim:
            style_parts.append("dim")
        if style.reverse:
            style_parts.append("reverse")

        return " ".join(style_parts)

    @staticmethod
    def _color_token(color: object | None, *, prefix: str) -> str:
        if color is None:
            return ""
        name = getattr(color, "name", None)
        if not isinstance(name, str) or not name or name == "default":
            return ""
        return f"{prefix}:{remap_rich_color_name(name)}"


class PromptQuestionPanel:
    def __init__(self, payload: QuestionAskedPayload) -> None:
        self._payload = payload
        self._ui = QuestionSelectionUI(payload)
        try:
            self._ui.setup()
        except RuntimeError:
            self._ui._states = self._ui.build_states()

    @property
    def call_id(self) -> str:
        return self._payload.id

    def handle_key(self, key: KeyInput) -> bool:
        return self._ui.handle_key(key)

    def begin_focused_type_text_edit(self) -> bool:
        return self._ui.begin_focused_type_text_edit()

    def begin_selected_input_edit(self) -> bool:
        return self.begin_focused_type_text_edit()

    def end_focused_type_text_edit(self) -> None:
        self._ui.end_focused_type_text_edit()

    def end_selected_input_edit(self) -> None:
        self.end_focused_type_text_edit()

    def is_editing_type_option(self) -> bool:
        return self._ui.is_editing_type_option()

    def is_editing_selected_input(self) -> bool:
        return self.is_editing_type_option()

    def supports_selected_input(self) -> bool:
        return self._ui.is_type_option_focused()

    def append_selected_input_text(self, text: str) -> None:
        if not self.supports_selected_input():
            return
        clean = "".join(ch for ch in text if ch.isprintable())
        if not clean:
            return
        current = self._ui.focused_type_text()
        self._ui.update_focused_type_text(current + clean)

    def pop_selected_input_char(self) -> None:
        if not self.supports_selected_input():
            return
        current = self._ui.focused_type_text()
        self._ui.update_focused_type_text(current[:-1])

    def render(self, *, width: int, input_frame: InputFrameRenderer) -> FormattedText:
        parts: list[_Fragment] = []
        title = self._border_title()
        if title:
            parts.extend([
                ("", title),
                ("", "\n"),
            ])

        lines = self._render_lines(width=width)
        if lines:
            if parts:
                parts.append(("", "\n"))
            for index, line in enumerate(lines):
                parts.extend(self._truncate_fragments(line, width))
                if index != len(lines) - 1:
                    parts.append(("", "\n"))

        return FormattedText(parts)

    def line_count(self, *, width: int) -> int:
        title_height = 1 if self._border_title() else 0
        return title_height + len(self._render_lines(width=width))

    def _border_title(self) -> str | None:
        requesting_agent_name = self._payload.metadata.get("requesting_agent_name")
        if not isinstance(requesting_agent_name, str) or not requesting_agent_name.strip():
            return None
        return f"@{requesting_agent_name.strip()}"

    def _render_lines(self, *, width: int) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        is_review = self._ui._page >= len(self._ui._states)
        state = self._ui._review_state if is_review else self._ui._states[self._ui._page]

        lines.append(self._tab_bar_fragments(is_review=is_review))
        lines.append([])
        question_lines = _MarkdownPromptFormatter.render_lines(
            state.question,
            width=width,
            fallback_style=themed_style("accent", bold=True),
        )
        lines.extend(question_lines or [[(themed_style("accent", bold=True), state.question)]])
        lines.append([])

        if is_review:
            lines.extend(self._review_lines(width=width))
            if self._ui._review_error:
                lines.append([])
                lines.append([(themed_style("error", bold=True), self._ui._review_error)])
            lines.append([])
            lines.append([(themed_style("subtle"), "Ready to submit your answers?")])
            lines.append([])
            lines.extend(self._option_lines(state, width=width))
        else:
            split_widths = self._split_widths(width)
            option_lines = self._option_lines(state, width=split_widths[0])
            preview_lines = self._preview_lines(
                state,
                is_review=is_review,
                width=split_widths[1],
            )
            if preview_lines and width >= 90:
                lines.extend(
                    self._render_split_section(
                        left_lines=option_lines,
                        right_lines=preview_lines,
                        width=width,
                        left_width=split_widths[0],
                        right_width=split_widths[1],
                    )
                )
            else:
                lines.extend(option_lines)
                if preview_lines:
                    lines.append([])
                    lines.extend(preview_lines)

        lines.append([])
        lines.append([
            (themed_style("subtle"), self._hint_text(
                state.multi_select,
                editing=self._ui.is_editing_type_option(),
                is_review=is_review,
            ))
        ])
        return lines

    def _tab_bar_fragments(self, *, is_review: bool) -> list[_Fragment]:
        parts: list[_Fragment] = [(themed_style("subtle"), "← ")]
        for index, state in enumerate(self._ui._states):
            if index < self._ui._page:
                parts.append((themed_style("inactive"), f"☒ {state.header}  "))
            elif index == self._ui._page and not is_review:
                parts.append((themed_style("text", bold=True), f"☐ {state.header}  "))
            else:
                parts.append((themed_style("subtle"), f"☐ {state.header}  "))
        submit_style = themed_style("success", bold=True) if is_review else themed_style("subtle")
        parts.append((submit_style, "✔ Submit"))
        parts.append((themed_style("subtle"), " →"))
        return parts

    def _review_lines(self, *, width: int) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        for state in self._ui._states:
            lines.extend(
                self._indented_markdown_lines(
                    state.question,
                    width=max(width - 3, 16),
                    first_prefix=" ● ",
                    next_prefix="   ",
                    fallback_style=themed_style("inactive"),
                )
            )
            if state.selected:
                lines.append([(themed_style("success"), f"   → {self._ui._format_answers(state)}")])
            else:
                lines.append([(themed_style("error"), "   → Required")])
        return lines

    @staticmethod
    def _indented_markdown_lines(
        text: str,
        *,
        width: int,
        first_prefix: str,
        next_prefix: str,
        fallback_style: str,
    ) -> list[list[_Fragment]]:
        rendered = _MarkdownPromptFormatter.render_lines(
            text,
            width=max(width, 1),
            fallback_style=fallback_style,
        )
        if not rendered:
            rendered = [[(fallback_style, text)]]
        lines: list[list[_Fragment]] = []
        for index, line in enumerate(rendered):
            prefix = first_prefix if index == 0 else next_prefix
            lines.append([(themed_style("inactive"), prefix), *line])
        return lines

    def _option_lines(self, state: QuestionState, *, width: int) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        for index, option in enumerate(state.options):
            focused = index == state.focused
            selected = index in state.selected
            cursor = "❯" if focused else " "

            if isinstance(option, ReviewOption):
                style = themed_style("text", bold=True) if focused else themed_style("inactive")
                lines.append([
                    ("", f"  {cursor} {index + 1}. "),
                    (style, option.label),
                ])
                continue

            if isinstance(option, TypeSomethingOption):
                display_label = option.label
                label_style = themed_style("inactive")
                editing = focused and self._ui.is_editing_type_option()
                if editing:
                    label_style = themed_style("text", bold=True)
                elif focused:
                    label_style = (
                        themed_style("text", bold=True)
                        if display_label != TYPE_SOMETHING_PLACEHOLDER
                        else themed_style("inactive")
                    )
                elif display_label != TYPE_SOMETHING_PLACEHOLDER:
                    label_style = themed_style("success") if selected else themed_style("inactive")

                line: list[_Fragment] = [("", f"  {cursor} {index + 1}. ")]
                if state.multi_select:
                    line.append(("", "[✔] " if selected else "[ ] "))
                    line.extend(self._type_option_fragments(display_label, label_style=label_style, editing=editing))
                else:
                    suffix = " ✔" if selected and not focused else ""
                    line.extend(self._type_option_fragments(
                        f"{display_label}{suffix}",
                        label_style=label_style,
                        editing=editing,
                    ))
                lines.append(line)
                continue

            if isinstance(option, NextOption):
                style = themed_style("text", bold=True) if focused else themed_style("inactive")
                lines.append([
                    ("", f"  {cursor} {index + 1}. "),
                    (style, option.label),
                ])
                continue

            assert isinstance(option, TextOption)
            line = [("", f"  {cursor} {index + 1}. ")]
            if state.multi_select:
                line.append(("", "[✔] " if selected else "[ ] "))
                label_style = (
                    themed_style("success")
                    if selected
                    else (
                        themed_style("text", bold=True)
                        if focused
                        else themed_style("inactive")
                    )
                )
                line.append((label_style, option.label))
            else:
                label_style = themed_style("text", bold=True) if focused else themed_style("inactive")
                suffix = " ✔" if selected else ""
                line.append((label_style, f"{option.label}{suffix}"))
            lines.append(line)
            if option.description and focused:
                description_lines = _MarkdownPromptFormatter.render_lines(
                    option.description,
                    width=max(width - 5, 16),
                    fallback_style=themed_style("subtle"),
                )
                if description_lines:
                    for description_line in description_lines:
                        lines.append([(themed_style("subtle"), "     "), *description_line])
        return lines

    @staticmethod
    def _preview_lines(
        state: QuestionState,
        *,
        is_review: bool,
        width: int,
    ) -> list[list[_Fragment]]:
        if is_review:
            return []
        option = state.options[state.focused]
        if not isinstance(option, TextOption) or not option.preview:
            return []
        lines: list[list[_Fragment]] = [[(themed_style("subtle"), "Preview:")]]
        markdown_lines = _MarkdownPromptFormatter.render_lines(
            option.preview,
            width=max(width - 2, 16),
            fallback_style=themed_style("inactive"),
        )
        for line in markdown_lines:
            lines.append([(themed_style("inactive"), "  "), *line])
        return lines

    @staticmethod
    def _render_split_section(
        *,
        left_lines: list[list[_Fragment]],
        right_lines: list[list[_Fragment]],
        width: int,
        left_width: int,
        right_width: int,
    ) -> list[list[_Fragment]]:
        gap = 4
        row_count = max(len(left_lines), len(right_lines))
        rows: list[list[_Fragment]] = []
        for index in range(row_count):
            left = left_lines[index] if index < len(left_lines) else [("", "")]
            right = right_lines[index] if index < len(right_lines) else [("", "")]
            left_rendered = PromptQuestionPanel._truncate_fragments(left, left_width)
            right_rendered = PromptQuestionPanel._truncate_fragments(right, right_width)
            padding = max(left_width - PromptQuestionPanel._fragments_width(left_rendered), 0)
            rows.append([
                *left_rendered,
                ("", " " * (padding + gap)),
                *right_rendered,
            ])
        return rows

    @staticmethod
    def _split_widths(width: int) -> tuple[int, int]:
        gap = 3
        left_width = min(24, max(20, width // 5))
        right_width = max(width - left_width - gap, 30)
        return left_width, right_width

    @staticmethod
    def _hint_text(multi_select: bool, *, editing: bool, is_review: bool) -> str:
        if editing:
            return "Type answer · Enter finish editing · Esc back"
        if is_review:
            return "Enter to select · Tab next option · ↑/↓ navigate · Esc to cancel"
        if multi_select:
            return (
                "Enter to toggle · Tab edit 'Type something' · Next goes to next page · "
                "←/→ switch tab · ↑/↓ navigate · Esc to cancel"
            )
        return (
            "Enter to select · Tab edit 'Type something' · "
            "←/→ switch tab · ↑/↓ navigate · Esc to cancel"
        )

    @staticmethod
    def _truncate_fragments(fragments: list[_Fragment], width: int) -> list[_Fragment]:
        if not fragments:
            return [("", "")]
        available = max(width, 1)
        remaining = available
        rendered: list[_Fragment] = []
        for style, text in fragments:
            if remaining <= 0:
                break
            if len(text) <= remaining:
                rendered.append((style, text))
                remaining -= len(text)
                continue
            if remaining == 1:
                rendered.append((style, "…"))
            else:
                rendered.append((style, text[: remaining - 1] + "…"))
            remaining = 0
        return rendered

    @staticmethod
    def _fragments_width(fragments: list[_Fragment]) -> int:
        return sum(get_cwidth(text) for _style, text in fragments)

    @staticmethod
    def _type_option_fragments(value: str, *, label_style: str, editing: bool) -> list[_Fragment]:
        if not editing:
            return [(label_style, value)]
        display_value = "" if value == TYPE_SOMETHING_PLACEHOLDER else value
        return [(label_style, display_value), ("[SetCursorPosition]", "")]
