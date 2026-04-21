"""SendMessage builtin MCP 工具."""
import json
import uuid
from datetime import datetime, timezone
from textwrap import dedent
from typing import Any, Literal, Optional, Union

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
from we0_agent.core.team.dispatcher import TeamMessageNotification, team_message_dispatcher
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import teammate_manager

mcp = FastMCP()


async def _team_member_names(team_name: str) -> set[str]:
    config = await TeamConfigStore.read(team_name)
    if config is None:
        raise ToolError(f"Team config not found for '{team_name}'")
    return {member.name for member in config.members}


class ShutdownRequest(BaseModel):
    type: Literal["shutdown_request"]
    reason: Optional[str] = None


class ShutdownResponse(BaseModel):
    type: Literal["shutdown_response"]
    request_id: str
    approve: bool
    reason: Optional[str] = None


class PlanApprovalResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: Literal["plan_approval_response"]
    request_id: str
    approve: bool
    feedback: Optional[str] = None
    permission_mode: Optional[str] = Field(default=None, alias="permissionMode")


class ModeSetRequest(BaseModel):
    type: Literal["mode_set_request"]
    mode: str


class TeamPermissionRuleEntry(BaseModel):
    toolName: str
    ruleContent: Optional[str] = None


class TeamPermissionSetModeUpdate(BaseModel):
    type: Literal["setMode"]
    mode: str


class TeamPermissionRulesUpdate(BaseModel):
    type: Literal["addRules", "replaceRules", "removeRules"]
    rules: list[TeamPermissionRuleEntry]
    behavior: Optional[Literal["allow", "deny", "ask"]] = None


class TeamPermissionUpdate(BaseModel):
    type: Literal["team_permission_update"]
    updates: list[dict[str, Any]]

    @staticmethod
    def _validate_update(update: dict[str, Any]) -> None:
        update_type = update.get("type")
        if update_type == "setMode":
            TeamPermissionSetModeUpdate.model_validate(update)
            return

        parsed = TeamPermissionRulesUpdate.model_validate(update)
        if parsed.type in {"addRules", "replaceRules"} and parsed.behavior is None:
            raise ValueError(f"{parsed.type} requires behavior")

    @classmethod
    def model_validate(cls, obj: Any, *args: Any, **kwargs: Any) -> "TeamPermissionUpdate":
        parsed = super().model_validate(obj, *args, **kwargs)
        for update in parsed.updates:
            if not isinstance(update, dict):
                raise ValueError("updates entries must be objects")
            cls._validate_update(update)
        return parsed


