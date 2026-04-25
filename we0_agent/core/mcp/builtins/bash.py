import asyncio
import os
import re
import shlex
import sys
from contextlib import suppress
from datetime import date
from functools import lru_cache
from pathlib import Path
from textwrap import dedent
from typing import Optional, List, Literal

import aiofiles
import tree_sitter_bash
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field
from pydantic.fields import FieldInfo
from tree_sitter import Language, Parser, Node

from we0_agent.common.constants.constants import Constants
from we0_agent.core.background.notification import notification_manager, TaskNotification
from we0_agent.core.background.shell_manager import BackgroundShell
from we0_agent.core.background.shell_manager import get_shell_manager, ShellManager
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.mcp.builtins.utils.shell_result import build_shell_result
from we0_agent.core.mcp.builtins.utils.user_profile_guard import (
    bash_attempts_user_profile_write,
    ensure_user_profile_write_allowed,
    resolve_user_profile_write_target_path,
)
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.arity import prefix as command_prefix
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import ShellEnvHookInput, ShellEnvHookOutput
from we0_agent.core.project.instance import Instance
from we0_agent.core.we0.im.shell_env import We0IMShellEnvService
from we0_agent.core.we0.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.we0.storage.reflection_storage import ReflectionStorage
from we0_agent.core.storage.tool_output_storage import ToolOutputStorageState
from we0_agent.core.utils.filesystem import Filesystem
from we0_agent.tui.tool_labels import first_command_line

mcp = FastMCP()
shell_manager = get_shell_manager()

MAX_LINES = 2000
MAX_BYTES = 50 * 1024

