from __future__ import annotations

from pathlib import Path

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRequest, Reply
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.layout import InputFrameRenderer

_Fragment = tuple[str, str]


class PromptPermissionPanel:
    OPTIONS: tuple[tuple[str, Reply], ...] = (
        ("Allow once", "once"),
        ("Always allow in this project", "always"),
        ("Reject", "reject"),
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
        clean = "".join(ch for ch in text if ch.isprintable())
        if not clean:
            return
        self._inputs[self.selected] = self._inputs.get(self.selected, "") + clean

    def pop_selected_input_char(self) -> None:
        if not self.supports_selected_input():
            return
        current = self._inputs.get(self.selected, "")
        self._inputs[self.selected] = current[:-1]

    def render(self, *, width: int, input_frame: InputFrameRenderer) -> FormattedText:
        lines: list[list[_Fragment]] = []
        requester_line = self._requester_line()
        if requester_line:
            lines.append([("bold fg:#c084fc", requester_line)])
            lines.append([])

        if self.request.message:
            lines.append([("bold fg:#38bdf8", self.request.message)])
            lines.append([])

        detail_lines = self._detail_lines()
        for style, line in detail_lines:
            lines.append([(style, line)])
        if detail_lines:
            lines.append([])

        lines.append([("fg:#e5e7eb", self._question_line())])
        lines.append([])

        for index, label in enumerate(self._option_labels()):
            focused = index == self.selected
            pointer = "❯" if focused else " "
            style = "bold fg:#4fc3f7" if focused else "fg:#d1d5db"
            option_line: list[_Fragment] = [(style, f"  {pointer} {label}")]
            if index in self._inputs:
                option_line.extend(self._render_inline_input(index, focused=focused, style=style))
            lines.append(option_line)

        lines.append([])
        lines.append([("fg:#6b7280", f"  {self._hint_text()}")])

        return self._compose_panel(
            width=width,
            input_frame=input_frame,
            lines=lines,
            title=self._border_title(),
        )

    def _border_title(self) -> str | None:
        origin_session_id = self.request.session_id
        metadata_origin = self.request.metadata.get(PermissionScopeResolver.ORIGIN_SESSION_ID_KEY)
        if isinstance(metadata_origin, str) and metadata_origin.strip():
            origin_session_id = metadata_origin.strip()
        teammate = teammate_manager.get_teammate(origin_session_id)
        if teammate is None:
            return None
        agent_name = getattr(teammate, "agent_name", None)
        if not isinstance(agent_name, str) or not agent_name.strip():
            metadata_name = self.request.metadata.get("requesting_agent_name")
            if isinstance(metadata_name, str) and metadata_name.strip():
                agent_name = metadata_name.strip()
        if not isinstance(agent_name, str) or not agent_name.strip():
            return None
        return f"@{agent_name.strip()}"

    def _target_label(self) -> str:
        filepath = self.request.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            return Path(filepath).name
        if self.request.patterns:
            first = self.request.patterns[0].strip()
            if first and first != "*":
                return Path(first).name
        return "this target"

    def _first_pattern(self) -> str:
        for pattern in self.request.patterns:
            value = pattern.strip()
            if value and value != "*":
                return value
        return ""

    def _scope_path(self) -> str | None:
        filepath = self.request.metadata.get("filepath")
        if isinstance(filepath, str) and filepath.strip():
            return Path(filepath.strip()).parent.as_posix()

        pattern = self._first_pattern()
        if not pattern:
            return None

        normalized = pattern.rstrip("/")
        for suffix in ("/**", "/*"):
            if normalized.endswith(suffix):
                normalized = normalized[:-len(suffix)]
                return normalized or None

        if normalized.endswith("*") and "/" in normalized:
            scope = normalized.rsplit("/", 1)[0]
            return scope or None

        path_obj = Path(normalized)
        if path_obj.suffix:
            return path_obj.parent.as_posix()
        if "/" in normalized:
            return normalized
        return None

    def _question_line(self) -> str:
        permission = self.request.permission
        if permission in (Constants.PermissionNames.EDIT, Constants.PermissionNames.WRITE):
            return f"Do you want to make this edit to {self._target_label()}?"
        if permission == Constants.PermissionNames.READ:
            return f"Do you want to allow reading {self._target_label()}?"
        if permission == Constants.PermissionNames.BASH:
            return "Do you want to run this command?"
        if permission == Constants.PermissionNames.EXTERNAL_DIRECTORY:
            scope = self._scope_path()
            if scope:
                return f"Do you want to access {scope}?"
            return "Do you want to access this external directory?"
        if permission == Constants.PermissionNames.AGENT:
            agent_name = str(self.request.metadata.get("name") or "").strip()
            team_name = str(self.request.metadata.get("team_name") or "").strip()
            if agent_name and team_name:
                return f'Do you want to start agent "{agent_name}" in team "{team_name}"?'
            if agent_name:
                return f'Do you want to start agent "{agent_name}"?'
        question_map = {
            Constants.PermissionNames.GLOB: "Do you want to run this glob lookup?",
            Constants.PermissionNames.GREP: "Do you want to run this grep search?",
            Constants.PermissionNames.LSP: "Do you want to send this LSP request?",
            Constants.PermissionNames.TEAM: "Do you want to update this team resource?",
            Constants.PermissionNames.SEND_MESSAGE: "Do you want to send this teammate message?",
            Constants.PermissionNames.TASK_STOP: "Do you want to stop this task?",
            Constants.PermissionNames.WORKTREE: "Do you want to modify worktree state?",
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
        return [label for label, _ in self.OPTIONS]

    def _render_inline_input(self, idx: int, *, focused: bool, style: str) -> list[_Fragment]:
        typed = self._inputs.get(idx, "")
        if focused and self._editing_input_idx == idx:
            return [(style, ", "), (style, typed), ("[SetCursorPosition]", "")]
        if typed:
            return [(style, f", {typed}")]
        return []

    def _hint_text(self) -> str:
        if self.is_editing_selected_input():
            return "Type note · Enter finish editing · Esc back"
        if self.supports_selected_input():
            return "↑/↓ navigate · Tab edit note · Enter confirm · Esc reject"
        return "↑/↓ navigate · Enter confirm · Esc reject"

    def _detail_lines(self) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        lines.append(("fg:#9ca3af", f"  Permission: {self.request.permission}"))

        if self.request.permission == Constants.PermissionNames.BASH:
            command = self._command_preview()
            if command:
                lines.append(("fg:#d1d5db", f"  Command: {command}"))
            return lines

        if self.request.permission == Constants.PermissionNames.EXTERNAL_DIRECTORY:
            scope = self._scope_path()
            if scope:
                lines.append(("fg:#d1d5db", f"  Scope: {scope}"))
            return lines

        if self.request.permission == Constants.PermissionNames.AGENT:
            agent_name = str(self.request.metadata.get("name") or "").strip()
            team_name = str(self.request.metadata.get("team_name") or "").strip()
            if agent_name:
                lines.append(("fg:#d1d5db", f"  Agent: {agent_name}"))
            if team_name:
                lines.append(("fg:#d1d5db", f"  Team: {team_name}"))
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
            lines: list[list[_Fragment]],
            title: str | None,
    ) -> FormattedText:
        parts: list[_Fragment] = []
        if title:
            header = input_frame.render_header_line(
                width=width,
                right_text=title,
                right_style="bold fg:#c084fc",
            )
        else:
            header = input_frame.render_top_border_formatted(width)
        parts.extend((fragment[0], fragment[1]) for fragment in header)
        if lines:
            parts.append(("", "\n"))
            for index, line in enumerate(lines):
                parts.extend(PromptPermissionPanel._truncate_fragments(line, width))
                if index != len(lines) - 1:
                    parts.append(("", "\n"))
        return FormattedText(parts)

    @staticmethod
    def _truncate_fragments(fragments: list[_Fragment], width: int) -> list[_Fragment]:
        if not fragments:
            return [("", "")]
        available = max(width, 1)
        remaining = available
        rendered: list[_Fragment] = []
        for style, text in fragments:
            if not text and "[SetCursorPosition]" in style:
                rendered.append((style, text))
                continue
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
