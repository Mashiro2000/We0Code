from __future__ import annotations

import asyncio
from pathlib import Path
from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.session.runtime_lane import RuntimeGate
from we0_agent.core.session.status import SessionStatus
from we0_agent.core.storage.inbox_storage import InboxStorage
from we0_agent.core.team.runtime import TeamRuntimeRecovery
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import TeammateInfo, teammate_manager

mcp = FastMCP()

_TEAM_DIR_TEMPLATE = "~/.we0claw/projects/{project_id}/teams/{team-name}/"
_TEAM_CONFIG_TEMPLATE = "~/.we0claw/projects/{project_id}/teams/{team-name}/config.json"
_TEAM_TASKS_TEMPLATE = "~/.we0claw/projects/{project_id}/tasks/{team-name}/"

_TEAM_CREATE_DESCRIPTION = dedent(f"""\
# TeamCreate

## When to Use

Use this tool proactively whenever:
- The user explicitly asks to use a team, swarm, or group of agents
- The user mentions wanting agents to work together, coordinate, or collaborate
- A task is complex enough that it would benefit from parallel work by multiple agents

When in doubt about whether a task warrants a team, prefer spawning a team.

## Choosing Agent Types for Teammates

When spawning teammates via the Agent tool with `name` and `team_name`, do **not** pass `subagent_type`.
Teammate sessions use the shared team-agent flow with built-in messaging and task coordination tools.
If you need a one-shot specialized subagent such as `explore`, omit `name` and launch a normal subagent instead.

Create a new team to coordinate multiple agents working on a project. Teams have a 1:1 correspondence with task lists (Team = TaskList).

```json
{{
  "team_name": "my-project",
  "description": "Working on feature X"
}}
```

This creates:
- A team config file at `{_TEAM_CONFIG_TEMPLATE}`
- A corresponding task list directory at `{_TEAM_TASKS_TEMPLATE}`

## Team Workflow

1. **Create a team** with TeamCreate - this creates both the team and its task list
2. **Create tasks** using the Task tools (TaskCreate, TaskList, etc.) - they automatically use the team's task list
3. **Spawn teammates** using the Agent tool with `team_name` and `name` parameters to create teammates that join the team
4. **Assign tasks** using TaskUpdate with `owner` to give tasks to idle teammates
5. **Teammates work on assigned tasks** and mark them completed via TaskUpdate
6. **Teammates go idle between turns** - after each turn, teammates automatically go idle and send a notification. IMPORTANT: Be patient with idle teammates! Don't comment on their idleness until it actually impacts your work.
7. **Shutdown your team** - when the task is completed, gracefully shut down your teammates via SendMessage with `message: {{type: "shutdown_request"}}`.

## Task Ownership

Tasks are assigned using TaskUpdate with the `owner` parameter. Any agent can set or change task ownership via TaskUpdate.

## Automatic Message Delivery

**IMPORTANT**: Messages from teammates are automatically delivered to you. You do NOT need to manually check your inbox.

When you spawn teammates:
- They will send you messages when they complete tasks or need help
- These messages appear automatically as new conversation turns (like user messages)
- If you're busy (mid-turn), messages are queued and delivered when your turn ends
- The UI shows a brief notification with the sender's name when messages are waiting

Messages will be delivered automatically.

When reporting on teammate messages, you do NOT need to quote the original message—it's already rendered to the user.

## Teammate Idle State

Teammates go idle after every turn—this is completely normal and expected. A teammate going idle immediately after sending you a message does NOT mean they are done or unavailable. Idle simply means they are waiting for input.

- **Idle teammates can receive messages.** Sending a message to an idle teammate wakes them up and they will process it normally.
- **Idle notifications are automatic.** The system sends an idle notification whenever a teammate's turn ends. You do not need to react to idle notifications unless you want to assign new work or send a follow-up message.
- **Do not treat idle as an error.** A teammate sending a message and then going idle is the normal flow—they sent their message and are now waiting for a response.
- **Peer DM visibility.** When a teammate sends a DM to another teammate, a brief summary is included in their idle notification. This gives you visibility into peer collaboration without the full message content. You do not need to respond to these summaries — they are informational.

## Discovering Team Members

Teammates can read the team config file to discover other team members:
- **Team config location**: `{_TEAM_CONFIG_TEMPLATE}`

The config file contains a `members` array with each teammate's:
- `name`: Human-readable name (**always use this** for messaging and task assignment)
- `agentId`: Unique identifier (for reference only - do not use for communication)
- `agentType`: Role/type of the agent

**IMPORTANT**: Always refer to teammates by their NAME (e.g., "team-lead", "researcher", "tester"). Names are used for:
- `to` when sending messages
- Identifying task owners

## Task List Coordination

Teams share a task list that all teammates can access at `{_TEAM_TASKS_TEMPLATE}`.

Teammates should:
1. Check TaskList periodically, **especially after completing each task**, to find available work or see newly unblocked tasks
2. Claim unassigned, unblocked tasks with TaskUpdate (set `owner` to your name). **Prefer tasks in ID order** (lowest ID first) when multiple tasks are available, as earlier tasks often set up context for later ones
3. Create new tasks with `TaskCreate` when identifying additional work
4. Mark tasks as completed with `TaskUpdate` when done, then check TaskList for next work
5. Coordinate with other teammates by reading the task list status
6. If all available tasks are blocked, notify the team lead or help resolve blocking tasks

**IMPORTANT notes for communication with your team**:
- Do not use terminal tools to view your team's activity; always send a message to your teammates (and remember, refer to them by name).
- Your team cannot hear you if you do not use the SendMessage tool. Always send a message to your teammates if you are responding to them.
- Do NOT send structured JSON status messages like `{{"type":"idle",...}}` or `{{"type":"task_completed",...}}`. Just communicate in plain text when you need to message teammates.
- Use TaskUpdate to mark tasks completed.
- If you are an agent in the team, the system will automatically send idle notifications to the team lead when you stop.
""").strip()

