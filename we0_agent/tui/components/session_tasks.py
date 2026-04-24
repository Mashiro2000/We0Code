from __future__ import annotations

import shutil
import time
import random

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.core.session.status import SessionStatus
from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.components.sidebar import TaskSidebarFormatter
from we0_agent.tui.components.message_surface import BusyTranscriptFormatter
from we0_agent.tui.models import ReplViewState, SessionTaskPreviewItem, TranscriptChunk, TranscriptLine
from we0_agent.tui.spinner_verbs import SPINNER_VERBS, TURN_COMPLETION_VERBS
from we0_agent.tui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.task_preview_status import TaskPreviewStatusFormatter
from we0_agent.tui.teammate_colors import resolve_teammate_display_color
from we0_agent.tui.theme_tokens import resolve_teammate_color

_DETAIL_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)


class SpinnerTaskFormatter:
    _MAX_VISIBLE_TASKS = 7

    @staticmethod
    def has_visible_tasks(tasks: list[SessionTaskPreviewItem]) -> bool:
        return bool(tasks)

    @staticmethod
    def task_prefix_width(message: str) -> int:
        _ = message
        # Align to the busy-row text start column:
        # one transcript gutter space + spinner glyph + trailing space, then
        # place the branch glyph under the first visible text column.
        return 5

    @staticmethod
    def render_formatted_text(
            tasks: list[SessionTaskPreviewItem],
            *,
            width: int | None = None,
            align_prefix_width: int | None = None,
    ) -> FormattedText:
        fragments: list[tuple[str, str]] = []
        rendered_lines = SpinnerTaskFormatter.lines(tasks, width=width)
        base_indent = 2
        branch_marker = "⎿ "
        effective_prefix_width = max(align_prefix_width or (base_indent + get_cwidth(branch_marker)), base_indent)
        branch_prefix = (" " * max(effective_prefix_width - get_cwidth(branch_marker), 0)) + branch_marker
        continuation_prefix = " " * effective_prefix_width
        for index, line in enumerate(rendered_lines):
            if index > 0:
                fragments.append(("", "\n"))
            prefix = branch_prefix if index == 0 else continuation_prefix
            fragments.append(("class:transcript.spinner.task.indent", prefix))
            for chunk in line.chunks:
                fragments.append((chunk.style, chunk.text))
        return FormattedText(fragments)

    @staticmethod
    def lines(
            tasks: list[SessionTaskPreviewItem],
            *,
            width: int | None = None,
    ) -> list[TranscriptLine]:
        if not tasks:
            return []
        render_width = width or max(shutil.get_terminal_size((120, 40)).columns - 6, 20)
        ordered = sorted(
            tasks,
            key=lambda item: TaskPreviewStatusFormatter.sort_key(
                task_id=item.id,
                status=item.status,
                blocked_by=item.blocked_by,
            ),
        )
        open_blocks = SpinnerTaskFormatter._open_blocks_by_task_id(ordered)
        visible = ordered[: SpinnerTaskFormatter._MAX_VISIBLE_TASKS]
        rows: list[TranscriptLine] = [
            SpinnerTaskFormatter._line_for_task(
                task,
                width=render_width,
                blocks=open_blocks.get(task.id, ()),
            )
            for task in visible
        ]
        hidden = len(ordered) - len(visible)
        if hidden > 0:
            rows.append(
                TranscriptLine(
                    chunks=(
                        TranscriptChunk("… ", "class:transcript.spinner.task.meta"),
                        TranscriptChunk(f"+{hidden} more tasks", "class:transcript.spinner.task.meta"),
                    )
                )
            )
        return rows

    @staticmethod
    def _line_for_task(
            task: SessionTaskPreviewItem,
            *,
            width: int,
            blocks: tuple[str, ...] = (),
    ) -> TranscriptLine:
        icon, icon_style, text_style, detail_style = SpinnerTaskFormatter._row_styles(
            task,
        )
        detail = SpinnerTaskFormatter._detail_text(task, blocks=blocks)
        prefix = f"{icon} "
        detail_suffix = f" › {detail}" if detail else ""
        available_width = max(width - get_cwidth(prefix), 8)
        subject_width = max(available_width - get_cwidth(detail_suffix), 4)
        subject = SpinnerTaskFormatter._truncate(task.subject, width=subject_width)
        if detail_suffix and get_cwidth(subject + detail_suffix) > available_width:
            detail_width = max(available_width - get_cwidth(subject) - 3, 4)
            detail_suffix = f" › {SpinnerTaskFormatter._truncate(detail, width=detail_width)}"
        chunks = [
            TranscriptChunk(prefix, icon_style),
            TranscriptChunk(subject, text_style),
        ]
        if detail_suffix:
            chunks.append(TranscriptChunk(detail_suffix, detail_style))
        return TranscriptLine(chunks=tuple(chunks))

    @staticmethod
    def _detail_text(
            task: SessionTaskPreviewItem,
            *,
            blocks: tuple[str, ...] = (),
    ) -> str:
        return TaskPreviewStatusFormatter.detail_text(
            blocked_by=task.blocked_by,
            blocks=blocks,
        )

    @staticmethod
    def _row_styles(
            task: SessionTaskPreviewItem,
    ) -> tuple[str, str, str, str]:
        presentation = TaskPreviewStatusFormatter.presentation(
            status=task.status,
            blocked_by=task.blocked_by,
        )
        if presentation.variant == "completed":
            return (
                presentation.symbol,
                "class:transcript.spinner.task.completed",
                "class:transcript.spinner.task.completed",
                "class:transcript.spinner.task.meta",
            )
        if presentation.variant == "running":
            return (
                presentation.symbol,
                "class:transcript.spinner.task.running",
                "class:transcript.spinner.task.running",
                "class:transcript.spinner.task.meta",
            )
        if presentation.variant == "blocked":
            return (
                presentation.symbol,
                "class:transcript.spinner.task.warning",
                "class:transcript.spinner.task.warning",
                "class:transcript.spinner.task.warning",
            )
        return (
            presentation.symbol,
            "class:transcript.spinner.task.pending",
            "class:transcript.spinner.task.pending",
            "class:transcript.spinner.task.meta",
        )

    @staticmethod
    def _open_blocks_by_task_id(
            tasks: list[SessionTaskPreviewItem],
    ) -> dict[str, tuple[str, ...]]:
        open_blocks: dict[str, list[str]] = {}
        for task in tasks:
            if task.status == "completed":
                continue
            for blocker_id in task.blocked_by:
                open_blocks.setdefault(blocker_id, []).append(task.id)
        return {
            task_id: tuple(
                sorted(
                    blocked_ids,
                    key=TaskPreviewStatusFormatter.task_id_key,
                )
            )
            for task_id, blocked_ids in open_blocks.items()
        }

    @staticmethod
    def _truncate(text: str, *, width: int) -> str:
        if width <= 0:
            return ""
        if get_cwidth(text) <= width:
            return text
        if width == 1:
            return "…"
        result = ""
        consumed = 0
        for character in text:
            char_width = get_cwidth(character)
            if consumed + char_width > width - 1:
                break
            result += character
            consumed += char_width
        return f"{result}…"


