import asyncio
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeClosedPayload,
    AgentRuntimeSpawnedPayload,
)
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.agent.agent import Agent
from we0_agent.core.background.agent_manager import agent_manager, BackgroundAgent
from we0_agent.core.background.agent_output import AgentOutputWriter
from we0_agent.core.background.notification import notification_manager, TaskNotification
from we0_agent.core.bus.runtime_events import RuntimeEventPublisher
from we0_agent.core.mcp.builtins.utils.result_format import build_agent_result
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.mcp.models import SessionToolOverlay
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import AssistantMessage, MessageModel, TextPart
from we0_agent.core.session.message_access import TokenUsageReader
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.session.session import Session
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.runtime import TeamRuntimeMember, TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_loop import TeammateLoopConfig
from we0_agent.core.team.teammate_manager import teammate_manager

mcp = FastMCP()

_TEAMMATE_STARTUP_GRACE_SECONDS = 0.2

# 子 agent 和 teammate 禁止使用的工具集合
_CHILD_RESTRICTED_TOOL_NAMES: frozenset[str] = frozenset({
    Constants.ToolNames.TEAM_CREATE,
    Constants.ToolNames.TEAM_DELETE,
    Constants.ToolNames.AGENT,
})

_DESCRIPTION_TEMPLATE = """\
Launch a new agent to handle complex, multistep tasks autonomously.

Available agent types and the tools they have access to:
{agents}

When using the Agent tool, you must specify a subagent_type parameter to select which agent type to use.

To launch a persistent teammate in a team, pass `name`. If `team_name` is omitted, the current team
context is used. In teammate mode, `subagent_type` is not required and the session becomes a full
team agent instead of a one-shot subagent. Do not pass `subagent_type` in teammate mode. You can
also set `mode="plan"` to start the teammate in plan mode before implementation.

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


async def resolve_prompt_parts(template: str):
    from we0_agent.core.session.helper.loop_helper import resolve_prompt_parts as _resolve_prompt_parts

    return await _resolve_prompt_parts(template)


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


async def _select_model(
        *,
        requested_model: Optional[Literal["fast", "pro", "max"]],
        parent_session_id: str,
        agent_info: Optional[Any] = None,
) -> dict[str, str]:
    if requested_model:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids(requested_model)
            return {
                "model_id": model_id,
                "provider_id": provider_id,
            }
        except KeyError as e:
            raise ValueError(f"Unknown model selector: {requested_model!r}. {e}") from e

    if agent_info and agent_info.model:
        return {
            "model_id": agent_info.model.model_id,
            "provider_id": agent_info.model.provider_id,
        }

    try:
        last_model = await Session.get_last_model(parent_session_id)
        return {
            "model_id": last_model.model_id,
            "provider_id": last_model.provider_id,
        }
    except RuntimeError:
        default_model = model_card_manager.default_model_card()
        return {
            "model_id": default_model.id,
            "provider_id": default_model.provider_id or model_card_manager.default_provider,
        }


async def _resolve_subagent_type(
        *,
        subagent_type: Optional[str],
        task_id: Optional[str],
) -> tuple[Optional[str], Any]:
    session = await Session.get(task_id) if task_id else None
    effective_subagent_type = (subagent_type or "").strip() or None

    if session is not None and effective_subagent_type is None:
        effective_subagent_type = await Session.get_last_user_agent(session.id)

    return effective_subagent_type, session


async def _await_teammate_startup(
        *,
        teammate_name: str,
        team_name: str,
        startup_barrier: asyncio.Future[None],
        loop_task: asyncio.Task[None],
) -> None:
    try:
        await asyncio.wait_for(
            asyncio.shield(startup_barrier),
            timeout=_TEAMMATE_STARTUP_GRACE_SECONDS,
        )
    except asyncio.TimeoutError:
        if loop_task.done():
            await asyncio.gather(loop_task, return_exceptions=True)
            raise ToolError(
                f"Failed to start teammate '{teammate_name}' in team '{team_name}': "
                "the teammate exited during startup"
            )
        return
    except Exception as exc:
        await asyncio.gather(loop_task, return_exceptions=True)
        reason = str(exc).strip() or exc.__class__.__name__
        raise ToolError(
            f"Failed to start teammate '{teammate_name}' in team '{team_name}': {reason}"
        ) from exc


@mcp.tool(
    name=Constants.ToolNames.AGENT,
    description="Launch a new agent to handle complex, multistep tasks autonomously.",
)
async def agent_tool(
        description: str,
        prompt: str,
        ctx: ToolContext,
        subagent_type: Optional[str] = None,
        model: Optional[Literal["fast", "pro", "max"]] = None,
        task_id: Optional[str] = None,
        run_in_background: bool = False,
        name: Optional[str] = None,
        team_name: Optional[str] = None,
        mode: Optional[Literal["default", "plan"]] = None,
        plan_mode_required: bool = False,
        color: Optional[str] = None,
) -> ToolResult:
    from we0_agent.core.session.prompt import SessionPrompt
    from we0_agent.core.session.helper.loop_helper import PromptInput, resolve_prompt_parts

    current_team = teammate_manager.get_by_session(ctx.tool_session_id)
    decision = await RuntimeGate.main_agent_only_decision(
        ctx.tool_session_id,
        action="The Agent tool",
    )
    if decision is not None:
        raise ToolError(decision.message)
    effective_team_name_input = team_name
    if name and not effective_team_name_input and current_team is not None:
        effective_team_name_input = current_team.team_name

    is_teammate_mode = bool(name and effective_team_name_input)
    if team_name is not None and not name:
        raise ToolError("team_name requires name")
    if mode is not None and not is_teammate_mode:
        raise ToolError(
            "mode is only supported when spawning a teammate with name "
            "and an explicit or inherited team_name"
        )

    if is_teammate_mode:
        if subagent_type is not None:
            raise ToolError(
                "subagent_type is not supported when spawning a teammate. "
                'Omit "subagent_type" and use teammate mode with "name" and "team_name" only.'
            )
        effective_plan_mode_required = plan_mode_required
        if mode == "plan":
            effective_plan_mode_required = True
        elif mode == "default" and plan_mode_required:
            raise ToolError('mode="default" conflicts with plan_mode_required=True')

        teammate_name = (name or "").strip()
        normalized_team_name = TeamConfigStore.normalize_team_name(effective_team_name_input or "")
        if not teammate_name:
            raise ToolError("name must not be empty")
        if teammate_name in {"*", "team-lead"}:
            raise ToolError('name must be a unique teammate name, not "*" or "team-lead"')
        if "@" in teammate_name:
            raise ToolError('name must not contain "@"')
        if not normalized_team_name:
            raise ToolError("team_name must not be empty")
        if task_id is not None:
            raise ToolError("task_id resume is not supported for teammate sessions")
        if run_in_background:
            logger.debug(
                "[Agent] ignoring run_in_background=True for teammate spawn {}@{}; "
                "teammates are already persistent background sessions",
                teammate_name,
                normalized_team_name,
            )

        await ctx.tool_ask(
            permission=Constants.PermissionNames.AGENT,
            patterns=[teammate_name],
            always=[teammate_name],
            metadata={
                "description": description,
                "name": teammate_name,
                "team_name": normalized_team_name,
                "mode": mode,
                "plan_mode_required": effective_plan_mode_required,
                "model": model,
            },
        )

        if current_team is None:
            raise ToolError("Current session is not registered in a team")
        if current_team.team_name != normalized_team_name:
            raise ToolError(
                f"Current session belongs to team '{current_team.team_name}', not '{normalized_team_name}'"
            )
        if not current_team.is_lead:
            raise ToolError(
                "Teammates cannot spawn other teammates — the team roster is flat. "
                'To spawn a subagent instead, omit the "name" parameter.'
            )
        if await TeamConfigStore.read(normalized_team_name) is None:
            raise ToolError(f"Team config not found for '{normalized_team_name}'")
        if teammate_manager.get_by_name(normalized_team_name, teammate_name) is not None:
            raise ToolError(f"Teammate '{teammate_name}' already exists in team '{normalized_team_name}'")

        selected_model = await _select_model(
            requested_model=model,
            parent_session_id=ctx.tool_session_id,
        )

        initial_permission_rules = TeamMailbox.build_ask_permission_rules(
            TeamMailbox.build_plan_mode_permission_rules()
            if effective_plan_mode_required
            else TeamMailbox.build_bypass_permission_rules()
        )
        # Teammate 禁止 Agent / Team* 工具
        initial_permission_rules.extend([
            PermissionRule(permission=Constants.PermissionNames.AGENT, pattern="*", action="deny"),
            PermissionRule(permission=Constants.PermissionNames.TEAM, pattern="*", action="deny"),
        ])

        session = await Session.create(
            parent_id=ctx.tool_session_id,
            title=f"{description} ({teammate_name}@{normalized_team_name} teammate)",
        )
        # Schema 级隐藏：teammate 看不到 Agent / Team* 工具
        MCPServerManager.set_session_overlay(session.id, SessionToolOverlay(
            shadowed_tool_names=set(_CHILD_RESTRICTED_TOOL_NAMES),
        ))
        await Session.set_runtime_permission(
            session.id,
            initial_permission_rules,
        )

        try:
            teammate_manager.register(
                session_id=session.id,
                team_name=normalized_team_name,
                agent_name=teammate_name,
                color=color,
                plan_mode_required=effective_plan_mode_required,
            )
            await TeamConfigStore.upsert_member(
                team_name=normalized_team_name,
                agent_name=teammate_name,
                agent_type="teammate",
                color=color,
            )
            await TeamRuntimeStore.upsert_teammate(
                normalized_team_name,
                TeamRuntimeMember(
                    session_id=session.id,
                    agent_name=teammate_name,
                    color=color,
                    plan_mode_required=effective_plan_mode_required,
                    initial_prompt=prompt,
                    initial_agent="plan" if effective_plan_mode_required else "build",
                    model_id=selected_model["model_id"],
                    provider_id=selected_model["provider_id"],
                    mode=ctx.tool_mode,
                    source=ctx.tool_source,
                    user_id=ctx.tool_user_id,
                ),
            )

            startup_barrier: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            config = TeammateLoopConfig(
                session_id=session.id,
                team_name=normalized_team_name,
                agent_name=teammate_name,
                initial_prompt=prompt,
                initial_agent="plan" if effective_plan_mode_required else "build",
                initial_model=MessageModel(
                    model_id=selected_model["model_id"],
                    provider_id=selected_model["provider_id"],
                ),
                mode=ctx.tool_mode,
                source=ctx.tool_source,
                user_id=ctx.tool_user_id,
                startup_barrier=startup_barrier,
            )
            await teammate_manager.start_task(
                parent_session_id=ctx.tool_session_id,
                description=description,
                config=config,
            )
            loop_task = teammate_manager.get_loop_task(session.id)
            if loop_task is None:
                raise RuntimeError(f"Teammate '{teammate_name}' has no running loop task")
            await _await_teammate_startup(
                teammate_name=teammate_name,
                team_name=normalized_team_name,
                startup_barrier=startup_barrier,
                loop_task=loop_task,
            )
        except Exception:
            with suppress(Exception):
                await TeamRuntimeStore.remove_teammate(normalized_team_name, teammate_name)
            with suppress(Exception):
                await TeamConfigStore.remove_member(normalized_team_name, teammate_name)
            teammate_manager.unregister(session.id)
            raise

        base_metadata = {
            "sessionId": session.id,
            "model": selected_model,
            "team_name": normalized_team_name,
            "teammate_name": teammate_name,
            "persistent": True,
            "mode": mode or ("plan" if effective_plan_mode_required else "default"),
            "plan_mode_required": effective_plan_mode_required,
        }
        await ctx.tool_metadata(title=description, metadata=base_metadata)
        await RuntimeEventPublisher.publish_agent_runtime_spawned(
            AgentRuntimeSpawnedPayload(
                session_id=session.id,
                parent_session_id=ctx.tool_session_id,
                kind="teammate",
                persistent=True,
                title=f"{description} ({teammate_name}@{normalized_team_name} teammate)",
                description=description,
                teammate_name=teammate_name,
                team_name=normalized_team_name,
                mode=base_metadata["mode"],
                plan_mode_required=effective_plan_mode_required,
                color=color,
                model=selected_model,
            )
        )
        return ToolResult(
            content=[TextContent(
                type="text",
                text=(
                    f"Started teammate '{teammate_name}' in team '{normalized_team_name}'. "
                    f"Session ID: {session.id}"
                ),
            )],
            structured_content=base_metadata,
        )

    if current_team is not None and run_in_background:
        raise ToolError(
            "In-process teammates cannot spawn background agents. "
            "Use run_in_background=false for synchronous subagents."
        )

    resolved_subagent_type, session = await _resolve_subagent_type(
        subagent_type=subagent_type,
        task_id=task_id,
    )
    if not resolved_subagent_type:
        raise ToolError(
            "subagent_type is required when starting a new subagent. "
            "When resuming an existing subagent, task_id alone is enough."
        )

    await ctx.tool_ask(
        permission=Constants.PermissionNames.AGENT,
        patterns=[resolved_subagent_type],
        always=[resolved_subagent_type],
        metadata={
            "description": description,
            "subagent_type": resolved_subagent_type,
            "model": model,
        },
    )

    agent_info = await Agent.get(resolved_subagent_type)
    if not agent_info:
        raise ValueError(f"Unknown agent type: {resolved_subagent_type} is not a valid agent type")

    if session is None:
        # 子 agent 禁止 Todo / Agent / Team* 工具
        permission_rules = TeamMailbox.build_ask_permission_rules([
            PermissionRule(permission=Constants.PermissionNames.TODO_WRITE, pattern="*", action="deny"),
            PermissionRule(permission=Constants.PermissionNames.TODO_READ, pattern="*", action="deny"),
            PermissionRule(permission=Constants.PermissionNames.AGENT, pattern="*", action="deny"),
            PermissionRule(permission=Constants.PermissionNames.TEAM, pattern="*", action="deny"),
        ])

        session = await Session.create(
            parent_id=ctx.tool_session_id,
            title=f"{description} (@{agent_info.name} subagent)",
        )
        # Schema 级隐藏：子 agent 看不到 Agent / Team* 工具
        MCPServerManager.set_session_overlay(session.id, SessionToolOverlay(
            shadowed_tool_names=set(_CHILD_RESTRICTED_TOOL_NAMES),
        ))
        await Session.set_runtime_permission(session.id, permission_rules)

    selected_model = await _select_model(
        requested_model=model,
        parent_session_id=ctx.tool_session_id,
        agent_info=agent_info,
    )

    base_metadata = {
        "sessionId": session.id,
        "model": selected_model,
    }
    await ctx.tool_metadata(
        title=description,
        metadata=base_metadata,
    )
    await RuntimeEventPublisher.publish_agent_runtime_spawned(
        AgentRuntimeSpawnedPayload(
            session_id=session.id,
            parent_session_id=ctx.tool_session_id,
            kind="subagent",
            persistent=False,
            title=f"{description} (@{agent_info.name} subagent)",
            description=description,
            agent_type=agent_info.name,
            model=selected_model,
        )
    )

    prompt_input = PromptInput(
        session_id=session.id,
        model=MessageModel(
            model_id=selected_model["model_id"],
            provider_id=selected_model["provider_id"],
        ),
        agent=agent_info.name,
        parts=await resolve_prompt_parts(prompt),
        mode=ctx.tool_mode,
        source=ctx.tool_source,
        user_id=ctx.tool_user_id,
        runtime_context=RuntimeLaneRegistry.for_label(RuntimeLabel.SUBAGENT),
    )

    if run_in_background:
        # ---- 后台模式: 注册到 AgentManager，立即返回 ----

        async def _on_agent_complete(bg_agent: BackgroundAgent) -> None:
            """后台 agent 完成后 → 路由通知（busy→队列, idle→注入 UserMessage）"""
            MCPServerManager.clear_session_overlay(bg_agent.session_id)
            duration_ms = int(bg_agent.get_duration() * 1000)
            await notification_manager.push_or_resume(
                session_id=bg_agent.parent_session_id,
                payload=TaskNotification(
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
            await RuntimeEventPublisher.publish_agent_runtime_closed(
                AgentRuntimeClosedPayload(
                    session_id=bg_agent.session_id,
                    parent_session_id=bg_agent.parent_session_id,
                    kind="subagent",
                    persistent=False,
                    reason=bg_agent.status,
                    final_status=bg_agent.status,
                    agent_type=bg_agent.agent_type,
                )
            )

        bg_agent = agent_manager.register(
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
            await RuntimeEventPublisher.publish_agent_runtime_closed(
                AgentRuntimeClosedPayload(
                    session_id=session.id,
                    parent_session_id=ctx.tool_session_id,
                    kind="subagent",
                    persistent=False,
                    reason="start_failed",
                    final_status="failed",
                    agent_type=agent_info.name,
                )
            )
            raise RuntimeError(start_result.error or "Failed to start background agent")

        output, result_metadata = build_agent_result(
            session_id=session.id,
            agent_type=agent_info.name,
            description=description,
            model=selected_model,
            background=True,
            output_file=bg_agent.output_file,
            tool_use_count=bg_agent.progress.tool_use_count,
            token_count=bg_agent.progress.token_count,
        )

        logger.info(f"[Agent] background task launched session_id={session.id} agent={agent_info.name}")
        return ToolResult(
            content=[TextContent(type="text", text=output)],
            structured_content=result_metadata,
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
    close_payload = AgentRuntimeClosedPayload(
        session_id=session.id,
        parent_session_id=ctx.tool_session_id,
        kind="subagent",
        persistent=False,
        reason="completed",
        final_status="completed",
        agent_type=agent_info.name,
    )
    try:
        result = await SessionPrompt.prompt(prompt_input)
    except asyncio.CancelledError:
        close_payload.reason = "cancelled"
        close_payload.final_status = "cancelled"
        await RuntimeEventPublisher.publish_agent_runtime_closed(close_payload)
        raise
    except Exception:
        close_payload.reason = "failed"
        close_payload.final_status = "failed"
        await RuntimeEventPublisher.publish_agent_runtime_closed(close_payload)
        raise
    finally:
        fg_abort_task.cancel()
        fg_writer.stop()
        await fg_writer.flush()
        MCPServerManager.clear_session_overlay(session.id)

    text = ""
    if result and result.parts:
        for p in reversed(result.parts):
            if isinstance(p, TextPart) and p.text:
                text = p.text
                break

    result_token_count = fg_writer.total_tokens
    if result is not None and isinstance(result.info, AssistantMessage):
        result_token_count = max(
            result_token_count,
            TokenUsageReader.score(result.info.tokens),
        )

    output, result_metadata = build_agent_result(
        session_id=session.id,
        agent_type=agent_info.name,
        description=description,
        model=selected_model,
        background=False,
        result_text=text,
        output_file=fg_output_file,
        tool_use_count=fg_writer.tool_use_count,
        token_count=result_token_count,
    )

    logger.info(f"[Agent] task completed session_id={session.id} agent={agent_info.name}")
    await RuntimeEventPublisher.publish_agent_runtime_closed(close_payload)
    return ToolResult(
        content=[TextContent(type="text", text=output)],
        structured_content=result_metadata,
    )
