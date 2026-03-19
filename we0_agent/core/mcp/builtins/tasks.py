from textwrap import dedent
from typing import List, Optional, Dict, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.tasks import (
    TaskV2,
    TaskCreateInput,
    TaskUpdateInput
)
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.session.task import TaskSession
from we0_agent.core.team.teammate_manager import teammate_manager

mcp = FastMCP()

# ============================================================================
# Tool Descriptions
# ============================================================================

TASK_CREATE_DESCRIPTION = dedent("""Use this tool to create a structured task list for your current coding session. This helps you track progress, organize complex tasks, and demonstrate thoroughness to the user.
It also helps the user understand the progress of the task and overall progress of their requests.

## When to Use This Tool

Use this tool proactively in these scenarios:

- Complex multi-step tasks - When a task requires 3 or more distinct steps or actions
- Non-trivial and complex tasks - Tasks that require careful planning or multiple operations
- User explicitly requests todo list - When the user directly asks you to use the todo list
- User provides multiple tasks - When users provide a list of things to be done (numbered or comma-separated)
- After receiving new instructions - Immediately capture user requirements as tasks
- When you start working on a task - Mark it as in_progress BEFORE beginning work
- After completing a task - Mark it as completed and add any new follow-up tasks discovered during implementation

## When NOT to Use This Tool

Skip using this tool when:
- There is only a single, straightforward task
- The task is trivial and tracking it provides no organizational benefit
- The task can be completed in less than 3 trivial steps
- The task is purely conversational or informational

NOTE that you should not use this tool if there is only one trivial task to do. In this case you are better off just doing the task directly.

## Task Fields

- **subject**: A brief, actionable title in imperative form (e.g., "Fix authentication bug in login flow")
- **description**: Detailed description of what needs to be done, including context and acceptance criteria
- **active_form**: Present continuous form shown in spinner when task is in_progress (e.g., "Fixing authentication bug"). This is displayed to the user while you work on the task.

**IMPORTANT**: Always provide active_form when creating tasks. The subject should be imperative ("Run tests") while active_form should be present continuous ("Running tests"). All tasks are created with status `pending`.""").strip()

TASK_GET_DESCRIPTION = dedent("""Use this tool to retrieve a task by its ID from the task list.

## When to Use This Tool

- When you need the full description and context before starting work on a task
- To understand task dependencies (what it blocks, what blocks it)
- After being assigned a task, to get complete requirements

## Output

Returns full task details:
- **subject**: Task title
- **description**: Detailed requirements and context
- **status**: 'pending', 'in_progress', or 'completed'
- **blocks**: Tasks waiting on this one to complete
- **blocked_by**: Tasks that must complete before this one can start

## Tips

- After fetching a task, verify its blocked_by list is empty before beginning work.
- Use TaskList to see all tasks in summary form.""").strip()

TASK_UPDATE_DESCRIPTION = dedent("""Use this tool to update a task in the task list.

## When to Use This Tool

**Mark tasks as resolved:**
- When you have completed the work described in a task
- When a task is no longer needed or has been superseded
- IMPORTANT: Always mark your assigned tasks as resolved when you finish them
- After resolving, call TaskList to find your next task

- ONLY mark a task as completed when you have FULLY accomplished it
- If you encounter errors, blockers, or cannot finish, keep the task as in_progress
- When blocked, create a new task describing what needs to be resolved
- Never mark a task as completed if:
  - Tests are failing
  - Implementation is partial
  - You encountered unresolved errors
  - You couldn't find necessary files or dependencies

**Delete tasks:**
- When a task is no longer relevant or was created in error
- Setting status to `deleted` permanently removes the task

**Update task details:**
- When requirements change or become clearer
- When establishing dependencies between tasks

## Fields You Can Update

- **status**: The task status (see Status Workflow below)
- **subject**: Change the task title (imperative form, e.g., "Run tests")
- **description**: Change the task description
- **active_form**: Present continuous form shown in spinner when in_progress (e.g., "Running tests")
- **owner**: Change the task owner (agent name)
- **metadata**: Merge metadata keys into the task (set a key to null to delete it)
- **addBlocks**: Mark tasks that cannot start until this one completes
- **addBlockedBy**: Mark tasks that must complete before this one can start

## Status Workflow

Status progresses: `pending` → `in_progress` → `completed`

Use `deleted` to permanently remove a task.

## Staleness

Make sure to read a task's latest state using `TaskGet` before updating it.

## Examples

Mark task as in progress when starting work:
```json
{"taskId": "1", "status": "in_progress"}
```

Mark task as completed after finishing work:
```json
{"taskId": "1", "status": "completed"}
```

Delete a task:
```json
{"taskId": "1", "status": "deleted"}
```

Claim a task by setting owner:
```json
{"taskId": "1", "owner": "my-name"}
```

Set up task dependencies:
```json
{"taskId": "2", "addBlockedBy": ["1"]}
```""").strip()

