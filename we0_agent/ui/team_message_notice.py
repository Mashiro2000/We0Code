from __future__ import annotations

from dataclasses import dataclass
from html import escape

from we0_agent.common.domain.entities.bus_message import (
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.team_panel import TeamPanel, TeamPanelSnapshot


@dataclass(frozen=True, slots=True)
class TeamViewIdentity:
    team_name: str
    agent_name: str
    is_lead: bool = False


class TeamMessageNoticeFormatter:
    _STRUCTURED_MESSAGE_LABELS: dict[str, str] = {
        "idle_notification": "Idle notification",
        "failure_notification": "Failure notification",
        "shutdown_request": "Shutdown requested",
        "shutdown_approved": "Shutdown approved",
        "shutdown_rejected": "Shutdown rejected",
        "plan_approval_request": "Plan approval request",
        "plan_approval_response": "Plan approval response",
        "mode_set_request": "Mode switch request",
        "team_permission_update": "Permission update",
        "permission_request": "Permission request",
        "permission_response": "Permission response",
        "sandbox_permission_request": "Network access request",
        "sandbox_permission_response": "Network access response",
    }

    @staticmethod
    def identity_for_session(
            session_id: str | None,
            snapshot: TeamPanelSnapshot,
    ) -> TeamViewIdentity | None:
        current_session_id = (session_id or "").strip()
        if not current_session_id or not snapshot.available:
            return None
        member = TeamPanel.active_member(snapshot, current_session_id)
        if member is None:
            return None
        return TeamViewIdentity(
            team_name=snapshot.team_name,
            agent_name=member.agent_name,
            is_lead=member.is_lead,
        )

    @staticmethod
    def format_sent_notice(
            payload: TeamMessageSentPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> str | None:
        parts = TeamMessageNoticeFormatter._sent_notice_parts(payload, identity=identity)
        if parts is None:
            return None
        teammate_id, summary = parts
        return f"@{teammate_id}❯ {summary}"

    @staticmethod
    def format_received_notice(
            payload: TeamMessageReceivedPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> str | None:
        parts = TeamMessageNoticeFormatter._received_notice_parts(payload, identity=identity)
        if parts is None:
            return None
        teammate_id, summary = parts
        return f"@{teammate_id}❯ {summary}"

    @staticmethod
    def format_sent_teammate_message(
            payload: TeamMessageSentPayload,
            *,
            identity: TeamViewIdentity | None,
            snapshot: TeamPanelSnapshot | None = None,
    ) -> str | None:
        parts = TeamMessageNoticeFormatter._sent_notice_parts(payload, identity=identity)
        if parts is None:
            return None
        teammate_id, summary = parts
        return TeamMessageNoticeFormatter._teammate_message_markup(
            teammate_id=teammate_id,
            summary=summary,
            color=TeamMessageNoticeFormatter._resolve_agent_color(
                team_name=identity.team_name,
                agent_name=teammate_id,
                snapshot=snapshot,
            ) if identity is not None else None,
        )

    @staticmethod
    def format_received_teammate_message(
            payload: TeamMessageReceivedPayload,
            *,
            identity: TeamViewIdentity | None,
            snapshot: TeamPanelSnapshot | None = None,
    ) -> str | None:
        parts = TeamMessageNoticeFormatter._received_notice_parts(payload, identity=identity)
        if parts is None:
            return None
        teammate_id, summary = parts
        return TeamMessageNoticeFormatter._teammate_message_markup(
            teammate_id=teammate_id,
            summary=summary,
            color=TeamMessageNoticeFormatter._resolve_agent_color(
                team_name=identity.team_name,
                agent_name=teammate_id,
                snapshot=snapshot,
            ) if identity is not None else None,
        )

    @staticmethod
    def _message_label(
            *,
            summary: str | None,
            structured: bool,
            message_type: str | None,
    ) -> str:
        rendered_summary = (summary or "").strip()
        if rendered_summary:
            return rendered_summary
        normalized_type = (message_type or "").strip()
        if normalized_type:
            return TeamMessageNoticeFormatter._STRUCTURED_MESSAGE_LABELS.get(
                normalized_type,
                normalized_type.replace("_", " "),
            )
        if structured:
            return "Structured message"
        return "Team message"

    @staticmethod
    def _display_agent_name(agent_name: str) -> str:
        normalized = (agent_name or "").strip()
        if normalized == TeamPanel.LEAD_AGENT_NAME:
            return "main"
        return normalized or "teammate"

    @staticmethod
    def _sent_notice_parts(
            payload: TeamMessageSentPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> tuple[str, str] | None:
        if identity is None:
            return None
        if payload.team_name != identity.team_name:
            return None
        if payload.from_agent == identity.agent_name:
            return None
        if payload.from_agent == TeamPanel.LEAD_AGENT_NAME:
            return None
        if identity.is_lead and payload.recipient_agent == TeamPanel.LEAD_AGENT_NAME:
            return None
        if not identity.is_lead and payload.recipient_agent != identity.agent_name:
            return None
        label = TeamMessageNoticeFormatter._message_label(
            summary=payload.summary,
            structured=payload.structured,
            message_type=payload.message_type,
        )
        sender = TeamMessageNoticeFormatter._display_agent_name(payload.from_agent)
        recipient = TeamMessageNoticeFormatter._display_agent_name(payload.recipient_agent)
        if identity.is_lead:
            return sender, f"To @{recipient} · {label}"
        return sender, label

    @staticmethod
    def _received_notice_parts(
            payload: TeamMessageReceivedPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> tuple[str, str] | None:
        if identity is None:
            return None
        if payload.team_name != identity.team_name:
            return None
        if identity.is_lead:
            return None
        if payload.recipient_agent != identity.agent_name:
            return None
        runtime_info = teammate_manager.get_by_name(identity.team_name, identity.agent_name)
        if (
                payload.session_id
                and runtime_info is not None
                and runtime_info.session_id
                and payload.session_id != runtime_info.session_id
        ):
            return None

        label = TeamMessageNoticeFormatter._message_label(
            summary=payload.summary,
            structured=payload.structured,
            message_type=payload.message_type,
        )
        sender = TeamMessageNoticeFormatter._display_agent_name(payload.from_agent)
        recipient = TeamMessageNoticeFormatter._display_agent_name(payload.recipient_agent)
        return recipient, f"Received @{sender}'s message · {label}"

    @staticmethod
    def _teammate_message_markup(*, teammate_id: str, summary: str, color: str | None = None) -> str:
        safe_id = escape(teammate_id, quote=True)
        safe_summary = escape(summary, quote=True)
        attrs = [f'teammate_id="{safe_id}"', f'summary="{safe_summary}"']
        if color:
            attrs.append(f'color="{escape(color, quote=True)}"')
        return f"<teammate-message {' '.join(attrs)}></teammate-message>"

    @staticmethod
    def _resolve_agent_color(
            *,
            team_name: str,
            agent_name: str,
            snapshot: TeamPanelSnapshot | None = None,
    ) -> str:
        normalized_team_name = (team_name or "").strip()
        normalized_agent_name = (agent_name or "").strip()
        if snapshot is not None and snapshot.available and snapshot.team_name == normalized_team_name:
            for member in snapshot.members:
                if member.agent_name == normalized_agent_name:
                    return TeamPanel.resolve_member_color(
                        normalized_agent_name,
                        color=member.color,
                        is_lead=member.is_lead,
                    )

        runtime_info = teammate_manager.get_by_name(normalized_team_name, normalized_agent_name)
        return TeamPanel.resolve_member_color(
            normalized_agent_name,
            color=runtime_info.color if runtime_info is not None else None,
            is_lead=bool(
                runtime_info.is_lead) if runtime_info is not None else normalized_agent_name == TeamPanel.LEAD_AGENT_NAME,
        )
