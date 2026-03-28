from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.core.background.agent_manager import agent_manager
from we0_agent.core.background.shell_manager import shell_manager
from we0_agent.core.mcp.context import ToolContext

mcp = FastMCP()

description = dedent("""
- Stops a running background task by its ID
- Takes a task_id parameter identifying the task to stop
- Returns a success or failure status
- Use this tool when you need to terminate a long-running task
- Task IDs can be found using the /tasks command
""").strip()


@mcp.tool(
    name=Constants.ToolNames.TASK_STOP,
    description=description,
)
async def task_stop(task_id: str, ctx: ToolContext):
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK_STOP,
        patterns=[task_id],
        always=[task_id],
    )
    await ctx.tool_metadata(title=task_id)

    # --- 先查后台 Agent ---
    bg_agent = agent_manager.get(task_id)
    if bg_agent:
        if not bg_agent.is_running():
            raise ToolError(f"Agent {task_id} is already {bg_agent.status}")
        cancelled = await agent_manager.cancel(task_id)
        if not cancelled:
            raise ToolError(f"Failed to cancel agent {task_id}")
        return ToolResult(
            content=[TextContent(type="text", text=f"Agent {task_id} cancelled")]
        )

    # --- 再查后台 Shell ---
    result = await shell_manager.kill_shell(task_id)

    if not result.success:
        raise ToolError(result.message)

    return ToolResult(
        content=[TextContent(type="text", text=result.message)]
    )
