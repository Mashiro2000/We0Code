from __future__ import annotations

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth
from rich.segment import Segment
from rich.style import Style as RichStyle

from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.tui.keyboard import KeyInput
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.question_ui import (
    NextOption,
    QuestionSelectionUI,
    QuestionState,
    ReviewOption,
    TERMINAL_BLOCK_CURSOR,
    TextOption,
    TypeSomethingOption,
    TYPE_SOMETHING_PLACEHOLDER,
)
from we0_agent.tui.rich_console import console, render_markdown
from we0_agent.tui.theme_tokens import (
    current_palette,
    remap_rich_color_name,
    resolve_teammate_color,
    style as themed_style,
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
        top_border = self._top_border_fragments(width=width, input_frame=input_frame)
        if top_border:
            parts.extend(top_border)
            parts.append(("", "\n"))
        title_parts = self._title_fragments()
        if title_parts:
            parts.extend(title_parts)
            parts.append(("", "\n"))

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
        border_height = 1 if self._requesting_agent_name() else 0
        title_height = 1 if self._title_fragments() else 0
        return border_height + title_height + len(self._render_lines(width=width))

    def _requesting_agent_name(self) -> str:
        requesting_agent_name = self._payload.metadata.get("requesting_agent_name")
        if not isinstance(requesting_agent_name, str) or not requesting_agent_name.strip():
            return ""
        return requesting_agent_name.strip()

    def _plan_request_kind(self) -> str:
        value = self._payload.metadata.get("plan_request_kind")
        if not isinstance(value, str) or not value.strip():
            return ""
        return value.strip()

    def _current_title_text(self) -> str:
        is_review = self._ui._page >= len(self._ui._states)
        if is_review:
            if self._plan_request_kind() == "teammate_plan_approval":
                return "Review your decision"
            return "Review your answers"
        if self._plan_request_kind() == "teammate_plan_approval":
            if self._ui._page < len(self._ui._states):
                state = self._ui._states[self._ui._page]
                header = " ".join((state.header or "").split()).strip()
                return header or "Plan review"
            return "Plan review"
        question_text = self._page_question_text()
        if question_text:
            if self._should_render_question_body(question_text):
                state = self._ui._states[self._ui._page]
                header = " ".join((state.header or "").split()).strip()
                return header or "Question"
            return question_text
        return "Question"

    def _title_fragments(self) -> list[_Fragment]:
        title = self._current_title_text().strip()
        if not title:
            return []
        return [(themed_style("text", bold=True), title)]

    def _requesting_agent_color(self) -> str:
        requesting_agent_color = self._payload.metadata.get("requesting_agent_color")
        if not isinstance(requesting_agent_color, str) or not requesting_agent_color.strip():
            return ""
        return requesting_agent_color.strip()

    @staticmethod
    def _badge_text_color(background: str) -> str:
        palette = current_palette()
        normalized = background.strip()
        if not normalized.startswith("#") or len(normalized) != 7:
            return palette.inverse_text
        try:
            red = int(normalized[1:3], 16)
            green = int(normalized[3:5], 16)
            blue = int(normalized[5:7], 16)
        except ValueError:
            return palette.inverse_text
        brightness = (red * 299 + green * 587 + blue * 114) / 1000
        return palette.inverse_text if brightness >= 128 else palette.text

    def _requester_badge_style(self) -> str:
        background = resolve_teammate_color(self._requesting_agent_color()) or resolve_teammate_color("cyan")
        text_color = PromptQuestionPanel._badge_text_color(background)
        return f"bg:{background} fg:{text_color} bold"

    def _top_border_fragments(
        self,
        *,
        width: int,
        input_frame: InputFrameRenderer,
    ) -> list[_Fragment]:
        requester = self._requesting_agent_name()
        if not requester:
            return []
        rendered = input_frame.render_header_line(
            width=max(width, 1),
            right_text=f" @{requester} ",
            right_style=self._requester_badge_style(),
        )
        return [(style, text) for style, text, *_rest in rendered]

    def _page_question_text(self) -> str:
        if self._ui._page >= len(self._ui._states):
            return ""
        return " ".join(self._ui._states[self._ui._page].question.split()).strip()

    @staticmethod
    def _should_render_question_body(text: str) -> bool:
        stripped = text.strip()
        if not stripped:
            return False
        if "\n" in stripped:
            return True
        return any(token in stripped for token in ("`", "*", "#", "- ", "1. "))

    def _render_lines(self, *, width: int) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        is_review = self._ui._page >= len(self._ui._states)
        state = self._ui._review_state if is_review else self._ui._states[self._ui._page]

        lines.append(self._navigation_fragments(width=width, is_review=is_review))
        lines.append([])
        if not is_review and self._should_render_question_body(state.question):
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
            lines.append([(themed_style("subtle"), self._review_ready_copy())])
            lines.append([])
            lines.extend(self._option_lines(state, width=width))
        else:
            left_width, right_width = self._split_widths(width)
            option_lines = self._option_lines(state, width=left_width)
            preview_lines = self._preview_lines(state, is_review=is_review, width=right_width)
            if preview_lines and width >= 90:
                lines.extend(
                    self._render_split_section(
                        left_lines=option_lines,
                        right_lines=preview_lines,
                        width=width,
                        left_width=left_width,
                        right_width=right_width,
                    )
                )
            else:
                lines.extend(option_lines)
                if preview_lines:
                    lines.append([])
                    lines.extend(preview_lines)

        lines.append([])
        lines.append(
            [
                (
                    themed_style("subtle"),
                    self._hint_text(
                        state.multi_select,
                        supports_custom_input=any(isinstance(option, TypeSomethingOption) for option in state.options),
                        editing=self._ui.is_editing_type_option(),
                        is_review=is_review,
                    ),
                )
            ]
        )
        return lines

    def _navigation_fragments(self, *, width: int, is_review: bool) -> list[_Fragment]:
        question_count = max(len(self._ui._states), 1)
        item_budget = max((width - 4) // (question_count + 1), 6)
        parts: list[_Fragment] = [
            (
                themed_style("inactive" if self._ui._page <= 0 else "subtle"),
                "← ",
            )
        ]
        for index, state in enumerate(self._ui._states):
            answered = bool(state.selected)
            checkbox = "☒" if answered else "☐"
            header = self._truncate_plain_text(
                state.header or f"Q{index + 1}",
                max(item_budget - 4, 3),
            )
            active = index == self._ui._page and not is_review
            parts.extend(
                self._navigation_item_fragments(
                    f" {checkbox} {header} ",
                    active=active,
                    answered=answered,
                )
            )
        parts.extend(
            self._navigation_item_fragments(
                " ✔ Submit ",
                active=is_review,
                answered=all(bool(state.selected) for state in self._ui._states),
            )
        )
        parts.append(
            (
                themed_style("inactive" if is_review else "subtle"),
                " →",
            )
        )
        return parts

    def _navigation_item_fragments(
        self,
        text: str,
        *,
        active: bool,
        answered: bool,
    ) -> list[_Fragment]:
        palette = current_palette()
        if active:
            return [(f"fg:{palette.text} bg:{palette.selection_bg}", text)]
        if answered:
            return [(themed_style("text"), text)]
        return [(themed_style("inactive"), text)]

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

    def _review_ready_copy(self) -> str:
        if self._plan_request_kind() == "teammate_plan_approval":
            return "Ready to submit your decision?"
        return "Ready to submit your answers?"

    @staticmethod
    def _indented_markdown_lines(
        text: str,
        *,
        width: int,
        first_prefix: str,
        next_prefix: str,
        fallback_style: str,
    ) -> list[list[_Fragment]]:
        rendered = _MarkdownPromptFormatter.render_lines(text, width=max(width, 1), fallback_style=fallback_style)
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
            prefix = f"  {cursor} {index + 1}. "
            prefix_style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            description_prefix_width = get_cwidth(prefix) + (4 if state.multi_select else 0)
            description_prefix = " " * description_prefix_width

            if isinstance(option, ReviewOption):
                style = themed_style("accent", bold=True) if focused else themed_style("text")
                lines.append([(prefix_style, prefix), (style, option.label)])
                continue

            if isinstance(option, TypeSomethingOption):
                typed_value = "" if option.label == TYPE_SOMETHING_PLACEHOLDER else option.label
                display_label = "Other"
                if typed_value:
                    display_label = f"Other: {typed_value}"
                label_style = themed_style("text")
                editing = focused and self._ui.is_editing_type_option()
                if editing:
                    display_label = "Other: "
                    if typed_value:
                        display_label += typed_value
                    display_label += TERMINAL_BLOCK_CURSOR
                    label_style = themed_style("accent", bold=True) if typed_value else themed_style("accent", bold=True)
                elif focused:
                    label_style = themed_style("accent", bold=True)
                elif typed_value:
                    label_style = themed_style("success") if selected else themed_style("text")
                line: list[_Fragment] = [(prefix_style, prefix)]
                if state.multi_select:
                    line.append((themed_style("success") if selected else themed_style("inactive"), "[✔] " if selected else "[ ] "))
                    line.extend(
                        self._type_option_fragments(
                            display_label,
                            label_style=label_style,
                            editing=editing,
                        )
                    )
                else:
                    line.extend(
                        self._type_option_fragments(
                            display_label,
                            label_style=label_style,
                            editing=editing,
                        )
                    )
                lines.append(line)
                continue

            if isinstance(option, NextOption):
                style = themed_style("accent", bold=True) if focused else themed_style("text")
                lines.append([(prefix_style, prefix), (style, option.label)])
                continue

            assert isinstance(option, TextOption)
            line = [(prefix_style, prefix)]
            if state.multi_select:
                line.append((themed_style("success") if selected else themed_style("inactive"), "[✔] " if selected else "[ ] "))
                label_style = themed_style("success") if selected else (
                    themed_style("accent", bold=True) if focused else themed_style("text")
                )
                line.append((label_style, option.label))
            else:
                label_style = themed_style("success") if selected else (
                    themed_style("accent", bold=True) if focused else themed_style("text")
                )
                suffix = " ✔" if selected else ""
                line.append((label_style, f"{option.label}{suffix}"))
            lines.append(line)
            if option.description:
                description_lines = _MarkdownPromptFormatter.render_lines(
                    option.description,
                    width=max(width - description_prefix_width, 16),
                    fallback_style=themed_style("inactive"),
                )
                if description_lines:
                    for description_line in description_lines:
                        lines.append([(themed_style("inactive"), description_prefix), *description_line])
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
            rows.append([*left_rendered, ("", " " * (padding + gap)), *right_rendered])
        return rows

    @staticmethod
    def _split_widths(width: int) -> tuple[int, int]:
        gap = 3
        left_width = min(24, max(20, width // 5))
        right_width = max(width - left_width - gap, 30)
        return left_width, right_width

    @staticmethod
    def _hint_text(
        multi_select: bool,
        *,
        supports_custom_input: bool,
        editing: bool,
        is_review: bool,
    ) -> str:
        if editing:
            return "Type answer · Enter to finish · Esc to cancel"
        if is_review:
            return "Enter to select · ←/→ switch tab · ↑/↓ move · Esc to cancel"
        if multi_select:
            if supports_custom_input:
                return "Enter to toggle · Tab edit Other · ←/→ switch tab · ↑/↓ move · Esc to cancel"
            return "Enter to toggle · ←/→ switch tab · ↑/↓ move · Esc to cancel"
        if supports_custom_input:
            return "Enter to select · Tab edit Other · ←/→ switch tab · ↑/↓ move · Esc to cancel"
        return "Enter to select · ←/→ switch tab · ↑/↓ move · Esc to cancel"

    @staticmethod
    def _truncate_plain_text(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if get_cwidth(text) <= width:
            return text
        if width == 1:
            return "…"
        truncated = ""
        consumed = 0
        for character in text:
            char_width = get_cwidth(character)
            if consumed + char_width > width - 1:
                break
            truncated += character
            consumed += char_width
        return f"{truncated}…"

    @staticmethod
    def _truncate_fragments(fragments: list[_Fragment], width: int) -> list[_Fragment]:
        if not fragments:
            return [("", "")]
        remaining = max(width, 0)
        rendered: list[_Fragment] = []
        for style, text in fragments:
            if remaining <= 0:
                break
            text_width = get_cwidth(text)
            if text_width <= remaining:
                rendered.append((style, text))
                remaining -= text_width
                continue
            if remaining == 1:
                rendered.append((style, "…"))
                remaining = 0
                break
            truncated = ""
            consumed = 0
            for character in text:
                char_width = get_cwidth(character)
                if consumed + char_width > remaining - 1:
                    break
                truncated += character
                consumed += char_width
            rendered.append((style, f"{truncated}…"))
            remaining = 0
        return rendered or [("", "")]

    @staticmethod
    def _fragments_width(fragments: list[_Fragment]) -> int:
        return sum(get_cwidth(text) for _style, text in fragments)

    @staticmethod
    def _type_option_fragments(
        display_label: str,
        *,
        label_style: str,
        editing: bool,
    ) -> list[_Fragment]:
        del editing
        return [(label_style, display_label)]
