from __future__ import annotations

import time
from dataclasses import dataclass
from hashlib import md5
from typing import Callable

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.core.background.agent_manager import BackgroundAgent, get_agent_manager
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.session.status import SessionStatus, StatusRetry
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.layout import InputFrameRenderer

_TEAM_LEAD_COLOR = "#22d3ee"
_TEAMMATE_COLOR_PALETTE = (
    "#60a5fa",
    "#34d399",
    "#f59e0b",
    "#f472b6",
    "#a78bfa",
    "#facc15",
    "#38bdf8",
)


@dataclass(frozen=True, slots=True)
class TeamPanelMember:
    agent_name: str
    session_id: str | None = None
    color: str | None = None
    is_lead: bool = False
    status_kind: str = "offline"
    status_text: str = "Offline"
    token_count: int = 0
    tool_use_count: int = 0
    latest_tool: str = ""
    pending_permission_count: int = 0
    pending_permission_preview: str = ""
    permission_mode: str = ""


@dataclass(frozen=True, slots=True)
class TeamPanelSnapshot:
    team_name: str = ""
    members: tuple[TeamPanelMember, ...] = ()

    @property
    def available(self) -> bool:
        return bool(self.team_name and self.members)

    @property
    def member_names(self) -> tuple[str, ...]:
        return tuple(member.agent_name for member in self.members)


@dataclass(frozen=True, slots=True)
class TeamPanelTaskMetrics:
    token_count: int = 0
    tool_use_count: int = 0
    latest_tool: str = ""


