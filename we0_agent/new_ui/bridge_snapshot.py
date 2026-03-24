from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from we0_agent.new_ui.interaction_stack import PanelSurfaceKind
from we0_agent.new_ui.legacy_surface_common import LegacySurfaceCommon
from we0_agent.new_ui.overlay import OverlayLane, OverlayLaneState, OverlayTicket
from we0_agent.new_ui.runtime_state import (
    BackgroundJobKind,
    BackgroundJobState,
    QueuedEvent,
    QueuedEventKind,
    SessionMode,
    SourceKind,
)
from we0_agent.new_ui.spec import LiveOverlayKind
from we0_agent.new_ui.widget import ChoiceItem, CommandItem, StreamLine, Widget, WidgetFactory
from we0_agent.ui.mcp_panel import McpPanel
from we0_agent.ui.prompt import (
    format_prompt_badge,
    format_thinking_token_status,
    get_current_prompt_badge,
    get_current_prompt_hint,
)
from we0_agent.ui.question_ui import QuestionSelectionUI, ReviewOption, TextOption, TypeSomethingOption
from we0_agent.ui.tasks.models import TaskItem
from we0_agent.ui.tasks_panel import TaskPanel
from we0_agent.ui.team_panel import TeamPanel
from we0_agent.ui.visualize import _PermissionPanel

if TYPE_CHECKING:
    from we0_agent.new_ui.legacy_bridge import LegacyLiveBridge, LegacyPromptBridge


@dataclass(frozen=True, slots=True)
class BridgeStreamSnapshot:
    widget_id: str
    title: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BridgeChoiceOption:
    option_id: str
    label: str
    description: str = ""
    selected: bool = False


@dataclass(frozen=True, slots=True)
class BridgeChoiceSnapshot:
    widget_id: str
    title: str
    question: str
    items: tuple[BridgeChoiceOption, ...]
    focused_index: int = 0
    allow_freeform: bool = False
    freeform_text: str = ""
    footer_hint: str = ""


@dataclass(frozen=True, slots=True)
class BridgeCommandEntry:
    command_id: str
    label: str
    status: str = ""
    description: str = ""
    active: bool = False
    section_title: str = ""
    line_style: str = ""


@dataclass(frozen=True, slots=True)
class BridgeCommandSnapshot:
    widget_id: str
    title: str
    scope_id: str
    items: tuple[BridgeCommandEntry, ...]
    focused_index: int = 0
    detail_text: str = ""
    header_lines: tuple[str, ...] = ()
    footer_hint: str = ""
    view_kind: str = "list"


BridgeWidgetSnapshot = BridgeStreamSnapshot | BridgeChoiceSnapshot | BridgeCommandSnapshot


class BridgeWidgetMapper:
    @staticmethod
    def to_widget(snapshot: BridgeWidgetSnapshot | None) -> Widget | None:
        if snapshot is None:
            return None
        if isinstance(snapshot, BridgeStreamSnapshot):
            return WidgetFactory.stream(
                widget_id=snapshot.widget_id,
                title=snapshot.title,
                lines=tuple(
                    StreamLine(
                        line_id=f"{snapshot.widget_id}:{index}",
                        source=snapshot.widget_id,
                        text=line,
                    )
                    for index, line in enumerate(snapshot.lines)
                ),
            )
        if isinstance(snapshot, BridgeChoiceSnapshot):
            return WidgetFactory.choice(
                widget_id=snapshot.widget_id,
                title=snapshot.title,
                question=snapshot.question,
                items=tuple(
                    ChoiceItem(
                        option_id=item.option_id,
                        label=item.label,
                        description=item.description,
                        selected=item.selected,
                    )
                    for item in snapshot.items
                ),
                focused_index=snapshot.focused_index,
                allow_freeform=snapshot.allow_freeform,
                freeform_text=snapshot.freeform_text,
                footer_hint=snapshot.footer_hint,
            )
        return WidgetFactory.command_browser(
            widget_id=snapshot.widget_id,
            title=snapshot.title,
            scope_id=snapshot.scope_id,
            items=tuple(
                CommandItem(
                    command_id=item.command_id,
                    label=item.label,
                    status=item.status,
                    description=item.description,
                    active=item.active,
                    section_title=item.section_title,
                    line_style=item.line_style,
                )
                for item in snapshot.items
            ),
            focused_index=snapshot.focused_index,
            detail_text=snapshot.detail_text,
            header_lines=snapshot.header_lines,
            footer_hint=snapshot.footer_hint,
            view_kind=snapshot.view_kind,
        )


