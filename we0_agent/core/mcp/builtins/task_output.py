import asyncio
from textwrap import dedent

import aiofiles
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.background.agent_manager import agent_manager
from we0_agent.core.background.shell_manager import shell_manager
from we0_agent.core.mcp.context import ToolContext

mcp = FastMCP()


def _require_ctx(ctx: ToolContext | None) -> ToolContext:
    if ctx is None:
        raise ToolError("Tool context is required")
    return ctx


description = dedent("""- Retrieves output from a running or completed task (background shell, agent, or remote session)
    - Takes a task_id parameter identifying the task
    - Returns the task output along with status information
    - Use block=true (default) to wait for task completion
    - Use block=false for non-blocking check of current status
    - Task IDs can be found using the /tasks command
    - Works with all task types: background shells, async agents, and remote sessions""").strip()


@mcp.tool(
    name=Constants.ToolNames.TASK_OUTPUT,
    description=description,
)
async def task_output(
        task_id: str = Field(..., description="The task ID to get output from"),
        block: bool = Field(default=True, description="Whether to wait for completion"),
        timeout: int = Field(default=30000, description="Max wait time in ms (0-600000)"),
        ctx: ToolContext | None = None,
):
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TASK_OUTPUT,
        patterns=[task_id],
        always=[task_id],
    )
    await ctx.tool_metadata(title=task_id)

    if not 0 <= timeout <= 600000:
        raise ToolError("timeout must be between 0 and 600000")

    # --- 先查后台 Agent ---
    bg_agent = agent_manager.get(task_id)
    if bg_agent:
        return await handle_agent_task(bg_agent, block, timeout)

    # --- 再查后台 Shell ---
    shell = shell_manager.get_shell(task_id)
    if not shell:
        raise ToolError(f"Task {task_id} not found")

    # 如果 block=true，等待任务完成
    if block and shell.is_running():
        timeout_seconds = timeout / 1000.0
        try:
            output_task = shell.get_output_task()
            if output_task:
                await asyncio.wait_for(output_task, timeout=timeout_seconds)
        except asyncio.TimeoutError:
            pass

    # 读取输出
    output = await shell_manager.get_output(task_id)
    if output is None:
        output = ""

    # 重新获取 shell 状态（可能已经完成）
    shell = shell_manager.get_shell(task_id)
    if not shell:
        raise ToolError(f"Task {task_id} not found")

    # 构建结构化输出（对标 Claude Code 格式）
    retrieval_status = "success" if not shell.is_running() else "not_ready"

    result_lines = [
        f"<retrieval_status>{retrieval_status}</retrieval_status>",
        "",
        f"<task_id>{task_id}</task_id>",
        "",
        "<task_type>local_bash</task_type>",
        "",
        f"<status>{shell.status}</status>",
    ]

    if shell.exit_code is not None:
        result_lines.extend([
            "",
            f"<exit_code>{shell.exit_code}</exit_code>",
        ])

    result_lines.extend([
        "",
        "<output>",
        output,
        "</output>"
    ])

    full_output = "\n".join(result_lines)

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=full_output
            )
        ]
    )


async def handle_agent_task(bg_agent, block: bool, timeout: int) -> ToolResult:
    """处理后台 Agent 任务的输出查询"""

    # 如果 block=true 且还在运行，等待完成
    if block and bg_agent.is_running():
        timeout_seconds = timeout / 1000.0
        task = bg_agent.get_task()
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                pass

    retrieval_status = "success" if not bg_agent.is_running() else "not_ready"

    result_lines = [
        f"<retrieval_status>{retrieval_status}</retrieval_status>",
        "",
        f"<task_id>{bg_agent.id}</task_id>",
        "",
        "<task_type>background_agent</task_type>",
        "",
        f"<agent_type>{bg_agent.agent_type}</agent_type>",
        "",
        f"<status>{bg_agent.status}</status>",
        "",
        f"<duration>{bg_agent.get_duration():.1f}s</duration>",
        "",
        f"<usage>tool_uses={bg_agent.progress.tool_use_count} total_tokens={bg_agent.progress.token_count}</usage>",
    ]

    # 读取 output 文件内容
    output_file = bg_agent.output_file
    if output_file:
        try:
            async with aiofiles.open(output_file, "r", encoding="utf-8") as f:
                file_content = await f.read()
            result_lines.extend([
                "",
                "<output>",
                file_content.strip(),
                "</output>",
            ])
        except FileNotFoundError:
            if bg_agent.result:
                result_lines.extend(["", "<output>", bg_agent.result, "</output>"])
            else:
                result_lines.extend(["", "<output>(no output yet)</output>"])
        except Exception as e:
            result_lines.extend(["", f"<output>(error reading output: {e})</output>"])
    elif bg_agent.result:
        result_lines.extend(["", "<output>", bg_agent.result, "</output>"])
    elif bg_agent.error:
        result_lines.extend(["", "<error>", bg_agent.error, "</error>"])
    else:
        result_lines.extend(["", "<output>(agent still running, no output yet)</output>"])

    full_output = "\n".join(result_lines)

    return ToolResult(
        content=[TextContent(type="text", text=full_output)]
    )