_DESCRIPTION = dedent("""\
# SendMessageTool

Send messages to agent teammates and handle protocol requests/responses in a team.

## Schema

Every call has three fields:

- **to**: The recipient address (string, required)
- **message**: The message content — either a plain string or a structured protocol object (required)
- **summary**: A 5-10 word preview shown in the UI

## Addressing (`to`)

There is one team per session. Addressing is by member name:

| Address | Meaning |
|---------|---------|
| `"researcher"` | Direct message to the teammate named "researcher" |
| `"*"` | Broadcast to all teammates (except yourself) |

Structured protocol messages (shutdown, plan approval) cannot be broadcast — they require a specific recipient name.

## Plain Text Messages

Send a message to a **single specific teammate**:

```json
{
  "to": "researcher",
  "message": "Start working on task #1",
  "summary": "Assign task #1 to researcher"
}
```

**IMPORTANT for teammates**: Your plain text output is NOT visible to the team lead or other teammates. To communicate with anyone on your team, you **MUST** use this tool. Just typing a response or acknowledgment in text is not enough.

## Broadcast to All Teammates (USE SPARINGLY)

Send the **same message to everyone** on the team at once:

```json
{
  "to": "*",
  "message": "Critical blocking issue found — stop all work",
  "summary": "Critical blocking issue found"
}
```

**WARNING: Broadcasting is expensive.** Each broadcast sends a separate message to every teammate. Costs scale linearly with team size.

**CRITICAL: Use broadcast only when absolutely necessary.** Valid use cases:
- Critical issues requiring immediate team-wide attention
- Major announcements that genuinely affect every teammate equally

**Default to direct messages.** Use a specific `to` name for responding to one teammate, normal back-and-forth, or anything that doesn't require everyone's attention.

## Structured Protocol Messages

### Shutdown Request

Ask a teammate to gracefully shut down:

```json
{
  "to": "researcher",
  "message": {
    "type": "shutdown_request",
    "reason": "Task complete, wrapping up the session"
  }
}
```

The teammate will receive a shutdown request and can either approve (exit) or reject (continue working).

### Shutdown Response

When you receive a shutdown request as a JSON message with `type: "shutdown_request"`, you **MUST** respond to approve or reject it. Do NOT just acknowledge in text — call this tool.

**Approve:**
```json
{
  "to": "team-lead",
  "message": {
    "type": "shutdown_response",
    "request_id": "abc-123",
    "approve": true
  }
}
```

Extract `requestId` from the incoming JSON and pass it as `request_id`. This sends confirmation to the leader and terminates your process.

**Reject:**
```json
{
  "to": "team-lead",
  "message": {
    "type": "shutdown_response",
    "request_id": "abc-123",
    "approve": false,
    "reason": "Still working on task #3, need 5 more minutes"
  }
}
```

### Plan Approval Response

When a teammate with `plan_mode_required` calls ExitPlanMode, they send you a plan approval request as a JSON message with `type: "plan_approval_request"`.

**Approve:**
```json
{
  "to": "researcher",
  "message": {
    "type": "plan_approval_response",
    "request_id": "abc-123",
    "approve": true
  }
}
```

After approval, the teammate will automatically exit plan mode and can proceed with implementation.

**Reject:**
```json
{
  "to": "researcher",
  "message": {
    "type": "plan_approval_response",
    "request_id": "abc-123",
    "approve": false,
    "feedback": "Please add error handling for the API calls"
  }
}
```

The teammate will receive the rejection with your feedback and can revise their plan.

## Important Notes

- Messages from teammates are automatically delivered to you. You do NOT need to manually check your inbox.
- When reporting on teammate messages, you do NOT need to quote the original message — it's already rendered to the user.
- **IMPORTANT**: Always refer to teammates by their NAME (e.g., "team-lead", "researcher"), never by UUID.
- Do NOT send structured JSON status messages. Use TaskUpdate to mark tasks completed and the system will automatically send idle notifications when you stop.
""").strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_protocol_message(
        *,
        from_agent: str,
        sender_session_id: str,
        message: dict[str, Any],
) -> tuple[str, str | None]:
    timestamp = _now_iso()
    message_type = message.get("type")

    if message_type == "shutdown_request":
        payload = ShutdownRequest.model_validate(message)
        request_id = uuid.uuid4().hex
        return json.dumps(
            {
                "type": "shutdown_request",
                "requestId": request_id,
                "from": from_agent,
                "reason": payload.reason,
                "timestamp": timestamp,
            },
            ensure_ascii=False,
        ), request_id

    if message_type == "shutdown_response":
        payload = ShutdownResponse.model_validate(message)
        if payload.approve:
            teammate_manager.request_stop(sender_session_id)
            return json.dumps(
                {
                    "type": "shutdown_approved",
                    "requestId": payload.request_id,
                    "from": from_agent,
                    "timestamp": timestamp,
                },
                ensure_ascii=False,
            ), payload.request_id
        return json.dumps(
            {
                "type": "shutdown_rejected",
                "requestId": payload.request_id,
                "from": from_agent,
                "reason": payload.reason,
                "timestamp": timestamp,
            },
            ensure_ascii=False,
        ), payload.request_id

    if message_type == "plan_approval_response":
        payload = PlanApprovalResponse.model_validate(message)
        body = {
            "type": "plan_approval_response",
            "requestId": payload.request_id,
            "approved": payload.approve,
            "timestamp": timestamp,
        }
        if payload.feedback:
            body["feedback"] = payload.feedback
        if payload.permission_mode:
            body["permissionMode"] = payload.permission_mode
        return json.dumps(body, ensure_ascii=False), payload.request_id

    if message_type == "mode_set_request":
        payload = ModeSetRequest.model_validate(message)
        return json.dumps(
            {
                "type": "mode_set_request",
                "from": from_agent,
                "mode": payload.mode,
                "timestamp": timestamp,
            },
            ensure_ascii=False,
        ), None

    if message_type == "team_permission_update":
        payload = TeamPermissionUpdate.model_validate(message)
        return json.dumps(
            {
                "type": "team_permission_update",
                "from": from_agent,
                "updates": payload.updates,
                "timestamp": timestamp,
            },
            ensure_ascii=False,
        ), None

    raise ToolError(f"Unsupported structured message type: {message_type!r}")