class TeammateTreeFormatter:
    _LEADER_INDEX = -1
    _MAX_PREVIEW_LINES = 3
    _SELECT_HINT = "shift + ↑/↓ to select"

    @staticmethod
    def visible(state: ReplViewState) -> bool:
        if state.teammate_tree_mode == "hidden":
            return False
        return bool(TeammateTreeFormatter._teammates(state))

    @staticmethod
    def render_formatted_text(
            state: ReplViewState,
            *,
            width: int | None = None,
    ) -> FormattedText:
        teammates = TeammateTreeFormatter._teammates(state)
        if not teammates:
            return FormattedText([])
        render_width = width or max(shutil.get_terminal_size((120, 40)).columns - 6, 20)
        fragments: list[tuple[str, str]] = []
        lines = TeammateTreeFormatter._lines(state, teammates=teammates, width=render_width)
        for line_index, line in enumerate(lines):
            if line_index > 0:
                fragments.append(("", "\n"))
            fragments.append(("class:transcript.gutter", " "))
            fragments.extend(line)
        return FormattedText(fragments)

    @staticmethod
    def _lines(
            state: ReplViewState,
            *,
            teammates: list[TaskItem],
            width: int,
    ) -> list[list[tuple[str, str]]]:
        lines: list[list[tuple[str, str]]] = []
        all_idle = bool(teammates) and all(
            TeammateTreeFormatter._teammate_is_idle(item)
            for item in teammates
        )
        leader_foregrounded = TeammateTreeFormatter._leader_foregrounded(state)
        leader_selected = state.teammate_tree_mode == "selecting" and state.teammate_tree_index == TeammateTreeFormatter._LEADER_INDEX
        leader_highlighted = leader_foregrounded or leader_selected
        leader_status = TeammateTreeFormatter._leader_status_text(
            state,
            foregrounded=leader_foregrounded,
            selected=leader_selected,
        )
        lines.append(
            TeammateTreeFormatter._row_fragments(
                pointer=leader_selected,
                branch="╒═" if leader_highlighted else "┌─",
                label="team-lead",
                label_style=(
                    "class:transcript.team.selected"
                    if leader_selected
                    else "class:transcript.team.leader"
                ),
                detail=leader_status,
                detail_style="class:transcript.spinner.task.meta",
                detail_separator=" · " if leader_foregrounded else ": ",
                width=width,
            )
        )
        for index, teammate in enumerate(teammates):
            selected = (
                state.teammate_tree_mode in {"expanded", "selecting"}
                and state.teammate_tree_index == index
            )
            viewed = TeammateTreeFormatter._current_viewed_owner_label(state) == teammate.owner_name.strip().lstrip("@")
            is_last_row = index == len(teammates) - 1 and state.teammate_tree_mode != "selecting"
            if selected or viewed:
                branch = "╘═" if is_last_row else "╞═"
            else:
                branch = "└─" if is_last_row else "├─"
            detail_fragments = TeammateTreeFormatter._teammate_detail_fragments(
                teammate,
                selected=selected,
                viewed=viewed,
                busy=state.busy,
            )
            lines.append(
                TeammateTreeFormatter._teammate_row_fragments(
                    state,
                    teammate,
                    pointer=selected,
                    viewed=viewed,
                    branch=branch,
                    detail_fragments=detail_fragments,
                    all_idle=all_idle,
                    width=width,
                )
            )
            preview_lines = (
                TeammateTreeFormatter._preview_lines(teammate)
                if state.show_teammate_message_preview
                else []
            )
            if preview_lines:
                preview_branch = "   " if index == len(teammates) - 1 and state.teammate_tree_mode != "selecting" else "│  "
                for preview_line in preview_lines:
                    lines.append([
                        ("class:transcript.spinner.task.meta", "  "),
                        ("class:transcript.spinner.task.meta", f"{preview_branch} "),
                        ("class:transcript.spinner.task.meta", preview_line),
                    ])
        if state.teammate_tree_mode == "selecting":
            hide_selected = state.teammate_tree_index == len(teammates)
            lines.append(
                TeammateTreeFormatter._row_fragments(
                    pointer=hide_selected,
                    branch="╘═" if hide_selected else "└─",
                    label="hide",
                    label_style=(
                        "class:transcript.team.selected"
                        if hide_selected
                        else "class:transcript.team.summary"
                    ),
                    detail="enter to collapse" if hide_selected else "",
                    detail_style="class:transcript.spinner.task.meta",
                    detail_separator=" · ",
                    width=width,
                )
            )
        return lines

    @staticmethod
    def _row_fragments(
            *,
            pointer: bool,
            branch: str,
            label: str,
            label_style: str,
            detail: str,
            detail_style: str,
            detail_separator: str,
            detail_fragments: list[tuple[str, str]] | None = None,
            width: int,
    ) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        pointer_style = "class:transcript.team.selected" if pointer else "class:transcript.spinner.task.meta"
        fragments.append((pointer_style, "❯ " if pointer else "  "))
        branch_style = "class:transcript.team.selected" if pointer else "class:transcript.spinner.task.meta"
        fragments.append((branch_style, f"{branch} "))
        available = max(width - 6, 8)
        text = label
        if detail_fragments:
            detail_text = "".join(text for _style, text in detail_fragments)
            detail_suffix_width = get_cwidth(detail_separator) + get_cwidth(detail_text)
            label_width = max(available - detail_suffix_width, 4)
            text = SpinnerTaskFormatter._truncate(label, width=label_width)
            fragments.append((label_style, text))
            fragments.append((detail_style, detail_separator))
            fragments.extend(detail_fragments)
            return fragments
        if detail:
            detail_suffix = f"{detail_separator}{detail}"
            label_width = max(available - get_cwidth(detail_suffix), 4)
            text = SpinnerTaskFormatter._truncate(label, width=label_width)
            fragments.append((label_style, text))
            fragments.append((detail_style, detail_suffix))
            return fragments
        fragments.append((label_style, SpinnerTaskFormatter._truncate(text, width=available)))
        return fragments

    @staticmethod
    def _teammate_row_fragments(
            state: ReplViewState,
            item: TaskItem,
            *,
            pointer: bool,
            viewed: bool,
            branch: str,
            detail_fragments: list[tuple[str, str]] | None,
            all_idle: bool,
            width: int,
    ) -> list[tuple[str, str]]:
        highlighted = pointer or viewed
        label = f"@{item.owner_name.strip().lstrip('@') or item.team_name.strip() or item.id}"
        label_style = TeammateTreeFormatter._teammate_label_style(item, selected=pointer, viewed=viewed)

        base_prefix = 8
        full_name_width = get_cwidth(label)
        min_activity_width = 25
        space_with_full_name = width - base_prefix - full_name_width - 2
        show_name = width >= 60 and space_with_full_name >= min_activity_width
        name_width = full_name_width + 2 if show_name else 0
        available_for_activity = max(width - base_prefix - name_width, min_activity_width)

        noun = "tool use" if item.tool_use_count == 1 else "tool uses"
        stats_text = (
            f" · {item.tool_use_count} {noun}"
            f" · {TeammateTreeFormatter._rendered_tokens(item.token_count)}"
        )

        select_hint_text = f" · {TeammateTreeFormatter._SELECT_HINT}"
        view_hint_text = " · enter to view"
        stats_width = get_cwidth(stats_text)
        show_view_hint = (
            pointer
            and not viewed
            and available_for_activity
            > get_cwidth(view_hint_text) + stats_width + min_activity_width + 5
        )
        show_select_hint = (
            highlighted
            and available_for_activity
            > get_cwidth(select_hint_text)
            + (get_cwidth(view_hint_text) if show_view_hint else 0)
            + stats_width
            + min_activity_width
            + 5
        )
        show_stats = available_for_activity > stats_width + min_activity_width + 5
        activity_max_width = max(
            min_activity_width,
            available_for_activity
            - (stats_width if show_stats else 0)
            - (get_cwidth(select_hint_text) if show_select_hint else 0)
            - (get_cwidth(view_hint_text) if show_view_hint else 0)
            - 1,
        )
        status_fragments = TeammateTreeFormatter._teammate_status_fragments(
            state,
            item,
            highlighted=highlighted,
            all_idle=all_idle,
            max_width=activity_max_width,
            detail_fragments=detail_fragments,
        )

        fragments: list[tuple[str, str]] = []
        pointer_style = "class:transcript.team.selected" if pointer else "class:transcript.spinner.task.meta"
        fragments.append((pointer_style, "❯ " if pointer else "  "))
        branch_style = "class:transcript.team.selected" if pointer else "class:transcript.spinner.task.meta"
        fragments.append((branch_style, f"{branch} "))
        if show_name:
            fragments.append((label_style, label))
            fragments.append(("class:transcript.spinner.task.meta", ": "))
        fragments.extend(status_fragments)
        if show_stats and stats_text:
            fragments.append(("class:transcript.spinner.task.meta", stats_text))
        if show_select_hint:
            fragments.append(("class:transcript.spinner.task.meta", select_hint_text))
        if show_view_hint:
            fragments.append(("class:transcript.spinner.task.meta", view_hint_text))
        return fragments

    @staticmethod
    def _teammates(state: ReplViewState) -> list[TaskItem]:
        snapshot: TaskSnapshot | None = state.sidebar.task_snapshot
        if snapshot is None:
            return []
        items = [
            item
            for item in snapshot.agents
            if item.status == "running" and (
                item.agent_type == "teammate"
                or (
                    item.session_id.strip()
                    and teammate_manager.get_teammate(item.session_id.strip()) is not None
                )
                or (
                    item.team_name.strip()
                    and item.owner_name.strip().lstrip("@")
                    and teammate_manager.get_by_name(
                        item.team_name.strip(),
                        item.owner_name.strip().lstrip("@"),
                    ) is not None
                )
            )
            and not TeammateTreeFormatter._is_hidden_item(item)
        ]
        return sorted(
            items,
            key=lambda item: (
                (item.owner_name.strip() or item.team_name.strip() or item.id).casefold(),
                item.id,
            ),
        )

    @staticmethod
    def _leader_status_text(
            state: ReplViewState,
            *,
            foregrounded: bool,
            selected: bool,
    ) -> str:
        parts: list[str] = []
        if not foregrounded:
            if state.busy:
                parts.append(BusyTranscriptFormatter._message(state))
            else:
                parts.append("Idle")
        if foregrounded:
            parts.append("shift + ↑/↓ to select")
        if state.context_tokens > 0:
            parts.append(TeammateTreeFormatter._rendered_tokens(state.context_tokens))
        if selected and not foregrounded:
            parts.append("enter to view")
        return " · ".join(parts)

    @staticmethod
    def _teammate_detail(
            state: ReplViewState,
            item: TaskItem,
            *,
            selected: bool,
            viewed: bool,
            busy: bool,
            all_idle: bool,
    ) -> str:
        parts: list[str] = []
        passive_wait = item.passive_wait_message.strip()
        highlighted = selected or viewed
        if passive_wait:
            if TeammateTreeFormatter._is_approval_wait_message(passive_wait):
                parts.append("[awaiting approval]")
            else:
                parts.append(passive_wait.rstrip("."))
        primary_detail = ""
        if not passive_wait:
            if TeammateTreeFormatter._teammate_is_idle(item):
                primary_detail = TeammateTreeFormatter._teammate_idle_detail_text(
                    state,
                    item,
                    all_idle=all_idle,
                )
            elif not highlighted:
                TeammateTreeFormatter._clear_idle_started_at(state, item)
                primary_detail = item.recent_activity.strip().rstrip(".")
        if primary_detail:
            parts.append(primary_detail)
        if item.tool_use_count > 0 or (item.tool_use_count == 0 and item.token_count > 0):
            noun = "tool use" if item.tool_use_count == 1 else "tool uses"
            parts.append(f"{item.tool_use_count} {noun}")
        if item.token_count > 0:
            parts.append(TeammateTreeFormatter._rendered_tokens(item.token_count))
        if highlighted:
            parts.append(TeammateTreeFormatter._SELECT_HINT)
        if selected and not viewed:
            parts.append("enter to view")
        if passive_wait:
            return " · ".join(parts)
        if not primary_detail and parts:
            return f"· {' · '.join(parts)}"
        return " · ".join(parts)

    @staticmethod
    def _teammate_detail_fragments(
            item: TaskItem,
            *,
            selected: bool,
            viewed: bool,
            busy: bool,
    ) -> list[tuple[str, str]]:
        del selected, viewed, busy
        passive_wait = item.passive_wait_message.strip()
        if not passive_wait:
            return []
        if not TeammateTreeFormatter._is_approval_wait_message(passive_wait):
            return []
        return [
            ("class:transcript.spinner.task.warning", "[awaiting approval]"),
        ]

    @staticmethod
    def _teammate_status_fragments(
            state: ReplViewState,
            item: TaskItem,
            *,
            highlighted: bool,
            all_idle: bool,
            max_width: int,
            detail_fragments: list[tuple[str, str]] | None,
    ) -> list[tuple[str, str]]:
        if detail_fragments:
            return detail_fragments
        passive_wait = item.passive_wait_message.strip()
        if passive_wait:
            return [(
                "class:transcript.spinner.task.meta",
                SpinnerTaskFormatter._truncate(passive_wait.rstrip("."), width=max_width),
            )]
        if TeammateTreeFormatter._teammate_is_idle(item):
            return [(
                "class:transcript.spinner.task.meta",
                SpinnerTaskFormatter._truncate(
                    TeammateTreeFormatter._teammate_idle_detail_text(
                        state,
                        item,
                        all_idle=all_idle,
                    ),
                    width=max_width,
                ),
            )]
        TeammateTreeFormatter._clear_idle_started_at(state, item)
        if highlighted:
            return []
        detail = item.recent_activity.strip().rstrip(".") or TeammateTreeFormatter._spinner_verb(state, item)
        detail = SpinnerTaskFormatter._truncate(detail, width=max_width)
        if not detail.endswith("…"):
            detail = f"{detail}…"
        return [("class:transcript.spinner.task.meta", detail)]

    @staticmethod
    def _is_approval_wait_message(message: str) -> bool:
        normalized = " ".join(message.split()).casefold()
        return (
            normalized.startswith("waiting for team lead approval")
            or normalized.startswith("waiting for team lead to review and approve")
        )

    @staticmethod
    def _teammate_label_style(item: TaskItem, *, selected: bool, viewed: bool) -> str:
        color = TeammateTreeFormatter._teammate_color(item) or resolve_teammate_color("cyan")
        del viewed
        if selected:
            return f"class:transcript.team.selected fg:{color}" if color else "class:transcript.team.selected"
        if color:
            return f"fg:{color}"
        return "class:transcript.team.label"

    @staticmethod
    def _teammate_color(item: TaskItem) -> str:
        return resolve_teammate_display_color(
            session_id=item.session_id,
            team_name=item.team_name,
            agent_name=item.owner_name,
        )

    @staticmethod
    def _is_hidden_item(item: TaskItem) -> bool:
        session_id = item.session_id.strip()
        if session_id and teammate_manager.is_hidden_session(session_id):
            return True
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            return teammate_manager.is_hidden_identity(team_name, owner_name)
        return False

    @staticmethod
    def _leader_foregrounded(state: ReplViewState) -> bool:
        return not state.sidebar.viewer_active

    @staticmethod
    def _preview_lines(item: TaskItem) -> list[str]:
        detail = _DETAIL_READER.read_agent_detail(item)
        candidates = [line.strip() for line in detail.preview_lines if line.strip()]
        return [
            SpinnerTaskFormatter._truncate(line, width=80)
            for line in candidates[: TeammateTreeFormatter._MAX_PREVIEW_LINES]
        ]

    @staticmethod
    def _teammate_is_idle(item: TaskItem) -> bool:
        session_id = item.session_id.strip()
        if not session_id:
            return False
        try:
            return SessionStatus.get(session_id).type != "busy"
        except LookupError:
            return False

    @staticmethod
    def _rendered_tokens(token_count: int) -> str:
        if token_count >= 1000:
            return f"{token_count / 1000:.1f}k tokens"
        return f"{token_count} tokens"

    @staticmethod
    def _idle_started_at_key(item: TaskItem) -> str:
        return item.session_id.strip() or item.key

    @staticmethod
    def _clear_idle_started_at(state: ReplViewState, item: TaskItem) -> None:
        state.teammate_idle_started_at.pop(
            TeammateTreeFormatter._idle_started_at_key(item),
            None,
        )

    @staticmethod
    def _teammate_idle_detail_text(
            state: ReplViewState,
            item: TaskItem,
            *,
            all_idle: bool,
    ) -> str:
        if all_idle:
            TeammateTreeFormatter._clear_idle_started_at(state, item)
            return f"{TeammateTreeFormatter._completion_verb(state, item)} for {format_activity_duration(item.duration)}"
        key = TeammateTreeFormatter._idle_started_at_key(item)
        current = time.monotonic()
        started_at = state.teammate_idle_started_at.get(key)
        if started_at is None:
            started_at = current
            state.teammate_idle_started_at[key] = started_at
        return f"Idle for {format_activity_duration(max(current - started_at, 0.0))}"

    @staticmethod
    def _completion_verb(state: ReplViewState, item: TaskItem) -> str:
        key = TeammateTreeFormatter._idle_started_at_key(item)
        existing = state.teammate_completion_verbs.get(key)
        if existing:
            return existing
        verb = random.choice(TURN_COMPLETION_VERBS) if TURN_COMPLETION_VERBS else "Worked"
        state.teammate_completion_verbs[key] = verb
        return verb

    @staticmethod
    def _spinner_verb(state: ReplViewState, item: TaskItem) -> str:
        key = TeammateTreeFormatter._idle_started_at_key(item)
        existing = state.teammate_spinner_verbs.get(key)
        if existing:
            return existing
        verb = random.choice(SPINNER_VERBS) if SPINNER_VERBS else "Working"
        state.teammate_spinner_verbs[key] = verb
        return verb

    @staticmethod
    def _current_viewed_owner_label(state: ReplViewState) -> str:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None or not state.sidebar.viewer_active:
            return ""
        viewed_session_id = state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            for item in snapshot.items:
                if item.session_id.strip() != viewed_session_id:
                    continue
                if TaskSidebarFormatter._is_synthetic_leader(item):
                    return "main"
                return item.owner_name.strip().lstrip("@") or item.team_name.strip()
        viewed_item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=state.sidebar.viewed_index,
            limit=state.sidebar.item_limit,
        )
        if viewed_item is None:
            return ""
        if TaskSidebarFormatter._is_synthetic_leader(viewed_item):
            return "main"
        return viewed_item.owner_name.strip().lstrip("@") or viewed_item.team_name.strip()