@dataclass(frozen=True, slots=True)
class PromptBridgeSnapshot:
    session_id: str
    session_mode: SessionMode
    input_text: str
    panel_kind: PanelSurfaceKind | None
    external_input_message: str = ""
    background_jobs: tuple[BackgroundJobState, ...] = ()
    body: BridgeStreamSnapshot | None = None
    panel: BridgeWidgetSnapshot | None = None
    footer: BridgeStreamSnapshot | None = None


@dataclass(frozen=True, slots=True)
class LiveBridgeSnapshot:
    session_id: str
    session_mode: SessionMode
    interactive_keyboard: bool
    input_text: str
    overlay_lane: OverlayLaneState
    team_panel_open: bool
    completer_open: bool
    busy: bool
    background_jobs: tuple[BackgroundJobState, ...] = ()
    queued_events: tuple[QueuedEvent, ...] = ()
    body: BridgeStreamSnapshot | None = None
    panel: BridgeCommandSnapshot | None = None
    overlay: BridgeWidgetSnapshot | None = None
    footer: BridgeStreamSnapshot | None = None


class PromptBridgeSnapshotFactory:
    @staticmethod
    def build(bridge: LegacyPromptBridge) -> PromptBridgeSnapshot:
        panel_kind = PromptBridgeSnapshotFactory._panel_kind(bridge)
        blocked = bridge.external_input_block_message()
        return PromptBridgeSnapshot(
            session_id=bridge.session_id(),
            session_mode=PromptBridgeSnapshotFactory._session_mode(bridge),
            input_text=bridge.input_text(),
            panel_kind=panel_kind,
            external_input_message=str(blocked[1] or "").strip() if blocked is not None else "",
            background_jobs=LegacySurfaceCommon.background_jobs_from_task_summary(bridge.task_summary_snapshot()),
            body=PromptBridgeSnapshotFactory._body(bridge),
            panel=PromptBridgeSnapshotFactory._panel(bridge),
            footer=PromptBridgeSnapshotFactory._footer(bridge),
        )

    @staticmethod
    def _session_mode(bridge: LegacyPromptBridge) -> SessionMode:
        session_id = bridge.session_id()
        mode = bridge.mode().value
        status = bridge.status().value
        if mode == "shell":
            return SessionMode.SHELL
        if status == "plan":
            return SessionMode.PLAN
        if status == "accept_edits":
            return SessionMode.ACCEPT_EDITS
        if session_id and LegacySurfaceCommon.window_role(session_id).value in {"lead", "teammate"}:
            return SessionMode.TEAM
        return SessionMode.DEFAULT

    @staticmethod
    def _panel_kind(bridge: LegacyPromptBridge) -> PanelSurfaceKind | None:
        if bridge.prompt_permission_panel() is not None:
            return PanelSurfaceKind.PROMPT_PERMISSION
        if bridge.task_panel().is_open:
            return PanelSurfaceKind.TASKS
        if bridge.mcp_panel().is_open:
            return PanelSurfaceKind.MCP
        if bridge.team_panel_selection_active():
            return PanelSurfaceKind.TEAM
        return None

    @staticmethod
    def _body(bridge: LegacyPromptBridge) -> BridgeStreamSnapshot | None:
        lines = tuple(line.rstrip() for line in bridge.live_overlay_lines() if line.rstrip())
        if not lines:
            return None
        return BridgeStreamSnapshot(
            widget_id="prompt-body",
            title="prompt",
            lines=lines,
        )

    @staticmethod
    def _panel(bridge: LegacyPromptBridge) -> BridgeWidgetSnapshot | None:
        permission_panel = bridge.prompt_permission_panel()
        if permission_panel is not None:
            requester = permission_panel._requester_line()
            message = str(permission_panel.request.message or "").strip()
            question = str(permission_panel._question_line() or "").strip()
            lines = [value for value in (requester, message, question) if value]
            return BridgeChoiceSnapshot(
                widget_id="prompt-panel-permission",
                title="permission",
                question="\n".join(lines) if lines else "permission",
                items=tuple(
                    BridgeChoiceOption(
                        option_id=str(reply),
                        label=label,
                    )
                    for label, reply in permission_panel.OPTIONS
                ),
                focused_index=permission_panel.selected,
                footer_hint="  ↑/↓ navigate · Enter confirm · Esc reject",
            )

        task_panel = bridge.task_panel()
        if task_panel.is_open:
            detail_snapshot = PromptBridgeSnapshotFactory._task_detail_snapshot(task_panel)
            if detail_snapshot is not None:
                return detail_snapshot
            task_snapshot = task_panel._refresh_selection()
            counts = PromptBridgeSnapshotFactory._task_counts(task_snapshot)
            task_hint = "  ↑/↓ to select · Enter to view · x to stop · Esc to close"
            if getattr(task_snapshot, "agents", ()):
                task_hint = "  ↑/↓ to select · Enter to view · x to stop · ctrl+f to stop all agents · Esc to close"
            return BridgeCommandSnapshot(
                widget_id="prompt-panel-tasks",
                title="tasks",
                scope_id="tasks",
                items=PromptBridgeSnapshotFactory._task_entries(task_snapshot),
                focused_index=PromptBridgeSnapshotFactory._focused_index(
                    selected_key=str(task_panel._selected_key or ""),
                    keys=tuple(item.key for item in task_snapshot.items),
                ),
                header_lines=("  Background tasks", f"  {counts}"),
                footer_hint=task_hint,
                view_kind="tasks_list",
            )

        mcp_panel = bridge.mcp_panel()
        if mcp_panel.is_open:
            if mcp_panel.view == "detail":
                item = mcp_panel.current_item()
                actions = mcp_panel._detail_actions()
                tool_count = (
                    item.active_tool_count if item is not None and item.active_tool_count else len(item.tools)
                ) if item is not None else 0
                header_lines = ("  No MCP server selected",) if item is None else tuple(
                    line
                    for line in (
                        f"  {item.name} MCP Server" if not item.is_builtin else f"  {item.name}",
                        "",
                        f"  Status: {item.status_text}",
                        f"  Type: {item.transport_kind}",
                        f"  Command: {item.command}" if item.command else None,
                        f"  Args: {' '.join(item.args)}" if item.args else None,
                        f"  URL: {item.url}" if item.url else None,
                        f"  Tools: {tool_count} tool" + ("s" if tool_count != 1 else ""),
                        f"  Error: {item.error}" if item.error else None,
                        "",
                    )
                    if line is not None
                )
                return BridgeCommandSnapshot(
                    widget_id="prompt-panel-mcp",
                    title="mcp",
                    scope_id="mcp",
                    items=tuple(
                        BridgeCommandEntry(
                            command_id=action,
                            label=f"{index}. {label}",
                            active=mcp_panel._selected_action_index == index - 1,
                        )
                        for index, (action, label) in enumerate(actions, start=1)
                    ),
                    focused_index=mcp_panel._selected_action_index,
                    header_lines=header_lines,
                    footer_hint="  ↑↓ to navigate · Enter to select · Esc to back",
                    view_kind="mcp_detail",
                )
            if mcp_panel.view == "tools":
                item = mcp_panel.current_item()
                tools = item.tools if item is not None else ()
                return BridgeCommandSnapshot(
                    widget_id="prompt-panel-mcp",
                    title="mcp",
                    scope_id="mcp",
                    items=tuple(
                        BridgeCommandEntry(
                            command_id=f"tool:{index}",
                            label=f"{index + 1}. {tool_name}",
                            active=mcp_panel._selected_tool_index == index,
                        )
                        for index, tool_name in enumerate(tools)
                    ),
                    focused_index=mcp_panel._selected_tool_index,
                    header_lines=(
                        (f"  Tools for {item.name}", f"  {len(tools)} tool" + ("s" if len(tools) != 1 else ""))
                        if item is not None
                        else ("  No MCP server selected",)
                    ),
                    footer_hint="  ↑↓ to navigate · Esc to back",
                    view_kind="mcp_tools",
                )
            return BridgeCommandSnapshot(
                widget_id="prompt-panel-mcp",
                title="mcp",
                scope_id="mcp",
                items=PromptBridgeSnapshotFactory._mcp_entries(mcp_panel),
                focused_index=PromptBridgeSnapshotFactory._focused_index(
                    selected_key=str(mcp_panel._selected_key or ""),
                    keys=tuple(item.key for item in mcp_panel._snapshot.items),
                ),
                header_lines=(
                    "  Manage MCP servers",
                    f"  {mcp_panel._snapshot.total_count} server" + (
                        "s" if mcp_panel._snapshot.total_count != 1 else ""),
                    "",
                    "  mcp",
                ) if any(section.title in {"stdio", "sse", "http"} for section in mcp_panel._snapshot.sections) else (
                    "  Manage MCP servers",
                    f"  {mcp_panel._snapshot.total_count} server" + (
                        "s" if mcp_panel._snapshot.total_count != 1 else ""),
                ),
                footer_hint="  ↑↓ to navigate · Enter to confirm · Esc to cancel",
                view_kind="mcp_list",
            )

        if bridge.team_panel_selection_active():
            snapshot = bridge.team_panel_snapshot()
            selected_name = str(bridge.team_panel_selected_name() or "")
            keys = tuple(member.agent_name for member in snapshot.members) + (TeamPanel.HIDE_SELECTION,)
            return BridgeCommandSnapshot(
                widget_id="prompt-panel-team",
                title="team",
                scope_id="team",
                items=tuple(
                    BridgeCommandEntry(
                        command_id=member.agent_name,
                        label=member.agent_name,
                        status=member.status_text,
                        active=member.agent_name == selected_name,
                    )
                    for member in snapshot.members
                ) + (
                          BridgeCommandEntry(
                              command_id=TeamPanel.HIDE_SELECTION,
                              label="hide",
                              active=selected_name == TeamPanel.HIDE_SELECTION,
                          ),
                      ),
                focused_index=PromptBridgeSnapshotFactory._focused_index(
                    selected_key=selected_name,
                    keys=keys,
                ),
            )
        return None

    @staticmethod
    def _footer(bridge: LegacyPromptBridge) -> BridgeStreamSnapshot | None:
        badge = format_prompt_badge(
            bridge.mode(),
            bridge.status(),
        )[1]
        hint = get_current_prompt_hint()[1]
        lines = tuple(value for value in (badge, hint) if value)
        if not lines:
            return None
        return BridgeStreamSnapshot(
            widget_id="prompt-footer",
            title="footer",
            lines=lines,
        )

    @staticmethod
    def _task_entry(item: TaskItem, *, selected_key: str) -> BridgeCommandEntry:
        return BridgeCommandEntry(
            command_id=item.key,
            label=item.title,
            status=item.status,
            active=item.key == selected_key,
            line_style=PromptBridgeSnapshotFactory._task_status_style(item.status),
        )

    @staticmethod
    def _task_entries(task_snapshot: object) -> tuple[BridgeCommandEntry, ...]:
        shells = tuple(getattr(task_snapshot, "shells", ()))
        agents = tuple(getattr(task_snapshot, "agents", ()))
        entries: list[BridgeCommandEntry] = []
        has_agents = bool(agents)
        if shells:
            shell_section = f"    Bashes ({len(shells)})" if has_agents else ""
            for index, item in enumerate(shells):
                entry = PromptBridgeSnapshotFactory._task_entry(item, selected_key="")
                entries.append(
                    BridgeCommandEntry(
                        command_id=entry.command_id,
                        label=entry.label,
                        status=entry.status,
                        description=entry.description,
                        active=entry.active,
                        section_title=shell_section if index == 0 else "",
                        line_style=entry.line_style,
                    )
                )
        if agents:
            agent_section = f"    Local agents ({len(agents)})"
            for index, item in enumerate(agents):
                entry = PromptBridgeSnapshotFactory._task_entry(item, selected_key="")
                entries.append(
                    BridgeCommandEntry(
                        command_id=entry.command_id,
                        label=entry.label,
                        status=entry.status,
                        description=entry.description,
                        active=entry.active,
                        section_title=agent_section if index == 0 else "",
                        line_style=entry.line_style,
                    )
                )
        return tuple(entries)

    @staticmethod
    def _mcp_entries(mcp_panel: McpPanel) -> tuple[BridgeCommandEntry, ...]:
        sections = tuple(mcp_panel._snapshot.sections)
        entries: list[BridgeCommandEntry] = []
        for section in sections:
            section_title = f"    {section.title}" if section.title != "builtin" else "  builtin"
            for index, item in enumerate(section.items):
                entries.append(
                    BridgeCommandEntry(
                        command_id=item.key,
                        label=item.name,
                        status=item.status_text,
                        active=item.key == mcp_panel._selected_key,
                        section_title=section_title if index == 0 else "",
                        line_style=item.status_style,
                    )
                )
        return tuple(entries)

    @staticmethod
    def _task_counts(task_snapshot: object) -> str:
        active_shells = int(getattr(task_snapshot, "active_shells", 0) or 0)
        active_agents = int(getattr(task_snapshot, "active_agents", 0) or 0)
        parts: list[str] = []
        if active_shells:
            parts.append(f"{active_shells} active shell" + ("s" if active_shells != 1 else ""))
        if active_agents:
            parts.append(f"{active_agents} active agent" + ("s" if active_agents != 1 else ""))
        if not parts:
            return "0 active tasks"
        return " · ".join(parts)

    @staticmethod
    def _task_detail_snapshot(task_panel: TaskPanel) -> BridgeCommandSnapshot | None:
        detail_key = str(getattr(task_panel, "_detail_key", "") or "").strip()
        if not detail_key:
            return None
        item = task_panel.current_item()
        if item is None:
            return None
        store = getattr(task_panel, "_store", None)
        if item.kind == "shell":
            output_lines, total_lines = store.read_shell_output(item.output_file) if store is not None else ((), 0)
            detail_lines = tuple(PromptBridgeSnapshotFactory._render_shell_output_box(output_lines))
            if total_lines > 0:
                detail_lines = (*detail_lines, f"  Showing {min(total_lines, len(output_lines))} lines")
            return BridgeCommandSnapshot(
                widget_id="prompt-panel-tasks",
                title="tasks",
                scope_id="tasks",
                items=(),
                header_lines=(
                    "  Shell details",
                    "",
                    f"  Status: {item.status}",
                    f"  Runtime: {PromptBridgeSnapshotFactory._format_duration(item.duration)}",
                    f"  Command: {item.command}",
                    "",
                    "  Output:",
                ),
                detail_text="\n".join(detail_lines),
                footer_hint="  ← to go back · x to stop",
                view_kind="tasks_shell_detail",
            )
        detail = store.read_agent_detail(item) if store is not None else None
        prompt_lines = getattr(detail, "prompt_lines", ()) if detail is not None else ()
        recent_tools = getattr(detail, "recent_tools", ()) if detail is not None else ()
        detail_lines: list[str] = []
        if recent_tools:
            detail_lines.append("  Progress")
            for tool in recent_tools:
                detail_lines.append(f"  │ {tool.title}")
        if prompt_lines:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Prompt")
            for line in prompt_lines[:6]:
                detail_lines.append(f"  │ {line}")
        if item.error:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Error")
            detail_lines.append(f"  │ {item.error}")
        elif item.result:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Result")
            for line in str(item.result).splitlines()[:4]:
                detail_lines.append(f"  │ {line}")
        title = f"{item.agent_type} › {item.title}" if item.agent_type else item.title
        token_count = max(int(item.token_count), int(getattr(detail, "token_count", 0) or 0))
        tool_count = max(int(item.tool_use_count), int(getattr(detail, "tool_use_count", 0) or 0))
        header_lines = [
            f"  {title}",
            f"  {PromptBridgeSnapshotFactory._format_duration(item.duration)} · {PromptBridgeSnapshotFactory._format_tokens(token_count)} · {tool_count} tools",
        ]
        if item.status != "running":
            header_lines.append(f"  Status: {item.status}")
        return BridgeCommandSnapshot(
            widget_id="prompt-panel-tasks",
            title="tasks",
            scope_id="tasks",
            items=(),
            header_lines=tuple(header_lines),
            detail_text="\n".join(detail_lines),
            footer_hint="  ← to go back · x to stop",
            view_kind="tasks_agent_detail",
        )

    @staticmethod
    def _render_shell_output_box(output_lines: tuple[str, ...]) -> tuple[str, ...]:
        visible = list(output_lines[-9:])
        while len(visible) < 9:
            visible.append("")
        content_width = 62
        top = f"  ╭{'─' * (content_width + 2)}╮"
        bottom = f"  ╰{'─' * (content_width + 2)}╯"
        body = [f"  │ {PromptBridgeSnapshotFactory._truncate(line, content_width + 1).ljust(content_width)} │" for line
                in visible]
        return tuple([top, *body, bottom])

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(int(seconds), 0)
        if total < 60:
            return f"{total}s"
        minutes, remainder = divmod(total, 60)
        if minutes < 60:
            return f"{minutes}m {remainder}s"
        hours, minutes = divmod(minutes, 60)
        return f"{hours}h {minutes}m"

    @staticmethod
    def _format_tokens(tokens: int) -> str:
        if tokens <= 0:
            return "0 tokens"
        if tokens < 1_000:
            return f"{tokens} tokens"
        if tokens < 1_000_000:
            return f"{tokens / 1_000:.1f}k tokens"
        return f"{tokens / 1_000_000:.1f}M tokens"

    @staticmethod
    def _task_status_style(status: str) -> str:
        if status == "running":
            return "fg:#ffffff"
        if status == "completed":
            return "fg:#9ca3af"
        if status in {"failed", "error"}:
            return "fg:#fca5a5"
        return "fg:#d1d5db"

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return text[:1]
        return text[: width - 1] + "…"

    @staticmethod
    def _focused_index(*, selected_key: str, keys: tuple[str, ...]) -> int:
        for index, key in enumerate(keys):
            if key == selected_key:
                return index
        return 0


