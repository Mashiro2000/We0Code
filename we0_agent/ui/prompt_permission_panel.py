from __future__ import annotations

from pathlib import Path

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRequest, Reply
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.question_ui import blinking_terminal_cursor_text


class PromptPermissionPanel:
    OPTIONS: tuple[tuple[str, Reply], ...] = (
        ("Yes", "once"),
        ("Yes for session", "always"),
        ("No", "reject"),
    )
    _CURSOR = "█"

    def __init__(self, request: PermissionRequest) -> None:
        self.request = request
        self.selected = 0
        self._inputs: dict[int, str] = {0: "", 2: ""}
        self._editing_input_idx: int | None = None

    @property
    def call_id(self) -> str:
        return self.request.id

    def move_up(self) -> None:
        self._editing_input_idx = None
        self.selected = (self.selected - 1) % len(self.OPTIONS)

    def move_down(self) -> None:
        self._editing_input_idx = None
        self.selected = (self.selected + 1) % len(self.OPTIONS)

    def resolve(self, idx: int | None = None) -> tuple[Reply, str | None]:
        if idx is None:
            idx = self.selected
        _, reply = self.OPTIONS[idx]
        return reply, self._selected_message(idx)

    def supports_selected_input(self) -> bool:
        return self.selected in self._inputs

    def selected_input(self) -> str:
        return self._inputs.get(self.selected, "")

    def set_selected_input(self, value: str) -> None:
        if not self.supports_selected_input():
            return
        self._inputs[self.selected] = value.rstrip("\r\n")

    def begin_selected_input_edit(self) -> None:
        if not self.supports_selected_input():
            self._editing_input_idx = None
            return
        self._editing_input_idx = self.selected

    def end_selected_input_edit(self) -> None:
        self._editing_input_idx = None

    def is_editing_selected_input(self) -> bool:
        return self._editing_input_idx == self.selected and self.supports_selected_input()

    def append_selected_input_text(self, text: str) -> None:
        if not self.supports_selected_input():
            return
        if not self.is_editing_selected_input():
            self.begin_selected_input_edit()
        self._inputs[self.selected] = self._inputs.get(self.selected, "") + text

    def pop_selected_input_char(self) -> None:
        if not self.supports_selected_input():
            return
        if not self.is_editing_selected_input():
            self.begin_selected_input_edit()
        current = self._inputs.get(self.selected, "")
        self._inputs[self.selected] = current[:-1]

    def render(self, *, width: int, input_frame: InputFrameRenderer) -> FormattedText:
        lines: list[tuple[str, str]] = []
        requester_line = self._requester_line()
        if requester_line:
            lines.append(("bold fg:#c084fc", requester_line))
            lines.append(("", ""))

        if self.request.message:
            lines.append(("bold fg:#38bdf8", self.request.message))
            lines.append(("", ""))

        detail_lines = self._detail_lines()
        for style, line in detail_lines:
            lines.append((style, line))
        if detail_lines:
            lines.append(("", ""))

        lines.append(("fg:#e5e7eb", self._question_line()))
        lines.append(("", ""))

        for index, label in enumerate(self._option_labels()):
            focused = index == self.selected
            pointer = "❯" if focused else " "
            style = "bold fg:#4fc3f7" if focused else "fg:#d1d5db"
            option_line = f"  {pointer} {label}"
            if index in self._inputs:
                rendered_inline = self._render_inline_input(index, focused=focused)
                if rendered_inline:
                    option_line = f"{option_line} {rendered_inline}"
            lines.append((style, option_line))

        lines.append(("", ""))
        lines.append(("fg:#6b7280", "  ↑/↓ navigate · Enter confirm · Esc reject"))

        return self._compose_panel(width=width, input_frame=input_frame, lines=lines)

    def _target_label(self) -> str:
        filepath = self.request.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            return Path(filepath).name
        if self.request.patterns:
            first = self.request.patterns[0].strip()
            if first and first != "*":
                return Path(first).name
        return "this target"

    def _scope_label(self) -> str:
        filepath = self.request.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            parent = Path(filepath).parent.name
            if parent:
                return f"{parent}/"

        if self.request.patterns:
            first = self.request.patterns[0].strip().lstrip("./")
            if first and first != "*" and "/" in first:
                return f"{first.split('/', 1)[0]}/"
        return "this workspace"

    def _permission_noun(self) -> str:
        noun_map = {
            Constants.PermissionNames.EDIT: "edits",
            Constants.PermissionNames.WRITE: "edits",
            Constants.PermissionNames.READ: "reads",
            Constants.PermissionNames.BASH: "commands",
            Constants.PermissionNames.GLOB: "glob lookups",
            Constants.PermissionNames.GREP: "grep searches",
            Constants.PermissionNames.LSP: "lsp requests",
        }
        return noun_map.get(self.request.permission, f"{self.request.permission} requests")

    def _question_line(self) -> str:
        permission = self.request.permission
        if permission in (Constants.PermissionNames.EDIT, Constants.PermissionNames.WRITE):
            return f"Do you want to make this edit to {self._target_label()}?"
        if permission == Constants.PermissionNames.READ:
            return f"Do you want to allow reading {self._target_label()}?"
        if permission == Constants.PermissionNames.BASH:
            return "Do you want to run this command?"
        question_map = {
            Constants.PermissionNames.GLOB: "Do you want to run this glob lookup?",
            Constants.PermissionNames.GREP: "Do you want to run this grep search?",
            Constants.PermissionNames.LSP: "Do you want to send this LSP request?",
            Constants.PermissionNames.AGENT: "Do you want to start this agent?",
            Constants.PermissionNames.TEAM: "Do you want to update this team resource?",
            Constants.PermissionNames.SEND_MESSAGE: "Do you want to send this teammate message?",
            Constants.PermissionNames.TASK_STOP: "Do you want to stop this task?",
            Constants.PermissionNames.WORKTREE: "Do you want to modify worktree state?",
            Constants.PermissionNames.EXTERNAL_DIRECTORY: "Do you want to access this external directory?",
            Constants.PermissionNames.WEB_SEARCH: "Do you want to run this web search?",
            Constants.PermissionNames.WEB_FETCH: "Do you want to fetch this URL?",
        }
        if permission in question_map:
            return question_map[permission]
        joined_patterns = ", ".join(self.request.patterns) if self.request.patterns else "*"
        return f"Allow {permission} for {joined_patterns}?"

    def _requester_line(self) -> str | None:
        requesting_agent_name = self.request.metadata.get("requesting_agent_name")
        if not isinstance(requesting_agent_name, str) or not requesting_agent_name.strip():
            return None
        team_name = self.request.metadata.get("team_name")
        if isinstance(team_name, str) and team_name.strip():
            return f'Teammate "{requesting_agent_name.strip()}" in team "{team_name.strip()}" is requesting permission.'
        return f'Teammate "{requesting_agent_name.strip()}" is requesting permission.'

    def _option_labels(self) -> list[str]:
        scope = self._scope_label()
        noun = self._permission_noun()
        allow_all = f"Yes, allow all {noun} in {scope} during this session"
        return [
            self.OPTIONS[0][0],
            allow_all,
            self.OPTIONS[2][0],
        ]

    def _render_inline_input(self, idx: int, *, focused: bool) -> str:
        typed = self._inputs.get(idx, "")
        if focused and idx in self._inputs:
            return blinking_terminal_cursor_text(typed)
        if typed:
            return typed
        return ""

    def _detail_lines(self) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        lines.append(("fg:#9ca3af", f"  Permission: {self.request.permission}"))

        if self.request.permission == Constants.PermissionNames.BASH:
            command = self._command_preview()
            if command:
                lines.append(("fg:#d1d5db", f"  Command: {command}"))
            return lines

        filepath = self.request.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            lines.append(("fg:#d1d5db", f"  Target: {filepath.strip()}"))
            return lines

        if self.request.patterns:
            pattern_text = ", ".join(pattern for pattern in self.request.patterns if pattern.strip())
            if pattern_text:
                lines.append(("fg:#d1d5db", f"  Target: {pattern_text}"))
        return lines

    def _command_preview(self) -> str:
        for pattern in self.request.patterns:
            value = pattern.strip()
            if value and value != "*":
                return value
        return ""

    def _selected_message(self, idx: int) -> str | None:
        if idx not in self._inputs:
            return None
        text = self._inputs.get(idx, "").strip()
        return text or None

    @staticmethod
    def _compose_panel(
            *,
            width: int,
            input_frame: InputFrameRenderer,
            lines: list[tuple[str, str]],
    ) -> FormattedText:
        parts: list[tuple[str, str]] = []
        parts.extend((fragment[0], fragment[1]) for fragment in input_frame.render_top_border_formatted(width))
        if lines:
            parts.append(("", "\n"))
            for index, (style, line) in enumerate(lines):
                parts.append((style, PromptPermissionPanel._truncate(line, width)))
                if index != len(lines) - 1:
                    parts.append(("", "\n"))
        return FormattedText(parts)

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        available = max(width, 1)
        if len(text) <= available:
            return text
        if available <= 1:
            return text[:available]
        return text[: available - 1] + "…"
