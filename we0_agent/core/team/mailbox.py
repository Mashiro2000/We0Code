from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from html import escape
from typing import Any, Optional, cast

import aiofiles
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeModeChangedPayload,
    TeamMessageReceivedPayload,
)
from we0_agent.common.domain.entities.permission import Action, PermissionName, PermissionRule, Ruleset
from we0_agent.core.bus.runtime_events import RuntimeEventPublisher
from we0_agent.core.session.message import AssistantMessage, TextPart, ToolPart, ToolStateCompleted
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
from we0_agent.core.team.dispatcher import TeamMessageNotification, team_message_dispatcher
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import teammate_manager


class MailboxWakePrompt(BaseModel):
    prompt: str
    agent: Optional[str] = None


class ProtocolMessageEnvelope(BaseModel):
    type: str


class TeamMailbox:
    _BUILD_MODE_DENIED_PERMISSIONS = (
        Constants.PermissionNames.EXTERNAL_DIRECTORY,
        Constants.PermissionNames.DOOM_LOOP,
    )
    _PLAN_MODE_DENIED_PERMISSIONS = (
        Constants.PermissionNames.WRITE,
        Constants.PermissionNames.EDIT,
        Constants.PermissionNames.BASH,
        Constants.PermissionNames.WORKTREE,
    )
    _STRUCTURED_PROTOCOL_TYPES = frozenset({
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
    })
    _LEAD_VISIBLE_STRUCTURED_PROTOCOL_TYPES = frozenset({
        # Our current lead flow still expects the model to approve/reject plans.
        "plan_approval_request",
    })

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def team_message_response_guidance() -> str:
        return (
            "The injected teammate message is already visible to the user. "
            "Do not restate, acknowledge, or summarize it in plain text. "
            "After using SendMessage, do not add waiting-for-reply or idle narration. "
            "If action is needed, use tools directly; otherwise end the turn quietly."
        )

    @staticmethod
    def parse_protocol_message(text: str) -> Optional[dict[str, Any]]:
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def protocol_message_type(text: str) -> Optional[str]:
        try:
            payload = ProtocolMessageEnvelope.model_validate_json(text)
        except Exception:
            return None
        message_type = payload.type.strip()
        return message_type or None

    @staticmethod
    def is_structured_protocol_type(message_type: str | None) -> bool:
        normalized = (message_type or "").strip()
        return normalized in TeamMailbox._STRUCTURED_PROTOCOL_TYPES

    @staticmethod
    def should_render_for_lead(message: InboxMessage) -> bool:
        message_type = TeamMailbox.protocol_message_type(message.text)
        if message_type is None:
            return True
        if not TeamMailbox.is_structured_protocol_type(message_type):
            return True
        return message_type in TeamMailbox._LEAD_VISIBLE_STRUCTURED_PROTOCOL_TYPES

    @staticmethod
    def _request_id(payload: dict[str, Any]) -> Optional[str]:
        raw = payload.get("requestId")
        if raw is None:
            raw = payload.get("request_id")
        if raw is None:
            return None
        value = str(raw).strip()
        return value or None

    @staticmethod
    def _render_permission_updates(updates_raw: Any) -> list[str]:
        if not isinstance(updates_raw, list):
            return []

        rendered: list[str] = []
        for update in updates_raw:
            if not isinstance(update, dict):
                continue
            update_type = str(update.get("type") or "").strip()
            if update_type == "setMode":
                mode = str(update.get("mode") or "").strip()
                if mode:
                    rendered.append(f"set mode to {mode}")
                continue

            rules = update.get("rules")
            if not isinstance(rules, list):
                continue
            behavior = str(update.get("behavior") or "").strip()
            for rule in rules:
                if not isinstance(rule, dict):
                    continue
                tool_name = str(rule.get("toolName") or "").strip()
                if not tool_name:
                    continue
                pattern = str(rule.get("ruleContent") or "").strip() or "*"
                detail = f"{update_type} {tool_name} ({pattern})"
                if behavior:
                    detail += f" -> {behavior}"
                rendered.append(detail)
        return rendered

    @staticmethod
    def render_protocol_message(message: InboxMessage) -> Optional[tuple[str, Optional[str]]]:
        payload = TeamMailbox.parse_protocol_message(message.text)
        if not payload:
            return None

        message_type = str(payload.get("type") or "").strip()
        request_id = TeamMailbox._request_id(payload)

        if message_type == "idle_notification":
            lines = ["Idle and available for more work."]
            completed_task_id = payload.get("completedTaskId")
            if completed_task_id is not None:
                status = str(payload.get("completedStatus") or "completed").strip() or "completed"
                lines.append(f"Completed task #{completed_task_id} ({status}).")
            summary = str(payload.get("summary") or "").strip()
            if summary:
                lines.append(f"Peer DM summary: {summary}")
            failure_reason = str(payload.get("failureReason") or "").strip()
            if failure_reason:
                lines.append(f"Turn ended with an error: {failure_reason}")
            return "\n".join(lines), "Idle notification"

        if message_type == "failure_notification":
            phase = str(payload.get("phase") or "").strip()
            lines = [
                "Failed during startup." if phase == "startup" else "Crashed and exited unexpectedly."
            ]
            reason = str(payload.get("reason") or "").strip()
            if reason:
                lines.append(f"Reason: {reason}")
            return "\n".join(lines), "Failure notification"

        if message_type == "shutdown_request":
            lines = ["Shutdown requested."]
            if request_id:
                lines.append(f"request_id: {request_id}")
            reason = str(payload.get("reason") or "").strip()
            if reason:
                lines.append(f"Reason: {reason}")
            lines.append(
                'Respond with SendMessage using `{"type":"shutdown_response","request_id":"...","approve":true|false}`.'
            )
            return "\n".join(lines), "Shutdown requested"

        if message_type == "shutdown_approved":
            lines = ["Shutdown approved. The teammate confirmed they are exiting."]
            if request_id:
                lines.append(f"request_id: {request_id}")
            return "\n".join(lines), "Shutdown approved"

        if message_type == "shutdown_rejected":
            lines = ["Shutdown rejected."]
            if request_id:
                lines.append(f"request_id: {request_id}")
            reason = str(payload.get("reason") or "").strip()
            if reason:
                lines.append(f"Reason: {reason}")
            return "\n".join(lines), "Shutdown rejected"

        if message_type == "plan_approval_request":
            lines = ["Plan approval requested."]
            if request_id:
                lines.append(f"request_id: {request_id}")
            plan_file_path = str(payload.get("planFilePath") or "").strip()
            if plan_file_path:
                lines.append(f"plan_file: {plan_file_path}")
            lines.append(
                'Respond with SendMessage using `{"type":"plan_approval_response","request_id":"...","approve":true|false}`.'
            )
            plan_content = str(payload.get("planContent") or "").strip()
            if plan_content:
                lines.extend(["", "<plan>", plan_content, "</plan>"])
            return "\n".join(lines), "Plan approval request"

        if message_type == "plan_approval_response":
            approved = bool(payload.get("approved"))
            lines = ["Plan approved." if approved else "Plan rejected."]
            if request_id:
                lines.append(f"request_id: {request_id}")
            permission_mode = str(payload.get("permissionMode") or "").strip()
            if permission_mode:
                lines.append(f"permission_mode: {permission_mode}")
            feedback = str(payload.get("feedback") or "").strip()
            if feedback:
                lines.append(f"Feedback: {feedback}")
            return "\n".join(lines), "Plan review"

        if message_type == "mode_set_request":
            mode = str(payload.get("mode") or "").strip()
            lines = ["Mode switch requested."]
            if mode:
                lines.append(f"mode: {mode}")
            return "\n".join(lines), "Mode switch request"

        if message_type == "team_permission_update":
            lines = ["Permissions updated."]
            for item in TeamMailbox._render_permission_updates(
                    payload.get("permissionUpdates", payload.get("updates"))
            ):
                lines.append(f"- {item}")
            return "\n".join(lines), "Permission update"

        if message_type == "permission_request":
            lines = ["Permission request from teammate."]
            request_id = TeamMailbox._request_id(payload)
            if request_id:
                lines.append(f"request_id: {request_id}")
            tool_name = str(payload.get("tool_name") or payload.get("toolName") or "").strip()
            if tool_name:
                lines.append(f"tool: {tool_name}")
            description = str(payload.get("description") or "").strip()
            if description:
                lines.append(f"Description: {description}")
            return "\n".join(lines), "Permission request"

        if message_type == "permission_response":
            subtype = str(payload.get("subtype") or "").strip()
            lines = ["Permission response received."]
            if subtype:
                lines.append(f"subtype: {subtype}")
            error = str(payload.get("error") or "").strip()
            if error:
                lines.append(f"Error: {error}")
            return "\n".join(lines), "Permission response"

        if message_type == "sandbox_permission_request":
            lines = ["Network access request from teammate."]
            request_id = TeamMailbox._request_id(payload)
            if request_id:
                lines.append(f"request_id: {request_id}")
            worker_name = str(payload.get("workerName") or "").strip()
            if worker_name:
                lines.append(f"worker: {worker_name}")
            host_pattern = payload.get("hostPattern")
            if isinstance(host_pattern, dict):
                host = str(host_pattern.get("host") or "").strip()
                if host:
                    lines.append(f"host: {host}")
            return "\n".join(lines), "Network access request"

        if message_type == "sandbox_permission_response":
            lines = ["Network access response received."]
            request_id = TeamMailbox._request_id(payload)
            if request_id:
                lines.append(f"request_id: {request_id}")
            host = str(payload.get("host") or "").strip()
            if host:
                lines.append(f"host: {host}")
            if "allow" in payload:
                lines.append(f"allowed: {bool(payload.get('allow'))}")
            return "\n".join(lines), "Network access response"

        return None

    @staticmethod
    def render_messages(messages: list[InboxMessage]) -> str:
        rendered: list[str] = []
        for message in messages:
            text = message.text
            summary = message.summary
            rendered_protocol = TeamMailbox.render_protocol_message(message)
            if rendered_protocol is not None:
                text, rendered_summary = rendered_protocol
                if rendered_summary and not summary:
                    summary = rendered_summary
            attrs = [f'teammate_id="{escape(message.from_agent, quote=True)}"']
            if message.color:
                attrs.append(f'color="{escape(message.color, quote=True)}"')
            if summary:
                attrs.append(f'summary="{escape(summary, quote=True)}"')
            rendered.append(
                f"<teammate-message {' '.join(attrs)}>\n"
                f"{text}\n"
                f"</teammate-message>"
            )
        return "\n\n".join(rendered)

    @staticmethod
    def build_injected_turn_parts(
            *,
            team_name: str,
            sender: str,
            attachment: str,
            count: int = 1,
            wake_prompt: str | None = None,
    ) -> list[TextPart]:
        parts: list[TextPart] = [
            TextPart(
                id="",
                message_id="",
                session_id="",
                text=attachment,
                synthetic=True,
                metadata={
                    "source": "team_message",
                    "origin": "teammate",
                    "team_name": team_name,
                    "sender": sender,
                    "count": count,
                },
            )
        ]
        rendered_prompt = (wake_prompt or "").strip()
        if rendered_prompt:
            parts.append(
                TextPart(
                    id="",
                    message_id="",
                    session_id="",
                    text=rendered_prompt,
                    synthetic=True,
                    metadata={
                        "source": "team_wake_prompt",
                        "origin": "teammate",
                        "team_name": team_name,
                        "sender": sender,
                        "count": count,
                    },
                )
            )
        return parts

    @staticmethod
    def _allow_all_rules() -> Ruleset:
        return [
            PermissionRule(
                permission=Constants.PermissionNames.ALL,
                pattern="*",
                action="allow",
            )
        ]

    @staticmethod
    def _ask_all_rules() -> Ruleset:
        return [
            PermissionRule(
                permission=Constants.PermissionNames.ALL,
                pattern="*",
                action="ask",
            )
        ]

    @staticmethod
    def _append_denied_permissions(
            rules: Ruleset,
            permissions: tuple[PermissionName, ...],
    ) -> Ruleset:
        return [
            *rules,
            *[
                PermissionRule(
                    permission=permission,
                    pattern="*",
                    action="deny",
                )
                for permission in permissions
            ],
        ]

    @staticmethod
    def build_bypass_permission_rules() -> Ruleset:
        return TeamMailbox._allow_all_rules()

    @staticmethod
    def build_accept_edits_permission_rules() -> Ruleset:
        return TeamMailbox._append_denied_permissions(
            TeamMailbox._allow_all_rules(),
            TeamMailbox._BUILD_MODE_DENIED_PERMISSIONS,
        )

    @staticmethod
    def build_plan_mode_permission_rules() -> Ruleset:
        return TeamMailbox._append_denied_permissions(
            TeamMailbox.build_accept_edits_permission_rules(),
            TeamMailbox._PLAN_MODE_DENIED_PERMISSIONS,
        )

    @staticmethod
    def build_ask_permission_rules(base_rules: Ruleset) -> Ruleset:
        denied_rules = [
            rule.model_copy(deep=True)
            for rule in base_rules
            if rule.action == "deny"
        ]
        return [
            *TeamMailbox._ask_all_rules(),
            *denied_rules,
        ]

    @staticmethod
    def build_permission_rules_for_mode(permission_mode: Optional[str]) -> Optional[Ruleset]:
        normalized = (permission_mode or "").strip()
        if normalized == "plan":
            return TeamMailbox.build_plan_mode_permission_rules()
        if normalized in {"bypassPermissions", "bypass"}:
            return TeamMailbox.build_bypass_permission_rules()
        if normalized in {"", "default", "acceptEdits"}:
            return TeamMailbox.build_accept_edits_permission_rules()
        return None

    @staticmethod
    def build_permission_rules_for_plan_approval(permission_mode: Optional[str]) -> Ruleset:
        return TeamMailbox.build_permission_rules_for_mode(permission_mode) or (
            TeamMailbox.build_accept_edits_permission_rules()
        )

    @staticmethod
    def agent_for_mode(mode: Optional[str]) -> Optional[str]:
        normalized = (mode or "").strip()
        if normalized == "plan":
            return "plan"
        if normalized in {"default", "acceptEdits", "bypassPermissions", "dontAsk"}:
            return "build"
        return None

    @staticmethod
    async def _current_permission_rules(session_id: str) -> Ruleset:
        row = await Session.get(session_id)
        if row is None:
            return []
        rules = Session.display_permission_rules(
            session_id=session_id,
            directory=row.directory,
        )
        return rules or []

    @staticmethod
    def _matches_update_rule(
            existing: PermissionRule,
            *,
            permission: PermissionName,
            pattern: Optional[str],
    ) -> bool:
        if existing.permission != permission:
            return False
        if pattern is None:
            return True
        return existing.pattern == pattern

    @staticmethod
    def _permission_rule_from_update(
            rule: dict[str, Any],
            behavior: Any,
    ) -> Optional[PermissionRule]:
        tool_name = rule.get("toolName")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return None
        normalized_permission = Constants.ToolPermissionMap.canonical_permission_name(tool_name.strip())
        if normalized_permission not in Constants.ToolPermissionMap.PERMISSION_VALUES:
            return None
        permission_name = cast(PermissionName, normalized_permission)
        action_raw = str(behavior or "").strip()
        if action_raw not in {"allow", "deny", "ask"}:
            return None
        action = cast(Action, action_raw)
        pattern_raw = rule.get("ruleContent")
        pattern = str(pattern_raw).strip() if isinstance(pattern_raw, str) and pattern_raw.strip() else "*"
        return PermissionRule(
            permission=permission_name,
            pattern=pattern,
            action=action,
        )

    @staticmethod
    def _apply_permission_updates(
            current_rules: Ruleset,
            updates: list[dict[str, Any]],
    ) -> tuple[Ruleset, Optional[str], Optional[str]]:
        next_rules = list(current_rules)
        next_agent: Optional[str] = None
        next_mode: Optional[str] = None

        for update in updates:
            update_type = update.get("type")
            if update_type == "setMode":
                mode = update.get("mode")
                mapped_rules = TeamMailbox.build_permission_rules_for_mode(
                    mode if isinstance(mode, str) else None
                )
                if mapped_rules is not None:
                    next_rules = list(mapped_rules)
                if isinstance(mode, str) and mode.strip():
                    next_mode = mode.strip()
                mapped_agent = TeamMailbox.agent_for_mode(mode if isinstance(mode, str) else None)
                if mapped_agent is not None:
                    next_agent = mapped_agent
                continue

            rule_entries = update.get("rules")
            if not isinstance(rule_entries, list):
                continue
            behavior = update.get("behavior")
            if update_type in {"addRules", "replaceRules"}:
                for entry in rule_entries:
                    if not isinstance(entry, dict):
                        continue
                    new_rule = TeamMailbox._permission_rule_from_update(entry, behavior)
                    if new_rule is None:
                        continue
                    if update_type == "replaceRules":
                        rule_pattern = entry.get("ruleContent")
                        pattern = (
                            str(rule_pattern).strip()
                            if isinstance(rule_pattern, str) and rule_pattern.strip()
                            else None
                        )
                        next_rules = [
                            existing
                            for existing in next_rules
                            if not TeamMailbox._matches_update_rule(
                                existing,
                                permission=new_rule.permission,
                                pattern=pattern,
                            )
                        ]
                    next_rules.append(new_rule)
                continue

            if update_type == "removeRules":
                for entry in rule_entries:
                    if not isinstance(entry, dict):
                        continue
                    tool_name = entry.get("toolName")
                    if not isinstance(tool_name, str) or not tool_name.strip():
                        continue
                    normalized_permission = Constants.ToolPermissionMap.canonical_permission_name(tool_name.strip())
                    if normalized_permission not in Constants.ToolPermissionMap.PERMISSION_VALUES:
                        continue
                    permission_name = cast(PermissionName, normalized_permission)
                    rule_pattern = entry.get("ruleContent")
                    pattern = (
                        str(rule_pattern).strip()
                        if isinstance(rule_pattern, str) and rule_pattern.strip()
                        else None
                    )
                    next_rules = [
                        existing
                        for existing in next_rules
                        if not TeamMailbox._matches_update_rule(
                            existing,
                            permission=permission_name,
                            pattern=pattern,
                        )
                    ]

        return next_rules, next_agent, next_mode

    @staticmethod
    async def apply_team_permission_update(
            session_id: str,
            payload: dict[str, Any],
    ) -> tuple[Optional[str], Optional[str]]:
        updates_raw = payload.get("permissionUpdates")
        if not isinstance(updates_raw, list):
            updates_raw = payload.get("updates")
        if not isinstance(updates_raw, list):
            return None, None

        updates = [item for item in updates_raw if isinstance(item, dict)]
        if not updates:
            return None, None

        current_rules = await TeamMailbox._current_permission_rules(session_id)
        next_rules, next_agent, next_mode = TeamMailbox._apply_permission_updates(current_rules, updates)
        if next_rules != current_rules:
            await Session.set_runtime_permission(session_id, next_rules)
        return next_agent, next_mode

    @staticmethod
    async def apply_protocol_effects(session_id: str, messages: list[InboxMessage]) -> None:
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return
        if info.is_lead:
            await TeamMailbox.apply_lead_protocol_effects(info.team_name, messages)
            return

        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None:
            return

        next_rules: Optional[Ruleset] = None
        for message in messages:
            if message.from_agent != "team-lead":
                continue
            payload = TeamMailbox.parse_protocol_message(message.text)
            if not payload:
                continue
            if payload.get("type") == "team_permission_update":
                next_agent, next_mode = await TeamMailbox.apply_team_permission_update(session_id, payload)
                if next_agent or next_mode:
                    request_id = TeamMailbox._request_id(payload)
                    await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
                        AgentRuntimeModeChangedPayload(
                            session_id=session_id,
                            parent_session_id=teammate.lead_session_id,
                            mode=next_mode or next_agent or "default",
                            agent=next_agent,
                            trigger="team_permission_update",
                            team_name=teammate.team_name,
                            teammate_name=teammate.agent_name,
                            request_id=request_id,
                        )
                    )
                continue
            if payload.get("type") == "mode_set_request":
                requested_mode = str(payload.get("mode") or "").strip()
                next_rules = TeamMailbox.build_permission_rules_for_mode(requested_mode)
                await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
                    AgentRuntimeModeChangedPayload(
                        session_id=session_id,
                        parent_session_id=teammate.lead_session_id,
                        mode=requested_mode or "default",
                        agent=TeamMailbox.agent_for_mode(requested_mode),
                        trigger="mode_set_request",
                        team_name=teammate.team_name,
                        teammate_name=teammate.agent_name,
                    )
                )
                continue
            if payload.get("type") != "plan_approval_response":
                continue
            if not teammate.plan_mode_required:
                continue
            if bool(payload.get("approved")):
                permission_mode = str(payload.get("permissionMode") or "").strip() or None
                next_rules = TeamMailbox.build_permission_rules_for_plan_approval(
                    payload.get("permissionMode")
                )
                await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
                    AgentRuntimeModeChangedPayload(
                        session_id=session_id,
                        parent_session_id=teammate.lead_session_id,
                        mode="build",
                        agent="build",
                        trigger="plan_approval_response",
                        team_name=teammate.team_name,
                        teammate_name=teammate.agent_name,
                        request_id=TeamMailbox._request_id(payload),
                        permission_mode=permission_mode,
                    )
                )
            else:
                next_rules = TeamMailbox.build_plan_mode_permission_rules()
                await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
                    AgentRuntimeModeChangedPayload(
                        session_id=session_id,
                        parent_session_id=teammate.lead_session_id,
                        mode="plan",
                        agent="plan",
                        trigger="plan_approval_response",
                        team_name=teammate.team_name,
                        teammate_name=teammate.agent_name,
                        request_id=TeamMailbox._request_id(payload),
                    )
                )

        if next_rules is not None:
            await Session.set_runtime_permission(session_id, next_rules)

    @staticmethod
    async def apply_lead_protocol_effects(team_name: str, messages: list[InboxMessage]) -> None:
        removed_names: set[str] = set()
        for message in messages:
            payload = TeamMailbox.parse_protocol_message(message.text)
            if not payload:
                continue
            if payload.get("type") != "shutdown_approved":
                continue
            agent_name = str(payload.get("from") or message.from_agent or "").strip()
            if not agent_name or agent_name == "team-lead" or agent_name in removed_names:
                continue
            await TeamRuntimeStore.remove_teammate(team_name, agent_name)
            await TeamConfigStore.remove_member(team_name, agent_name)
            removed_names.add(agent_name)

    @staticmethod
    def _select_next_teammate_message(unread: list[InboxMessage]) -> Optional[InboxMessage]:
        for message in unread:
            payload = TeamMailbox.parse_protocol_message(message.text)
            if payload and payload.get("type") == "shutdown_request":
                return message

        for message in unread:
            if message.from_agent == "team-lead":
                return message

        return unread[0] if unread else None

    @staticmethod
    async def claim_next_teammate_message(session_id: str) -> Optional[InboxMessage]:
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None:
            return None

        claimed = teammate_manager.peek_claimed_message(session_id)
        if claimed is not None:
            return claimed

        unread = await InboxStorage.read_unread(teammate.agent_name, teammate.team_name)
        next_message = TeamMailbox._select_next_teammate_message(unread)
        if next_message is None:
            return None

        teammate_manager.set_claimed_message(session_id, next_message)
        await InboxStorage.mark_read(teammate.agent_name, teammate.team_name, {next_message.id})
        await TeamMailbox.apply_protocol_effects(session_id, [next_message])
        payload = TeamMailbox.parse_protocol_message(next_message.text)
        await RuntimeEventPublisher.publish_team_message_received(
            TeamMessageReceivedPayload(
                message_id=next_message.id,
                session_id=session_id,
                team_name=teammate.team_name,
                recipient_agent=teammate.agent_name,
                from_agent=next_message.from_agent,
                delivery="claim",
                summary=next_message.summary,
                structured=payload is not None,
                message_type=str(payload.get("type")).strip() if payload and payload.get("type") else None,
            )
        )
        return next_message

    @staticmethod
    async def unread_attachment(session_id: str) -> Optional[str]:
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return None

        if not info.is_lead:
            claimed = teammate_manager.pop_claimed_message(session_id)
            if claimed is None:
                claimed = await TeamMailbox.claim_next_teammate_message(session_id)
                if claimed is None:
                    return None
                teammate_manager.pop_claimed_message(session_id)
            return TeamMailbox.render_messages([claimed])

        unread = await InboxStorage.read_unread(info.agent_name, info.team_name)
        if not unread:
            return None

        await TeamMailbox.apply_protocol_effects(session_id, unread)
        await InboxStorage.mark_read(info.agent_name, info.team_name, {message.id for message in unread})
        for message in unread:
            payload = TeamMailbox.parse_protocol_message(message.text)
            await RuntimeEventPublisher.publish_team_message_received(
                TeamMessageReceivedPayload(
                    message_id=message.id,
                    session_id=session_id,
                    team_name=info.team_name,
                    recipient_agent=info.agent_name,
                    from_agent=message.from_agent,
                    delivery="read",
                    summary=message.summary,
                    structured=payload is not None,
                    message_type=str(payload.get("type")).strip() if payload and payload.get("type") else None,
                )
            )
        visible_messages = [message for message in unread if TeamMailbox.should_render_for_lead(message)]
        if not visible_messages:
            return None
        return TeamMailbox.render_messages(visible_messages)

    @staticmethod
    def system_prompt(session_id: str) -> Optional[str]:
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return None

        team_config_path = Constants.PathConstants.team_config_path(info.team_name)
        task_list_path = Constants.PathConstants.team_tasks_dir(info.team_name)
        if info.is_lead:
            return (
                "<system-reminder>\n"
                "# Team Coordination\n\n"
                f'You are the team lead for team "{info.team_name}".\n\n'
                "**Team Resources:**\n"
                f"- Team config: {team_config_path}\n"
                f"- Task list: {task_list_path}\n\n"
                "**IMPORTANT**: Messages from teammates are automatically delivered to you. "
                "You do NOT need to manually check your inbox.\n\n"
                "When reporting on teammate messages, you do NOT need to quote the original "
                "message—it's already rendered to the user.\n\n"
                f"{TeamMailbox.team_message_response_guidance()}\n\n"
                "## Teammate Idle State\n\n"
                "Teammates go idle after every turn—this is completely normal and expected. "
                "A teammate going idle immediately after sending you a message does NOT mean "
                "they are done or unavailable. Idle simply means they are waiting for input.\n\n"
                "- **Idle teammates can receive messages.** Sending a message to an idle teammate "
                "wakes them up and they will process it normally.\n"
                "- **Idle notifications are automatic.** The system sends an idle notification "
                "whenever a teammate's turn ends. You do not need to react to idle notifications "
                "unless you want to assign new work or send a follow-up message.\n"
                "- **Do not treat idle as an error.** A teammate sending a message and then going "
                "idle is the normal flow—they sent their message and are now waiting for a response.\n"
                "- **Peer DM visibility.** When a teammate sends a DM to another teammate, a brief "
                "summary is included in their idle notification. This gives you visibility into peer "
                "collaboration without the full message content. You do not need to respond to these "
                "summaries — they are informational.\n\n"
                "**IMPORTANT:** Always refer to teammates by their NAME "
                '(e.g., "team-lead", "researcher", "tester"), never by UUID.\n'
                "</system-reminder>"
            )

        return (
            "<system-reminder>\n"
            "# Team Coordination\n\n"
            f'You are a teammate in team "{info.team_name}".\n\n'
            "**Your Identity:**\n"
            f"- Name: {info.agent_name}\n\n"
            "**Team Resources:**\n"
            f"- Team config: {team_config_path}\n"
            f"- Task list: {task_list_path}\n\n"
            '**Team Leader:** The team lead\'s name is "team-lead". '
            "Send updates and completion notifications to them.\n\n"
            "Read the team config to discover your teammates' names. "
            "Check the task list periodically. Create new tasks when work should be divided. "
            "Mark tasks resolved when complete.\n\n"
            "**IMPORTANT:** Always refer to teammates by their NAME "
            '(e.g., "team-lead", "analyzer", "researcher"), never by UUID. '
            "When messaging, use the name directly:\n\n"
            "```json\n"
            "{\n"
            '  "to": "team-lead",\n'
            '  "message": "Your message here",\n'
            '  "summary": "Brief 5-10 word preview"\n'
            "}\n"
            "```\n\n"
            '- Use the SendMessage tool with `to: "<name>"` to send messages to specific teammates\n'
            '- Use the SendMessage tool with `to: "*"` sparingly for team-wide broadcasts\n\n'
            "Just writing a response in text is not visible to others on your team - you MUST "
            "use the SendMessage tool.\n\n"
            f"{TeamMailbox.team_message_response_guidance()}\n\n"
            "The user interacts primarily with the team lead. Your work is coordinated through "
            "the task system and teammate messaging.\n"
            "</system-reminder>"
        )

    @staticmethod
    def build_wake_prompt(session_id: str, unread: list[InboxMessage]) -> MailboxWakePrompt:
        teammate = teammate_manager.get_teammate(session_id)

        for message in unread:
            payload = TeamMailbox.parse_protocol_message(message.text)
            if payload and payload.get("type") == "shutdown_request":
                reason = str(payload.get("reason") or "").strip()
                reason_suffix = f" Reason: {reason}." if reason else ""
                return MailboxWakePrompt(
                    prompt=(
                        "You received a shutdown request from a teammate. "
                        "Review the injected teammate messages and respond with SendMessage "
                        f"using a shutdown_response.{reason_suffix} "
                        f"{TeamMailbox.team_message_response_guidance()}"
                    )
                )

        for message in unread:
            payload = TeamMailbox.parse_protocol_message(message.text)
            if payload and payload.get("type") == "plan_approval_response":
                approved = bool(payload.get("approved"))
                feedback = str(payload.get("feedback") or "").strip()
                if approved:
                    return MailboxWakePrompt(
                        prompt=(
                            "Your plan approval request was approved. "
                            "Review the injected teammate messages and continue implementation. "
                            f"{TeamMailbox.team_message_response_guidance()}"
                        ),
                        agent="build" if teammate and teammate.plan_mode_required else None,
                    )
                feedback_suffix = f" Feedback: {feedback}." if feedback else ""
                return MailboxWakePrompt(
                    prompt=(
                        "Your plan approval request was rejected. "
                        "Review the injected teammate messages and revise your plan."
                        f"{feedback_suffix} {TeamMailbox.team_message_response_guidance()}"
                    ),
                    agent="plan" if teammate and teammate.plan_mode_required else None,
                )

        for message in unread:
            payload = TeamMailbox.parse_protocol_message(message.text)
            if not payload:
                continue
            if payload.get("type") == "mode_set_request":
                mode = str(payload.get("mode") or "").strip()
                mode_agent = TeamMailbox.agent_for_mode(mode)
                return MailboxWakePrompt(
                    prompt=(
                        f'Your team lead requested a mode switch to "{mode}". '
                        "Review the injected teammate messages and continue. "
                        f"{TeamMailbox.team_message_response_guidance()}"
                    ),
                    agent=mode_agent,
                )
            if payload.get("type") == "team_permission_update":
                updates_raw = payload.get("permissionUpdates")
                if not isinstance(updates_raw, list):
                    updates_raw = payload.get("updates")
                updates = [item for item in updates_raw if isinstance(item, dict)] if isinstance(updates_raw,
                                                                                                 list) else []
                _, mode_agent, _ = TeamMailbox._apply_permission_updates([], updates)
                return MailboxWakePrompt(
                    prompt=(
                        "Your team permissions were updated. "
                        "Review the injected teammate messages and continue with the updated permissions. "
                        f"{TeamMailbox.team_message_response_guidance()}"
                    ),
                    agent=mode_agent,
                )

        return MailboxWakePrompt(
            prompt=(
                "You have new teammate messages. Review the injected teammate messages and continue. "
                f"{TeamMailbox.team_message_response_guidance()}"
            )
        )

    @staticmethod
    def last_peer_dm_summary(turn_result: MessageWithParts, *, lead_name: str = "team-lead") -> Optional[str]:
        last_summary: Optional[str] = None
        lead_name_normalized = lead_name.casefold()
        for part in turn_result.parts:
            if not isinstance(part, ToolPart) or part.tool != Constants.ToolNames.SEND_MESSAGE:
                continue
            if not isinstance(part.state, ToolStateCompleted):
                continue
            tool_input = part.state.input or {}
            recipient = tool_input.get("to")
            if (
                    not isinstance(recipient, str)
                    or recipient == "*"
                    or recipient.casefold() == lead_name_normalized
            ):
                continue
            message = tool_input.get("message")
            if not isinstance(message, str):
                continue
            summary = tool_input.get("summary")
            if isinstance(summary, str) and summary.strip():
                last_summary = f"[to {recipient}] {summary.strip()}"
            else:
                last_summary = f"[to {recipient}] {message[:80]}"
        return last_summary

    @staticmethod
    def completed_task(turn_result: MessageWithParts) -> tuple[Optional[str], Optional[str]]:
        task_id: Optional[str] = None
        task_status: Optional[str] = None
        for part in turn_result.parts:
            if not isinstance(part, ToolPart) or part.tool != Constants.ToolNames.TASK_UPDATE:
                continue
            if not isinstance(part.state, ToolStateCompleted):
                continue
            tool_input = part.state.input or {}
            status = tool_input.get("status")
            if status in {"completed", "deleted"}:
                task_status = str(status)
                if tool_input.get("task_id") is not None:
                    task_id = str(tool_input["task_id"])
                elif tool_input.get("taskId") is not None:
                    task_id = str(tool_input["taskId"])
        return task_id, task_status

    @staticmethod
    async def send_idle_notification(session_id: str, turn_result: Optional[MessageWithParts]) -> None:
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None:
            return

        lead = teammate_manager.get_lead(teammate.team_name)
        if lead is None:
            return

        payload: dict[str, Any] = {
            "type": "idle_notification",
            "from": teammate.agent_name,
            "timestamp": TeamMailbox._now_iso(),
            "idleReason": "available",
        }
        if turn_result is not None:
            summary = TeamMailbox.last_peer_dm_summary(turn_result)
            if summary:
                payload["summary"] = summary
            completed_task_id, completed_status = TeamMailbox.completed_task(turn_result)
            if completed_task_id:
                payload["completedTaskId"] = completed_task_id
            if completed_status:
                payload["completedStatus"] = completed_status
            if isinstance(turn_result.info, AssistantMessage) and turn_result.info.error is not None:
                error_message = getattr(turn_result.info.error, "message", None)
                if isinstance(error_message, str) and error_message.strip():
                    payload["failureReason"] = error_message.strip()

        await InboxStorage.append(
            lead.agent_name,
            teammate.team_name,
            InboxMessage(
                from_agent=teammate.agent_name,
                text=json.dumps(payload, ensure_ascii=False),
                color=teammate.color,
            ),
        )
        await team_message_dispatcher.push_or_resume(
            lead.session_id,
            TeamMessageNotification(
                sender=teammate.agent_name,
                team_name=teammate.team_name,
            ),
        )

    @staticmethod
    async def send_failure_notification(
            session_id: str,
            reason: str,
            *,
            phase: str = "runtime",
    ) -> None:
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None:
            return

        lead = teammate_manager.get_lead(teammate.team_name)
        if lead is None:
            return

        payload = {
            "type": "failure_notification",
            "from": teammate.agent_name,
            "timestamp": TeamMailbox._now_iso(),
            "phase": phase,
            "reason": reason,
        }
        await InboxStorage.append(
            lead.agent_name,
            teammate.team_name,
            InboxMessage(
                from_agent=teammate.agent_name,
                text=json.dumps(payload, ensure_ascii=False),
                color=teammate.color,
                summary=reason.strip() or None,
            ),
        )
        await team_message_dispatcher.push_or_resume(
            lead.session_id,
            TeamMessageNotification(
                sender=teammate.agent_name,
                team_name=teammate.team_name,
            ),
        )

    @staticmethod
    def build_plan_approval_request(
            *,
            from_agent: str,
            plan_file_path: str,
            plan_content: str,
    ) -> tuple[str, str]:
        request_id = uuid.uuid4().hex
        payload = {
            "type": "plan_approval_request",
            "from": from_agent,
            "timestamp": TeamMailbox._now_iso(),
            "planFilePath": plan_file_path,
            "planContent": plan_content,
            "requestId": request_id,
        }
        return json.dumps(payload, ensure_ascii=False), request_id

    @staticmethod
    async def read_plan_file(plan_path: str) -> str:
        async with aiofiles.open(plan_path, "r", encoding="utf-8") as handle:
            return await handle.read()
