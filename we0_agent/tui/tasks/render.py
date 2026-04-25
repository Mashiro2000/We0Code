from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.tui.tasks.models import AgentDetail, AgentToolProgress, DreamTurn, TaskItem, TaskSnapshot
from we0_agent.tui.tasks.store import TaskStore

_DETAIL_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)
_SHELL_OUTPUT_LINE_LIMIT = 9
_VISIBLE_DREAM_TURNS = 6


@dataclass(frozen=True, slots=True)
class TaskPanelGroup:
    label: str
    total_count: int
    items: tuple[TaskItem, ...]


class TaskPanelFormatter:
    @staticmethod
    def items(snapshot: TaskSnapshot) -> tuple[TaskItem, ...]:
        grouped = TaskPanelFormatter._groups(snapshot)
        ordered: list[TaskItem] = []
        for group in grouped:
            ordered.extend(group.items)
        return tuple(ordered)

    @staticmethod
    def selection_count(snapshot: TaskSnapshot) -> int:
        return len(TaskPanelFormatter.items(snapshot))

    @staticmethod
    def clamp_selected_index(snapshot: TaskSnapshot, selected_index: int) -> int:
        count = TaskPanelFormatter.selection_count(snapshot)
        if count <= 0:
            return -1
        return max(-1, min(selected_index, count - 1))

    @staticmethod
    def clamp_viewed_index(snapshot: TaskSnapshot, viewed_index: int) -> int:
        count = TaskPanelFormatter.selection_count(snapshot)
        if count <= 0:
            return 0
        return max(0, min(viewed_index, count - 1))

    @staticmethod
    def item_for_index(snapshot: TaskSnapshot, index: int) -> TaskItem | None:
        items = TaskPanelFormatter.items(snapshot)
        if not items:
            return None
        clamped = max(0, min(index, len(items) - 1))
        return items[clamped]

    @staticmethod
    def label_for_index(snapshot: TaskSnapshot, index: int) -> str:
        item = TaskPanelFormatter.item_for_index(snapshot, index)
        if item is None:
            return ""
        return TaskPanelFormatter._row_primary_text(item)

    @staticmethod
    def render_list_formatted_text(
        snapshot: TaskSnapshot,
        *,
        selected_index: int,
        width: int,
    ) -> FormattedText:
        groups = TaskPanelFormatter._groups(snapshot)
        if not groups:
            return FormattedText([("class:sidebar.empty", "No tasks currently running")])

        fragments: list[tuple[str, str]] = []
        row_index = 0

        def _append_line(parts: list[tuple[str, str]]) -> None:
            if fragments:
                fragments.append(("", "\n"))
            fragments.extend(parts)

        _append_line([("class:sidebar.summary", TaskPanelFormatter._summary_line(snapshot))])
        for group in groups:
            _append_line([("", "")])
            _append_line([("class:sidebar.section", f"{group.label} ({group.total_count})")])
            for item in group.items:
                selected = row_index == selected_index
                _append_line(TaskPanelFormatter._list_row_fragments(item, selected=selected, width=width))
                row_index += 1
        return FormattedText(fragments)

    @staticmethod
    def render_detail_formatted_text(item: TaskItem, *, width: int) -> FormattedText:
        return TaskPanelFormatter.render_detail_formatted_text_for_mode(
            item,
            width=width,
            live_view=False,
        )

    @staticmethod
    def render_detail_formatted_text_for_mode(
        item: TaskItem,
        *,
        width: int,
        live_view: bool,
    ) -> FormattedText:
        if item.kind == "shell":
            return TaskPanelFormatter._render_shell_detail(item, width=width)
        if item.agent_type == "dream":
            return TaskPanelFormatter._render_dream_detail(item, width=width)
        return TaskPanelFormatter._render_agent_detail(
            item,
            width=width,
            live_view=live_view,
        )

    @staticmethod
    def _groups(snapshot: TaskSnapshot) -> tuple[TaskPanelGroup, ...]:
        shells = tuple(snapshot.shells)
        local_agents = tuple(
            item
            for item in snapshot.agents
            if item.agent_type not in {"dream", "teammate"}
        )
        dreams = tuple(item for item in snapshot.agents if item.agent_type == "dream")
        groups: list[TaskPanelGroup] = []
        if shells:
            groups.append(TaskPanelGroup(label="Shells", total_count=len(snapshot.shells), items=shells))
        if local_agents:
            groups.append(TaskPanelGroup(label="Local agents", total_count=len(local_agents), items=local_agents))
        if dreams:
            groups.append(TaskPanelGroup(label="Dreams", total_count=len(dreams), items=dreams))
        return tuple(groups)

    @staticmethod
    def _summary_line(snapshot: TaskSnapshot) -> str:
        running_shells = sum(1 for item in snapshot.shells if item.is_running)
        running_agents = sum(
            1
            for item in snapshot.agents
            if item.is_running and item.agent_type not in {"dream", "teammate"}
        )
        running_dreams = sum(
            1
            for item in snapshot.agents
            if item.is_running and item.agent_type == "dream"
        )
        parts: list[str] = []
        if running_shells > 0:
            noun = "active shell" if running_shells == 1 else "active shells"
            parts.append(f"{running_shells} {noun}")
        if running_agents > 0:
            noun = "active agent" if running_agents == 1 else "active agents"
            parts.append(f"{running_agents} {noun}")
        if running_dreams > 0:
            noun = "active dream" if running_dreams == 1 else "active dreams"
            parts.append(f"{running_dreams} {noun}")
        if not parts:
            return "No tasks currently running"
        return " · ".join(parts)

    @staticmethod
    def _list_row_fragments(
        item: TaskItem,
        *,
        selected: bool,
        width: int,
    ) -> list[tuple[str, str]]:
        prefix_style = "class:sidebar.item.icon.selected" if selected else "class:sidebar.item.icon"
        title_style = "class:sidebar.item.title.selected" if selected else "class:sidebar.item.title"
        meta_style = "class:sidebar.item.meta.selected" if selected else TaskPanelFormatter._status_meta_style(item.status)
        prefix = "❯ " if selected else "  "
        status_text = TaskPanelFormatter._status_display_text(item.status)
        primary = TaskPanelFormatter._truncate_to_width(
            TaskPanelFormatter._row_primary_text(item),
            max(width - len(prefix) - len(status_text) - 3, 8),
        )
        return [
            (prefix_style, prefix),
            (title_style, primary),
            (meta_style, f" ({status_text})"),
        ]

    @staticmethod
    def _row_primary_text(item: TaskItem) -> str:
        if item.agent_type == "teammate":
            name = item.owner_name.strip() or item.title.strip() or item.id
            activity = item.recent_activity.strip() or item.description.strip() or "working"
            return f"@{name.lstrip('@')}: {activity}"
        if item.agent_type == "dream":
            detail = TaskPanelFormatter._dream_row_detail(item)
            if detail:
                return f"{item.title} · {detail}"
        return item.title

    @staticmethod
    def _dream_row_detail(item: TaskItem) -> str:
        if item.dream_phase == "updating" and item.dream_files_touched_count > 0:
            count = item.dream_files_touched_count
            noun = "file" if count == 1 else "files"
            return f"{item.dream_phase} · {count} {noun}"
        if item.dream_sessions_reviewing > 0:
            count = item.dream_sessions_reviewing
            noun = "session" if count == 1 else "sessions"
            return f"{item.dream_phase} · {count} {noun}"
        return item.dream_phase

    @staticmethod
    def _render_shell_detail(item: TaskItem, *, width: int) -> FormattedText:
        output_lines, total_lines = _DETAIL_READER.read_shell_output(item.output_file)
        visible_lines = list(output_lines[-_SHELL_OUTPUT_LINE_LIMIT:])
        if not visible_lines:
            visible_lines = ["No output available"]
        while len(visible_lines) < _SHELL_OUTPUT_LINE_LIMIT:
            visible_lines.append("")

        rows: list[list[tuple[str, str]]] = [
            TaskPanelFormatter._label_value_row("Status:", TaskPanelFormatter._status_display_text(item.status), value_style=TaskPanelFormatter._status_value_style(item.status)),
            TaskPanelFormatter._label_value_row("Runtime:", format_activity_duration(item.duration)),
        ]
        rows.extend(TaskPanelFormatter._wrapped_labeled_rows("Command:", item.command, width=width))
        rows.append([])
        rows.append([("class:sidebar.section", "Output")])
        rows.extend(TaskPanelFormatter._boxed_rows(tuple(visible_lines), width=width))
        rows.append([])
        shown_lines = min(total_lines, len(output_lines)) if output_lines else 0
        noun = "line" if shown_lines == 1 else "lines"
        rows.append([("class:sidebar.viewer.box.meta", f"Showing {shown_lines} {noun}")])
        return TaskPanelFormatter._rows_to_formatted_text(rows)

    @staticmethod
    def _render_agent_detail(
        item: TaskItem,
        *,
        width: int,
        live_view: bool,
    ) -> FormattedText:
        detail = _DETAIL_READER.read_agent_detail(item)
        prompt_lines = detail.prompt_lines or _DETAIL_READER.read_agent_prompt_lines(item)
        prompt_text = TaskPanelFormatter._join_lines(prompt_lines)
        if len(prompt_text) > 300:
            prompt_text = prompt_text[:297] + "…"

        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.item.title.viewed", TaskPanelFormatter._agent_detail_title(item))],
            [("class:sidebar.item.meta.viewed", TaskPanelFormatter._agent_detail_subtitle(item, detail))],
        ]
        if not live_view and detail.recent_tools and item.status == "running":
            rows.append([])
            rows.append([("class:sidebar.section", "Progress")])
            rows.extend(TaskPanelFormatter._agent_progress_rows(detail.recent_tools, width=width))
        if not live_view and prompt_text:
            rows.append([])
            rows.append([("class:sidebar.section", "Prompt")])
            rows.extend(TaskPanelFormatter._wrapped_section_text(prompt_text, width=width))
        if item.error and item.status in {"failed", "error"}:
            rows.append([])
            rows.append([("class:sidebar.section", "Error")])
            rows.extend(
                TaskPanelFormatter._wrapped_section_text(
                    item.error,
                    width=width,
                    style="class:sidebar.item.icon.failed",
                )
            )
        return TaskPanelFormatter._rows_to_formatted_text(rows)

    @staticmethod
    def _render_dream_detail(item: TaskItem, *, width: int) -> FormattedText:
        detail = _DETAIL_READER.read_agent_detail(item)
        turns = [turn for turn in detail.dream_turns if turn.text.strip()]
        shown = turns[-_VISIBLE_DREAM_TURNS:]
        hidden = len(turns) - len(shown)

        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.item.title.viewed", "Memory consolidation")],
            [("class:sidebar.item.meta.viewed", TaskPanelFormatter._dream_detail_subtitle(item, detail))],
            [],
            TaskPanelFormatter._label_value_row("Status:", TaskPanelFormatter._status_display_text(item.status), value_style=TaskPanelFormatter._status_value_style(item.status)),
        ]
        rows.append([])
        rows.append([("class:sidebar.section", "Recent turns")])
        if not shown:
            fallback = "Starting…" if item.status == "running" else "(no text output)"
            rows.append([("class:sidebar.item.meta.viewed", fallback)])
            return TaskPanelFormatter._rows_to_formatted_text(rows)
        if hidden > 0:
            noun = "turn" if hidden == 1 else "turns"
            rows.append([("class:sidebar.item.meta.viewed", f"({hidden} earlier {noun})")])
        for index, turn in enumerate(shown):
            rows.extend(TaskPanelFormatter._dream_turn_rows(turn, width=width))
            if index != len(shown) - 1:
                rows.append([])
        return TaskPanelFormatter._rows_to_formatted_text(rows)

    @staticmethod
    def _agent_detail_title(item: TaskItem) -> str:
        if item.agent_type == "teammate":
            name = item.owner_name.strip() or item.title.strip() or item.id
            activity = item.recent_activity.strip()
            if activity:
                return f"@{name.lstrip('@')} ({activity})"
            return f"@{name.lstrip('@')}"
        agent_type = item.agent_type.strip() or "agent"
        return f"{agent_type} › {item.title}"

    @staticmethod
    def _agent_detail_subtitle(item: TaskItem, detail: AgentDetail) -> str:
        parts: list[str] = []
        if item.status != "running":
            parts.append(TaskPanelFormatter._status_display_title(item.status))
        parts.append(format_activity_duration(item.duration))
        token_count = max(item.token_count, detail.token_count)
        tool_count = max(item.tool_use_count, detail.tool_use_count)
        if token_count > 0:
            parts.append(TaskPanelFormatter._format_token_count(token_count))
        if tool_count > 0:
            noun = "tool" if tool_count == 1 else "tools"
            parts.append(f"{tool_count} {noun}")
        return " · ".join(part for part in parts if part)

    @staticmethod
    def _dream_detail_subtitle(item: TaskItem, detail: AgentDetail) -> str:
        parts = [format_activity_duration(item.duration)]
        sessions_reviewing = max(item.dream_sessions_reviewing, 0)
        if sessions_reviewing > 0:
            noun = "session" if sessions_reviewing == 1 else "sessions"
            parts.append(f"reviewing {sessions_reviewing} {noun}")
        files_touched = max(item.dream_files_touched_count, len(detail.dream_files_touched))
        if files_touched > 0:
            noun = "file" if files_touched == 1 else "files"
            parts.append(f"{files_touched} {noun} touched")
        return " · ".join(parts)

    @staticmethod
    def _agent_progress_rows(
        recent_tools: tuple[AgentToolProgress, ...],
        *,
        width: int,
    ) -> list[list[tuple[str, str]]]:
        highlighted_index = TaskPanelFormatter._progress_highlight_index(recent_tools)
        rows: list[list[tuple[str, str]]] = []
        for index, tool in enumerate(recent_tools):
            prefix = "› " if index == highlighted_index else "  "
            style = (
                "class:sidebar.item.title.viewed"
                if index == highlighted_index
                else TaskPanelFormatter._progress_style(tool.status)
            )
            rows.extend(
                TaskPanelFormatter._wrapped_section_text(
                    f"{prefix}{tool.title}",
                    width=width,
                    style=style,
                )
            )
        return rows

    @staticmethod
    def _dream_turn_rows(turn: DreamTurn, *, width: int) -> list[list[tuple[str, str]]]:
        rows = TaskPanelFormatter._wrapped_section_text(turn.text, width=width)
        if turn.tool_use_count > 0:
            noun = "tool" if turn.tool_use_count == 1 else "tools"
            rows.append([("class:sidebar.item.meta.viewed", f"  ({turn.tool_use_count} {noun})")])
        return rows

    @staticmethod
    def _wrapped_labeled_rows(label: str, value: str, *, width: int) -> list[list[tuple[str, str]]]:
        label_prefix = f"{label} "
        available = max(width - len(label_prefix), 12)
        lines = TaskPanelFormatter._wrap_text(value, width=available)
        rows: list[list[tuple[str, str]]] = []
        for index, line in enumerate(lines):
            if index == 0:
                rows.append([
                    ("class:sidebar.item.meta_prefix.viewed", label_prefix),
                    ("class:sidebar.item.detail.viewed", line),
                ])
            else:
                rows.append([
                    ("class:sidebar.item.meta_prefix.viewed", " " * len(label_prefix)),
                    ("class:sidebar.item.detail.viewed", line),
                ])
        return rows

    @staticmethod
    def _wrapped_section_text(
        value: str,
        *,
        width: int,
        style: str = "class:sidebar.item.detail.viewed",
    ) -> list[list[tuple[str, str]]]:
        lines = TaskPanelFormatter._wrap_text(value, width=max(width, 12))
        return [[(style, line)] for line in lines]

    @staticmethod
    def _label_value_row(
        label: str,
        value: str,
        *,
        value_style: str = "class:sidebar.item.detail.viewed",
    ) -> list[tuple[str, str]]:
        return [
            ("class:sidebar.item.meta_prefix.viewed", f"{label} "),
            (value_style, value),
        ]

    @staticmethod
    def _boxed_rows(lines: tuple[str, ...], *, width: int) -> list[list[tuple[str, str]]]:
        inner_width = max(width - 2, 8)
        horizontal = "─" * inner_width
        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.viewer.box.border", f"┌{horizontal}┐")],
        ]
        for line in lines:
            content = TaskPanelFormatter._slice_to_width(line.rstrip(), inner_width)
            padding = max(inner_width - get_cwidth(content), 0)
            rows.append([
                ("class:sidebar.viewer.box.border", "│"),
                ("class:sidebar.viewer.box.text", content),
                ("class:sidebar.viewer.box.text", " " * padding),
                ("class:sidebar.viewer.box.border", "│"),
            ])
        rows.append([("class:sidebar.viewer.box.border", f"└{horizontal}┘")])
        return rows

    @staticmethod
    def _rows_to_formatted_text(rows: list[list[tuple[str, str]]]) -> FormattedText:
        fragments: list[tuple[str, str]] = []
        for row_index, row in enumerate(rows):
            if row_index > 0:
                fragments.append(("", "\n"))
            fragments.extend(row)
        return FormattedText(fragments)

    @staticmethod
    def _status_display_text(status: str) -> str:
        normalized = status.replace("_", " ").strip().lower()
        if normalized == "completed":
            return "completed"
        if normalized in {"failed", "error"}:
            return "failed"
        if normalized in {"killed", "cancelled"}:
            return "stopped"
        if normalized == "pending":
            return "pending"
        return "running"

    @staticmethod
    def _status_display_title(status: str) -> str:
        display = TaskPanelFormatter._status_display_text(status)
        if display == "completed":
            return "Completed"
        if display == "failed":
            return "Failed"
        if display == "stopped":
            return "Stopped"
        if display == "pending":
            return "Pending"
        return "Running"

    @staticmethod
    def _status_meta_style(status: str) -> str:
        normalized = status.strip().lower()
        if normalized == "completed":
            return "class:sidebar.item.icon.completed"
        if normalized in {"failed", "error"}:
            return "class:sidebar.item.icon.failed"
        if normalized in {"cancelled", "killed"}:
            return "class:sidebar.item.icon.cancelled"
        return "class:sidebar.item.meta"

    @staticmethod
    def _status_value_style(status: str) -> str:
        normalized = status.strip().lower()
        if normalized == "completed":
            return "class:sidebar.item.icon.completed"
        if normalized in {"failed", "error"}:
            return "class:sidebar.item.icon.failed"
        if normalized in {"cancelled", "killed"}:
            return "class:sidebar.item.icon.cancelled"
        return "class:sidebar.item.title.viewed"

    @staticmethod
    def _progress_highlight_index(entries: tuple[AgentToolProgress, ...]) -> int:
        for index in range(len(entries) - 1, -1, -1):
            if entries[index].status == "running":
                return index
        return len(entries) - 1

    @staticmethod
    def _progress_style(status: Literal["running", "completed", "error"]) -> str:
        if status == "error":
            return "class:sidebar.item.icon.failed"
        if status == "completed":
            return "class:sidebar.item.meta.viewed"
        return "class:sidebar.item.detail.viewed"

    @staticmethod
    def _format_token_count(tokens: int) -> str:
        if tokens < 1_000:
            return f"{tokens} tokens"
        if tokens < 1_000_000:
            return f"{tokens / 1_000:.1f}k tokens"
        return f"{tokens / 1_000_000:.1f}M tokens"

    @staticmethod
    def _join_lines(lines: tuple[str, ...]) -> str:
        return "\n".join(lines).strip()

    @staticmethod
    def _wrap_text(text: str, *, width: int) -> list[str]:
        normalized = text or ""
        wrapped: list[str] = []
        for raw_line in normalized.splitlines() or [""]:
            remaining = raw_line.rstrip()
            if not remaining:
                wrapped.append("")
                continue
            while remaining:
                segment = TaskPanelFormatter._slice_to_width(remaining, width)
                if not segment:
                    break
                wrapped.append(segment)
                remaining = remaining[len(segment):].lstrip()
        return wrapped or [""]

    @staticmethod
    def _truncate_to_width(text: str, width: int) -> str:
        if get_cwidth(text) <= width:
            return text
        if width <= 1:
            return "…"
        return f"{TaskPanelFormatter._slice_to_width(text, width - 1)}…"

    @staticmethod
    def _slice_to_width(text: str, width: int) -> str:
        if width <= 0:
            return ""
        consumed = 0
        output: list[str] = []
        for character in text:
            char_width = max(get_cwidth(character), 0)
            if consumed + char_width > width:
                break
            output.append(character)
            consumed += char_width
        return "".join(output)