_TEAM_DELETE_DESCRIPTION = dedent(f"""\
# TeamDelete

Remove team and task directories when the swarm work is complete.

This operation:
- Removes the team directory (`{_TEAM_DIR_TEMPLATE}`)
- Removes the task directory (`{_TEAM_TASKS_TEMPLATE}`)
- Clears team context from the current session

**IMPORTANT**: TeamDelete will fail if the team still has active members. Gracefully terminate teammates first, then call TeamDelete after all teammates have shut down.

Use this when all teammates have finished their work and you want to clean up the team resources. The team name is automatically determined from the current session's team context.

If We0 was force-quit and the in-memory team registry was lost, you can retry with `force: true` to remove a stale team. `force` should only be used for cleanup after an interrupted session. When multiple stale teams exist, pass `team_name` to choose which one to delete.
""").strip()


def _validate_team_name(team_name: str) -> str:
    normalized = TeamConfigStore.normalize_team_name(team_name)
    if not normalized:
        raise ToolError("team_name must not be empty")
    if "@" in normalized:
        raise ToolError('team_name must not contain "@"')
    if "/" in normalized or "\\" in normalized:
        raise ToolError("team_name must not contain path separators")
    return normalized


def _persisted_team_names() -> list[str]:
    base = Path(Constants.PathConstants.TeamsPath)
    if not base.exists():
        return []
    return sorted({
        path.parent.name
        for path in base.glob("*/config.json")
        if path.parent.is_dir()
    })


def _non_lead_config_member_names(config) -> list[str]:
    return sorted(
        member.name
        for member in config.members
        if member.name != "team-lead"
    )


def _runtime_teammate_names(state) -> list[str]:
    return sorted(
        {
            member.agent_name
            for member in state.teammates
            if member.agent_name != "team-lead"
        }
    )


def _format_reattach_message(
        *,
        team_name: str,
        config_path: Path,
        config,
        runtime,
) -> str:
    configured_names = _non_lead_config_member_names(config)
    runtime_names = _runtime_teammate_names(runtime) if runtime is not None else []
    if not configured_names and not runtime_names:
        return (
            f"Reattached current session to existing team '{team_name}'. "
            f"Team config: {config_path}"
        )

    resumed_names = runtime_names or configured_names
    return (
        f"Reattached current session to existing team '{team_name}'. "
        f"Recovered teammates: {', '.join(resumed_names)}. "
        "Using the same team name resumes prior team state rather than creating a clean team. "
        f"Team config: {config_path}"
    )


