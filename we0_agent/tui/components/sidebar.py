from __future__ import annotations

import re
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.tui.models import SidebarState
from we0_agent.tui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.theme_tokens import resolve_teammate_color

_DETAIL_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)


@dataclass(frozen=True, slots=True)
class _SidebarGroup:
    label: str
    items: tuple[tuple[int, TaskItem], ...]


def _empty_sidebar_lines(*, hint_override: str | None = None) -> tuple[str, ...]:
    resolved_hint = hint_override.strip() if isinstance(hint_override, str) else ""
    if not resolved_hint:
        resolved_hint = "↑/↓ to select · Enter to view · ←/Esc to close"
    return (
        "No tasks currently running",
        "",
        resolved_hint,
    )


def render_sidebar_body(sidebar: SidebarState, *, empty_hint_override: str | None = None) -> str:
    body = sidebar.body.rstrip()
    if body:
        return body
    return "\n".join(_empty_sidebar_lines(hint_override=empty_hint_override))


def render_sidebar_formatted_text(
        sidebar: SidebarState,
        *,
        focused: bool = False,
        limit: int | None = None,
        empty_hint_override: str | None = None,
) -> FormattedText:
    snapshot = sidebar.task_snapshot
    if snapshot is not None:
        resolved_limit = sidebar.item_limit if limit is None else limit
        return TaskSidebarFormatter.render_formatted_text(
            snapshot,
            limit=resolved_limit,
            selected_index=sidebar.selected_index,
            viewed_index=sidebar.viewed_index,
            viewer_active=sidebar.viewer_active,
            focused=focused,
        )

    body = sidebar.body.rstrip()
    generated_empty_state = not body
    if generated_empty_state:
        body = render_sidebar_body(sidebar, empty_hint_override=empty_hint_override)
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(body.splitlines() or [body]):
        if index > 0:
            fragments.append(("", "\n"))
        if generated_empty_state:
            if not line:
                style = "class:sidebar"
            elif index == 0:
                style = "class:sidebar.empty"
            else:
                style = "class:sidebar.hint"
        else:
            style = "class:sidebar.section" if index == 0 else "class:sidebar.text"
        fragments.append((style, line))
    return FormattedText(fragments)


def _empty_sidebar_formatted_text() -> FormattedText:
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(_empty_sidebar_lines()):
        if index > 0:
            fragments.append(("", "\n"))
        if not line:
            style = "class:sidebar"
        elif index == 0:
            style = "class:sidebar.empty"
        else:
            style = "class:sidebar.hint"
        fragments.append((style, line))
    return FormattedText(fragments)


