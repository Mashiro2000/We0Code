from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.session.task import TaskSession
from we0_agent.core.session.session import Session
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.prompt_local_panel import (
    PromptLocalInputFrameRenderer,
    PromptLocalPanelFragment,
    PromptLocalPanelLine,
    PromptLocalPanelFormatter,
    PromptLocalPanelSpec,
)
from we0_agent.tui.tasks.models import TaskItem
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.task_preview_status import TaskPreviewStatusFormatter
from we0_agent.tui.theme_tokens import resolve_teammate_color, style as themed_style


TeamsView = Literal["list", "detail"]
TeamsActionKind = Literal["view", "mode", "shutdown", "kill"]

_DETAIL_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)


@dataclass(slots=True)
class TeamsPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class TeamsPanelItem:
    team_name: str
    agent_name: str
    session_id: str
    is_lead: bool = False
    color: str = ""
    hidden: bool = False
    status: str = "idle"
    model_label: str = ""
    working_path: str = ""
    prompt_text: str = ""
    recent_activity: str = ""
    output_file: str = ""
    start_time: float = 0.0
    end_time: float = 0.0
    token_count: int = 0
    tool_use_count: int = 0
    error: str = ""
    plan_mode_required: bool = False
    mode: str = "default"
    tasks: tuple["TeamsPanelTaskLine", ...] = ()

    @property
    def display_name(self) -> str:
        return "@team-lead" if self.is_lead else f"@{self.agent_name}"


@dataclass(slots=True, frozen=True)
class TeamsPanelAction:
    kind: TeamsActionKind
    item: TeamsPanelItem


@dataclass(slots=True, frozen=True)
class TeamsPanelTaskLine:
    id: str
    subject: str
    status: str
    blocked_by: tuple[str, ...] = ()
    blocks: tuple[str, ...] = ()