class TeamPanelStore:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._status_since: dict[str, tuple[str, float]] = {}

    async def refresh(self, session_id: str | None) -> TeamPanelSnapshot:
        if not session_id:
            return TeamPanelSnapshot()

        current = teammate_manager.get_by_session(session_id)
        if current is None:
            return TeamPanelSnapshot()

        lead = teammate_manager.get_lead(current.team_name)
        if lead is None:
            return TeamPanelSnapshot()

        pending_permissions = self._pending_permissions_by_agent(
            current_session_id=session_id,
            team_name=current.team_name,
            current_agent_name=current.agent_name,
        )

        members: list[TeamPanelMember] = []

        # Lead
        lead_status_kind, lead_status_text = self._status_text(lead.session_id)
        lead_perm_count, lead_perm_preview = pending_permissions.get(lead.agent_name, (0, ""))
        lead_metrics = self._task_metrics(
            session_id=lead.session_id,
            team_name=current.team_name,
            agent_name=lead.agent_name,
        )
        members.append(TeamPanelMember(
            agent_name=lead.agent_name,
            session_id=lead.session_id,
            color=lead.color,
            is_lead=True,
            status_kind=lead_status_kind,
            status_text=lead_status_text,
            token_count=lead_metrics.token_count,
            tool_use_count=lead_metrics.tool_use_count,
            latest_tool=lead_metrics.latest_tool,
            pending_permission_count=lead_perm_count,
            pending_permission_preview=lead_perm_preview,
        ))

        # Teammates
        for info in teammate_manager.list_team(current.team_name):
            status_kind, status_text = self._status_text(info.session_id)
            perm_count, perm_preview = pending_permissions.get(info.agent_name, (0, ""))
            metrics = self._task_metrics(
                session_id=info.session_id,
                team_name=current.team_name,
                agent_name=info.agent_name,
            )
            members.append(TeamPanelMember(
                agent_name=info.agent_name,
                session_id=info.session_id,
                color=info.color,
                is_lead=False,
                status_kind=status_kind,
                status_text=status_text,
                token_count=metrics.token_count,
                tool_use_count=metrics.tool_use_count,
                latest_tool=metrics.latest_tool,
                pending_permission_count=perm_count,
                pending_permission_preview=perm_preview,
            ))

        return TeamPanelSnapshot(team_name=current.team_name, members=tuple(members))

    def _status_text(self, session_id: str | None) -> tuple[str, str]:
        if not session_id:
            return "offline", "Offline"

        status = SessionStatus.get(session_id)
        kind = status.type
        since = self._remember_status(session_id, kind)

        if kind == "busy":
            return kind, f"Gesticulating for {self._format_elapsed(self._clock() - since)}"
        if kind == "retry" and isinstance(status, StatusRetry):
            now_ms = int(time.time() * 1000)
            remaining = max(int((status.next - now_ms) / 1000), 0)
            return kind, f"Retrying in {remaining}s"
        return kind, f"Idle for {self._format_elapsed(self._clock() - since)}"

    def _remember_status(self, session_id: str, kind: str) -> float:
        now = self._clock()
        current = self._status_since.get(session_id)
        if current is None or current[0] != kind:
            self._status_since[session_id] = (kind, now)
            return now
        return current[1]

    @staticmethod
    def _task_metrics(
            *,
            session_id: str | None,
            team_name: str,
            agent_name: str,
    ) -> TeamPanelTaskMetrics:
        if not session_id:
            return TeamPanelTaskMetrics()

        background_agent = get_agent_manager().get_by_session(session_id)
        if background_agent is None:
            return TeamPanelTaskMetrics()
        if not TeamPanelStore._is_matching_teammate_task(
                background_agent,
                team_name=team_name,
                agent_name=agent_name,
        ):
            return TeamPanelTaskMetrics()

        return TeamPanelTaskMetrics(
            token_count=background_agent.progress.token_count,
            tool_use_count=background_agent.progress.tool_use_count,
        )

    @staticmethod
    def _is_matching_teammate_task(
            background_agent: BackgroundAgent,
            *,
            team_name: str,
            agent_name: str,
    ) -> bool:
        if background_agent.agent_type != "teammate":
            return False
        if background_agent.team_name != team_name:
            return False
        return background_agent.teammate_name == agent_name

    @staticmethod
    def _pending_permissions_by_agent(
            *,
            current_session_id: str,
            team_name: str,
            current_agent_name: str,
    ) -> dict[str, tuple[int, str]]:
        counts: dict[str, int] = {}
        previews: dict[str, str] = {}
        for request in PermissionNext.list_pending():
            target_agent_name: str | None = None
            teammate = teammate_manager.get_teammate(request.session_id)
            if teammate is not None and teammate.team_name == team_name and teammate.lead_session_id == current_session_id:
                target_agent_name = teammate.agent_name
            elif request.session_id == current_session_id:
                target_agent_name = current_agent_name
            if target_agent_name is None:
                continue
            counts[target_agent_name] = counts.get(target_agent_name, 0) + 1
            if target_agent_name not in previews:
                previews[target_agent_name] = TeamPanelStore._permission_preview(request)
        return {
            agent_name: (counts.get(agent_name, 0), previews.get(agent_name, ""))
            for agent_name in set(counts) | set(previews)
        }

    @staticmethod
    def _permission_preview(request: PermissionRequest) -> str:
        if request.message and request.message.strip():
            return request.message.strip()
        if request.patterns:
            first = str(request.patterns[0]).strip()
            if first:
                return f"{request.permission} · {first}"
        return str(request.permission or "permission request")

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        total = max(int(seconds), 0)
        if total < 60:
            return f"{total}s"
        minutes, secs = divmod(total, 60)
        if minutes < 60:
            return f"{minutes}m {secs:02d}s"
        hours, minutes = divmod(minutes, 60)
        return f"{hours}h {minutes:02d}m"


