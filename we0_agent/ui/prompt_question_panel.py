from __future__ import annotations

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.ui.keyboard import KeyInput
from we0_agent.ui.layout import InputFrameRenderer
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
            header = input_frame.render_header_line(
                width=width,
                right_text=title,
                right_style="bold fg:#38bdf8",
            )
        else:
            header = input_frame.render_top_border_formatted(width)
        parts.extend((fragment[0], fragment[1]) for fragment in header)

        lines = self._render_lines()
        if lines:
            parts.append(("", "\n"))
            for index, line in enumerate(lines):
                parts.extend(self._truncate_fragments(line, width))
                if index != len(lines) - 1:
                    parts.append(("", "\n"))

        return FormattedText(parts)

    def _border_title(self) -> str | None:
        requesting_agent_name = self._payload.metadata.get("requesting_agent_name")
        if not isinstance(requesting_agent_name, str) or not requesting_agent_name.strip():
            return None
        return f"@{requesting_agent_name.strip()}"

    def _render_lines(self) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        is_review = self._ui._page >= len(self._ui._states)
        state = self._ui._review_state if is_review else self._ui._states[self._ui._page]

        lines.append(self._tab_bar_fragments(is_review=is_review))
        lines.append([])
        lines.append([("bold fg:#38bdf8", state.question)])
        lines.append([])

        if is_review:
            lines.extend(self._review_lines())
            if self._ui._review_error:
                lines.append([])
                lines.append([("bold fg:#f87171", self._ui._review_error)])
            lines.append([])

        lines.extend(self._option_lines(state))

        preview_lines = self._preview_lines(state, is_review=is_review)
        if preview_lines:
            lines.append([])
            lines.extend(preview_lines)

        lines.append([])
        lines.append([("fg:#6b7280", self._hint_text(state.multi_select, editing=self._ui.is_editing_type_option()))])
        return lines

    def _tab_bar_fragments(self, *, is_review: bool) -> list[_Fragment]:
        parts: list[_Fragment] = [("fg:#6b7280", "← ")]
        for index, state in enumerate(self._ui._states):
            if index < self._ui._page:
                parts.append(("fg:#9ca3af", f"☒ {state.header}  "))
            elif index == self._ui._page and not is_review:
                parts.append(("bold fg:#ffffff", f"☐ {state.header}  "))
            else:
                parts.append(("fg:#6b7280", f"☐ {state.header}  "))
        submit_style = "bold fg:#4ade80" if is_review else "fg:#6b7280"
        parts.append((submit_style, "✔ Submit"))
        parts.append(("fg:#6b7280", " →"))
        return parts

    def _review_lines(self) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        for state in self._ui._states:
            lines.append([("fg:#9ca3af", f" ● {state.question}")])
            if state.selected:
                lines.append([("fg:#4ade80", f"   → {self._ui._format_answers(state)}")])
            else:
                lines.append([("fg:#f87171", "   → Required")])
        return lines

    def _option_lines(self, state: QuestionState) -> list[list[_Fragment]]:
        lines: list[list[_Fragment]] = []
        for index, option in enumerate(state.options):
            focused = index == state.focused
            selected = index in state.selected
            cursor = "❯" if focused else " "

            if isinstance(option, ReviewOption):
                style = "bold fg:#ffffff" if focused else "fg:#9ca3af"
                lines.append([
                    ("", f"  {cursor} {index + 1}. "),
                    (style, option.label),
                ])
                continue

            if isinstance(option, TypeSomethingOption):
                display_label = option.label
                label_style = "fg:#9ca3af"
                editing = focused and self._ui.is_editing_type_option()
                if editing:
                    label_style = "bold fg:#ffffff"
                elif focused:
                    label_style = "bold fg:#ffffff" if display_label != TYPE_SOMETHING_PLACEHOLDER else "fg:#9ca3af"
                elif display_label != TYPE_SOMETHING_PLACEHOLDER:
                    label_style = "fg:#4ade80" if selected else "fg:#d1d5db"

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
                style = "bold fg:#ffffff" if focused else "fg:#9ca3af"
                lines.append([
                    ("", f"  {cursor} {index + 1}. "),
                    (style, option.label),
                ])
                continue

            assert isinstance(option, TextOption)
            line = [("", f"  {cursor} {index + 1}. ")]
            if state.multi_select:
                line.append(("", "[✔] " if selected else "[ ] "))
                label_style = "fg:#4ade80" if selected else ("bold fg:#ffffff" if focused else "fg:#d1d5db")
                line.append((label_style, option.label))
            else:
                label_style = "bold fg:#ffffff" if focused else "fg:#d1d5db"
                suffix = " ✔" if selected else ""
                line.append((label_style, f"{option.label}{suffix}"))
            lines.append(line)
            if option.description and focused:
                lines.append([("fg:#6b7280", f"     {option.description}")])
        return lines

    @staticmethod
    def _preview_lines(state: QuestionState, *, is_review: bool) -> list[list[_Fragment]]:
        if is_review:
            return []
        option = state.options[state.focused]
        if not isinstance(option, TextOption) or not option.preview:
            return []
        lines: list[list[_Fragment]] = [[("fg:#6b7280", "Preview:")]]
        for line in option.preview.strip().splitlines():
            lines.append([("fg:#9ca3af", f"  {line}")])
        return lines

    @staticmethod
    def _hint_text(multi_select: bool, *, editing: bool) -> str:
        if editing:
            return "Type answer · Enter finish editing · Esc back · Ctrl-E full editor"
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
    def _type_option_fragments(value: str, *, label_style: str, editing: bool) -> list[_Fragment]:
        if not editing:
            return [(label_style, value)]
        display_value = "" if value == TYPE_SOMETHING_PLACEHOLDER else value
        return [(label_style, f", {display_value}"), ("[SetCursorPosition]", "")]
