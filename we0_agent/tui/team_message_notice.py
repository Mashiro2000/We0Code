from __future__ import annotations

from dataclasses import dataclass

from we0_agent.common.domain.entities.bus_message import (
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.core.team.teammate_manager import teammate_manager


@dataclass(frozen=True, slots=True)
class TeamViewIdentity:
    team_name: str
    agent_name: str
    is_lead: bool = False


class TeamMessageNoticeFormatter:
    _SUPPRESSED_NOTICE_TYPES = frozenset({
        "permission_request",
        "permission_response",
        "sandbox_permission_request",
        "sandbox_permission_response",
        "shutdown_request",
        "shutdown_approved",
        "team_permission_update",
        "mode_set_request",
        "plan_approval_request",
        "plan_approval_response",
        "idle_notification",
    })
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
    _LEAD_NAME = "team-lead"

    @staticmethod
    def identity_for_session(session_id: str | None) -> TeamViewIdentity | None:
        normalized_session_id = (session_id or "").strip()
        if not normalized_session_id:
            return None
        info = teammate_manager.get_by_session(normalized_session_id)
        if info is None:
            return None
        return TeamViewIdentity(
            team_name=info.team_name,
            agent_name=info.agent_name,
            is_lead=info.is_lead,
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
        if normalized == TeamMessageNoticeFormatter._LEAD_NAME:
            return "main"
        return normalized or "teammate"

    @staticmethod
    def _sent_notice_parts(
            payload: TeamMessageSentPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> tuple[str, str] | None:
        if identity is None or payload.team_name != identity.team_name:
            return None
        message_type = (payload.message_type or "").strip()
        if message_type in TeamMessageNoticeFormatter._SUPPRESSED_NOTICE_TYPES:
            return None
        if payload.from_agent == identity.agent_name:
            return None
        if payload.from_agent == TeamMessageNoticeFormatter._LEAD_NAME:
            return None
        direct_to_lead = identity.is_lead and payload.recipient_agent == TeamMessageNoticeFormatter._LEAD_NAME
        if not identity.is_lead and payload.recipient_agent != identity.agent_name:
            return None
        label = TeamMessageNoticeFormatter._message_label(
            summary=payload.summary,
            structured=payload.structured,
            message_type=message_type,
        )
        sender = TeamMessageNoticeFormatter._display_agent_name(payload.from_agent)
        recipient = TeamMessageNoticeFormatter._display_agent_name(payload.recipient_agent)
        if direct_to_lead:
            return sender, label
        if identity.is_lead:
            return sender, f"To @{recipient} · {label}"
        return sender, label

    @staticmethod
    def _received_notice_parts(
            payload: TeamMessageReceivedPayload,
            *,
            identity: TeamViewIdentity | None,
    ) -> tuple[str, str] | None:
        if identity is None or payload.team_name != identity.team_name:
            return None
        message_type = (payload.message_type or "").strip()
        if message_type in TeamMessageNoticeFormatter._SUPPRESSED_NOTICE_TYPES:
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
            message_type=message_type,
        )
        sender = TeamMessageNoticeFormatter._display_agent_name(payload.from_agent)
        recipient = TeamMessageNoticeFormatter._display_agent_name(payload.recipient_agent)
        return recipient, f"Received @{sender}'s message · {label}"
