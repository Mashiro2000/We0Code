import asyncio
from pathlib import Path
from typing import Any, Literal, Optional

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.agent_manager import agent_manager, BackgroundAgent
from we0_agent.core.background.agent_output import AgentOutputWriter
from we0_agent.core.background.notification import notification_manager, TaskNotification
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.helper.loop_helper import resolve_prompt_parts
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.session import Session

mcp = FastMCP()

_DESCRIPTION_TEMPLATE = """\
Launch a new agent to handle complex, multistep tasks autonomously.

Available agent types and the tools they have access to:
{agents}

When using the Agent tool, you must specify a subagent_type parameter to select which agent type to use.

When to use the Agent tool:
- When you are instructed to execute custom slash commands. Use the Agent tool with the slash command invocation as the entire prompt. The slash command can take arguments. For example: Agent(description="Check the file", prompt="/check-file path/to/file.py")

When NOT to use the Agent tool:
- If you want to read a specific file path, use the Read or Glob tool instead of the Agent tool, to find the match more quickly
- If you are searching for a specific class definition like "class Foo", use the Glob tool instead, to find the match more quickly
- If you are searching for code within a specific file or set of 2-3 files, use the Read tool instead of the Agent tool, to find the match more quickly
- Other tasks that are not related to the agent descriptions above


Usage notes:
1. Launch multiple agents concurrently whenever possible, to maximize performance; to do that, use a single message with multiple tool uses
2. When the agent is done, it will return a single message back to you. The result returned by the agent is not visible to the user. To show the user the result, you should send a text message back to the user with a concise summary of the result. The output includes a task_id you can reuse later to continue the same subagent session.
3. Each agent invocation starts with a fresh context unless you provide task_id to resume the same subagent session (which continues with its previous messages and tool outputs). When starting fresh, your prompt should contain a highly detailed task description for the agent to perform autonomously and you should specify exactly what information the agent should return back to you in its final and only message to you.
4. The agent's outputs should generally be trusted
5. Clearly tell the agent whether you expect it to write code or just to do research (search, file reads, web fetches, etc.), since it is not aware of the user's intent. Tell it how to verify its work if possible (e.g., relevant test commands).
6. If the agent description mentions that it should be used proactively, then you should try your best to use it without the user having to ask for it first. Use your judgement.
7. The optional `model` argument only supports `fast`, `pro`, or `max`. Only pass it when the user explicitly asks to choose a model tier; otherwise omit it.

Example usage (NOTE: The agents below are fictional examples for illustration only - use the actual agents listed above):

<example_agent_descriptions>
"code-reviewer": use this agent after you are done writing a significant piece of code
"greeting-responder": use this agent when to respond to user greetings with a friendly joke
</example_agent_description>

<example>
user: "Please write a function that checks if a number is prime"
assistant: Sure let me write a function that checks if a number is prime
assistant: First let me use the Write tool to write a function that checks if a number is prime
assistant: I'm going to use the Write tool to write the following code:
<code>
function isPrime(n) {{
  if (n <= 1) return false
  for (let i = 2; i * i <= n; i++) {{
    if (n % i === 0) return false
  }}
  return true
}}
</code>
<commentary>
Since a significant piece of code was written and the task was completed, now use the code-reviewer agent to review the code
</commentary>
assistant: Now let me use the code-reviewer agent to review the code
assistant: Uses the Agent tool to launch the code-reviewer agent
</example>

<example>
user: "Hello"
<commentary>
Since the user is greeting, use the greeting-responder agent to respond with a friendly joke
</commentary>
assistant: "I'm going to use the Agent tool to launch the with the greeting-responder agent"
</example>"""