@mcp.tool(name=Constants.ToolNames.SEND_MESSAGE, description=_DESCRIPTION)
async def send_message(
        ctx: ToolContext,
        to: str,
        message: Union[str, dict],
        summary: Optional[str] = None,
) -> ToolResult:
    normalized_to = to.strip()
    if not normalized_to:
        raise ToolError("to must not be empty")
    if "@" in normalized_to:
        raise ToolError('to must be a bare teammate name or "*"')

    await ctx.tool_ask(
        permission=Constants.PermissionNames.SEND_MESSAGE,
        patterns=[normalized_to],
        always=[normalized_to],
    )

    info = teammate_manager.get_by_session(ctx.tool_session_id)
    if info is None:
        raise ToolError("Not registered in a team. SendMessage requires a team session.")

    team_name = info.team_name
    from_agent = info.agent_name
    from_color = info.color
    is_broadcast = normalized_to == "*"
    if is_broadcast and isinstance(message, dict):
        raise ToolError('structured messages cannot be broadcast (to: "*")')
    if isinstance(message, str) and not (summary or "").strip():
        raise ToolError("summary is required when message is a string")
    if isinstance(message, dict):
        message_type = str(message.get("type") or "").strip()
        if message.get("type") == "shutdown_response" and normalized_to != "team-lead":
            raise ToolError('shutdown_response must be sent to "team-lead"')
        if (
                message.get("type") == "shutdown_response"
                and not bool(message.get("approve"))
                and not str(message.get("reason") or "").strip()
        ):
            raise ToolError("reason is required when rejecting a shutdown request")
        if message_type in {"mode_set_request", "team_permission_update"}:
            if not info.is_lead:
                raise ToolError(f'{message_type} can only be sent by "team-lead"')
            if normalized_to == "team-lead":
                raise ToolError(f'{message_type} must target a teammate, not "team-lead"')
        if message_type == "plan_approval_response" and not info.is_lead:
            raise ToolError('plan_approval_response can only be sent by "team-lead"')

    if isinstance(message, str):
        text = message
        request_id = None
    else:
        text, request_id = _serialize_protocol_message(
            from_agent=from_agent,
            sender_session_id=ctx.tool_session_id,
            message=message,
        )

    if is_broadcast:
        member_names = await _team_member_names(team_name)
        recipients = sorted(name for name in member_names if name != from_agent)
        if not recipients:
            raise ToolError(f"No team members to broadcast to in team '{team_name}'.")
    else:
        member_names = await _team_member_names(team_name)
        if normalized_to not in member_names:
            raise ToolError(
                f"Unknown teammate '{normalized_to}' in team '{team_name}'. "
                "Read the team config and use an exact member name."
            )
        recipients = [normalized_to]

    timestamp = _now_iso()
    sent_to: list[str] = []
    last_message_id: str | None = None

    for recipient in recipients:
        inbox_msg = InboxMessage(
            id=uuid.uuid4().hex,
            from_agent=from_agent,
            text=text,
            timestamp=timestamp,
            color=from_color,
            summary=summary.strip() if isinstance(message, str) and summary else None,
        )
        last_message_id = inbox_msg.id
        await InboxStorage.append(recipient, team_name, inbox_msg)
        recipient_info = teammate_manager.get_by_name(team_name, recipient)
        if recipient_info is not None:
            if recipient_info.is_lead:
                # Team lead runs on the main SessionPrompt loop, so inbox delivery must
                # create a fresh turn when they are idle.
                await team_message_dispatcher.push_or_resume(
                    recipient_info.session_id,
                    TeamMessageNotification(
                        sender=from_agent,
                        team_name=team_name,
                    ),
                )
            else:
                # In-process teammates have their own mailbox loop; wake that loop
                # directly instead of injecting a competing SessionPrompt turn.
                teammate_manager.notify_message(recipient_info.session_id)
        sent_to.append(recipient)

    await ctx.tool_metadata(title=f"Message sent to {', '.join(sent_to)}")

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=json.dumps(
                    {
                        "success": True,
                        "message": f"Message sent to {', '.join(sent_to)}.",
                        "request_id": request_id or last_message_id,
                        "target": normalized_to,
                    },
                    ensure_ascii=False,
                ),
            )
        ],
        structured_content={
            "success": True,
            "message": f"Message sent to {', '.join(sent_to)}.",
            "request_id": request_id or last_message_id,
            "target": normalized_to,
        },
    )