description = dedent("""Executes a given bash command with optional timeout, ensuring proper handling and security measures.

All commands run in the current project directory by default. Use the `cwd` parameter if you need to run a command in a different directory. AVOID using `cd <directory> && <command>` patterns - use `cwd` instead.

IMPORTANT: This tool is for terminal operations like git, npm, docker, etc. DO NOT use it for file operations (reading, writing, editing, searching, finding files) - use the specialized tools for this instead.

Before executing the command, please follow these steps:

1. Directory Verification:
   - If the command will create new directories or files, first use `ls` to verify the parent directory exists and is the correct location
   - For example, before running "mkdir foo/bar", first use `ls foo` to check that "foo" exists and is the intended parent directory

2. Command Execution:
   - Always quote file paths that contain spaces with double quotes (e.g., rm "path with spaces/file.txt")
   - Examples of proper quoting:
     - mkdir "/Users/name/My Documents" (correct)
     - mkdir /Users/name/My Documents (incorrect - will fail)
     - python "/path/with spaces/script.py" (correct)
     - python /path/with spaces/script.py (incorrect - will fail)
   - After ensuring proper quoting, execute the command.
   - Capture the output of the command.

Usage notes:
  - The command argument is required.
  - You can specify an optional timeout in seconds. If not specified, commands will time out after 120s (2 minutes).
  - It is very helpful if you write a clear, concise description of what this command does in 5-10 words.
  - If the output exceeds {MAX_LINES} lines or {MAX_BYTES} bytes, it will be truncated and the full output will be written to a file. You can use Read with offset/limit to read specific sections or Grep to search the full content. Because of this, you do NOT need to use `head`, `tail`, or other truncation commands to limit output - just run the command directly.

  - Avoid using Bash with the `find`, `grep`, `cat`, `head`, `tail`, `sed`, `awk`, or `echo` commands, unless explicitly instructed or when these commands are truly necessary for the task. Instead, always prefer using the dedicated tools for these commands:
    - File search: Use Glob (NOT find or ls)
    - Content search: Use Grep (NOT grep or rg)
    - Read files: Use Read (NOT cat/head/tail)
    - Edit files: Use Edit (NOT sed/awk)
    - Write files: Use Write (NOT echo >/cat <<EOF)
    - Communication: Output text directly (NOT echo/printf)
  - When issuing multiple commands:
    - If the commands are independent and can run in parallel, make multiple Bash tool calls in a single message. For example, if you need to run "git status" and "git diff", send a single message with two Bash tool calls in parallel.
    - If the commands depend on each other and must run sequentially, use a single Bash call with '&&' to chain them together (e.g., `git add . && git commit -m "message" && git push`). For instance, if one operation must complete before another starts (like mkdir before cp, Write before Bash for git operations, or git add before git commit), run these operations sequentially instead.
    - Use ';' only when you need to run commands sequentially but don't care if earlier commands fail
    - DO NOT use newlines to separate commands (newlines are ok in quoted strings)
  - AVOID using `cd <directory> && <command>`. Use the `cwd` parameter to change directories instead.
    <good-example>
    Use cwd="/foo/bar" with command: pytest tests
    </good-example>
    <bad-example>
    cd /foo/bar && pytest tests
    </bad-example>

# Committing changes with git

Only create commits when requested by the user. If unclear, ask first. When the user asks you to create a new git commit, follow these steps carefully:

Git Safety Protocol:
- NEVER update the git config
- NEVER run destructive/irreversible git commands (like push --force, hard reset, etc) unless the user explicitly requests them
- NEVER skip hooks (--no-verify, --no-gpg-sign, etc) unless the user explicitly requests it
- NEVER run force push to main/master, warn the user if they request it
- Avoid git commit --amend. ONLY use --amend when ALL conditions are met:
  (1) User explicitly requested amend, OR commit SUCCEEDED but pre-commit hook auto-modified files that need including
  (2) HEAD commit was created by you in this conversation (verify: git log -1 --format='%an %ae')
  (3) Commit has NOT been pushed to remote (verify: git status shows "Your branch is ahead")
- CRITICAL: If commit FAILED or was REJECTED by hook, NEVER amend - fix the issue and create a NEW commit
- CRITICAL: If you already pushed to remote, NEVER amend unless user explicitly requests it (requires force push)
- NEVER commit changes unless the user explicitly asks you to. It is VERY IMPORTANT to only commit when explicitly asked, otherwise the user will feel that you are being too proactive.

1. You can call multiple tools in a single response. When multiple independent pieces of information are requested and all commands are likely to succeed, run multiple tool calls in parallel for optimal performance. run the following bash commands in parallel, each using the Bash tool:
  - Run a git status command to see all untracked files.
  - Run a git diff command to see both staged and unstaged changes that will be committed.
  - Run a git log command to see recent commit messages, so that you can follow this repository's commit message style.
2. Analyze all staged changes (both previously staged and newly added) and draft a commit message:
  - Summarize the nature of the changes (eg. new feature, enhancement to an existing feature, bug fix, refactoring, test, docs, etc.). Ensure the message accurately reflects the changes and their purpose (i.e. "add" means a wholly new feature, "update" means an enhancement to an existing feature, "fix" means a bug fix, etc.).
  - Do not commit files that likely contain secrets (.env, credentials.json, etc.). Warn the user if they specifically request to commit those files
  - Draft a concise (1-2 sentences) commit message that focuses on the "why" rather than the "what"
  - Ensure it accurately reflects the changes and their purpose
3. You can call multiple tools in a single response. When multiple independent pieces of information are requested and all commands are likely to succeed, run multiple tool calls in parallel for optimal performance. run the following commands:
   - Add relevant untracked files to the staging area.
   - Create the commit with a message
   - Run git status after the commit completes to verify success.
   Note: git status depends on the commit completing, so run it sequentially after the commit.
4. If the commit fails due to pre-commit hook, fix the issue and create a NEW commit (see amend rules above)

Important notes:
- NEVER run additional commands to read or explore code, besides git bash commands
- NEVER use the TodoWrite or Task tools
- DO NOT push to the remote repository unless the user explicitly asks you to do so
- IMPORTANT: Never use git commands with the -i flag (like git rebase -i or git add -i) since they require interactive input which is not supported.
- If there are no changes to commit (i.e., no untracked files and no modifications), do not create an empty commit

# Creating pull requests
Use the gh command via the Bash tool for ALL GitHub-related tasks including working with issues, pull requests, checks, and releases. If given a Github URL use the gh command to get the information needed.

IMPORTANT: When the user asks you to create a pull request, follow these steps carefully:

1. You can call multiple tools in a single response. When multiple independent pieces of information are requested and all commands are likely to succeed, run multiple tool calls in parallel for optimal performance. run the following bash commands in parallel using the Bash tool, in order to understand the current state of the branch since it diverged from the main branch:
   - Run a git status command to see all untracked files
   - Run a git diff command to see both staged and unstaged changes that will be committed
   - Check if the current branch tracks a remote branch and is up to date with the remote, so you know if you need to push to the remote
   - Run a git log command and `git diff [base-branch]...HEAD` to understand the full commit history for the current branch (from the time it diverged from the base branch)
2. Analyze all changes that will be included in the pull request, making sure to look at all relevant commits (NOT just the latest commit, but ALL commits that will be included in the pull request!!!), and draft a pull request summary
3. You can call multiple tools in a single response. When multiple independent pieces of information are requested and all commands are likely to succeed, run multiple tool calls in parallel for optimal performance. run the following commands in parallel:
   - Create new branch if needed
   - Push to remote with -u flag if needed
   - Create PR using gh pr create with the format below. Use a HEREDOC to pass the body to ensure correct formatting.
<example>
gh pr create --title "the pr title" --body "$(cat <<'EOF'
## Summary
<1-3 bullet points>
</example>

Important:
- DO NOT use the TodoWrite or Task tools
- Return the PR URL when you're done, so the user can see it

# Other common operations
- View comments on a Github PR: gh api repos/foo/bar/pulls/123/comments""").strip()

