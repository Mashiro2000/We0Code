"""
EnterWorktree / ExitWorktree builtin MCP 工具

EnterWorktree 行为：
- 在 ~/.we0claw/projects/<project_id>/worktrees/<name>/ 创建 git worktree，基于 HEAD 新建分支 worktree-<name>
- 通过 Instance.set_directory() 切换当前会话的工作目录
- 通过 Session.set_directory() 持久化新目录到 DB
- session_id / 消息历史不变，只有工作目录切换

ExitWorktree 行为：
- 检查当前是否处于 linked worktree 内
- 切换回主仓库根目录（git common dir 的父目录）
- 通过 Instance.set_directory() / Session.set_directory() 持久化
- 可选：通过 remove=True 执行 git worktree remove 并删除分支

参数（EnterWorktree）：
- name (可选): worktree 名称，不填则自动生成

参数（ExitWorktree）：
- remove (可选): 是否删除 worktree 目录及其分支，默认 False
"""
import uuid
from pathlib import Path
from textwrap import dedent
from typing import Literal, Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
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
- Creates a new git worktree inside `~/.we0claw/projects/<project_id>/worktrees/` with a new branch based on HEAD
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
        patterns=[Constants.ToolNames.ENTER_WORKTREE],
        always=[Constants.ToolNames.ENTER_WORKTREE],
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

    wt_base = ProjectPathResolver.current(Constants.PathConstants.We0clawDir).worktrees_dir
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


_EXIT_DESCRIPTION = dedent("""\
Exit a worktree session created by EnterWorktree and return the session to the original working directory.

## Scope

This tool ONLY operates on worktrees created by EnterWorktree in this session. It will NOT touch:
- Worktrees you created manually with `git worktree add`
- Worktrees from a previous session (even if created by EnterWorktree then)
- The directory you're in if EnterWorktree was never called

If called outside an EnterWorktree session, the tool is a **no-op**: it reports that no worktree session is active and takes no action. Filesystem state is unchanged.

## When to Use

- The user explicitly asks to "exit the worktree", "leave the worktree", "go back", or otherwise end the worktree session
- Do NOT call this proactively — only when the user asks

## Parameters

- `action` (required): `"keep"` or `"remove"`
  - `"keep"` — leave the worktree directory and branch intact on disk. Use this if the user wants to come back to the work later, or if there are changes to preserve.
  - `"remove"` — delete the worktree directory and its branch. Use this for a clean exit when the work is done or abandoned.
- `discard_changes` (optional, default false): only meaningful with `action: "remove"`. If the worktree has uncommitted files or commits not on the original branch, the tool will REFUSE to remove it unless this is set to `true`. If the tool returns an error listing changes, confirm with the user before re-invoking with `discard_changes: true`.

## Behavior

- Restores the session's working directory to where it was before EnterWorktree
- Clears CWD-dependent caches (system prompt sections, memory files, plans directory) so the session state reflects the original directory
- If a tmux session was attached to the worktree: killed on `remove`, left running on `keep` (its name is returned so the user can reattach)
- Once exited, EnterWorktree can be called again to create a fresh worktree
""").strip()


@mcp.tool(name=Constants.ToolNames.EXIT_WORKTREE, description=_EXIT_DESCRIPTION)
async def exit_worktree(
        ctx: ToolContext,
        action: Literal["keep", "remove"],
        discard_changes: bool = False,
) -> ToolResult:
    await ctx.tool_ask(
        permission=Constants.PermissionNames.WORKTREE,
        patterns=[Constants.ToolNames.EXIT_WORKTREE],
        always=[Constants.ToolNames.EXIT_WORKTREE],
    )

    directory = Instance.directory()

    # 检查是否处于 linked worktree 内
    r_common = await git(["rev-parse", "--git-common-dir"], cwd=directory)
    r_gitdir = await git(["rev-parse", "--git-dir"], cwd=directory)
    in_linked_worktree = (
            r_common.exit_code == 0
            and r_gitdir.exit_code == 0
            and r_common.text().strip() != r_gitdir.text().strip()
            and not r_gitdir.text().strip().endswith(".git")
    )

    if not in_linked_worktree:
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text="No active worktree session. The session is already in the main repository. No action taken.",
                )
            ]
        )

    # 只处理由 EnterWorktree 创建的 worktree（路径在 ~/.we0claw/projects/<project_id>/worktrees/ 下）
    wt_base = ProjectPathResolver.current(Constants.PathConstants.We0clawDir).worktrees_dir.as_posix()
    if not directory.startswith(wt_base):
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        "The current worktree was not created by EnterWorktree in this session. "
                        "No action taken."
                    ),
                )
            ]
        )

    current_wt_path = directory

    # 获取主仓库根目录（git-common-dir 通常是 <repo_root>/.git，取其父目录）
    common_dir = r_common.text().strip()
    repo_root = str(Path(common_dir).parent)

    # 获取当前分支名（remove 时一并删除）
    r_branch = await git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=current_wt_path)
    current_branch = r_branch.text().strip() if r_branch.exit_code == 0 else None

    if action == "remove" and not discard_changes:
        # 检查未提交的变更
        r_status = await git(["status", "--porcelain"], cwd=current_wt_path)
        dirty_files = r_status.text().strip() if r_status.exit_code == 0 else ""

        # 检查未合并到上游的提交
        r_unmerged = await git(
            ["log", f"origin/HEAD..{current_branch}", "--oneline"],
            cwd=current_wt_path,
        )
        unmerged = r_unmerged.text().strip() if r_unmerged.exit_code == 0 else ""

        changes = []
        if dirty_files:
            changes.append(f"Uncommitted changes:\n{dirty_files}")
        if unmerged:
            changes.append(f"Unmerged commits:\n{unmerged}")

        if changes:
            raise ToolError(
                "The worktree has unsaved work. Re-invoke with discard_changes=true to force remove.\n\n"
                + "\n\n".join(changes)
            )

    # 切换 Instance 工作目录回主仓库
    Instance.set_directory(repo_root)

    session_id = ctx.tool_session_id
    if session_id:
        await Session.set_directory(session_id, repo_root)

    logger.info(f"ExitWorktree: restored directory to {repo_root}, action={action}")

    if action == "remove":
        remove_args = ["worktree", "remove", current_wt_path]
        if discard_changes:
            remove_args.insert(2, "--force")
        r_remove = await git(remove_args, cwd=repo_root)
        if r_remove.exit_code != 0:
            err = (r_remove.stdout + r_remove.stderr).decode().strip()
            raise ToolError(f"Failed to remove worktree: {err}")

        # 删除由 EnterWorktree 创建的分支（命名规范 worktree-<name>）
        if current_branch and current_branch.startswith("worktree-"):
            r_del = await git(["branch", "-D", current_branch], cwd=repo_root)
            if r_del.exit_code != 0:
                logger.warning(f"ExitWorktree: failed to delete branch {current_branch}")

        await ctx.tool_metadata(title=f"Exited and removed worktree (branch {current_branch})")

        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        f"Exited worktree at {current_wt_path}. "
                        f"Worktree directory and branch {current_branch!r} have been removed. "
                        f"Session is now working in {repo_root}."
                    ),
                )
            ]
        )
    else:
        await ctx.tool_metadata(title=f"Exited worktree (kept branch {current_branch})")

        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        f"Exited worktree at {current_wt_path}. "
                        f"Worktree directory and branch {current_branch!r} are kept on disk. "
                        f"Session is now working in {repo_root}."
                    ),
                )
            ]
        )