class LiveBridgeSnapshotFactory:
    @staticmethod
    def build(bridge: LegacyLiveBridge) -> LiveBridgeSnapshot:
        session_id = bridge.session_id()
        overlay_lane = LiveBridgeSnapshotFactory._overlay_lane(bridge, session_id=session_id)
        team_panel_open = bridge.team_panel_selection_active() and overlay_lane.active is None
        return LiveBridgeSnapshot(
            session_id=session_id,
            session_mode=LiveBridgeSnapshotFactory._session_mode(session_id),
            interactive_keyboard=bridge.interactive_keyboard(),
            input_text=bridge.input_text(),
            overlay_lane=overlay_lane.snapshot(),
            team_panel_open=team_panel_open,
            completer_open=bridge.completer_is_active(),
            busy=bridge.has_active_content_animation() or bridge.has_live_tool_preview(),
            background_jobs=LiveBridgeSnapshotFactory._tool_jobs(bridge, session_id=session_id),
            queued_events=LiveBridgeSnapshotFactory._queued_events(bridge, session_id=session_id),
            body=LiveBridgeSnapshotFactory._body(bridge),
            panel=LiveBridgeSnapshotFactory._panel(bridge),
            overlay=LiveBridgeSnapshotFactory._overlay(bridge),
            footer=LiveBridgeSnapshotFactory._footer(),
        )

    @staticmethod
    def _session_mode(session_id: str) -> SessionMode:
        if session_id and LegacySurfaceCommon.window_role(session_id).value in {"lead", "teammate"}:
            return SessionMode.TEAM
        return SessionMode.DEFAULT

    @staticmethod
    def _overlay_lane(bridge: LegacyLiveBridge, *, session_id: str) -> OverlayLane:
        lane = OverlayLane()
        created_at_ms = int(time.time() * 1000)
        active_kind = LiveBridgeSnapshotFactory._overlay_kind(bridge.active_overlay_kind())
        if active_kind is not None:
            lane.enqueue(
                OverlayTicket(
                    overlay_id=f"{active_kind.value}:active",
                    kind=active_kind,
                    owner_session_id=session_id,
                    scope_session_id=bridge.permission_scope_session_id() or session_id,
                    created_at_ms=created_at_ms,
                )
            )
        for index, queued in enumerate(bridge.queued_overlays()):
            kind = LiveBridgeSnapshotFactory._overlay_kind(queued.kind)
            if kind is None:
                continue
            lane.enqueue(
                OverlayTicket(
                    overlay_id=f"{kind.value}:queued:{index}",
                    kind=kind,
                    owner_session_id=session_id,
                    scope_session_id=bridge.permission_scope_session_id() or session_id,
                    created_at_ms=created_at_ms + index + 1,
                )
            )
        return lane

    @staticmethod
    def _overlay_kind(value: object) -> LiveOverlayKind | None:
        if value is None:
            return None
        normalized = str(value).strip()
        if normalized == "permission":
            return LiveOverlayKind.PERMISSION
        if normalized == "question":
            return LiveOverlayKind.QUESTION
        if normalized == "btw":
            return LiveOverlayKind.BTW
        return None

    @staticmethod
    def _tool_jobs(bridge: LegacyLiveBridge, *, session_id: str) -> tuple[BackgroundJobState, ...]:
        jobs: list[BackgroundJobState] = []
        now_ms = int(time.time() * 1000)
        for call_id, block in bridge.tool_blocks().items():
            label = block._get_label()
            jobs.append(
                BackgroundJobState(
                    job_id=f"tool:{call_id}",
                    kind=BackgroundJobKind.TOOL,
                    owner_session_id=session_id,
                    title=label or str(block.tool_name or "tool"),
                    preview="running" if not block.finished else "done",
                    running=not block.finished,
                    created_at_ms=now_ms,
                    source=SourceKind.TOOL,
                )
            )
        return tuple(jobs)

    @staticmethod
    def _queued_events(bridge: LegacyLiveBridge, *, session_id: str) -> tuple[QueuedEvent, ...]:
        events: list[QueuedEvent] = []
        now_ms = int(time.time() * 1000)
        for index, (queue_id, text) in enumerate(bridge.queued_blocks().items()):
            events.append(
                QueuedEvent(
                    event_id=f"queued:{queue_id}",
                    kind=QueuedEventKind.FOLLOW_UP,
                    source_session_id=session_id,
                    text=str(text or "").strip(),
                    created_at_ms=now_ms + index,
                    source=SourceKind.USER,
                )
            )
        return tuple(events)

    @staticmethod
    def _body(bridge: LegacyLiveBridge) -> BridgeStreamSnapshot | None:
        lines: list[str] = []
        content_blocks = bridge.content_blocks()
        tool_blocks = bridge.tool_blocks()
        queued_blocks = bridge.queued_blocks()
        system_blocks = bridge.system_blocks()
        team_notice_blocks = bridge.team_notice_blocks()
        for block_kind, block_id in bridge.render_order():
            if block_kind == "content":
                block = content_blocks.get(block_id)
                if block is None:
                    continue
                text = str(block.raw_text or "").strip()
                if text:
                    lines.extend(text.splitlines())
                continue
            if block_kind == "tool":
                block = tool_blocks.get(block_id)
                if block is None:
                    continue
                label = block._get_label() or str(block.tool_name or "tool")
                status = "done" if block.finished else "running"
                lines.append(f"{label} [{status}]")
                continue
            if block_kind == "queued":
                text = str(queued_blocks.get(block_id, "") or "").strip()
                if text:
                    lines.append(text)
                continue
            if block_kind == "system":
                text = str(system_blocks.get(block_id, "") or "").strip()
                if text:
                    lines.append(text)
                continue
            if block_kind == "team_notice":
                text = str(team_notice_blocks.get(block_id, "") or "").strip()
                if text:
                    lines.append(text)
        cleaned = tuple(line.rstrip() for line in lines if line.rstrip())
        if not cleaned:
            return None
        return BridgeStreamSnapshot(
            widget_id="live-body",
            title="live",
            lines=cleaned,
        )

    @staticmethod
    def _panel(bridge: LegacyLiveBridge) -> BridgeCommandSnapshot | None:
        if not bridge.team_panel_selection_active():
            return None
        snapshot = bridge.team_panel_snapshot()
        selected_name = str(bridge.team_panel_selected_name() or "")
        members = snapshot.members
        keys = tuple(member.agent_name for member in members) + (TeamPanel.HIDE_SELECTION,)
        return BridgeCommandSnapshot(
            widget_id="live-panel-team",
            title="team",
            scope_id="team",
            items=tuple(
                BridgeCommandEntry(
                    command_id=member.agent_name,
                    label=member.agent_name,
                    status=member.status_text,
                    active=member.agent_name == selected_name,
                )
                for member in members
            ) + (
                      BridgeCommandEntry(
                          command_id=TeamPanel.HIDE_SELECTION,
                          label="hide",
                          active=selected_name == TeamPanel.HIDE_SELECTION,
                      ),
                  ),
            focused_index=PromptBridgeSnapshotFactory._focused_index(
                selected_key=selected_name,
                keys=keys,
            ),
        )

    @staticmethod
    def _overlay(bridge: LegacyLiveBridge) -> BridgeWidgetSnapshot | None:
        permission_panel = bridge.permission_panel()
        if permission_panel is not None:
            return LiveBridgeSnapshotFactory._permission_overlay(permission_panel)

        question_panel = bridge.question_panel()
        if question_panel is not None:
            state = LiveBridgeSnapshotFactory._question_state(question_panel)
            if state is not None:
                return state

        btw_panel = bridge.btw_panel()
        if btw_panel is not None and btw_panel.is_visible:
            answer = str(btw_panel._answer or "").strip()
            question = str(btw_panel._question or "").strip()
            lines = [f"/btw {question}".rstrip()]
            if answer:
                lines.extend(answer.splitlines())
            else:
                lines.append("Answering...")
            return BridgeStreamSnapshot(
                widget_id="live-overlay-btw",
                title="btw",
                lines=tuple(line.rstrip() for line in lines if line.rstrip()),
            )
        return None

    @staticmethod
    def _permission_overlay(permission_panel: _PermissionPanel) -> BridgeChoiceSnapshot:
        requester = permission_panel._requester_line()
        message = str(permission_panel.message or "").strip()
        question = str(permission_panel._question_line() or "").strip()
        lines = [value for value in (requester, message, question) if value]
        return BridgeChoiceSnapshot(
            widget_id="live-overlay-permission",
            title="permission",
            question="\n".join(lines) if lines else "permission",
            items=tuple(
                BridgeChoiceOption(option_id=reply, label=label)
                for label, reply in permission_panel.OPTIONS
            ),
            focused_index=permission_panel.selected,
            footer_hint="↑/↓ navigate · Enter confirm · Esc reject",
        )

    @staticmethod
    def _question_state(question_panel: QuestionSelectionUI) -> BridgeChoiceSnapshot | None:
        page = question_panel._page
        states = question_panel._states
        if page >= len(states):
            return None
        state = states[page]
        return BridgeChoiceSnapshot(
            widget_id="live-overlay-question",
            title="question",
            question=state.question or "question",
            items=tuple(
                LiveBridgeSnapshotFactory._question_option(index=index, option=option, selected=index in state.selected)
                for index, option in enumerate(state.options)
            ),
            focused_index=state.focused,
            allow_freeform=bool(state.custom_answer),
            freeform_text=str(state.custom_answer or ""),
            footer_hint="↑/↓ navigate · Enter confirm · Esc reject",
        )

    @staticmethod
    def _question_option(*, index: int, option: object, selected: bool) -> BridgeChoiceOption:
        label = getattr(option, "label", "")
        if isinstance(option, TextOption):
            description = option.description
        elif isinstance(option, ReviewOption):
            description = "Submit" if option.is_submit else "Cancel"
        elif isinstance(option, TypeSomethingOption):
            description = ""
        else:
            description = ""
        return BridgeChoiceOption(
            option_id=str(index),
            label=str(label or ""),
            description=str(description or ""),
            selected=selected,
        )

    @staticmethod
    def _footer() -> BridgeStreamSnapshot | None:
        hint = get_current_prompt_hint()[1]
        badge_text = get_current_prompt_badge()[1]
        thinking = format_thinking_token_status()
        lines = tuple(value for value in (badge_text, hint, thinking) if value)
        if not lines:
            return None
        return BridgeStreamSnapshot(
            widget_id="live-footer",
            title="footer",
            lines=lines,
        )