TASK_LIST_DESCRIPTION = dedent("""Use this tool to list all tasks in the task list.

## When to Use This Tool

- To see what tasks are available to work on (status: 'pending', no owner, not blocked)
- To check overall progress on the project
- To find tasks that are blocked and need dependencies resolved
- After completing a task, to check for newly unblocked work or claim the next available task
- **Prefer working on tasks in ID order** (lowest ID first) when multiple tasks are available, as earlier tasks often set up context for later ones

## Output

Returns a summary of each task:
- **id**: Task identifier (use with TaskGet, TaskUpdate)
- **subject**: Brief description of the task
- **status**: 'pending', 'in_progress', or 'completed'
- **owner**: Agent ID if assigned, empty if available
- **blocked_by**: List of open task IDs that must be resolved first (tasks with blocked_by cannot be claimed until dependencies resolve)

Use TaskGet with a specific task ID to view full details including description and comments.""").strip()


# ============================================================================
# Helper Functions
# ============================================================================

def format_task_list_output(tasks: List[TaskV2]) -> str:
    """Format task list for display"""
    if not tasks:
        return "No tasks found."

    # Sort by ID (numeric)
    sorted_tasks = sorted(tasks, key=lambda t: int(t.id))

    # Get completed task IDs for filtering dependencies
    completed_ids = {t.id for t in sorted_tasks if t.status == "completed"}

    lines = ["Tasks:"]
    for task in sorted_tasks:
        line = f"  #{task.id} [{task.status}] {task.subject}"

        # Show active blockers (not completed)
        active_blockers = [bid for bid in task.blocked_by if bid not in completed_ids]
        if active_blockers:
            blockers_str = ", ".join(f"#{bid}" for bid in active_blockers)
            line += f" (blocked by: {blockers_str})"

        if task.owner:
            line += f" [owner: {task.owner}]"

        lines.append(line)

    # Add summary
    pending = sum(1 for t in sorted_tasks if t.status == "pending")
    in_progress = sum(1 for t in sorted_tasks if t.status == "in_progress")
    completed = sum(1 for t in sorted_tasks if t.status == "completed")

    lines.append("")
    lines.append(f"Summary: {pending} pending, {in_progress} in_progress, {completed} completed")

    return "\n".join(lines)


def resolve_task_list_id(ctx: ToolContext) -> str:
    team_name = teammate_manager.team_name_for_session(ctx.tool_session_id)
    return team_name or ctx.tool_session_id


def _require_ctx(ctx: ToolContext | None) -> ToolContext:
    if ctx is None:
        raise ToolError("Tool context is required")
    return ctx


# ============================================================================
# MCP Tools
# ============================================================================

@mcp.tool(name=Constants.ToolNames.TASK_CREATE, description=TASK_CREATE_DESCRIPTION)
async def task_create(
        subject: str,
        description: str,
        active_form: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        ctx: ToolContext | None = None,
) -> ToolResult:
    """Create a new task"""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK,
        patterns=[Constants.ToolNames.TASK_CREATE],
        always=["*"],
    )
    await ctx.tool_metadata(title=subject)
    try:
        list_id = resolve_task_list_id(ctx)

        input_data = TaskCreateInput(
            list_id=list_id,
            subject=subject,
            description=description,
            active_form=active_form,
            metadata=metadata
        )

        output = await TaskSession.create(input_data)

        return ToolResult(
            content=[{
                "type": "text",
                "text": f"Created task #{output.task.id}: {output.task.subject}"
            }],
            structured_content={
                "task": output.task.model_dump()
            }
        )
    except Exception as e:
        raise ToolError(f"Failed to create task: {str(e)}")