# 常量定义
MAX_METADATA_LENGTH = 30_000
DEFAULT_TIMEOUT = 2 * 60 * 1000  # 2分钟
_REFLECTION_NOTE_RE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})\.md$")
_REFLECTION_MEMORY_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+memory\s+add(\s|$)")
_REFLECTION_CLOSE_MEMORY_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+reflection\s+close-memory(\s|$)")
_REFLECTION_EMOTION_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+emotion\s+set-base(\s|$)")
_REFLECTION_SOUL_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+soul\s+append-trait(\s|$)")
_REFLECTION_CLOSE_SOUL_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+reflection\s+close-soul(\s|$)")
_REFLECTION_CLOSE_SKILL_CMD_RE = re.compile(r"(^|[\s;&|])we0\s+reflection\s+close-skill(\s|$)")
_SKILL_MD_RE = re.compile(r"SKILL\.md$", re.IGNORECASE)


def _reflection_note_mtimes(ctx: ToolContext) -> dict[Path, int]:
    if not ctx.tool_mode.is_im:
        return {}
    return _collect_note_mtimes(
        FileMemoryStorage.notes_dir(),
        FileMemoryStorage.legacy_notes_dir(),
    )


def _reflection_artifact_paths(ctx: ToolContext) -> dict[str, Path]:
    if not ctx.tool_mode.is_im:
        return {}
    return {
        "memory_updated": FileMemoryStorage.long_term_path(),
        "emotion_updated": Path(Constants.PathConstants.we0_emotions_path) / "base.md",
        "soul_updated": Path(Constants.PathConstants.we0_soul_path),
    }


def _reflection_artifact_mtimes(ctx: ToolContext) -> dict[str, int | None]:
    return {
        name: _path_mtime_ns(path)
        for name, path in _reflection_artifact_paths(ctx).items()
    }


def _reflection_skill_mtimes(ctx: ToolContext) -> dict[Path, int]:
    if not ctx.tool_mode.is_im:
        return {}
    skills_root = Path(Constants.PathConstants.we0_skills_path)
    if not skills_root.is_dir():
        return {}
    return _collect_matching_file_mtimes(skills_root, pattern="SKILL.md")


