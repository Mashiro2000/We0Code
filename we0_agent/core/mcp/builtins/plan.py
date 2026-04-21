from pathlib import Path
from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import AgentRuntimeModeChangedPayload
from we0_agent.common.domain.entities.question import QuestionInfo, QuestionOption
from we0_agent.common.exceptions.exceptions import QuestionRejectedError
from we0_agent.core.bus.runtime_events import RuntimeEventPublisher
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.project.instance import Instance
from we0_agent.core.question.question import Question
from we0_agent.core.session.message import (
    TextPart,
    TimeCreated,
    UserMessage,
)
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.teammate_manager import teammate_manager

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
        patterns=[Constants.ToolNames.ENTER_PLAN_MODE],
        always=[Constants.ToolNames.ENTER_PLAN_MODE],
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
    teammate = teammate_manager.get_teammate(ctx.tool_session_id)
    await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
        AgentRuntimeModeChangedPayload(
            session_id=ctx.tool_session_id,
            parent_session_id=teammate.lead_session_id if teammate is not None else None,
            mode="plan",
            agent="plan",
            trigger="plan_enter",
            team_name=teammate.team_name if teammate is not None else teammate_manager.team_name_for_session(
                ctx.tool_session_id),
            teammate_name=teammate.agent_name if teammate is not None else None,
        )
    )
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
    session = await Session.get(ctx.tool_session_id)
    if session is None:
        raise RuntimeError(f"Session not found: {ctx.tool_session_id}")
    plan = Instance.display_path(Session.plan(session))
    teammate = teammate_manager.get_teammate(ctx.tool_session_id)

    if teammate and teammate.plan_mode_required:
        lead = teammate_manager.get_lead(teammate.team_name)
        if lead is None:
            raise ToolError(f"Team lead not found for team '{teammate.team_name}'")

        plan_path = Session.plan(session)
        if not Path(plan_path).exists():
            raise ToolError(f"Plan file not found: {plan_path}")

        plan_content = await TeamMailbox.read_plan_file(plan_path)
        request_id = ascending_id("plan-approval")
        try:
            answers = await Question.ask(
                session_id=lead.session_id,
                questions=[
                    QuestionInfo(
                        header="Plan review",
                        question=f"Approve @{teammate.agent_name}'s plan and switch them to build mode?",
                        options=[
                            QuestionOption(
                                label="Approve",
                                description="Switch to build mode and start implementing the approved plan.",
                                preview=plan_content.strip() or None,
                            ),
                            QuestionOption(
                                label="Reject",
                                description="Stay in plan mode and revise the plan before coding.",
                            ),
                        ],
                    )
                ],
                metadata={
                    "requesting_agent_name": teammate.agent_name,
                    "requesting_agent_color": teammate.color or "",
                    "team_name": teammate.team_name,
                    "plan_approval_request_id": request_id,
                    "plan_file_path": plan_path,
                    "plan_request_kind": "teammate_plan_approval",
                },
            )
        except QuestionRejectedError:
            answers = []

        approved = bool(answers and answers[0] and answers[0][0] == "Approve")
        if approved:
            next_rules = TeamMailbox.build_permission_rules_for_plan_approval(None)
            await Session.set_runtime_permission(ctx.tool_session_id, next_rules)
            await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
                AgentRuntimeModeChangedPayload(
                    session_id=ctx.tool_session_id,
                    parent_session_id=teammate.lead_session_id,
                    mode="build",
                    agent="build",
                    trigger="plan_approval_response",
                    team_name=teammate.team_name,
                    teammate_name=teammate.agent_name,
                    request_id=request_id,
                )
            )
            await ctx.tool_metadata(title="Plan approved")
            logger.info(
                "[PlanExit] teammate={} approved via bubbled question owner team={} request_id={}",
                teammate.agent_name,
                teammate.team_name,
                request_id,
            )
            return ToolResult(
                content=[TextContent(type="text", text=(
                    "Plan approved. Switching to build mode and continuing implementation."
                ))],
                structured_content={
                    "title": "Plan approved",
                    "metadata": {
                        "requestId": request_id,
                        "teamName": teammate.team_name,
                        "planFilePath": Instance.display_path(plan_path),
                    },
                },
            )

        next_rules = TeamMailbox.build_plan_mode_permission_rules()
        await Session.set_runtime_permission(ctx.tool_session_id, next_rules)
        await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
            AgentRuntimeModeChangedPayload(
                session_id=ctx.tool_session_id,
                parent_session_id=teammate.lead_session_id,
                mode="plan",
                agent="plan",
                trigger="plan_approval_response",
                team_name=teammate.team_name,
                teammate_name=teammate.agent_name,
                request_id=request_id,
            )
        )
        await ctx.tool_metadata(title="Plan approval rejected")
        logger.info(
            "[PlanExit] teammate={} rejected via bubbled question owner team={} request_id={}",
            teammate.agent_name,
            teammate.team_name,
            request_id,
        )
        return ToolResult(
            content=[TextContent(type="text", text=(
                "Plan approval rejected. Stay in plan mode and revise the plan."
            ))],
            structured_content={
                "title": "Plan approval rejected",
                "metadata": {
                    "requestId": request_id,
                    "teamName": teammate.team_name,
                    "planFilePath": Instance.display_path(plan_path),
                },
            },
        )

    await ctx.tool_ask(
        permission=Constants.PermissionNames.PLAN_EXIT,
        patterns=[Constants.ToolNames.EXIT_PLAN_MODE],
        always=[Constants.ToolNames.EXIT_PLAN_MODE],
    )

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
    await RuntimeEventPublisher.publish_agent_runtime_mode_changed(
        AgentRuntimeModeChangedPayload(
            session_id=ctx.tool_session_id,
            parent_session_id=teammate.lead_session_id if teammate is not None else None,
            mode="build",
            agent="build",
            trigger="plan_exit",
            team_name=teammate.team_name if teammate is not None else teammate_manager.team_name_for_session(
                ctx.tool_session_id),
            teammate_name=teammate.agent_name if teammate is not None else None,
        )
    )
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
