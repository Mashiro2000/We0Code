from __future__ import annotations

from typing import Any

import acp
from acp.schema import PermissionOption

from we0_agent.acp.helpers import tool_content_items, tool_kind
from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.core.permission.permission import PermissionNext


def build_permission_options() -> list[PermissionOption]:
    return [
        PermissionOption(kind="allow_once", name="Allow once", option_id="once"),
        PermissionOption(
            kind="allow_always",
            name="Always allow in this project",
            option_id="always",
        ),
        PermissionOption(kind="reject_once", name="Reject", option_id="reject"),
    ]


def build_plan_exit_permission_options() -> list[PermissionOption]:
    return [
        PermissionOption(
            kind="allow_always",
            name="Yes, and bypass permissions",
            option_id="bypassPermissions",
        ),
        PermissionOption(
            kind="allow_always",
            name="Yes, and auto-accept edits",
            option_id="acceptEdits",
        ),
        PermissionOption(
            kind="allow_once",
            name="Yes, and manually approve edits",
            option_id="default",
        ),
        PermissionOption(
            kind="reject_once",
            name="No, keep planning",
            option_id="plan",
        ),
    ]


def build_permission_tool_call(payload: PermissionAskedPayload) -> Any:
    if payload.permission == Constants.PermissionNames.PLAN_EXIT:
        return acp.update_tool_call(
            tool_call_id=payload.tool.call_id if payload.tool else payload.id,
            title="Ready to code?",
            kind="switch_mode",
            status="pending",
            content=tool_content_items(
                None,
                metadata=payload.metadata,
                tool_name=Constants.ToolNames.EXIT_PLAN_MODE,
            ),
            raw_input={
                "permission": payload.permission,
                "patterns": payload.patterns,
                "metadata": payload.metadata,
            },
        )

    return acp.update_tool_call(
        tool_call_id=payload.tool.call_id if payload.tool else payload.id,
        title=payload.message or f"{payload.permission}: {', '.join(payload.patterns) if payload.patterns else '*'}",
        kind=tool_kind(str(payload.permission)),
        status="pending",
        content=tool_content_items(
            None,
            metadata=payload.metadata,
            tool_name=str(payload.permission),
        ),
        raw_input={
            "permission": payload.permission,
            "patterns": payload.patterns,
            "metadata": payload.metadata,
        },
    )


async def apply_permission_response(request_id: str, response: Any) -> None:
    outcome = getattr(response, "outcome", None)
    if getattr(outcome, "outcome", None) == "cancelled":
        await PermissionNext.reply(request_id, "reject")
        return

    option_id = getattr(outcome, "option_id", None)
    if option_id == "always":
        await PermissionNext.reply(request_id, "always")
        return
    if option_id == "once":
        await PermissionNext.reply(request_id, "once")
        return
    await PermissionNext.reply(request_id, "reject")
