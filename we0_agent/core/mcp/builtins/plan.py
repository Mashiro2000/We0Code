from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    TextPart,
    TimeCreated,
    UserMessage,
)
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session

mcp = FastMCP()

_ENTER_DESCRIPTION = dedent("""\
Use this tool to suggest switching to plan agent when the user's request would benefit from planning before implementation.

If they explicitly mention wanting to create a plan ALWAYS call this tool first.

This tool will ask the user if they want to switch to plan agent.

Call this tool when:
- The user's request is complex and would benefit from planning first
- You want to research and design before making changes
- The task involves multiple files or significant architectural decisions

Do NOT call this tool:
- For simple, straightforward tasks
- When the user explicitly wants immediate implementation""").strip()

_EXIT_DESCRIPTION = dedent("""\
Use this tool when you have completed the planning phase and are ready to exit plan agent.

This tool will ask the user if they want to switch to build agent to start implementing the plan.

Call this tool:
- After you have written a complete plan to the plan file
- After you have clarified any questions with the user
- When you are confident the plan is ready for implementation

Do NOT call this tool:
- Before you have created or finalized the plan
- If you still have unanswered questions about the implementation
- If the user has indicated they want to continue planning""").strip()


# ---------------------------------------------------------------------------
# PlanEnterTool
# ---------------------------------------------------------------------------

@mcp.tool(name=Constants.ToolNames.ENTER_PLAN_MODE, description=_ENTER_DESCRIPTION)
async def plan_enter(ctx: ToolContext) -> ToolResult:
    await ctx.tool_ask(
        permission=Constants.PermissionNames.PLAN_ENTER,
        patterns=[Constants.PermissionNames.ALL],
        always=[Constants.PermissionNames.ALL],
    )

    session = await Session.get(ctx.tool_session_id)
    if session is None:
        raise RuntimeError(f"Session not found: {ctx.tool_session_id}")
    plan = Instance.display_path(Session.plan(session))


    # 创建 synthetic UserMessage 切换到 plan agent
    model = await Session.get_last_model(ctx.tool_session_id)
    msg_id = ascending_id("message")

    user_msg = UserMessage(
        id=msg_id,
        session_id=ctx.tool_session_id,
        time=TimeCreated(created=_now()),
        agent="plan",
        model=model,
    )
    await Session.update_message(user_msg)
    await Session.update_part(TextPart(
        id=ascending_id("part"),
        message_id=msg_id,
        session_id=ctx.tool_session_id,
        text="User has requested to enter plan mode. Switch to plan mode and begin planning.",
        synthetic=True,
    ))

    await ctx.tool_metadata(title="Switching to plan agent")
    logger.info(f"[PlanEnter] Switching to plan agent, plan file: {plan}")
    return ToolResult(
        content=[TextContent(type="text", text=(
            f"User confirmed to switch to plan mode. A new message has been created "
            f"to switch you to plan mode. The plan file will be at {plan}. Begin planning."
        ))],
        structured_content={
            "title": "Switching to plan agent",
            "metadata": {},
        },
    )


# ---------------------------------------------------------------------------
# PlanExitTool
# ---------------------------------------------------------------------------

@mcp.tool(name=Constants.ToolNames.EXIT_PLAN_MODE, description=_EXIT_DESCRIPTION)
async def plan_exit(ctx: ToolContext) -> ToolResult:
    await ctx.tool_ask(
        permission=Constants.PermissionNames.PLAN_EXIT,
        patterns=[Constants.PermissionNames.ALL],
        always=[Constants.PermissionNames.ALL],
    )

    session = await Session.get(ctx.tool_session_id)
    if session is None:
        raise RuntimeError(f"Session not found: {ctx.tool_session_id}")
    plan = Instance.display_path(Session.plan(session))

    # 创建 synthetic UserMessage 切换到 build agent
    model = await Session.get_last_model(ctx.tool_session_id)
    msg_id = ascending_id("message")

    user_msg = UserMessage(
        id=msg_id,
        session_id=ctx.tool_session_id,
        time=TimeCreated(created=_now()),
        agent="build",
        model=model,
    )
    await Session.update_message(user_msg)
    await Session.update_part(TextPart(
        id=ascending_id("part"),
        message_id=msg_id,
        session_id=ctx.tool_session_id,
        text=f"The plan at {plan} has been approved, you can now edit files. Execute the plan",
        synthetic=True,
    ))

    await ctx.tool_metadata(title="Switching to build agent")
    logger.info(f"[PlanExit] Switching to build agent, plan file: {plan}")
    return ToolResult(
        content=[TextContent(type="text", text=(
            "User approved switching to build agent. Wait for further instructions."
        ))],
        structured_content={
            "title": "Switching to build agent",
            "metadata": {},
        },
    )