@mcp.tool(name=Constants.ToolNames.TASK_GET, description=TASK_GET_DESCRIPTION)
async def task_get(task_id: str, ctx: ToolContext | None = None) -> ToolResult:  # noqa: RUF013
    """Get a task by ID"""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK,
        patterns=[Constants.ToolNames.TASK_GET],
        always=["*"],
    )
    await ctx.tool_metadata(title=task_id)
    try:
        list_id = resolve_task_list_id(ctx)
        task = await TaskSession.get(list_id, task_id)

        if task is None:
            raise ToolError("Task not found")

        # Format output
        lines = [
            f"Task #{task.id}: {task.subject}",
            f"Status: {task.status}",
            f"Description: {task.description}"
        ]

        if task.blocked_by:
            blockers_str = ", ".join(f"#{bid}" for bid in task.blocked_by)
            lines.append(f"Blocked by: {blockers_str}")

        if task.blocks:
            blocks_str = ", ".join(f"#{bid}" for bid in task.blocks)
            lines.append(f"Blocks: {blocks_str}")

        if task.owner:
            lines.append(f"Owner: {task.owner}")

        return ToolResult(
            content=[{
                "type": "text",
                "text": "\n".join(lines)
            }],
            structured_content={
                "task": task.model_dump()
            }
        )
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Failed to get task: {str(e)}")


@mcp.tool(name=Constants.ToolNames.TASK_UPDATE, description=TASK_UPDATE_DESCRIPTION)
async def task_update(
        task_id: str,
        subject: Optional[str] = None,
        description: Optional[str] = None,
        active_form: Optional[str] = None,
        status: Optional[Literal["pending", "in_progress", "completed", "deleted"]] = None,
        add_blocks: Optional[List[str]] = None,
        add_blocked_by: Optional[List[str]] = None,
        owner: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        ctx: ToolContext | None = None,
) -> ToolResult:
    """Update a task"""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK,
        patterns=[Constants.ToolNames.TASK_UPDATE],
        always=["*"],
    )
    await ctx.tool_metadata(title=subject or task_id)
    try:
        list_id = resolve_task_list_id(ctx)

        input_data = TaskUpdateInput(
            list_id=list_id,
            task_id=task_id,
            subject=subject,
            description=description,
            active_form=active_form,
            status=status,
            add_blocks=add_blocks,
            add_blocked_by=add_blocked_by,
            owner=owner,
            metadata=metadata
        )

        output = await TaskSession.update(input_data)

        if not output.success:
            raise ToolError(output.error or "Failed to update task")

        # Format output
        output_text = f"Updated task #{task_id}"
        if output.updated_fields:
            output_text += f": {', '.join(output.updated_fields)}"
        if output.status_change:
            output_text += f" ({output.status_change['from']} → {output.status_change['to']})"

        return ToolResult(
            content=[{
                "type": "text",
                "text": output_text
            }],
            structured_content={
                "success": output.success,
                "taskId": output.task_id,
                "updatedFields": output.updated_fields,
                "statusChange": output.status_change
            }
        )
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"Failed to update task: {str(e)}")


@mcp.tool(name=Constants.ToolNames.TASK_LIST, description=TASK_LIST_DESCRIPTION)
async def task_list(ctx: ToolContext | None = None) -> ToolResult:  # noqa: RUF013
    """List all tasks"""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK,
        patterns=[Constants.ToolNames.TASK_LIST],
        always=["*"],
    )
    await ctx.tool_metadata(title="Task list")
    try:
        list_id = resolve_task_list_id(ctx)
        tasks = await TaskSession.list_all(list_id)

        output_text = format_task_list_output(tasks)

        return ToolResult(
            content=[{
                "type": "text",
                "text": output_text
            }],
            structured_content={
                "tasks": [task.model_dump() for task in tasks]
            }
        )
    except Exception as e:
        raise ToolError(f"Failed to list tasks: {str(e)}")