async def _existing_team_create_result(
        *,
        team_name: str,
        ctx: ToolContext,
) -> ToolResult:
    current_team = teammate_manager.get_by_session(ctx.tool_session_id)
    if current_team is not None:
        if current_team.team_name != team_name:
            raise ToolError(
                f"Current session is already registered in team '{current_team.team_name}'. "
                "Delete that team or use a different session first."
            )
        if not current_team.is_lead:
            raise ToolError("Only the team lead can reuse an existing team")
        config = await TeamConfigStore.read(team_name)
        if config is None:
            raise ToolError(f"Team already exists: {team_name}")
        await ctx.tool_metadata(title=f"Reuse team {team_name}")
        return ToolResult(
            content=[{
                "type": "text",
                "text": (
                    f"Team '{team_name}' is already active in this session. "
                    f"Team config: {TeamConfigStore.team_config_path(team_name)}"
                ),
            }],
            structured_content={
                "team": config.model_dump(exclude_none=True),
                "team_config_path": str(TeamConfigStore.team_config_path(team_name)),
                "task_dir": str(TeamConfigStore.team_tasks_dir(team_name)),
                "created": False,
                "recovered": False,
            },
        )

    active_lead = teammate_manager.get_lead(team_name)
    if active_lead is not None and active_lead.session_id != ctx.tool_session_id:
        raise ToolError(
            f"Team already exists and is active in another session: {team_name}"
        )

    runtime = await TeamRuntimeStore.read(team_name)
    if runtime is None or runtime.lead_session_id != ctx.tool_session_id:
        raise ToolError(
            f"Team '{team_name}' already exists from a different session. "
            "TeamCreate does not reuse prior team state across sessions. "
            f"Use TeamDelete(force=true, team_name='{team_name}') to remove it, or pick a new team name."
        )

    await TeamRuntimeRecovery.recover_for_session(ctx.tool_session_id)
    recovered_team = teammate_manager.get_by_session(ctx.tool_session_id)
    if recovered_team is None or recovered_team.team_name != team_name or not recovered_team.is_lead:
        raise ToolError(f"Team already exists: {team_name}")

    config = await TeamConfigStore.read(team_name)
    if config is None:
        raise ToolError(f"Team already exists: {team_name}")

    await ctx.tool_metadata(title=f"Reattach team {team_name}")
    return ToolResult(
        content=[{
            "type": "text",
            "text": _format_reattach_message(
                team_name=team_name,
                config_path=TeamConfigStore.team_config_path(team_name),
                config=config,
                runtime=runtime,
            ),
        }],
        structured_content={
            "team": config.model_dump(exclude_none=True),
            "team_config_path": str(TeamConfigStore.team_config_path(team_name)),
            "task_dir": str(TeamConfigStore.team_tasks_dir(team_name)),
            "created": False,
            "recovered": True,
            "configured_teammates": _non_lead_config_member_names(config),
            "runtime_teammates": _runtime_teammate_names(runtime) if runtime is not None else [],
        },
    )


async def _resolve_team_delete_team_name(
        session_id: str,
        *,
        force: bool,
        explicit_team_name: str | None,
) -> str:
    current = teammate_manager.get_by_session(session_id)
    if current is None:
        await TeamRuntimeRecovery.recover_for_session(session_id)
        current = teammate_manager.get_by_session(session_id)

    if current is not None:
        if explicit_team_name and explicit_team_name != current.team_name:
            raise ToolError(
                f"Current session is registered in team '{current.team_name}', "
                f"not '{explicit_team_name}'."
            )
        if not current.is_lead:
            raise ToolError("Only the team lead can delete the team")
        return current.team_name

    if not force:
        raise ToolError("Current session is not registered in a team")

    if explicit_team_name:
        normalized = _validate_team_name(explicit_team_name)
        if normalized not in _persisted_team_names():
            raise ToolError(f"Persisted team not found: {normalized}")
        return normalized

    team_names = _persisted_team_names()
    if not team_names:
        raise ToolError("No persisted team state was found to force delete")
    if len(team_names) > 1:
        names = ", ".join(team_names)
        raise ToolError(
            "Current session is not registered in a team, and force delete is ambiguous. "
            f"Found persisted teams: {names}"
        )
    return team_names[0]


async def _cancel_team_loops(team_name: str) -> None:
    tasks: list[asyncio.Task[None]] = []
    for teammate in teammate_manager.list_team(team_name):
        teammate_manager.request_stop(teammate.session_id)
        task = teammate_manager.get_loop_task(teammate.session_id)
        if task is None or task.done():
            continue
        task.cancel()
        tasks.append(task)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _session_status_type(session_id: str) -> str:
    try:
        return SessionStatus.get(session_id).type
    except LookupError:
        return "idle"


def _active_teammates(team_name: str) -> list[TeammateInfo]:
    return [
        teammate
        for teammate in teammate_manager.list_team(team_name)
        if _session_status_type(teammate.session_id) != "idle"
    ]


async def _shutdown_idle_team_loops(team_name: str) -> None:
    tasks: list[asyncio.Task[None]] = []
    for teammate in teammate_manager.list_team(team_name):
        if _session_status_type(teammate.session_id) != "idle":
            continue
        teammate_manager.request_stop(teammate.session_id)
        teammate_manager.notify_message(teammate.session_id)
        task = teammate_manager.get_loop_task(teammate.session_id)
        if task is None or task.done():
            continue
        tasks.append(task)

    if not tasks:
        return

    done, pending = await asyncio.wait(tasks, timeout=2.0)
    if done:
        await asyncio.gather(*done, return_exceptions=True)
    if not pending:
        return

    for task in pending:
        task.cancel()

    done_after_cancel, pending_after_cancel = await asyncio.wait(pending, timeout=2.0)
    if done_after_cancel:
        await asyncio.gather(*done_after_cancel, return_exceptions=True)
    if pending_after_cancel:
        raise ToolError(
            f"Team '{team_name}' still has idle teammates that did not stop promptly. "
            "Retry or use force=true."
        )