class TeamsPanel:
    def __init__(
            self,
            controller: TeamsPanelController,
            *,
            notify: Callable[[str], None],
            input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._team_name: str = ""
        self._items: tuple[TeamsPanelItem, ...] = ()
        self._selected_index = 0
        self._view: TeamsView = "list"
        self._selected_action_index = 0
        self._prompt_expanded = False
        self._mode_overrides: dict[str, str] = {}
        self._hidden_overrides: dict[str, bool] = {}

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def in_detail(self) -> bool:
        return self._view == "detail"

    @property
    def team_name(self) -> str:
        return self._team_name

    def open(self) -> None:
        self._controller.open()
        self._selected_index = 0
        self._view = "list"
        self._selected_action_index = 0
        self._prompt_expanded = False

    def close(self) -> None:
        self._controller.close()
        self._view = "list"
        self._selected_index = 0
        self._selected_action_index = 0
        self._prompt_expanded = False

    async def refresh(self, *, team_name: str | None) -> bool:
        normalized_team_name = (team_name or "").strip()
        if not normalized_team_name:
            team_names = sorted(_active_team_names())
            normalized_team_name = team_names[0] if team_names else ""
        previous_items = self._items
        previous_team_name = self._team_name
        self._team_name = normalized_team_name
        self._items = tuple(await _build_team_items(normalized_team_name))
        if self._mode_overrides:
            self._items = tuple(
                _apply_mode_override(item, self._mode_overrides.get(item.session_id.strip(), ""))
                for item in self._items
            )
        if self._hidden_overrides:
            self._items = tuple(
                _apply_hidden_override(item, self._hidden_overrides.get(item.session_id.strip()))
                for item in self._items
            )
        self._selected_index = min(self._selected_index, max(len(self._items) - 1, 0))
        if not self._items:
            self._view = "list"
        return self._items != previous_items or self._team_name != previous_team_name

    def move(self, delta: int) -> None:
        if delta == 0:
            return
        if self._view == "detail":
            return
        if not self._items:
            return
        self._selected_index = max(0, min(len(self._items) - 1, self._selected_index + delta))

    def current_item(self) -> TeamsPanelItem | None:
        if not self._items:
            return None
        return self._items[self._selected_index]

    def activate_selected(self) -> TeamsPanelAction | None:
        item = self.current_item()
        if item is None:
            self._notify("No teammates available")
            return None
        if self._view == "list":
            self._view = "detail"
            self._selected_action_index = 0
            self._prompt_expanded = False
            return None
        return TeamsPanelAction(kind="view", item=item)

    def go_back(self) -> None:
        if self._view == "detail":
            self._view = "list"
            self._selected_action_index = 0
            self._prompt_expanded = False
            return
        self.close()

    def current_mode(self) -> str:
        item = self.current_item()
        if item is None:
            return "default"
        return item.mode or "default"

    def visible_items(self) -> tuple[TeamsPanelItem, ...]:
        return self._items

    def set_mode_override(self, session_id: str, mode: str) -> None:
        normalized_session_id = (session_id or "").strip()
        normalized_mode = (mode or "").strip()
        if not normalized_session_id or not normalized_mode:
            return
        self._mode_overrides[normalized_session_id] = normalized_mode
        self._items = tuple(
            _apply_mode_override(item, normalized_mode if item.session_id.strip() == normalized_session_id else "")
            for item in self._items
        )

    def set_hidden_override(self, session_id: str, hidden: bool) -> None:
        normalized_session_id = (session_id or "").strip()
        if not normalized_session_id:
            return
        self._hidden_overrides[normalized_session_id] = hidden
        self._items = tuple(
            _apply_hidden_override(item, hidden if item.session_id.strip() == normalized_session_id else None)
            for item in self._items
        )

    def toggle_prompt_expanded(self) -> bool:
        if not self._view == "detail":
            return False
        item = self.current_item()
        if item is None or not item.prompt_text.strip():
            return False
        self._prompt_expanded = not self._prompt_expanded
        return True

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        if self._view == "detail":
            return self._render_detail(width=width, height=height, toast_text=toast_text)
        return self._render_list(width=width, height=height, toast_text=toast_text)

    def _render_list(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if self._team_name:
            teammate_count = len(self._items)
            lines.append((themed_style("text", bold=True), f"  Team {self._team_name}"))
            noun = "teammate" if teammate_count == 1 else "teammates"
            lines.append((themed_style("inactive"), f"  {teammate_count} {noun}"))
        else:
            lines.append((themed_style("text", bold=True), "  Teams"))
            lines.append((themed_style("inactive"), "  No teammates"))
        pinned_top_line_count = len(lines)

        if self._items:
            lines.append(("", ""))
            for index, item in enumerate(self._items):
                selected = index == self._selected_index
                lines.append(_team_list_fragments(item, selected=selected))
                if selected and focus_line is None:
                    focus_line = len(lines) - 1

        hint_parts = ["↑/↓ select"]
        if self._items:
            hint_parts.append("Enter view")
            hint_parts.append("k kill")
            hint_parts.append("s shutdown")
            if any((item.status or "").strip() == "idle" for item in self._items):
                hint_parts.append("p prune idle")
            if _supports_hide_show(self._items):
                hint_parts.append("h hide/show")
                if len(self._items) > 1:
                    hint_parts.append("H hide/show all")
            hint_parts.append("Shift-Tab sync cycle modes for all")
        hint_parts.append("Esc close")
        hint = " · ".join(hint_parts)
        return PromptLocalPanelFormatter.compose(
            spec=PromptLocalPanelSpec(
                width=width,
                height=height,
                lines=lines,
                hint=hint,
                focus_line=focus_line,
                pinned_top_line_count=pinned_top_line_count,
            ),
            input_frame=self._input_frame,
        )

    def _render_detail(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        item = self.current_item()
        if item is None:
            return self._render_list(width=width, height=height, toast_text=toast_text)
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        lines.append(_team_detail_header_fragments(item))
        subtitle = _team_detail_subtitle(item)
        if subtitle:
            lines.append((themed_style("inactive"), f"  {subtitle}"))
        pinned_top_line_count = len(lines)
        if item.tasks:
            lines.append(("", ""))
            lines.append((themed_style("text", bold=True), "  Tasks"))
            for task_line in item.tasks[:6]:
                lines.append(_team_task_fragments(task_line))
        prompt_lines = _prompt_lines(item.prompt_text)
        if prompt_lines:
            lines.append(("", ""))
            lines.append((themed_style("text", bold=True), "  Prompt"))
            if self._prompt_expanded:
                for prompt_line in prompt_lines:
                    lines.append((themed_style("inactive"), f"  {_truncate(prompt_line, width=max(width - 6, 8))}"))
            else:
                collapsed_text = _truncate(item.prompt_text.strip(), width=80)
                collapsed_lines = collapsed_text.splitlines() or [collapsed_text]
                needs_expand_hint = collapsed_text != item.prompt_text.strip()
                for index, collapsed_line in enumerate(collapsed_lines):
                    suffix = " (p to expand)" if needs_expand_hint and index == len(collapsed_lines) - 1 else ""
                    lines.append((themed_style("inactive"), f"  {collapsed_line}{suffix}"))
        hint_parts = ["← back", "Esc close", "k kill", "s shutdown"]
        if _supports_hide_show((item,)):
            hint_parts.append("h hide/show")
        hint_parts.append("Shift-Tab cycle mode")
        hint = " · ".join(hint_parts)
        return PromptLocalPanelFormatter.compose(
            spec=PromptLocalPanelSpec(
                width=width,
                height=height,
                lines=lines,
                hint=hint,
                focus_line=None,
                pinned_top_line_count=pinned_top_line_count,
            ),
            input_frame=self._input_frame,
        )


def _active_team_names() -> set[str]:
    return set(teammate_manager.list_team_names())


async def _build_team_items(team_name: str) -> list[TeamsPanelItem]:
    if not team_name:
        return []
    runtime = await TeamRuntimeStore.read(team_name)
    runtime_members = {
        member.agent_name: member
        for member in (runtime.teammates if runtime is not None else [])
    }
    items: list[TeamsPanelItem] = []
    agent_manager = get_agent_manager()
    teammate_infos = list(teammate_manager.list_team(team_name))
    for teammate in teammate_infos:
        runtime_member = runtime_members.get(teammate.agent_name)
        background_agent = agent_manager.get(teammate.session_id)
        output_file = background_agent.output_file if background_agent is not None else ""
        detail = _DETAIL_READER.read_agent_detail(
            TaskItem(
                key=f"agent:{teammate.session_id}",
                kind="agent",
                id=teammate.session_id,
                title=teammate.agent_name,
                status=background_agent.status if background_agent is not None else "idle",
                duration=0,
                output_file=output_file,
                agent_type="teammate",
                team_name=team_name,
                owner_name=teammate.agent_name,
                session_id=teammate.session_id,
            )
        )
        session_row = await Session.get(teammate.session_id)
        task_lines = await _team_task_lines(team_name, teammate.agent_name)
        items.append(
            TeamsPanelItem(
                team_name=team_name,
                agent_name=teammate.agent_name,
                session_id=teammate.session_id,
                is_lead=False,
                color=(teammate.color or "").strip(),
                hidden=bool(teammate.hidden),
                status=background_agent.status if background_agent is not None else "idle",
                model_label=_model_label(runtime_member),
                working_path=(session_row.directory if session_row is not None else "") or "",
                prompt_text=(runtime_member.initial_prompt if runtime_member is not None else "") or "\n".join(detail.prompt_lines),
                recent_activity=_recent_activity_text(detail),
                output_file=output_file,
                start_time=background_agent.start_time if background_agent is not None else 0.0,
                end_time=background_agent.end_time if background_agent is not None and background_agent.end_time is not None else 0.0,
                token_count=detail.token_count,
                tool_use_count=detail.tool_use_count,
                error=(background_agent.error if background_agent is not None and background_agent.error else "") or "",
                plan_mode_required=bool(runtime_member.plan_mode_required) if runtime_member is not None else False,
                mode=await _current_team_mode(teammate.session_id),
                tasks=task_lines,
            )
        )
    return items


def _model_label(member) -> str:
    if member is None:
        return ""
    provider_id = str(member.provider_id or "").strip()
    model_id = str(member.model_id or "").strip()
    if provider_id and model_id:
        return f"{provider_id}/{model_id}"
    return model_id or provider_id


def _recent_activity_text(detail) -> str:
    if detail.recent_tools:
        return detail.recent_tools[-1].title
    if detail.preview_lines:
        return detail.preview_lines[-1]
    return ""


def _team_line_style(item: TeamsPanelItem) -> str:
    if item.is_lead:
        return themed_style("text")
    if item.status == "running":
        color = resolve_teammate_color(item.color)
        return f"fg:{color}" if color else themed_style("text")
    if item.status == "failed":
        return themed_style("error")
    if item.status == "cancelled":
        return themed_style("warning")
    return themed_style("inactive")


def _team_name_style(item: TeamsPanelItem) -> str:
    if item.is_lead:
        return themed_style("text")
    if item.status == "idle":
        return themed_style("text")
    return _team_line_style(item)


def _team_list_fragments(item: TeamsPanelItem, *, selected: bool) -> list[PromptLocalPanelFragment]:
    should_dim = item.status == "idle" and not selected
    pointer_style = themed_style("accent", bold=True) if selected else themed_style("inactive")
    fragments: list[PromptLocalPanelFragment] = [
        (pointer_style, "  › " if selected else "    "),
    ]
    for status_marker in _team_status_markers(item):
        fragments.append((themed_style("inactive"), f"{status_marker} "))
    mode_symbol = _mode_symbol(item.mode)
    if mode_symbol:
        fragments.append(((themed_style("inactive") if should_dim else _mode_style(item.mode)), f"{mode_symbol} "))
    fragments.append((
        themed_style("accent", bold=True) if selected else (themed_style("inactive") if should_dim else _team_name_style(item)),
        item.display_name,
    ))
    if item.model_label:
        fragments.append(((themed_style("inactive") if should_dim else themed_style("inactive")), f" ({item.model_label})"))
    return fragments


def _team_detail_header_fragments(item: TeamsPanelItem) -> list[PromptLocalPanelFragment]:
    color = resolve_teammate_color(item.color)
    name_style = f"fg:{color}" if color else themed_style("text", bold=True)
    fragments: list[PromptLocalPanelFragment] = [("", "  ")]
    mode_symbol = _mode_symbol(item.mode)
    if mode_symbol:
        fragments.append((_mode_style(item.mode), f"{mode_symbol} "))
    fragments.append((name_style, item.display_name))
    return fragments


def _team_status_markers(item: TeamsPanelItem) -> tuple[str, ...]:
    if item.is_lead:
        return ()
    markers: list[str] = []
    if item.hidden:
        markers.append("[hidden]")
    if item.status == "idle":
        markers.append("[idle]")
    elif item.status == "failed":
        markers.append("[failed]")
    elif item.status == "cancelled":
        markers.append("[cancelled]")
    return tuple(markers)


def _team_task_fragments(task: TeamsPanelTaskLine) -> list[PromptLocalPanelFragment]:
    presentation = TaskPreviewStatusFormatter.presentation(
        status=task.status,
        blocked_by=task.blocked_by,
    )
    subject_style = {
        "completed": themed_style("success"),
        "running": themed_style("text"),
        "blocked": themed_style("warning"),
        "pending": themed_style("text"),
    }[presentation.variant]
    detail = TaskPreviewStatusFormatter.detail_text(
        blocked_by=task.blocked_by,
        blocks=task.blocks,
    )
    detail_style = themed_style("warning") if presentation.variant == "blocked" else themed_style("inactive")
    fragments: list[PromptLocalPanelFragment] = [
        ("", "  "),
        (subject_style, f"{presentation.symbol} {task.subject.strip() or f'Task #{task.id}'}"),
    ]
    if detail:
        fragments.append((detail_style, f" › {detail}"))
    return fragments


def _team_detail_subtitle(item: TeamsPanelItem) -> str:
    if item.is_lead:
        return ""
    bits: list[str] = []
    if item.model_label:
        bits.append(item.model_label)
    if item.working_path.strip():
        bits.append(item.working_path.strip())
    return " · ".join(bit for bit in bits if bit)


def _prompt_lines(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line]


def _truncate(text: str, *, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 1:
        return "…"
    return text[: width - 1] + "…"


def _normalize_rules(rules) -> tuple[tuple[str, str, str], ...]:
    if not rules:
        return ()
    normalized: list[tuple[str, str, str]] = []
    for rule in rules:
        normalized.append((rule.permission, rule.pattern, rule.action))
    return tuple(sorted(normalized))


async def _current_team_mode(session_id: str) -> str:
    row = await Session.get(session_id)
    if row is None:
        return "default"
    rules = Session.display_permission_rules(session_id=session_id, directory=row.directory) or []
    normalized = _normalize_rules(rules)
    if normalized == _normalize_rules(TeamMailbox.build_permission_rules_for_mode("plan")):
        return "plan"
    if normalized == _normalize_rules(TeamMailbox.build_permission_rules_for_mode("bypassPermissions")):
        return "bypassPermissions"
    if normalized == _normalize_rules(TeamMailbox.build_permission_rules_for_mode("acceptEdits")):
        return "acceptEdits"
    return "default"


def _mode_label(mode: str) -> str:
    normalized = (mode or "").strip()
    return {
        "acceptEdits": "Accept edits",
        "plan": "Plan mode",
        "bypassPermissions": "Bypass permissions",
        "default": "Default",
    }.get(normalized, normalized or "Default")


def _mode_symbol(mode: str) -> str:
    normalized = (mode or "").strip()
    if normalized == "plan":
        return "⏸"
    if normalized in {"acceptEdits", "bypassPermissions"}:
        return "⏵⏵"
    return ""


def _mode_style(mode: str) -> str:
    normalized = (mode or "").strip()
    if normalized == "plan":
        return themed_style("warning")
    if normalized == "bypassPermissions":
        return themed_style("error")
    if normalized == "acceptEdits":
        return themed_style("success")
    return themed_style("inactive")


def _supports_hide_show(items: tuple[TeamsPanelItem, ...]) -> bool:
    return any(not item.is_lead for item in items)


def _apply_mode_override(item: TeamsPanelItem, mode: str) -> TeamsPanelItem:
    normalized = (mode or "").strip()
    if not normalized:
        return item
    return TeamsPanelItem(
        team_name=item.team_name,
        agent_name=item.agent_name,
        session_id=item.session_id,
        is_lead=item.is_lead,
        color=item.color,
        hidden=item.hidden,
        status=item.status,
        model_label=item.model_label,
        working_path=item.working_path,
        prompt_text=item.prompt_text,
        recent_activity=item.recent_activity,
        output_file=item.output_file,
        start_time=item.start_time,
        end_time=item.end_time,
        token_count=item.token_count,
        tool_use_count=item.tool_use_count,
        error=item.error,
        plan_mode_required=item.plan_mode_required,
        mode=normalized,
        tasks=item.tasks,
    )


def _apply_hidden_override(item: TeamsPanelItem, hidden: bool | None) -> TeamsPanelItem:
    if hidden is None:
        return item
    return TeamsPanelItem(
        team_name=item.team_name,
        agent_name=item.agent_name,
        session_id=item.session_id,
        is_lead=item.is_lead,
        color=item.color,
        hidden=hidden,
        status=item.status,
        model_label=item.model_label,
        working_path=item.working_path,
        prompt_text=item.prompt_text,
        recent_activity=item.recent_activity,
        output_file=item.output_file,
        start_time=item.start_time,
        end_time=item.end_time,
        token_count=item.token_count,
        tool_use_count=item.tool_use_count,
        error=item.error,
        plan_mode_required=item.plan_mode_required,
        mode=item.mode,
        tasks=item.tasks,
    )


async def _team_task_lines(team_name: str, agent_name: str) -> tuple[TeamsPanelTaskLine, ...]:
    tasks = await TaskSession.list_all(team_name)
    unresolved_ids = {
        task.id
        for task in tasks
        if task.status != "completed"
    }
    filtered = [
        task
        for task in tasks
        if (task.owner or "").strip() in {agent_name, f"{agent_name}@{team_name}"} and task.status != "deleted"
    ]
    filtered.sort(
        key=lambda task: TaskPreviewStatusFormatter.sort_key(
            task_id=task.id,
            status=task.status,
            blocked_by=task.blocked_by,
        )
    )
    lines: list[TeamsPanelTaskLine] = []
    for task in filtered[:6]:
        lines.append(
            TeamsPanelTaskLine(
                id=task.id,
                subject=task.subject,
                status=task.status,
                blocked_by=tuple(
                    sorted(
                        (
                            blocker_id
                            for blocker_id in task.blocked_by
                            if blocker_id in unresolved_ids
                        ),
                        key=TaskPreviewStatusFormatter.task_id_key,
                    )
                ),
                blocks=tuple(
                    sorted(
                        (
                            blocked_id
                            for blocked_id in task.blocks
                            if blocked_id in unresolved_ids
                        ),
                        key=TaskPreviewStatusFormatter.task_id_key,
                    )
                ),
            )
        )
    return tuple(lines)
