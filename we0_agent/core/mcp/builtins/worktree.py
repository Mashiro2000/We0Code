"""
EnterWorktree builtin MCP 工具

行为：
- 在 .agent/.worktrees/<name>/ 创建 git worktree，基于 HEAD 新建分支 worktree-<name>
- 通过 Instance.set_directory() 切换当前会话的工作目录
- 通过 Session.set_directory() 持久化新目录到 DB
- session_id / 消息历史不变，只有工作目录切换

参数：
- name (可选): worktree 名称，不填则自动生成
"""
import uuid
from pathlib import Path
from textwrap import dedent
from typing import Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.utils.git import git

mcp = FastMCP()

_DESCRIPTION = dedent("""\
Use this tool ONLY when the user explicitly asks to work in a worktree.
This tool creates an isolated git worktree and switches the current session into it.

## When to Use
- The user explicitly says "worktree" (e.g., "start a worktree", "work in a worktree", "create a worktree", "use a worktree")

## When NOT to Use
- The user asks to create a branch, switch branches, or work on a different branch — use git commands instead
- The user asks to fix a bug or work on a feature — use normal git workflow unless they specifically mention worktrees
- Never use this tool unless the user explicitly mentions "worktree"

## Requirements
- Must be in a git repository
- Must not already be in a worktree

## Behavior
- Creates a new git worktree inside `.agent/.worktrees/` with a new branch based on HEAD
- Switches the session's working directory to the new worktree
- The session_id and message history are unchanged

## Parameters
- `name` (optional): A name for the worktree. If not provided, a random name is generated.
""").strip()


@mcp.tool(name=Constants.ToolNames.ENTER_WORKTREE, description=_DESCRIPTION)
async def enter_worktree(
        ctx: ToolContext,
        name: Optional[str] = None,
) -> ToolResult:
    await ctx.tool_ask(
        permission=Constants.PermissionNames.WORKTREE,
        patterns=[Constants.PermissionNames.ALL],
        always=[Constants.PermissionNames.ALL],
    )

    directory = Instance.directory()

    # 检查是否在 git 仓库
    r = await git(["rev-parse", "--show-toplevel"], cwd=directory)
    if r.exit_code != 0:
        raise ToolError("Not in a git repository. EnterWorktree requires git.")

    repo_root = r.text().strip()

    # 检查当前是否已在 linked worktree 内（防止嵌套）
    r_common = await git(["rev-parse", "--git-common-dir"], cwd=directory)
    r_gitdir = await git(["rev-parse", "--git-dir"], cwd=directory)
    if r_common.exit_code == 0 and r_gitdir.exit_code == 0:
        common = r_common.text().strip()
        gitdir = r_gitdir.text().strip()
        # git-dir != git-common-dir 说明已在 linked worktree 内
        if common != gitdir and not gitdir.endswith(".git"):
            raise ToolError("Already inside a git worktree. Cannot nest worktrees.")

    # 生成 worktree 名称
    wt_name = (name or uuid.uuid4().hex[:8]).replace("/", "-").replace(" ", "-")
    branch = f"worktree-{wt_name}"

    wt_base = Path(Constants.PathConstants.ProjectWorktreesPath)
    wt_path = wt_base / wt_name

    if wt_path.exists():
        raise ToolError(f"Worktree path already exists: {wt_path}")

    wt_base.mkdir(parents=True, exist_ok=True)

    # git worktree add -b <branch> <path> HEAD
    r_add = await git(["worktree", "add", "-b", branch, str(wt_path), "HEAD"], cwd=repo_root)
    if r_add.exit_code != 0:
        err = (r_add.stdout + r_add.stderr).decode().strip()
        raise ToolError(f"Failed to create worktree: {err}")

    logger.info(f"EnterWorktree: created worktree={wt_path} branch={branch}")

    # 切换 Instance 工作目录（影响后续所有工具的 cwd）
    Instance.set_directory(str(wt_path))

    # 持久化到 DB
    session_id = ctx.tool_session_id
    if session_id:
        await Session.set_directory(session_id, str(wt_path))

    await ctx.tool_metadata(title=f"Switched to worktree on branch {branch}")

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=(
                    f"Created worktree at {wt_path} on branch {branch}. "
                    f"The session is now working in the worktree. "
                    f"On exit, you will be prompted to keep or remove it."
                ),
            )
        ]
    )