class TeamPanel:
    HIDE_SELECTION = "__hide__"
    LEAD_AGENT_NAME = "team-lead"

    @staticmethod
    def has_expandable_teammates(snapshot: TeamPanelSnapshot) -> bool:
        if not snapshot.available:
            return False
        return any(
            not member.is_lead
            and member.agent_name != TeamPanel.LEAD_AGENT_NAME
            and bool((member.session_id or "").strip())
            for member in snapshot.members
        )

    @staticmethod
    def resolve_member_color(
            agent_name: str,
            *,
            color: str | None = None,
            is_lead: bool = False,
    ) -> str:
        if color and color.strip():
            return color.strip()
        if is_lead or agent_name == TeamPanel.LEAD_AGENT_NAME:
            return _TEAM_LEAD_COLOR
        digest = md5(agent_name.encode("utf-8")).digest()
        return _TEAMMATE_COLOR_PALETTE[digest[0] % len(_TEAMMATE_COLOR_PALETTE)]

    @staticmethod
    def identity_style(
            agent_name: str,
            *,
            color: str | None = None,
            is_lead: bool = False,
            bold: bool = False,
    ) -> str:
        prefix = "bold " if bold else ""
        resolved = TeamPanel.resolve_member_color(
            agent_name,
            color=color,
            is_lead=is_lead,
        )
        return f"{prefix}fg:{resolved}"

    @staticmethod
    def compact_text(
            snapshot: TeamPanelSnapshot,
            *,
            active_session_id: str | None,
    ) -> str:
        if not snapshot.available:
            return ""

        return "".join(fragment[1] for fragment in TeamPanel.render_compact_content(
            snapshot,
            active_session_id=active_session_id,
        ))

    @staticmethod
    def render_compact_content(
            snapshot: TeamPanelSnapshot,
            *,
            active_session_id: str | None,
    ) -> FormattedText:
        if not TeamPanel.has_expandable_teammates(snapshot):
            return FormattedText([])

        del active_session_id
        ordered = list(snapshot.members)
        fragments: list[tuple[str, str]] = []
        for index, member in enumerate(ordered):
            if index > 0:
                fragments.append(("fg:#6b7280", " "))
            fragments.append((
                TeamPanel.identity_style(
                    member.agent_name,
                    color=member.color,
                    is_lead=member.is_lead,
                    bold=True,
                ),
                f"@{TeamPanel._display_name(member, compact=True)}",
            ))
        if fragments:
            fragments.append(("fg:#6b7280", " · ↓ to expand"))
        else:
            fragments.append(("fg:#6b7280", "↓ to expand"))
        return FormattedText(fragments)

    @staticmethod
    def active_session_badge(
            snapshot: TeamPanelSnapshot,
            *,
            active_session_id: str | None,
    ) -> tuple[str, str] | None:
        member = TeamPanel.active_member(snapshot, active_session_id)
        if member is None:
            return None
        label = f"@{TeamPanel._display_name(member, compact=True)}"
        return (
            label,
            TeamPanel.identity_style(
                member.agent_name,
                color=member.color,
                is_lead=member.is_lead,
                bold=True,
            ),
        )

    @staticmethod
    def render_compact_header(
            snapshot: TeamPanelSnapshot,
            *,
            width: int,
            input_frame: InputFrameRenderer,
            active_session_id: str | None,
            right_text: str = "",
    ) -> FormattedText:
        if not snapshot.available:
            return FormattedText([])

        left_text = TeamPanel.compact_text(snapshot, active_session_id=active_session_id)
        return input_frame.render_header_line(
            width=width,
            left_text=left_text,
            right_text=right_text,
            left_style="fg:#9ca3af",
            right_style="bold fg:#7dd3fc",
        )

    @staticmethod
    def render(
            snapshot: TeamPanelSnapshot,
            *,
            width: int,
            selection_active: bool,
            selected_agent_name: str | None,
            active_session_id: str | None,
    ) -> FormattedText:
        if not TeamPanel.has_expandable_teammates(snapshot):
            return FormattedText([])

        lines: list[FormattedText] = []
        lead = TeamPanel._lead_member(snapshot)
        if lead is not None:
            lines.append(
                TeamPanel._render_lead_row(
                    lead,
                    selected=selection_active and selected_agent_name == lead.agent_name,
                )
            )

        teammates = TeamPanel._ordered_members(snapshot, active_session_id)
        for index, member in enumerate(teammates):
            lines.append(
                TeamPanel._render_member_row(
                    member,
                    selected=selection_active and selected_agent_name == member.agent_name,
                    foregrounded=member.session_id == active_session_id,
                    is_last=index == len(teammates) - 1 and not selection_active,
                )
            )

        lines.append(
            TeamPanel._render_hide_row(selected=selection_active and selected_agent_name == TeamPanel.HIDE_SELECTION))
        return TeamPanel._compose_overlay(width=width, lines=lines)

    @staticmethod
    def selected_member(
            snapshot: TeamPanelSnapshot,
            selected_agent_name: str | None,
    ) -> TeamPanelMember | None:
        if selected_agent_name == TeamPanel.HIDE_SELECTION:
            return None
        for member in snapshot.members:
            if member.agent_name == selected_agent_name:
                return member
        return snapshot.members[0] if snapshot.members else None

    @staticmethod
    def selection_keys(
            snapshot: TeamPanelSnapshot,
            *,
            active_session_id: str | None,
    ) -> tuple[str, ...]:
        if not TeamPanel.has_expandable_teammates(snapshot):
            return tuple()
        keys: list[str] = []
        lead = TeamPanel._lead_member(snapshot)
        if lead is not None:
            keys.append(lead.agent_name)
        keys.extend(
            member.agent_name
            for member in TeamPanel._ordered_members(snapshot, active_session_id)
        )
        keys.append(TeamPanel.HIDE_SELECTION)
        return tuple(keys)

    @staticmethod
    def default_selection_key(
            snapshot: TeamPanelSnapshot,
            *,
            active_session_id: str | None,
    ) -> str | None:
        keys = TeamPanel.selection_keys(snapshot, active_session_id=active_session_id)
        if not keys:
            return None
        active = TeamPanel.active_member(snapshot, active_session_id)
        active_name = active.agent_name if active is not None else None
        if active_name and active_name in keys and active_name != TeamPanel.HIDE_SELECTION:
            return active_name
        for key in keys:
            if key != TeamPanel.HIDE_SELECTION:
                return key
        return keys[0]

    @staticmethod
    def active_member(
            snapshot: TeamPanelSnapshot,
            active_session_id: str | None,
    ) -> TeamPanelMember | None:
        if not snapshot.members:
            return None
        if active_session_id:
            for member in snapshot.members:
                if member.session_id == active_session_id:
                    return member
        return snapshot.members[0]

    @staticmethod
    def _render_member_row(
            member: TeamPanelMember,
            *,
            selected: bool,
            foregrounded: bool,
            is_last: bool,
    ) -> FormattedText:
        del is_last
        fragments: list[tuple[str, str]] = []
        marker = "╞═" if (selected or foregrounded) else "├─"
        fragments.extend(TeamPanel._row_prefix(marker, selected=selected))
        fragments.append((
            TeamPanel.identity_style(
                member.agent_name,
                color=member.color,
                is_lead=member.is_lead,
                bold=selected or foregrounded,
            ),
            f"@{TeamPanel._display_name(member, compact=False)}",
        ))
        fragments.append((TeamPanel._body_style(), ": "))
        activity = TeamPanel._overlay_activity(member, selected=selected, foregrounded=foregrounded)
        if activity:
            fragments.append((TeamPanel._body_style(), activity))
        if member.pending_permission_count:
            label = "permission request" if member.pending_permission_count == 1 else "permission requests"
            fragments.append((TeamPanel._body_style(), f" · {member.pending_permission_count} {label}"))
        if member.permission_mode:
            fragments.append((TeamPanel._body_style(), f" · {member.permission_mode}"))
        if member.tool_use_count > 0:
            fragments.append((TeamPanel._body_style(), f" · {member.tool_use_count} tool uses"))
        fragments.append((TeamPanel._body_style(), f" · {TeamPanel._format_tokens(member.token_count)}"))
        if selected or foregrounded:
            fragments.append((TeamPanel._body_style(), " · ↑/↓ to select"))
        if selected:
            fragments.append((TeamPanel._body_style(), " · enter to view"))
        return FormattedText(fragments)

    @staticmethod
    def _render_hide_row(*, selected: bool) -> FormattedText:
        fragments = [
            *TeamPanel._row_prefix("└─", selected=selected),
            (TeamPanel._body_style(), "hide"),
        ]
        if selected:
            fragments.append((TeamPanel._body_style(), " · enter to collapse"))
        return FormattedText(fragments)

    @staticmethod
    def _lead_member(snapshot: TeamPanelSnapshot) -> TeamPanelMember | None:
        for member in snapshot.members:
            if member.is_lead or member.agent_name == TeamPanel.LEAD_AGENT_NAME:
                return member
        return snapshot.members[0] if snapshot.members else None

    @staticmethod
    def _render_lead_row(
            member: TeamPanelMember,
            *,
            selected: bool,
    ) -> FormattedText:
        fragments: list[tuple[str, str]] = []
        fragments.extend(TeamPanel._row_prefix("┌─", selected=selected))
        fragments.append((
            "bold fg:#ffffff",
            TeamPanel._display_name(member, compact=False),
        ))
        activity = TeamPanel._lead_activity(member, foregrounded=False)
        if activity:
            fragments.append((TeamPanel._body_style(), ": "))
            fragments.append((TeamPanel._body_style(), activity))
        return FormattedText(fragments)

    @staticmethod
    def _visible_teammates(snapshot: TeamPanelSnapshot) -> list[TeamPanelMember]:
        teammates = [
            member
            for member in snapshot.members
            if not member.is_lead and member.agent_name != TeamPanel.LEAD_AGENT_NAME
               and (member.session_id is not None or member.status_kind != "offline")
        ]
        return sorted(teammates, key=lambda member: member.agent_name)

    @staticmethod
    def _ordered_members(
            snapshot: TeamPanelSnapshot,
            active_session_id: str | None,
    ) -> list[TeamPanelMember]:
        del active_session_id
        return [
            member
            for member in snapshot.members
            if not member.is_lead and member.agent_name != TeamPanel.LEAD_AGENT_NAME
        ]

    @staticmethod
    def _display_name(member: TeamPanelMember, *, compact: bool = False) -> str:
        if compact and member.is_lead:
            return "main"
        return member.agent_name

    @staticmethod
    def _member_activity(member: TeamPanelMember, *, highlighted: bool = False) -> str:
        if member.status_kind == "busy":
            if highlighted:
                return ""
            if member.latest_tool:
                return f"{member.latest_tool}…"
            return f"{member.status_text}…"
        if member.status_kind == "retry":
            return member.status_text
        if member.status_kind == "offline":
            return member.status_text
        return member.status_text

    @staticmethod
    def _lead_activity(member: TeamPanelMember, *, foregrounded: bool) -> str:
        if foregrounded:
            return ""
        if member.status_kind == "busy" and member.latest_tool:
            return f"{member.latest_tool}…"
        return member.status_text

    @staticmethod
    def _overlay_activity(
            member: TeamPanelMember,
            *,
            selected: bool,
            foregrounded: bool,
    ) -> str:
        if selected or foregrounded:
            return ""
        if member.status_kind == "busy":
            if member.latest_tool:
                return f"Running {member.latest_tool}…"
            return "Running"
        return member.status_text

    @staticmethod
    def _formatted_fragments(value: FormattedText) -> list[tuple[str, str]]:
        return [(fragment[0], fragment[1]) for fragment in value]

    @staticmethod
    def _fragments_length(fragments: list[tuple[str, str]]) -> int:
        return sum(len(text) for _, text in fragments)

    @staticmethod
    def _truncate(text: str, width: int, reserve: int = 0) -> str:
        available = max(width - reserve, 1)
        if len(text) <= available:
            return text
        if available <= 1:
            return text[:available]
        return text[: available - 1] + "…"

    @staticmethod
    def _truncate_fragments(fragments: list[tuple[str, str]], width: int) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        remaining = max(width, 1)
        for style, text in fragments:
            if remaining <= 0:
                break
            if len(text) <= remaining:
                result.append((style, text))
                remaining -= len(text)
                continue
            if remaining == 1:
                result.append((style, "…"))
            else:
                result.append((style, text[: remaining - 1] + "…"))
            break
        return result

    @staticmethod
    def _row_prefix(marker: str, *, selected: bool) -> list[tuple[str, str]]:
        if selected:
            return [
                ("bold fg:#4fc3f7", "❯"),
                (TeamPanel._body_style(), marker),
                (TeamPanel._body_style(), " "),
            ]
        return [
            (TeamPanel._body_style(), marker),
            (TeamPanel._body_style(), " "),
        ]

    @staticmethod
    def _compose_overlay(
            *,
            width: int,
            lines: list[FormattedText],
    ) -> FormattedText:
        parts: list[tuple[str, str]] = []
        for index, line in enumerate(lines):
            parts.extend(TeamPanel._truncate_fragments(
                TeamPanel._formatted_fragments(line),
                max(width - 1, 1),
            ))
            if index != len(lines) - 1:
                parts.append(("", "\n"))
        return FormattedText(parts)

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
    def _member_style(member: TeamPanelMember) -> str:
        return TeamPanel.identity_style(
            member.agent_name,
            color=member.color,
            is_lead=member.is_lead,
        )

    @staticmethod
    def _body_style() -> str:
        return "fg:#ffffff"

    @staticmethod
    def _status_style(status_kind: str) -> str:
        if status_kind == "busy":
            return "fg:#34d399"
        if status_kind == "retry":
            return "fg:#fbbf24"
        if status_kind == "offline":
            return "fg:#f87171"
        return "fg:#9ca3af"