async def build_description(caller_agent: Optional[str] = None) -> str:
    agents = await Agent.list()
    non_primary = [a for a in agents if a.mode != "primary"]

    if caller_agent:
        caller = await Agent.get(caller_agent)
        if caller and caller.permission:
            non_primary = [
                a for a in non_primary
                if PermissionNext.evaluate(
                    Constants.PermissionNames.AGENT, a.name, caller.permission
                ).action != "deny"
            ]

    agents_text = "\n".join(
        f"- {a.name}: {a.description or 'This subagent should only be called manually by the user.'}"
        for a in non_primary
    )
    return _DESCRIPTION_TEMPLATE.replace("{agents}", agents_text)


@mcp.tool(
    name=Constants.ToolNames.AGENT,
    description="Launch a new agent to handle complex, multistep tasks autonomously.",
)
async def agent_tool(
        description: str,
        prompt: str,
        subagent_type: str,
        ctx: ToolContext,
        model: Optional[Literal["fast", "pro", "max"]] = None,
        task_id: Optional[str] = None,
        run_in_background: bool = False,
) -> ToolResult:
    from we0_agent.core.session.prompt import SessionPrompt
    from we0_agent.core.session.helper.loop_helper import PromptInput

    await ctx.tool_ask(
        permission=Constants.PermissionNames.AGENT,
        patterns=[subagent_type],
        always=["*"],
        metadata={
            "description": description,
            "subagent_type": subagent_type,
            "model": model,
        },
    )

    agent_info = await Agent.get(subagent_type)
    if not agent_info:
        raise ValueError(f"Unknown agent type: {subagent_type} is not a valid agent type")

    has_agent_permission = bool(
        agent_info.permission
        and any(
            r.permission == Constants.PermissionNames.AGENT
            for r in agent_info.permission
        )
    )

    session = None
    if task_id:
        session = await Session.get(task_id)

    if session is None:
        permission_rules = [
            PermissionRule(
                permission=Constants.PermissionNames.TODO_WRITE,
                pattern="*",
                action="deny",
            ),
            PermissionRule(
                permission=Constants.PermissionNames.TODO_READ,
                pattern="*",
                action="deny",
            ),
        ]
        if not has_agent_permission:
            permission_rules.append(
                PermissionRule(
                    permission=Constants.PermissionNames.AGENT,
                    pattern="*",
                    action="deny",
                ),
            )

        session = await Session.create(
            parent_id=ctx.tool_session_id,
            title=f"{description} (@{agent_info.name} subagent)",
            permission=permission_rules,
        )

    selected_model: dict[str, str]
    if model:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids(model)
            selected_model = {
                "model_id": model_id,
                "provider_id": provider_id,
            }
        except KeyError as e:
            raise ValueError(f"Unknown model selector: {model!r}. {e}") from e
    elif agent_info.model:
        selected_model = {
            "model_id": agent_info.model.model_id,
            "provider_id": agent_info.model.provider_id,
        }
    else:
        try:
            last_model = await Session.get_last_model(ctx.tool_session_id)
            selected_model = {
                "model_id": last_model.model_id,
                "provider_id": last_model.provider_id,
            }
        except RuntimeError:
            default_model = model_card_manager.default_model_card()
            selected_model = {
                "model_id": default_model.id,
                "provider_id": default_model.provider_id or model_card_manager.default_provider,
            }

    base_metadata = {
        "sessionId": session.id,
        "model": selected_model,
    }
    await ctx.tool_metadata(
        title=description,
        metadata=base_metadata,
    )

    tools_map = {
        Constants.PermissionNames.TODO_WRITE: False,
        Constants.PermissionNames.TODO_READ: False,
    }
    if not has_agent_permission:
        tools_map[Constants.PermissionNames.AGENT] = False

    prompt_input = PromptInput(
        session_id=session.id,
        model=MessageModel(
            model_id=selected_model["model_id"],
            provider_id=selected_model["provider_id"],
        ),
        agent=agent_info.name,
        tools=tools_map,
        parts=await resolve_prompt_parts(prompt),
    )

    if run_in_background:
        # ---- 后台模式: 注册到 AgentManager，立即返回 ----

        async def _on_agent_complete(bg_agent: BackgroundAgent) -> None:
            """后台 agent 完成后 → 路由通知（busy→队列, idle→注入 UserMessage）"""
            duration_ms = int(bg_agent.get_duration() * 1000)
            await notification_manager.push_or_resume(
                parent_session_id=bg_agent.parent_session_id,
                notification=TaskNotification(
                    task_id=bg_agent.id,
                    task_type="background_agent",
                    agent_type=bg_agent.agent_type,
                    description=bg_agent.description,
                    status=bg_agent.status if bg_agent.status in ("completed", "failed", "cancelled") else "failed",
                    result=bg_agent.result,
                    error=bg_agent.error,
                    duration_ms=duration_ms,
                ),
            )

        agent_manager.register(
            agent_id=session.id,
            session_id=session.id,
            parent_session_id=ctx.tool_session_id,
            agent_type=agent_info.name,
            description=description,
            on_complete=_on_agent_complete,
        )

        async def _bg_prompt() -> Any:
            return await SessionPrompt.prompt(prompt_input)

        start_result = await agent_manager.start(session.id, _bg_prompt())
        if not start_result.success:
            raise RuntimeError(start_result.error or "Failed to start background agent")

        output = "\n".join([
            f"task_id: {session.id}",
            f"status: running in background",
            f"agent_type: {agent_info.name}",
            f"description: {description}",
            "",
            "Use TaskOutput tool with this task_id to check status and retrieve results.",
        ])

        logger.info(f"[Agent] background task launched session_id={session.id} agent={agent_info.name}")
        return ToolResult(
            content=[TextContent(type="text", text=output)],
            structured_content={
                "title": description,
                "metadata": {
                    "sessionId": session.id,
                    "model": selected_model,
                    "background": True,
                },
            },
        )

    # ---- 前台模式: 阻塞等待完成 (原有逻辑) ----

    parent_abort = ctx.tool_abort

    async def fg_watch_abort():
        """监听父 session 的 abort 事件，联动取消子 session"""
        await parent_abort.wait()
        SessionPrompt.cancel(session.id)

    fg_output_file = str(
        Path(Constants.PathConstants.OptPutPath) / "agents" / f"{session.id}.output"
    )
    fg_metadata = {
        **base_metadata,
        "detail_kind": "agent",
        "output_file": fg_output_file,
        "agent_type": agent_info.name,
        "tool_use_count": 0,
        "token_count": 0,
    }
    await ctx.tool_metadata(title=description, metadata=fg_metadata)

    def _on_fg_progress(tool_use_count: int, token_count: int) -> None:
        loop = asyncio.get_running_loop()
        loop.create_task(
            ctx.tool_metadata(
                title=description,
                metadata={
                    **fg_metadata,
                    "tool_use_count": tool_use_count,
                    "token_count": token_count,
                },
            )
        )

    fg_writer = AgentOutputWriter(session.id, fg_output_file, on_progress=_on_fg_progress)
    fg_writer.start()

    fg_abort_task = asyncio.create_task(fg_watch_abort())
    try:
        result = await SessionPrompt.prompt(prompt_input)
    finally:
        fg_abort_task.cancel()
        fg_writer.stop()
        await fg_writer.flush()

    text = ""
    if result and result.parts:
        for p in reversed(result.parts):
            if isinstance(p, TextPart) and p.text:
                text = p.text
                break

    output = "\n".join([
        f"task_id: {session.id} (for resuming to continue this task if needed)",
        "",
        "<task_result>",
        text,
        "</task_result>",
    ])

    logger.info(f"[Agent] task completed session_id={session.id} agent={agent_info.name}")
    return ToolResult(
        content=[TextContent(type="text", text=output)],
        structured_content={
            "title": description,
            "metadata": {
                "sessionId": session.id,
                "model": selected_model,
            },
        },
    )