@mcp.tool(name=Constants.ToolNames.TEAM_CREATE, description=_TEAM_CREATE_DESCRIPTION)
async def team_create(
        team_name: str,
        ctx: ToolContext,
        description: str | None = None,
        agent_type: str | None = None,
) -> ToolResult:
    decision = await RuntimeGate.main_agent_only_decision(
        ctx.tool_session_id,
        action="TeamCreate",
    )
    if decision is not None:
        raise ToolError(decision.message)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TEAM,
        patterns=[Constants.ToolNames.TEAM_CREATE],
        always=[Constants.ToolNames.TEAM_CREATE],
    )

    normalized_team_name = _validate_team_name(team_name)
    existing = await TeamConfigStore.read(normalized_team_name)
    if existing is not None:
        return await _existing_team_create_result(
            team_name=normalized_team_name,
            ctx=ctx,
        )

    current_team = teammate_manager.get_by_session(ctx.tool_session_id)
    if current_team is not None:
        raise ToolError(
            f"Current session is already registered in team '{current_team.team_name}'. "
            "Delete that team or use a different session first."
        )

    config = await TeamConfigStore.create(
        team_name=normalized_team_name,
        description=description,
        lead_agent_type=agent_type or "team-lead",
    )
    TeamConfigStore.team_tasks_dir(normalized_team_name).mkdir(parents=True, exist_ok=True)
    lead = teammate_manager.register_lead(
        session_id=ctx.tool_session_id,
        team_name=normalized_team_name,
        agent_name="team-lead",
    )
    await TeamRuntimeStore.create(normalized_team_name, lead.session_id)

    await ctx.tool_metadata(title=f"Create team {normalized_team_name}")
    return ToolResult(
        content=[{
            "type": "text",
            "text": (
                f"Created team '{normalized_team_name}' with lead '{lead.agent_name}'. "
                f"Team config: {TeamConfigStore.team_config_path(normalized_team_name)}"
            ),
        }],
        structured_content={
            "team": config.model_dump(exclude_none=True),
            "team_config_path": str(TeamConfigStore.team_config_path(normalized_team_name)),
            "task_dir": str(TeamConfigStore.team_tasks_dir(normalized_team_name)),
        },
    )


@mcp.tool(name=Constants.ToolNames.TEAM_DELETE, description=_TEAM_DELETE_DESCRIPTION)
async def team_delete(
        ctx: ToolContext,
        force: bool = False,
        team_name: str | None = None,
) -> ToolResult:
    decision = await RuntimeGate.main_agent_only_decision(
        ctx.tool_session_id,
        action="TeamDelete",
    )
    if decision is not None:
        raise ToolError(decision.message)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TEAM,
        patterns=[Constants.ToolNames.TEAM_DELETE],
        always=[Constants.ToolNames.TEAM_DELETE],
    )

    resolved_team_name = await _resolve_team_delete_team_name(
        ctx.tool_session_id,
        force=force,
        explicit_team_name=team_name,
    )

    if not force:
        active_teammates = _active_teammates(resolved_team_name)
    else:
        active_teammates = []
    if active_teammates:
        names = ", ".join(sorted(info.agent_name for info in active_teammates))
        raise ToolError(
            f"Team '{resolved_team_name}' still has active teammates: {names}. "
            "Shut them down before deleting the team."
        )
    if not force:
        await _shutdown_idle_team_loops(resolved_team_name)
    if force:
        await _cancel_team_loops(resolved_team_name)

    config = await TeamConfigStore.read(resolved_team_name)
    if config is not None:
        for member in config.members:
            InboxStorage.delete_inbox(member.name, resolved_team_name)

    TeamConfigStore.delete_team_dir(resolved_team_name)
    TeamConfigStore.delete_team_tasks_dir(resolved_team_name)
    teammate_manager.unregister_team(resolved_team_name)

    await ctx.tool_metadata(title=f"{'Force delete' if force else 'Delete'} team {resolved_team_name}")
    return ToolResult(
        content=[{
            "type": "text",
            "text": (
                f"{'Force deleted' if force else 'Deleted'} "
                f"team '{resolved_team_name}' and its shared task list."
            ),
        }],
        structured_content={
            "team_name": resolved_team_name,
            "deleted": True,
            "force": force,
        },
    )