class TaskSidebarFormatter:
    _RECENT_COMPLETED_TTL_SECONDS = 30.0
    _INNER_DOCK_GUTTER = 4
    _ROW_RESERVED_WIDTH = 15
    _COMPACT_PREVIEW_TITLE_MAX_WIDTH = 26
    _COMPACT_PREVIEW_DETAIL_MAX_WIDTH = 32
    _SYNTHETIC_LEADER_KEY = "__leader__"
    _SYNTHETIC_LEADER_LABEL = "@main"
    _VISIBLE_DREAM_TURNS = 6
    _completion_timestamps: dict[str, float] = {}
    _last_status_by_key: dict[str, str] = {}

    @staticmethod
    def default_limit(*, terminal_rows: int | None = None) -> int:
        if terminal_rows is None:
            terminal_rows = shutil.get_terminal_size((120, 40)).lines
        if terminal_rows <= 10:
            return 0
        return min(10, max(3, terminal_rows - 14))

    @staticmethod
    def compact_preview_item(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
    ) -> TaskItem | None:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        visible_items = [
            item
            for item in TaskSidebarFormatter._visible_items(snapshot, limit=resolved_limit)
            if not TaskSidebarFormatter._is_synthetic_leader(item)
        ]
        if not visible_items:
            return None
        for item in visible_items:
            if item.status == "running" and TaskSidebarFormatter._passive_wait_message(item):
                return item
        for item in visible_items:
            if item.status == "running" and item.recent_activity.strip():
                return item
        for item in visible_items:
            if item.status == "running" and TaskSidebarFormatter._compact_detail_candidate(item).strip():
                return item
        return visible_items[0]

    @staticmethod
    def compact_preview_title(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
            width: int = 28,
    ) -> str:
        item = TaskSidebarFormatter.compact_preview_item(snapshot, limit=limit)
        if item is None:
            return ""
        return TaskSidebarFormatter.item_title(item, width=width)

    @staticmethod
    def compact_preview_detail(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
            width: int = 34,
    ) -> str:
        item = TaskSidebarFormatter.compact_preview_item(snapshot, limit=limit)
        if item is None:
            return ""
        return TaskSidebarFormatter.compact_item_detail(item, width=width)

    @staticmethod
    def compact_preview_owner(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
    ) -> str:
        item = TaskSidebarFormatter.compact_preview_item(snapshot, limit=limit)
        if item is None:
            return ""
        return TaskSidebarFormatter.item_owner(item, compact=True)

    @staticmethod
    def render_viewer_detail_formatted_text(
            snapshot: TaskSnapshot,
            *,
            viewed_index: int,
            limit: int | None = None,
            width: int | None = None,
    ) -> FormattedText:
        item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=viewed_index,
            limit=limit,
        )
        if item is None:
            return FormattedText([])
        detail_width = width or TaskSidebarFormatter.content_columns_for_terminal_columns(
            TaskSidebarFormatter._terminal_columns()
        )
        fragments: list[tuple[str, str]] = []
        rows = TaskSidebarFormatter._viewer_detail_rows(item, width=detail_width)
        for row_index, row in enumerate(rows):
            if row_index > 0:
                fragments.append(("", "\n"))
            fragments.extend(row)
        return FormattedText(fragments)

    @staticmethod
    def viewer_detail_line_count(
            snapshot: TaskSnapshot,
            *,
            viewed_index: int,
            limit: int | None = None,
            width: int | None = None,
    ) -> int:
        item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=viewed_index,
            limit=limit,
        )
        if item is None:
            return 0
        detail_width = width or TaskSidebarFormatter.content_columns_for_terminal_columns(
            TaskSidebarFormatter._terminal_columns()
        )
        return len(TaskSidebarFormatter._viewer_detail_rows(item, width=detail_width))

    def item_for_index(
            snapshot: TaskSnapshot,
            *,
            index: int,
            limit: int | None = None,
    ) -> TaskItem | None:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        visible_items = TaskSidebarFormatter._visible_items(snapshot, limit=resolved_limit)
        if not visible_items:
            return None
        clamped_index = max(0, min(index, len(visible_items) - 1))
        return visible_items[clamped_index]

    @staticmethod
    def viewed_item_for_index(
            snapshot: TaskSnapshot,
            *,
            index: int,
            limit: int | None = None,
    ) -> TaskItem | None:
        ordered_items = TaskSidebarFormatter._ordered_items(snapshot, limit=limit)
        if not ordered_items:
            return None
        clamped_index = TaskSidebarFormatter.clamp_viewed_index(
            snapshot,
            viewed_index=index,
            limit=limit,
        )
        return ordered_items[clamped_index]

    @staticmethod
    def item_title(item: TaskItem, *, width: int | None = None) -> str:
        return TaskSidebarFormatter._activity_label(item, width=width)

    @staticmethod
    def item_detail(item: TaskItem, *, width: int | None = None) -> str:
        detail = TaskSidebarFormatter._activity_detail(item)
        if not detail:
            return ""
        if width is None:
            return detail
        return TaskSidebarFormatter._truncate(detail, width=width)

    @staticmethod
    def compact_item_detail(item: TaskItem, *, width: int | None = None) -> str:
        detail = TaskSidebarFormatter._activity_detail(item, compact=True)
        if not detail:
            return ""
        if width is None:
            return detail
        return TaskSidebarFormatter._truncate(detail, width=width)

    @staticmethod
    def item_owner(item: TaskItem, *, compact: bool = False) -> str:
        if compact:
            return TaskSidebarFormatter._compact_owner_text(item)
        return TaskSidebarFormatter._owner_text(item)

    @staticmethod
    def render(snapshot: TaskSnapshot, *, limit: int | None = None) -> str:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        visible_items = TaskSidebarFormatter._visible_items(snapshot, limit=resolved_limit)
        if not visible_items:
            return "\n".join(_empty_sidebar_lines())
        lines = TaskSidebarFormatter._render_lines(
            snapshot,
            visible_items=visible_items,
            selected_index=-1,
            viewed_index=0,
            viewer_active=False,
            focused=False,
        )
        return "\n".join(lines).strip()

    @staticmethod
    def render_formatted_text(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
            selected_index: int = -1,
            viewed_index: int = 0,
            viewer_active: bool = False,
            focused: bool = False,
    ) -> FormattedText:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        visible_items = TaskSidebarFormatter._render_visible_items(
            snapshot,
            limit=resolved_limit,
            viewed_index=viewed_index,
            viewer_active=viewer_active,
        )
        if not visible_items:
            return _empty_sidebar_formatted_text()

        clamped_selected_index = TaskSidebarFormatter.clamp_selected_index(
            snapshot,
            selected_index=selected_index,
            limit=resolved_limit,
        )
        viewed_key = ""
        if viewer_active:
            viewed_item = TaskSidebarFormatter.viewed_item_for_index(
                snapshot,
                index=viewed_index,
                limit=resolved_limit,
            )
            if viewed_item is not None:
                viewed_key = viewed_item.key
        fragments: list[tuple[str, str]] = []
        rendered_rows = TaskSidebarFormatter._render_fragment_rows(
            snapshot,
            visible_items=visible_items,
            selected_index=clamped_selected_index,
            viewed_key=viewed_key,
            viewer_active=viewer_active,
            focused=focused,
        )
        for row_index, row in enumerate(rendered_rows):
            if row_index > 0:
                fragments.append(("", "\n"))
            fragments.extend(row)
        return FormattedText(fragments)

    @staticmethod
    def line_count(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
            selected_index: int = -1,
            viewed_index: int = 0,
            viewer_active: bool = False,
            focused: bool = False,
    ) -> int:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        visible_items = TaskSidebarFormatter._render_visible_items(
            snapshot,
            limit=resolved_limit,
            viewed_index=viewed_index,
            viewer_active=viewer_active,
        )
        if not visible_items:
            return len(_empty_sidebar_lines())
        clamped_selected_index = TaskSidebarFormatter.clamp_selected_index(
            snapshot,
            selected_index=selected_index,
            limit=resolved_limit,
        )
        viewed_key = ""
        if viewer_active:
            viewed_item = TaskSidebarFormatter.viewed_item_for_index(
                snapshot,
                index=viewed_index,
                limit=resolved_limit,
            )
            if viewed_item is not None:
                viewed_key = viewed_item.key
        rendered_rows = TaskSidebarFormatter._render_lines(
            snapshot,
            visible_items=visible_items,
            selected_index=clamped_selected_index,
            viewed_index=(
                next((index for index, item in enumerate(visible_items) if viewed_key and item.key == viewed_key), -1)
            ),
            viewer_active=viewer_active,
            focused=focused,
        )
        return len(rendered_rows)

    @staticmethod
    def _visible_items(snapshot: TaskSnapshot, *, limit: int | None) -> list[TaskItem]:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        ordered = TaskSidebarFormatter._ordered_items(snapshot, limit=resolved_limit)
        return ordered[:resolved_limit]

    @staticmethod
    def _render_visible_items(
            snapshot: TaskSnapshot,
            *,
            limit: int | None,
            viewed_index: int,
            viewer_active: bool,
    ) -> list[TaskItem]:
        visible_items = TaskSidebarFormatter._visible_items(snapshot, limit=limit)
        if not viewer_active or not visible_items:
            return visible_items
        viewed_item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=viewed_index,
            limit=limit,
        )
        if viewed_item is None or any(item.key == viewed_item.key for item in visible_items):
            return visible_items
        return [*visible_items[:-1], viewed_item]

    @staticmethod
    def _hidden_summary(snapshot: TaskSnapshot, *, limit: int | None) -> str:
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        hidden_items = TaskSidebarFormatter._ordered_items(snapshot, limit=resolved_limit)[resolved_limit:]
        return TaskSidebarFormatter._hidden_summary_from_items(hidden_items)

    @staticmethod
    def _hidden_summary_for_visible_items(
            snapshot: TaskSnapshot,
            visible_items: list[TaskItem],
    ) -> str:
        visible_keys = {item.key for item in visible_items}
        hidden_items = [
            item for item in TaskSidebarFormatter._ordered_items(snapshot, limit=len(visible_items))
            if item.key not in visible_keys
        ]
        return TaskSidebarFormatter._hidden_summary_from_items(hidden_items)

    @staticmethod
    def _hidden_summary_from_items(hidden_items: list[TaskItem]) -> str:
        hidden_items = [
            item
            for item in hidden_items
            if not TaskSidebarFormatter._is_synthetic_leader(item)
        ]
        if not hidden_items:
            return ""
        running_count = sum(1 for item in hidden_items if item.status == "running")
        completed_count = sum(
            1
            for item in hidden_items
            if item.status in {"completed", "failed", "error", "cancelled", "killed"}
        )
        pending_count = len(hidden_items) - running_count - completed_count
        parts: list[str] = []
        if running_count > 0:
            parts.append(f"{running_count} in progress")
        if pending_count > 0:
            parts.append(f"{pending_count} pending")
        if completed_count > 0:
            parts.append(f"{completed_count} completed")
        if not parts:
            parts.append(f"{len(hidden_items)} more")
        return f" … +{', '.join(parts)}"

    @staticmethod
    def _summary_line(snapshot: TaskSnapshot) -> str:
        shell_count = snapshot.active_shells
        local_agent_count = sum(
            1
            for item in snapshot.agents
            if item.is_running and item.agent_type not in {"teammate", "dream"}
        )
        teammate_count = sum(
            1
            for item in snapshot.agents
            if item.is_running and item.agent_type == "teammate"
        )
        dream_count = sum(
            1
            for item in snapshot.agents
            if item.is_running and item.agent_type == "dream"
        )
        parts: list[str] = []
        if shell_count > 0:
            noun = "active shell" if shell_count == 1 else "active shells"
            parts.append(f"{shell_count} {noun}")
        if local_agent_count > 0:
            noun = "active agent" if local_agent_count == 1 else "active agents"
            parts.append(f"{local_agent_count} {noun}")
        if teammate_count > 0:
            noun = "active teammate" if teammate_count == 1 else "active teammates"
            parts.append(f"{teammate_count} {noun}")
        if dream_count > 0:
            noun = "active dream" if dream_count == 1 else "active dreams"
            parts.append(f"{dream_count} {noun}")
        if parts:
            return " · ".join(parts)
        return "No tasks currently running"

    @staticmethod
    def _grouped_sections(
            snapshot: TaskSnapshot,
            visible_items: Sequence[TaskItem],
    ) -> list[_SidebarGroup]:
        shell_total = len(snapshot.shells)
        local_agent_total = sum(
            1
            for item in snapshot.agents
            if item.agent_type not in {"teammate", "dream"}
        )
        teammate_agent_total = sum(
            1
            for item in snapshot.agents
            if item.agent_type == "teammate"
        )
        dream_total = sum(
            1
            for item in snapshot.agents
            if item.agent_type == "dream"
        )
        shells = tuple(
            (index, item)
            for index, item in enumerate(visible_items)
            if item.kind == "shell"
        )
        local_agents = tuple(
            (index, item)
            for index, item in enumerate(visible_items)
            if item.kind == "agent" and item.agent_type not in {"teammate", "dream"}
        )
        teammate_agents = tuple(
            (index, item)
            for index, item in enumerate(visible_items)
            if item.kind == "agent" and item.agent_type == "teammate"
        )
        dreams = tuple(
            (index, item)
            for index, item in enumerate(visible_items)
            if item.kind == "agent" and item.agent_type == "dream"
        )
        groups: list[_SidebarGroup] = []
        if shells:
            groups.append(_SidebarGroup(
                label=f"Shells ({shell_total})",
                items=shells,
            ))
        if local_agents:
            groups.append(_SidebarGroup(
                label=f"Local agents ({local_agent_total})",
                items=local_agents,
            ))
        if teammate_agents:
            groups.append(_SidebarGroup(
                label=f"Agents ({teammate_agent_total})",
                items=teammate_agents,
            ))
        if dreams:
            groups.append(_SidebarGroup(
                label=f"Dreams ({dream_total})",
                items=dreams,
            ))
        return groups

    @staticmethod
    def _render_lines(
            snapshot: TaskSnapshot,
            *,
            visible_items: list[TaskItem],
            selected_index: int,
            viewed_index: int,
            viewer_active: bool,
            focused: bool,
    ) -> list[str]:
        lines: list[str] = [TaskSidebarFormatter._summary_line(snapshot), ""]
        groups = TaskSidebarFormatter._grouped_sections(snapshot, visible_items)
        viewed_key = ""
        if viewer_active:
            viewed_item = TaskSidebarFormatter.viewed_item_for_index(
                snapshot,
                index=viewed_index,
                limit=len(visible_items),
            )
            if viewed_item is not None:
                viewed_key = viewed_item.key
        for group_index, group in enumerate(groups):
            if group_index > 0:
                lines.append("")
            lines.append(group.label)
            for visible_index, item in group.items:
                selected = focused and selected_index == visible_index
                viewed = bool(viewed_key and item.key == viewed_key)
                lines.append(TaskSidebarFormatter._item_line(item, selected=selected, viewed=viewed))
                detail = ""
                detail = TaskSidebarFormatter._item_detail_line(
                    item,
                    index=visible_index,
                    selected_index=selected_index,
                    viewed_index=(visible_index if viewed else -1),
                    viewer_active=viewer_active,
                    focused=focused,
                )
                if detail:
                    lines.append(detail)
        hidden_summary = TaskSidebarFormatter._hidden_summary_for_visible_items(snapshot, visible_items)
        if hidden_summary:
            lines.extend(["", hidden_summary])
        return lines

    @staticmethod
    def _render_fragment_rows(
            snapshot: TaskSnapshot,
            *,
            visible_items: list[TaskItem],
            selected_index: int,
            viewed_key: str,
            viewer_active: bool,
            focused: bool,
    ) -> list[list[tuple[str, str]]]:
        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.summary", TaskSidebarFormatter._summary_line(snapshot))],
            [("", "")],
        ]
        groups = TaskSidebarFormatter._grouped_sections(snapshot, visible_items)
        for group_index, group in enumerate(groups):
            if group_index > 0:
                rows.append([("", "")])
            rows.append([("class:sidebar.section", group.label)])
            for visible_index, item in group.items:
                viewed_index_value = (
                    visible_index
                    if viewed_key and item.key == viewed_key
                    else -1
                )
                row_fragments: list[tuple[str, str]] = []
                TaskSidebarFormatter._append_item(
                    row_fragments,
                    item,
                    index=visible_index,
                    selected_index=selected_index,
                    viewed_index=viewed_index_value,
                    viewer_active=viewer_active,
                    selected=focused and selected_index == visible_index,
                    viewed=bool(viewed_key and item.key == viewed_key),
                    focused=focused,
                )
                rows.append(row_fragments)
        hidden_summary = TaskSidebarFormatter._hidden_summary_for_visible_items(snapshot, visible_items)
        if hidden_summary:
            rows.extend([
                [("", "")],
                [("class:sidebar.more", hidden_summary)],
            ])
        return rows

    @staticmethod
    def _ordered_items(
            snapshot: TaskSnapshot,
            *,
            limit: int | None = None,
    ) -> list[TaskItem]:
        real_items = sorted(
            [
                *(
                    item
                    for item in snapshot.agents
                    if not TaskSidebarFormatter._is_hidden_teammate_item(item)
                ),
                *snapshot.shells,
            ],
            key=TaskSidebarFormatter._sort_key,
        )
        TaskSidebarFormatter._sync_completion_timestamps(real_items)
        resolved_limit = TaskSidebarFormatter.default_limit() if limit is None else limit
        ordered_items = real_items
        if resolved_limit >= 0 and len(real_items) > resolved_limit:
            ordered_items = TaskSidebarFormatter._truncated_priority_items(real_items)
        return TaskSidebarFormatter._with_synthetic_teammate_leaders(ordered_items)

    @staticmethod
    def selection_count(snapshot: TaskSnapshot, *, limit: int | None = None) -> int:
        visible_items = TaskSidebarFormatter._visible_items(snapshot, limit=limit)
        if not visible_items:
            return 0
        return len(visible_items)

    @staticmethod
    def clamp_selected_index(
            snapshot: TaskSnapshot,
            *,
            selected_index: int,
            limit: int | None = None,
    ) -> int:
        count = TaskSidebarFormatter.selection_count(snapshot, limit=limit)
        if count <= 0:
            return -1
        return max(-1, min(selected_index, count - 1))

    @staticmethod
    def clamp_viewed_index(
            snapshot: TaskSnapshot,
            *,
            viewed_index: int,
            limit: int | None = None,
    ) -> int:
        count = len(TaskSidebarFormatter._ordered_items(snapshot, limit=limit))
        if count <= 0:
            return 0
        return max(0, min(viewed_index, count - 1))

    @staticmethod
    def label_for_index(
            snapshot: TaskSnapshot,
            *,
            index: int,
            limit: int | None = None,
    ) -> str:
        item = TaskSidebarFormatter.item_for_index(
            snapshot,
            index=index,
            limit=limit,
        )
        if item is None:
            return ""
        return TaskSidebarFormatter.item_title(item)

    @staticmethod
    def _item_line(item: TaskItem, *, selected: bool = False, viewed: bool = False) -> str:
        if TaskSidebarFormatter._is_synthetic_leader(item):
            prefix = "❯ " if selected else "  "
            if viewed and not selected:
                prefix = "· "
            return TaskSidebarFormatter._truncate(
                f"{prefix}{TaskSidebarFormatter._SYNTHETIC_LEADER_LABEL}",
                width=TaskSidebarFormatter._primary_line_width(),
            )
        owner = TaskSidebarFormatter._owner_text(item)
        meta = TaskSidebarFormatter._item_meta_text(item)
        title = TaskSidebarFormatter._activity_label(
            item,
            width=TaskSidebarFormatter._title_width(meta=meta, owner=owner),
        )
        prefix = "❯ " if selected else "  "
        if viewed and not selected:
            prefix = "· "
        line = f"{prefix}{TaskSidebarFormatter._status_symbol(item.status)} {title}"
        if owner:
            line = f"{line} {owner}"
        if meta:
            line = f"{line} · {meta}"
        return TaskSidebarFormatter._truncate(
            line,
            width=TaskSidebarFormatter._primary_line_width(),
        )

    @staticmethod
    def _append_item(
            fragments: list[tuple[str, str]],
            item: TaskItem,
            *,
            index: int,
            selected_index: int,
            viewed_index: int,
            viewer_active: bool,
            selected: bool,
            viewed: bool,
            focused: bool,
    ) -> None:
        if TaskSidebarFormatter._is_synthetic_leader(item):
            prefix_text = "❯ " if selected else "  "
            if viewed and not selected:
                prefix_text = "· "
            fragments.append((TaskSidebarFormatter._detail_prefix_style(selected=selected, viewed=viewed), prefix_text))
            fragments.append((
                TaskSidebarFormatter._row_style("class:sidebar.item.title", selected=selected, viewed=viewed),
                TaskSidebarFormatter._SYNTHETIC_LEADER_LABEL,
            ))
            return
        prefix_style = TaskSidebarFormatter._detail_prefix_style(
            selected=selected,
            viewed=viewed,
        )
        title_style = TaskSidebarFormatter._status_row_style(
            item.status,
            "class:sidebar.item.title",
            selected=selected,
            viewed=viewed,
        )
        meta_style = TaskSidebarFormatter._status_row_style(
            item.status,
            "class:sidebar.item.meta",
            selected=selected,
            viewed=viewed,
        )
        meta_prefix_style = TaskSidebarFormatter._status_row_style(
            item.status,
            "class:sidebar.item.meta_prefix",
            selected=selected,
            viewed=viewed,
        )
        detail_style = TaskSidebarFormatter._status_row_style(
            item.status,
            "class:sidebar.item.detail",
            selected=selected,
            viewed=viewed,
        )
        icon_style = TaskSidebarFormatter._status_row_style(
            item.status,
            "class:sidebar.item.icon",
            selected=selected,
            viewed=viewed,
        )
        prefix_text = "❯ " if selected else "  "
        if viewed and not selected:
            prefix_text = "· "
        fragments.append((TaskSidebarFormatter._detail_prefix_style(selected=selected, viewed=viewed), prefix_text))
        meta = TaskSidebarFormatter._item_meta_text(item)
        owner = TaskSidebarFormatter._owner_text(item)
        title = TaskSidebarFormatter._activity_label(
            item,
            width=TaskSidebarFormatter._title_width(meta=meta, owner=owner),
        )
        fragments.append((icon_style, f"{TaskSidebarFormatter._status_symbol(item.status)} "))
        fragments.append((title_style, title))
        owner_label = TaskSidebarFormatter._owner_label(item)
        if owner and owner_label:
            fragments.extend(
                TaskSidebarFormatter._owner_fragments(
                    item,
                    owner_label=owner_label,
                    meta_style=meta_style,
                    selected=selected,
                    viewed=viewed,
                )
            )
        if meta:
            fragments.append((meta_prefix_style, " · "))
            fragments.append((meta_style, TaskSidebarFormatter._truncate(meta, width=20)))
        detail = TaskSidebarFormatter._item_detail_line(
            item,
            index=index,
            selected_index=selected_index,
            viewed_index=viewed_index,
            viewer_active=viewer_active,
            focused=focused,
        )
        if detail:
            fragments.append(("", "\n"))
            detail_prefix = TaskSidebarFormatter._detail_prefix_text(
                selected=selected,
                viewed=viewed,
            )
            fragments.append((prefix_style, detail_prefix))
            fragments.append((detail_style, detail))

    @staticmethod
    def _synthetic_leader_item(*, team_name: str, session_id: str) -> TaskItem:
        normalized_team_name = team_name.strip()
        normalized_session_id = session_id.strip()
        suffix = normalized_team_name or normalized_session_id or "main"
        return TaskItem(
            key=f"{TaskSidebarFormatter._SYNTHETIC_LEADER_KEY}:{suffix}",
            kind="agent",
            id=f"{TaskSidebarFormatter._SYNTHETIC_LEADER_KEY}:{suffix}",
            title=TaskSidebarFormatter._SYNTHETIC_LEADER_LABEL,
            status="running",
            duration=0,
            output_file="",
            session_id=normalized_session_id,
            team_name=normalized_team_name,
            owner_name="main",
            agent_type="teammate",
        )

    @staticmethod
    def _is_synthetic_leader(item: TaskItem) -> bool:
        return item.key.startswith(f"{TaskSidebarFormatter._SYNTHETIC_LEADER_KEY}:")

    @staticmethod
    def _with_synthetic_teammate_leaders(items: Sequence[TaskItem]) -> list[TaskItem]:
        teammate_items = [
            item
            for item in items
            if item.kind == "agent" and item.agent_type == "teammate"
        ]
        shell_items = [item for item in items if item.kind == "shell"]
        local_agent_items = [
            item
            for item in items
            if item.kind == "agent" and item.agent_type not in {"teammate", "dream"}
        ]
        dream_items = [
            item
            for item in items
            if item.kind == "agent" and item.agent_type == "dream"
        ]
        if not teammate_items:
            return [*shell_items, *local_agent_items, *dream_items]

        ordered_teammates: list[TaskItem] = []
        team_order: list[str] = []
        team_items: dict[str, list[TaskItem]] = {}
        for item in teammate_items:
            team_name = item.team_name.strip()
            if team_name not in team_items:
                team_order.append(team_name)
                team_items[team_name] = []
            team_items[team_name].append(item)
        for team_name in team_order:
            lead_session_id = TaskSidebarFormatter._leader_session_id_for_team(
                team_name=team_name,
                team_items=team_items[team_name],
            )
            if lead_session_id:
                ordered_teammates.append(
                    TaskSidebarFormatter._synthetic_leader_item(
                        team_name=team_name,
                        session_id=lead_session_id,
                    )
                )
            ordered_teammates.extend(team_items[team_name])
        return [*ordered_teammates, *shell_items, *local_agent_items, *dream_items]

    @staticmethod
    def _leader_session_id_for_team(
            *,
            team_name: str,
            team_items: Sequence[TaskItem],
    ) -> str:
        normalized_team_name = team_name.strip()
        if normalized_team_name:
            lead = teammate_manager.get_lead(normalized_team_name)
            if lead is not None and lead.session_id.strip():
                return lead.session_id.strip()
        for item in team_items:
            teammate = teammate_manager.get_teammate(item.session_id.strip())
            if teammate is not None and teammate.lead_session_id.strip():
                return teammate.lead_session_id.strip()
        return ""

    @staticmethod
    def _activity_label(item: TaskItem, *, width: int | None = None) -> str:
        raw_label = item.title or item.description or item.command or item.id
        clean_label = " ".join(raw_label.split())
        return TaskSidebarFormatter._truncate(
            clean_label,
            width=width or TaskSidebarFormatter._primary_line_width(),
        )

    @staticmethod
    def _item_detail_line(
            item: TaskItem,
            *,
            index: int,
            selected_index: int,
            viewed_index: int,
            viewer_active: bool,
            focused: bool,
    ) -> str:
        if not TaskSidebarFormatter._detail_visible(
            item=item,
            index=index,
            selected_index=selected_index,
            viewed_index=viewed_index,
            viewer_active=viewer_active,
            focused=focused,
        ):
            return ""
        return TaskSidebarFormatter._sidebar_activity_detail(item)

    @staticmethod
    def _detail_visible(
            *,
            item: TaskItem,
            index: int,
            selected_index: int,
            viewed_index: int,
            viewer_active: bool,
            focused: bool,
    ) -> bool:
        _ = (index, selected_index, viewed_index, viewer_active, focused)
        return bool(TaskSidebarFormatter._sidebar_activity_detail(item))

    @staticmethod
    def _sidebar_activity_detail(item: TaskItem) -> str:
        # Match CC TaskListV2 row semantics: second line is a compact running
        # activity line, not a generic shell command/error dump row.
        if item.status != "running":
            return ""
        candidate = TaskSidebarFormatter._passive_wait_message(item)
        if not candidate and item.recent_activity.strip():
            candidate = item.recent_activity
        normalized = " ".join(candidate.split())
        if not normalized:
            return ""
        normalized = normalized.rstrip(".")
        if not normalized.endswith("…"):
            normalized = f"{normalized}…"
        return TaskSidebarFormatter._truncate(
            normalized,
            width=TaskSidebarFormatter._secondary_line_width(),
        )

    @staticmethod
    def _activity_detail(item: TaskItem, *, compact: bool = False) -> str:
        candidate = (
            TaskSidebarFormatter._compact_detail_candidate(item)
            if compact
            else TaskSidebarFormatter._detail_candidate(item)
        )

        normalized = " ".join(candidate.split())
        if not normalized:
            return ""
        if item.status == "running":
            normalized = normalized.rstrip(".")
            if not normalized.endswith("…"):
                normalized = f"{normalized}…"
        return TaskSidebarFormatter._truncate(
            normalized,
            width=TaskSidebarFormatter._secondary_line_width(),
        )

    @staticmethod
    def _detail_candidate(item: TaskItem) -> str:
        passive_wait_message = TaskSidebarFormatter._passive_wait_message(item)
        if passive_wait_message:
            return passive_wait_message
        if item.status in {"failed", "error"}:
            return (item.error or item.result or "").strip()
        if item.status != "running":
            return ""
        if item.recent_activity.strip():
            return item.recent_activity
        if item.result:
            return item.result
        if item.kind == "shell" and item.command and item.command.strip() != item.title.strip():
            return item.command
        return ""

    @staticmethod
    def _compact_detail_candidate(item: TaskItem) -> str:
        passive_wait_message = TaskSidebarFormatter._passive_wait_message(item)
        if passive_wait_message:
            return passive_wait_message
        if item.status in {"failed", "error"}:
            return (item.error or item.result or "").strip()
        if item.status != "running":
            return ""
        if item.recent_activity.strip():
            return item.recent_activity
        if item.result:
            return item.result
        if item.kind == "shell" and item.command and item.command.strip() != item.title.strip():
            return item.command
        return ""

    @staticmethod
    def _viewer_detail_rows(
            item: TaskItem,
            *,
            width: int,
    ) -> list[list[tuple[str, str]]]:
        if item.kind == "shell":
            return TaskSidebarFormatter._shell_viewer_detail_rows(item, width=width)
        if item.agent_type == "dream":
            return TaskSidebarFormatter._dream_viewer_detail_rows(item, width=width)
        return TaskSidebarFormatter._agent_viewer_detail_rows(item, width=width)

    @staticmethod
    def _viewer_meta_text(item: TaskItem) -> str:
        parts = [item.status.replace("_", " ")]
        if item.duration > 0:
            parts.append(format_activity_duration(item.duration))
        return " · ".join(part for part in parts if part)

    @staticmethod
    def _boxed_detail_rows(
            lines: Sequence[str],
            *,
            width: int,
    ) -> list[list[tuple[str, str]]]:
        inner_width = max(width - 2, 8)
        horizontal = "─" * inner_width
        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.viewer.box.border", f"┌{horizontal}┐")],
        ]
        for line in lines:
            content = TaskSidebarFormatter._slice_to_width(line.rstrip(), inner_width)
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
    def _shell_viewer_detail_rows(
            item: TaskItem,
            *,
            width: int,
    ) -> list[list[tuple[str, str]]]:
        rows: list[list[tuple[str, str]]] = [
            [
                ("class:sidebar.item.meta_prefix.viewed", "Status: "),
                ("class:sidebar.item.title.viewed", item.status.replace("_", " ")),
            ],
            [
                ("class:sidebar.item.meta_prefix.viewed", "Runtime: "),
                ("class:sidebar.item.detail.viewed", format_activity_duration(item.duration)),
            ],
        ]
        command = " ".join(item.command.split())
        if command:
            rows.append([
                ("class:sidebar.item.meta_prefix.viewed", "Command: "),
                ("class:sidebar.item.detail.viewed", TaskSidebarFormatter._truncate(command, width=max(width - 9, 8))),
            ])
        rows.append([])
        rows.append([("class:sidebar.item.meta_prefix.viewed", "Output:")])
        output_lines, _total = _DETAIL_READER.read_shell_output(item.output_file)
        boxed_output = output_lines or ("No output available",)
        rows.extend(TaskSidebarFormatter._boxed_detail_rows(boxed_output, width=width))
        if output_lines:
            noun = "line" if len(output_lines) == 1 else "lines"
            rows.append([])
            rows.append([("class:sidebar.viewer.box.meta", f"Showing {len(output_lines)} {noun}")])
        return rows

    @staticmethod
    def _agent_viewer_detail_rows(
            item: TaskItem,
            *,
            width: int,
    ) -> list[list[tuple[str, str]]]:
        detail = _DETAIL_READER.read_agent_detail(item)
        title = TaskSidebarFormatter._activity_label(item, width=width)
        agent_type = item.agent_type.strip() or "agent"
        header = f"{agent_type} \u203a {title}"
        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.item.title.viewed", header)],
            [("class:sidebar.item.meta.viewed", TaskSidebarFormatter._agent_viewer_meta(item, detail))],
        ]
        if detail.recent_tools:
            rows.append([])
            rows.append([("class:sidebar.section", "Progress")])
            rows.extend(
                TaskSidebarFormatter._boxed_detail_rows(
                    tuple(
                        TaskSidebarFormatter._truncate(tool.title, width=width)
                        for tool in detail.recent_tools[-5:]
                    ),
                    width=width,
                )
            )
        prompt_lines = detail.prompt_lines or _DETAIL_READER.read_agent_prompt_lines(item)
        if prompt_lines:
            rows.append([])
            rows.append([("class:sidebar.section", "Prompt")])
            rows.extend(
                TaskSidebarFormatter._boxed_detail_rows(
                    tuple(
                        TaskSidebarFormatter._truncate(line, width=width)
                        for line in prompt_lines[:4]
                    ),
                    width=width,
                )
        )
        return rows

    @staticmethod
    def _dream_viewer_detail_rows(
            item: TaskItem,
            *,
            width: int,
    ) -> list[list[tuple[str, str]]]:
        detail = _DETAIL_READER.read_agent_detail(item)
        files_touched = len(detail.dream_files_touched)
        sessions_reviewing = max(item.dream_sessions_reviewing, 0)
        rows: list[list[tuple[str, str]]] = [
            [("class:sidebar.item.title.viewed", "Memory consolidation")],
            [(
                "class:sidebar.item.meta.viewed",
                TaskSidebarFormatter._dream_viewer_meta(
                    item,
                    sessions_reviewing=sessions_reviewing,
                    files_touched=files_touched,
                ),
            )],
            [],
            [
                ("class:sidebar.item.meta_prefix.viewed", "Status: "),
                (
                    TaskSidebarFormatter._dream_status_style(item.status),
                    item.status.replace("_", " "),
                ),
            ],
        ]
        rows.append([])
        rows.append([("class:sidebar.section", "Recent turns")])
        rows.extend(
            TaskSidebarFormatter._dream_turn_detail_rows(
                detail,
                width=width,
                status=item.status,
            )
        )
        return rows

    @staticmethod
    def _dream_viewer_meta(
            item: TaskItem,
            *,
            sessions_reviewing: int,
            files_touched: int,
    ) -> str:
        parts = [format_activity_duration(item.duration)]
        if sessions_reviewing > 0:
            noun = "session" if sessions_reviewing == 1 else "sessions"
            parts.append(f"reviewing {sessions_reviewing} {noun}")
        if files_touched > 0:
            noun = "file" if files_touched == 1 else "files"
            parts.append(f"{files_touched} {noun} touched")
        return " · ".join(parts)

    @staticmethod
    def _dream_status_style(status: str) -> str:
        if status == "completed":
            return "class:sidebar.item.icon.completed"
        if status in {"failed", "error", "cancelled", "killed"}:
            if status in {"cancelled", "killed"}:
                return "class:sidebar.item.icon.cancelled"
            return "class:sidebar.item.icon.failed"
        return "class:sidebar.item.title.viewed"

    @staticmethod
    def _dream_turn_detail_rows(
            detail,
            *,
            width: int,
            status: str,
    ) -> list[list[tuple[str, str]]]:
        turns = [turn for turn in detail.dream_turns if turn.text.strip()]
        if not turns:
            message = "Starting…" if status == "running" else "(no text output)"
            return [[("class:sidebar.item.meta.viewed", message)]]

        shown = turns[-TaskSidebarFormatter._VISIBLE_DREAM_TURNS:]
        hidden = len(turns) - len(shown)
        rows: list[list[tuple[str, str]]] = []
        if hidden > 0:
            noun = "turn" if hidden == 1 else "turns"
            rows.append([("class:sidebar.item.meta.viewed", f"({hidden} earlier {noun})")])
        turn_width = max(width - 2, 8)
        for turn_index, turn in enumerate(shown):
            wrapped = TaskSidebarFormatter._wrap_detail_text(turn.text, width=turn_width)
            for line_index, line in enumerate(wrapped):
                prefix = "• " if line_index == 0 else "  "
                rows.append([("class:sidebar.item.detail.viewed", f"{prefix}{line}")])
            if turn.tool_use_count > 0:
                noun = "tool" if turn.tool_use_count == 1 else "tools"
                rows.append([(
                    "class:sidebar.item.meta.viewed",
                    f"  ({turn.tool_use_count} {noun})",
                )])
            if turn_index < len(shown) - 1:
                rows.append([])
        return rows

    @staticmethod
    def _wrap_detail_text(text: str, *, width: int) -> list[str]:
        wrapped: list[str] = []
        for raw_line in text.splitlines() or [""]:
            remaining = raw_line.rstrip()
            if not remaining:
                wrapped.append("")
                continue
            while remaining:
                segment = TaskSidebarFormatter._slice_to_width(remaining, width)
                if not segment:
                    break
                wrapped.append(segment)
                remaining = remaining[len(segment):]
        return wrapped or [""]

    @staticmethod
    def _agent_viewer_meta(item: TaskItem, detail) -> str:
        parts = [format_activity_duration(item.duration)]
        token_count = item.token_count or detail.token_count
        tool_use_count = item.tool_use_count or detail.tool_use_count
        if token_count > 0:
            parts.append(f"{token_count / 1000:.1f}k tokens" if token_count >= 1000 else f"{token_count} tokens")
        if tool_use_count > 0:
            noun = "tool" if tool_use_count == 1 else "tools"
            parts.append(f"{tool_use_count} {noun}")
        return " \u00b7 ".join(parts)

    @staticmethod
    def _passive_wait_message(item: TaskItem) -> str:
        if item.status != "running":
            return ""
        return item.passive_wait_message.strip()

    @staticmethod
    def _sort_key(item: TaskItem) -> tuple[int, int, str]:
        numeric_sort_id = TaskSidebarFormatter._numeric_sort_id(item.id)
        return (
            numeric_sort_id[0],
            numeric_sort_id[1],
            item.id.lower(),
        )

    @staticmethod
    def _sync_completion_timestamps(items: list[TaskItem]) -> None:
        current_status_by_key = {
            item.key: item.status
            for item in items
        }
        stale_keys = [
            key
            for key in TaskSidebarFormatter._last_status_by_key
            if key not in current_status_by_key
        ]
        for key in stale_keys:
            del TaskSidebarFormatter._last_status_by_key[key]
            TaskSidebarFormatter._completion_timestamps.pop(key, None)

        now = time.time()
        for key, status in current_status_by_key.items():
            previous_status = TaskSidebarFormatter._last_status_by_key.get(key)
            if status == "completed":
                if previous_status is not None and previous_status != "completed":
                    TaskSidebarFormatter._completion_timestamps[key] = now
                continue
            TaskSidebarFormatter._completion_timestamps.pop(key, None)
        TaskSidebarFormatter._last_status_by_key = current_status_by_key

    @staticmethod
    def _truncated_priority_items(items: list[TaskItem]) -> list[TaskItem]:
        now = time.time()
        recent_completed: list[TaskItem] = []
        running: list[TaskItem] = []
        pending: list[TaskItem] = []
        terminal: list[TaskItem] = []
        older_completed: list[TaskItem] = []

        for item in items:
            if item.status == "completed":
                timestamp = TaskSidebarFormatter._completion_timestamps.get(item.key)
                if (
                        timestamp is not None
                        and now - timestamp < TaskSidebarFormatter._RECENT_COMPLETED_TTL_SECONDS
                ):
                    recent_completed.append(item)
                else:
                    older_completed.append(item)
                continue
            if item.status == "running":
                running.append(item)
                continue
            if item.status in {"failed", "error", "cancelled", "killed"}:
                terminal.append(item)
                continue
            pending.append(item)

        return [
            *recent_completed,
            *running,
            *pending,
            *terminal,
            *older_completed,
        ]

    @staticmethod
    def _numeric_sort_id(task_id: str) -> tuple[int, int]:
        match = re.search(r"(\d+)$", task_id)
        if match is None:
            return (1, 0)
        try:
            return (0, int(match.group(1)))
        except ValueError:
            return (1, 0)

    @staticmethod
    def _status_style(status: str) -> str:
        if status == "running":
            return "class:sidebar.item.status.running"
        if status == "completed":
            return "class:sidebar.item.status.completed"
        if status in {"failed", "error"}:
            return "class:sidebar.item.status.failed"
        if status in {"cancelled", "killed"}:
            return "class:sidebar.item.status.cancelled"
        return "class:sidebar.item.status"

    @staticmethod
    def _status_symbol(status: str) -> str:
        if status == "completed":
            return "✓"
        if status in {"failed", "error"}:
            return "✕"
        if status in {"cancelled", "killed"}:
            return "◌"
        if status == "running":
            return "■"
        return "□"

    @staticmethod
    def _row_style(base_style: str, *, selected: bool, viewed: bool) -> str:
        if selected:
            return f"{base_style}.selected"
        if viewed:
            return f"{base_style}.viewed"
        return base_style

    @staticmethod
    def _status_row_style(
            status: str,
            base_style: str,
            *,
            selected: bool,
            viewed: bool,
    ) -> str:
        variant = TaskSidebarFormatter._row_style(base_style, selected=selected, viewed=viewed)
        if status == "running":
            return f"{variant} class:{base_style.removeprefix('class:')}.running"
        if status == "completed":
            return f"{variant} class:{base_style.removeprefix('class:')}.completed"
        if status in {"failed", "error"}:
            return f"{variant} class:{base_style.removeprefix('class:')}.failed"
        if status in {"cancelled", "killed"}:
            return f"{variant} class:{base_style.removeprefix('class:')}.cancelled"
        return variant

    @staticmethod
    def _detail_prefix_style(*, selected: bool, viewed: bool) -> str:
        return TaskSidebarFormatter._row_style(
            "class:sidebar.row.prefix",
            selected=selected,
            viewed=viewed,
        )

    @staticmethod
    def _detail_prefix_text(*, selected: bool, viewed: bool) -> str:
        if selected or viewed:
            return "│ "
        return "  "

    @staticmethod
    def _truncate(text: str, *, width: int) -> str:
        clean = " ".join(text.split())
        if get_cwidth(clean) <= width:
            return clean
        if width <= 1:
            return "…"
        return f"{TaskSidebarFormatter._slice_to_width(clean, width - 1)}…"

    @staticmethod
    def _item_meta_text(item: TaskItem) -> str:
        return ""

    @staticmethod
    def _owner_text(item: TaskItem) -> str:
        owner = TaskSidebarFormatter._owner_label(item)
        if not owner:
            return ""
        return f"(@{owner})"

    @staticmethod
    def _compact_owner_text(item: TaskItem) -> str:
        owner = TaskSidebarFormatter._owner_label(item)
        if not owner:
            return ""
        return f"(@{owner})"

    @staticmethod
    def _owner_label(item: TaskItem) -> str:
        if TaskSidebarFormatter._is_synthetic_leader(item):
            return ""
        if item.status != "running":
            return ""
        owner = item.owner_name.strip() or item.team_name.strip()
        if not owner:
            return ""
        if item.kind != "agent":
            return ""
        columns = TaskSidebarFormatter._terminal_columns()
        if columns < 60:
            return ""
        return owner

    @staticmethod
    def _owner_fragments(
            item: TaskItem,
            *,
            owner_label: str,
            meta_style: str,
            selected: bool,
            viewed: bool,
    ) -> list[tuple[str, str]]:
        owner_style = meta_style
        color = TaskSidebarFormatter._owner_color(item)
        if color and not selected and not viewed:
            owner_style = f"{meta_style} fg:{color}"
        return [
            (meta_style, " ("),
            (owner_style, f"@{owner_label}"),
            (meta_style, ")"),
        ]

    @staticmethod
    def _owner_color(item: TaskItem) -> str:
        if item.agent_type != "teammate":
            return ""
        session_id = item.session_id.strip()
        if session_id:
            teammate = teammate_manager.get_teammate(session_id)
            if teammate is not None and (teammate.color or "").strip():
                return resolve_teammate_color((teammate.color or "").strip())
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            teammate = teammate_manager.get_by_name(team_name, owner_name)
            if teammate is not None and (teammate.color or "").strip():
                return resolve_teammate_color((teammate.color or "").strip())
        return ""

    @staticmethod
    def _is_hidden_teammate_item(item: TaskItem) -> bool:
        if item.kind != "agent":
            return False
        session_id = item.session_id.strip()
        if session_id and teammate_manager.is_hidden_session(session_id):
            return True
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            return teammate_manager.is_hidden_identity(team_name, owner_name)
        return False

    @staticmethod
    def _terminal_columns() -> int:
        return shutil.get_terminal_size((120, 40)).columns

    @staticmethod
    def _primary_line_width() -> int:
        return TaskSidebarFormatter.line_width_for_terminal_columns(
            TaskSidebarFormatter._terminal_columns()
        )

    @staticmethod
    def _secondary_line_width() -> int:
        return TaskSidebarFormatter.line_width_for_terminal_columns(
            TaskSidebarFormatter._terminal_columns()
        )

    @staticmethod
    def _title_width(*, meta: str, owner: str) -> int:
        return TaskSidebarFormatter.title_width_for_terminal_columns(
            TaskSidebarFormatter._terminal_columns(),
            meta=meta,
            owner=owner,
        )

    @staticmethod
    def line_width_for_terminal_columns(terminal_columns: int) -> int:
        return max(
            TaskSidebarFormatter.content_columns_for_terminal_columns(terminal_columns)
            - TaskSidebarFormatter._ROW_RESERVED_WIDTH,
            15,
        )

    @staticmethod
    def title_width_for_terminal_columns(
            terminal_columns: int,
            *,
            meta: str,
            owner: str,
    ) -> int:
        reserved = 0
        if meta:
            reserved += get_cwidth(f" · {meta}")
        if owner:
            reserved += get_cwidth(f" {owner}")
        return max(
            TaskSidebarFormatter.content_columns_for_terminal_columns(terminal_columns)
            - TaskSidebarFormatter._ROW_RESERVED_WIDTH
            - reserved,
            15,
        )

    @staticmethod
    def compact_preview_line_width_for_terminal_columns(terminal_columns: int) -> int:
        return min(
            TaskSidebarFormatter.line_width_for_terminal_columns(terminal_columns),
            TaskSidebarFormatter._COMPACT_PREVIEW_DETAIL_MAX_WIDTH,
        )

    @staticmethod
    def compact_preview_title_width_for_terminal_columns(
            terminal_columns: int,
            *,
            meta: str,
            owner: str,
    ) -> int:
        return min(
            TaskSidebarFormatter.title_width_for_terminal_columns(
                terminal_columns,
                meta=meta,
                owner=owner,
            ),
            TaskSidebarFormatter._COMPACT_PREVIEW_TITLE_MAX_WIDTH,
        )

    @staticmethod
    def content_columns_for_terminal_columns(terminal_columns: int) -> int:
        return max(terminal_columns - TaskSidebarFormatter._INNER_DOCK_GUTTER, 1)

    @staticmethod
    def _slice_to_width(text: str, width: int) -> str:
        if width <= 0:
            return ""
        result = ""
        consumed = 0
        for character in text:
            char_width = get_cwidth(character)
            if consumed + char_width > width:
                break
            result += character
            consumed += char_width
        return result

    @staticmethod
    def _append_line(
            fragments: list[tuple[str, str]],
            text: str,
            style: str,
    ) -> None:
        fragments.append((style, text))

    @staticmethod
    def _append_separator(fragments: list[tuple[str, str]]) -> None:
        fragments.append(("class:sidebar.item.detail", " · "))