def _path_mtime_ns(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _collect_note_mtimes(*directories: Path) -> dict[Path, int]:
    mtimes: dict[Path, int] = {}
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.md"):
            mtime_ns = _path_mtime_ns(path)
            if mtime_ns is not None:
                mtimes[path] = mtime_ns
    return mtimes


def _collect_matching_file_mtimes(directory: Path, *, pattern: str) -> dict[Path, int]:
    mtimes: dict[Path, int] = {}
    if not directory.is_dir():
        return mtimes
    for path in directory.rglob(pattern):
        if not path.is_file():
            continue
        mtime_ns = _path_mtime_ns(path)
        if mtime_ns is not None:
            mtimes[path] = mtime_ns
    return mtimes


async def _mark_reflection_notes_if_changed(
        ctx: ToolContext,
        *,
        command: str,
        before_mtimes: dict[Path, int],
        before_artifact_mtimes: dict[str, int | None],
        before_skill_mtimes: dict[Path, int],
        exit_code: int | None,
        timed_out: bool,
) -> None:
    if timed_out or exit_code != 0:
        return
    if not ctx.tool_mode.is_im:
        return

    after_mtimes = _collect_note_mtimes(
        FileMemoryStorage.notes_dir(),
        FileMemoryStorage.legacy_notes_dir(),
    )
    changed_paths = [
        path
        for path in set(before_mtimes) | set(after_mtimes)
        if before_mtimes.get(path) != after_mtimes.get(path)
    ]
    changed_dates: list[str] = []
    for path in changed_paths:
        match = _REFLECTION_NOTE_RE.match(path.name)
        if match is None:
            continue
        target_date = match.group("date")
        changed_dates.append(target_date)
        await ReflectionStorage.mark_done(date.fromisoformat(target_date))

    after_artifact_mtimes = _reflection_artifact_mtimes(ctx)
    artifact_updates = {
        name: before_artifact_mtimes.get(name) != after_artifact_mtimes.get(name)
        and after_artifact_mtimes.get(name) is not None
        for name in before_artifact_mtimes
    }
    after_skill_mtimes = _reflection_skill_mtimes(ctx)
    artifact_updates["skill_updated"] = any(
        before_skill_mtimes.get(path) != after_skill_mtimes.get(path)
        for path in set(before_skill_mtimes) | set(after_skill_mtimes)
        if _SKILL_MD_RE.search(path.name) is not None
    )
    artifact_updates["memory_updated"] = artifact_updates.get("memory_updated", False) or bool(
        _REFLECTION_MEMORY_CMD_RE.search(command)
    )
    artifact_updates["memory_reviewed"] = bool(
        _REFLECTION_CLOSE_MEMORY_CMD_RE.search(command)
    )
    artifact_updates["emotion_updated"] = artifact_updates.get("emotion_updated", False) or bool(
        _REFLECTION_EMOTION_CMD_RE.search(command)
    )
    artifact_updates["soul_updated"] = artifact_updates.get("soul_updated", False)
    artifact_updates["soul_reviewed"] = bool(
        _REFLECTION_CLOSE_SOUL_CMD_RE.search(command)
    )
    artifact_updates["skill_reviewed"] = bool(
        _REFLECTION_CLOSE_SKILL_CMD_RE.search(command)
    )
    if not any(artifact_updates.values()):
        return

    target_dates = list(dict.fromkeys(changed_dates))
    if not target_dates:
        active_target_date = ReflectionStorage.current_target_date_for_day_sync(ReflectionStorage.today())
        if active_target_date is not None:
            target_dates = [active_target_date]

    for target_date in target_dates:
        ReflectionStorage.mark_artifacts_sync(target_date, **artifact_updates)


def _resolve_tool_default[T](value: T | FieldInfo, fallback: T) -> T:
    if isinstance(value, FieldInfo):
        return fallback
    return value


def _resolve_cwd(cwd: str | None) -> str:
    if cwd is not None:
        return cwd
    return Instance.directory()


def contains_path(filepath: str) -> bool:
    """
    Args:
        filepath: 要检查的路径

    Returns:
        bool: 如果路径在项目目录内返回 True
    """
    try:
        if Filesystem.contains(Instance.directory(), filepath):
            return True
        else:
            if Instance.directory() == Instance.worktree():
                return False
        return Filesystem.contains(Instance.worktree(), filepath)
    except (ValueError, OSError):
        return False


def _external_path_permission_pattern(path: str | Path) -> str:
    path_obj = Path(path).resolve()
    if path_obj.exists() and path_obj.is_dir():
        return PermissionPatternResolver.directory_tree(path_obj)
    return PermissionPatternResolver.file_path(path_obj)


_BASH_SILENT_COMMANDS = frozenset({
    "mv",
    "cp",
    "rm",
    "mkdir",
    "rmdir",
    "chmod",
    "chown",
    "chgrp",
    "touch",
    "ln",
    "cd",
    "export",
    "unset",
    "wait",
})


def _is_silent_bash_command(command: str) -> bool:
    try:
        parts = shlex.split(command, posix=True)
    except Exception:
        return False
    if not parts:
        return False
    base_command = (parts[0] or "").strip()
    if not base_command:
        return False
    return base_command in _BASH_SILENT_COMMANDS


def get_descendants_of_type(node: Node, node_type: str) -> List[Node]:
    """
    递归查找指定类型的所有子节点

    Args:
        node: 起始节点
        node_type: 要查找的节点类型

    Returns:
        List[Node]: 匹配的节点列表
    """
    result = []
    if node.type == node_type:
        result.append(node)

    for child in node.children:
        result.extend(get_descendants_of_type(child, node_type))

    return result


@lru_cache(maxsize=1)
def get_parser() -> Parser:
    """
    懒加载 tree-sitter bash 解析器

    使用 lru_cache 确保只初始化一次

    Returns:
        Parser: 配置好 bash 语法的解析器实例
    """
    bash_language = Language(tree_sitter_bash.language())
    parser = Parser(bash_language)
    return parser


@mcp.tool(name=Constants.ToolNames.BASH, description=description)
async def bash(
        command: str,
        description: str,
        ctx: ToolContext,
        timeout: Optional[int] = Field(default=120, gt=0),
        cwd: Optional[str] = Field(default=None),
        run_in_background: Optional[bool] = False
):
    timeout = _resolve_tool_default(timeout, 120)
    cwd = _resolve_tool_default(cwd, None)
    reflection_note_mtimes = _reflection_note_mtimes(ctx)
    reflection_artifact_mtimes = _reflection_artifact_mtimes(ctx)
    reflection_skill_mtimes = _reflection_skill_mtimes(ctx)
    parser = get_parser()
    tree = parser.parse(bytes(command, "utf8"))
    if not tree:
        raise ToolError("Failed to parse command")

    external_patterns: set[str] = set()
    external_paths: list[str] = []
    if cwd is not None and not contains_path(cwd):
        external_patterns.add(_external_path_permission_pattern(cwd))
        external_paths.append(_resolve_cwd(cwd))
    requires_bash_permission = False
    command_patterns: list[str] = []
    user_profile_write_permission_checked = False

    def _append_command_pattern(pattern: str) -> None:
        normalized = pattern.strip()
        if not normalized:
            return
        if normalized not in command_patterns:
            command_patterns.append(normalized)

    for node in get_descendants_of_type(tree.root_node, "command"):
        if not node:
            continue

        parsed_command: List[str] = []
        for i in range(node.child_count):
            child = node.child(i)
            if not child:
                continue
            if child.type not in [
                "command_name",
                "word",
                "string",
                "raw_string",
                "concatenation"
            ]:
                continue
            if child.text:
                parsed_command.append(child.text.decode("utf8"))

        if parsed_command and parsed_command[0] in ["cd", "rm", "cp", "mv", "mkdir", "touch", "chmod", "chown", "cat"]:
            for arg in parsed_command[1:]:
                # 跳过选项
                if arg.startswith("-") or (parsed_command[0] == "chmod" and arg.startswith("+")):
                    continue

                proc = await asyncio.create_subprocess_shell(
                    f"realpath {shlex.quote(arg)}",
                    cwd=_resolve_cwd(cwd),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, _ = await proc.communicate()
                resolved = stdout.decode("utf8").strip()

                if resolved:
                    if sys.platform == "win32" and re.match(r"^/[a-z]/", resolved):
                        normalized = re.sub(
                            r"^/([a-z])/",
                            lambda m: f"{m.group(1).upper()}:\\",
                            resolved
                        ).replace("/", "\\")
                    else:
                        normalized = resolved

                    if not contains_path(normalized):
                        external_patterns.add(_external_path_permission_pattern(normalized))
                        if normalized not in external_paths:
                            external_paths.append(normalized)

        if parsed_command and parsed_command[0] != "cd":
            requires_bash_permission = True
            prefixed_tokens = command_prefix(parsed_command)
            if prefixed_tokens:
                _append_command_pattern(" ".join(prefixed_tokens))
            else:
                _append_command_pattern(parsed_command[0])

        if (
                not user_profile_write_permission_checked
                and bash_attempts_user_profile_write(command, parsed_command, cwd=cwd)
        ):
            user_profile_write_permission_checked = True
            profile_path = resolve_user_profile_write_target_path(parsed_command)
            await ensure_user_profile_write_allowed(ctx, profile_path)
            permission_pattern = PermissionPatternResolver.file_path(profile_path)
            await ctx.tool_ask(
                permission=Constants.PermissionNames.WRITE,
                patterns=[permission_pattern],
                always=[permission_pattern],
                metadata={
                    "filepath": profile_path.as_posix(),
                    "command": command,
                    "cwd": _resolve_cwd(cwd),
                    "description": description,
                    "run_in_background": run_in_background,
                },
                message="This bash command would modify USER.md.",
            )

    bypass_memory_permissions = MemoryToolFilter.should_bypass_bash_permission(
        ctx.tool_session_id,
        command=command,
        external_paths=external_paths,
    )

    if external_patterns and not bypass_memory_permissions:
        await ctx.tool_ask(
            permission=Constants.PermissionNames.EXTERNAL_DIRECTORY,
            patterns=list(external_patterns),
            always=list(external_patterns),
        )

    # In-project bash commands run without extra permission prompts.
    # For out-of-project access, require both:
    # - external_directory permission (path-scoped)
    # - bash permission (command-expression scoped)
    if requires_bash_permission and external_patterns and not bypass_memory_permissions:
        bash_patterns = command_patterns if command_patterns else ["*"]
        bash_always = command_patterns if command_patterns else ["*"]
        await ctx.tool_ask(
            permission=Constants.PermissionNames.BASH,
            patterns=bash_patterns,
            always=bash_always,
            metadata={
                "command": command,
                "cwd": _resolve_cwd(cwd),
                "description": description,
                "run_in_background": run_in_background,
            },
        )

    cmd_first_line = first_command_line(command)
    live_output_file: str | None = None
    if not run_in_background and ctx.tool_call_id:
        live_output_file = (
            await ToolOutputStorageState.get_output_file(ctx.tool_session_id, ctx.tool_call_id)
        ).as_posix()
        async with aiofiles.open(live_output_file, "w", encoding="utf-8") as f:
            await f.write("")

    live_metadata = (
        {
            "detail_kind": "shell",
            "output_file": live_output_file,
        }
        if live_output_file
        else None
    )
    await ctx.tool_metadata(title=cmd_first_line or description, metadata=live_metadata)

    shell_env = await PluginManager.trigger(
        "shell.env",
        ShellEnvHookInput(
            cwd=_resolve_cwd(cwd),
            sessionID=ctx.tool_session_id,
            callID=ctx.tool_call_id,
        ),
        ShellEnvHookOutput(env={}),
    )
    im_shell_env = (
        await We0IMShellEnvService.build(ctx.tool_session_id)
        if ctx.tool_mode.is_im
        else {}
    )
    merged_env = {
        **os.environ.copy(),
        **shell_env.env,
        **im_shell_env,
        **(
            {
                "WE0_IM_SESSION_ID": ctx.tool_session_id,
                "WE0_IM_ASSISTANT_MESSAGE_ID": ctx.tool_message_id,
            }
            if ctx.tool_mode.is_im
            else {}
        ),
    }

    # 后台运行模式
    if run_in_background:

        async def _on_shell_complete(shell: BackgroundShell) -> None:
            """后台 shell 完成后 → 路由通知（busy→队列, idle→注入 UserMessage）"""
            duration_ms = int(shell.get_duration() * 1000)
            status: Literal[
                "completed", "failed", "cancelled"] = "completed" if shell.status == "completed" else "failed"
            # 通知上溯：子 session 内的后台 Bash 完成通知发给父 session
            notify_session = ctx.tool_parent_session_id or ctx.tool_session_id
            await notification_manager.push_or_resume(
                session_id=notify_session,
                payload=TaskNotification(
                    task_id=shell.id,
                    task_type="background_shell",
                    description=description or command[:50],
                    status=status,
                    result=f"Exit code: {shell.exit_code}" if shell.exit_code is not None else None,
                    error=f"Exit code: {shell.exit_code}" if shell.status == "failed" else None,
                    duration_ms=duration_ms,
                ),
            )

        result = await shell_manager.create_shell(
            command=command,
            cwd=_resolve_cwd(cwd),
            env=merged_env,
            description=description,
            on_complete=_on_shell_complete,
        )
        if result.success:
            return ToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=f"Command running in background with ID: {result.shell_id}. Output is being written to: {result.output_file}"
                    )
                ]
            )
        else:
            raise ToolError(f"Failed to start background command: {result.error}")

    # 正常执行模式
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=_resolve_cwd(cwd),
        env=merged_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
        start_new_session=True,
    )

    timed_out = False

    try:
        live_output_lock = asyncio.Lock()

        async def append_live_output(chunk_text: str) -> None:
            if not live_output_file or not chunk_text:
                return
            async with live_output_lock:
                async with aiofiles.open(live_output_file, "a", encoding="utf-8") as f:
                    await f.write(chunk_text)
                    await f.flush()

        async def read_stream(stream, output_list):
            """读取流并追加到 output_list"""
            while True:
                chunk = await stream.read(8192)
                if not chunk:
                    break
                text = chunk.decode("utf8", errors="replace")
                output_list.append(text)
                await append_live_output(text)

        output_parts = []

        read_stdout = asyncio.create_task(read_stream(proc.stdout, output_parts))
        read_stderr = asyncio.create_task(read_stream(proc.stderr, output_parts))

        # proc.wait() 与 abort 三方竞争（timeout 由 asyncio.wait 的 timeout 参数实现）
        proc_task = asyncio.ensure_future(proc.wait())
        abort_task = asyncio.ensure_future(ctx.tool_abort.wait())
        done, _ = await asyncio.wait(
            {proc_task, abort_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        proc_task.cancel()
        abort_task.cancel()
        await asyncio.gather(proc_task, abort_task, return_exceptions=True)

        if not done:
            # timeout：无任何 task 完成
            timed_out = True
            if proc.returncode is None and proc.pid:
                await ShellManager.kill_process_tree(proc.pid, "bash-timeout")
        elif abort_task in done:
            # 用户取消：SIGKILL 子进程，最多等 5 秒确认退出
            if proc.returncode is None and proc.pid:
                await ShellManager.kill_process_tree(proc.pid, "bash-abort")
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=5.0)

        try:
            await asyncio.wait_for(
                asyncio.gather(read_stdout, read_stderr, return_exceptions=True),
                timeout=5.0
            )
        except asyncio.TimeoutError:
            read_stdout.cancel()
            read_stderr.cancel()
            await asyncio.gather(read_stdout, read_stderr, return_exceptions=True)

        output = "".join(output_parts)

        exit_code = proc.returncode

    except Exception as e:

        raise ToolError(f"Failed to execute command: {str(e)}")

    final_output, result_metadata = build_shell_result(
        output,
        transport="local-shell",
        output_file=live_output_file,
        no_output_expected=_is_silent_bash_command(command),
        timed_out=timed_out,
        timeout_seconds=timeout,
        exit_code=exit_code,
    )

    await _mark_reflection_notes_if_changed(
        ctx,
        command=command,
        before_mtimes=reflection_note_mtimes,
        before_artifact_mtimes=reflection_artifact_mtimes,
        before_skill_mtimes=reflection_skill_mtimes,
        exit_code=exit_code,
        timed_out=timed_out,
    )

    return ToolResult(
        content=(
            [TextContent(type="text", text=final_output)]
            if final_output
            else None
        ),
        structured_content=result_metadata,
    )
