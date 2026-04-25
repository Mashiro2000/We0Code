import asyncio
import os
from pathlib import Path
from textwrap import dedent
from typing import Optional, List

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance
from we0_agent.tui.tool_labels import format_glob_label

mcp = FastMCP()

MATCH_LIMIT = 100

description = dedent("""- Fast file pattern matching tool that works with any codebase size
- Supports file glob filters like "*.js" or "**/*.ts"
- Use the `path` parameter to choose the search directory; do not include directory prefixes in `pattern`
- If you accidentally pass an absolute glob pattern like `/repo/src/**/*.ts`, the tool will treat the directory part as `path` and the remainder as `pattern`, but prefer the explicit `path` form
- Returns matching file paths sorted by modification time
- Use this tool when you need to find files by name patterns
- When you are doing an open-ended search that may require multiple rounds of globbing and grepping, use the Task tool instead
- You have the capability to call multiple tools in a single response. It is always better to speculatively perform multiple searches as a batch that are potentially useful.""").strip()


class FileMatch(BaseModel):
    """File match result"""
    path: str
    mtime: float


def normalize_glob_inputs(
        pattern: str,
        path: Optional[str],
) -> tuple[str, Optional[str]]:
    if path or not pattern or not os.path.isabs(pattern):
        return pattern, path

    wildcard_positions = [
        index
        for char in ("*", "?", "[")
        if (index := pattern.find(char)) >= 0
    ]
    first_wildcard = min(wildcard_positions) if wildcard_positions else -1

    if first_wildcard >= 0:
        static_prefix = pattern[:first_wildcard]
        stripped_prefix = static_prefix.rstrip(os.sep)
        base_dir = stripped_prefix if static_prefix.endswith(os.sep) else os.path.dirname(stripped_prefix)
    else:
        base_dir = os.path.dirname(pattern)

    if not base_dir:
        base_dir = os.sep

    try:
        rel_pattern = os.path.relpath(pattern, base_dir)
    except ValueError:
        return pattern, path

    if rel_pattern in {".", ""}:
        rel_pattern = "*"
    elif rel_pattern == "**":
        rel_pattern = "**/*"

    return rel_pattern, base_dir


@mcp.tool(name=Constants.ToolNames.GLOB, description=description)
async def glob(
        pattern: str,
        ctx: ToolContext,
        path: Optional[str] = None
):
    pattern, path = normalize_glob_inputs(pattern, path)
    if path:
        if Path(path).is_absolute():
            search_path_obj = Path(path).resolve()
        else:
            search_path_obj = (Path(Instance.directory()) / path).resolve()
    else:
        search_path_obj = Path(Instance.directory()).resolve()

    if search_path_obj.is_file():
        raise ToolError(f"Path is a file, not a directory: {search_path_obj}")

    if (
            not PermissionPatternResolver.is_project_path(search_path_obj)
            and not MemoryToolFilter.should_bypass_search_permission(Constants.ToolNames.GLOB)
            and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, search_path_obj)
    ):
        permission_pattern = PermissionPatternResolver.directory_tree(search_path_obj)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.GLOB,
            patterns=[permission_pattern],
            always=[permission_pattern],
            metadata={"pattern": pattern, "path": path},
        )
    display_path = Instance.display_path(search_path_obj.as_posix()) if path else None
    await ctx.tool_metadata(title=format_glob_label(pattern, path=display_path))

    # Use ripgrep --files with glob pattern
    ripgrep_path = Constants.PathConstants.RipgrepPath
    if not ripgrep_path:
        raise ToolError("ripgrep (rg) is not installed or not found in PATH")

    args = [
        ripgrep_path,
        "--files",
        "--glob",
        pattern,
    ]

    # Execute ripgrep
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=search_path_obj.as_posix()
    )
    stdout, stderr = await proc.communicate()
    exit_code = proc.returncode

    output = stdout.decode('utf-8', errors='replace')

    # ripgrep exit codes:
    # 0: matches found
    # 1: no matches found (not an error)
    # 2+: error occurred
    if exit_code is not None and exit_code >= 2:
        error_output = stderr.decode('utf-8', errors='replace')
        raise ToolError(f"ripgrep failed: {error_output}")

    # Parse output and collect files
    lines = output.strip().split('\n')
    lines = [line.rstrip('\r') for line in lines]  # Handle Windows line endings

    files: List[FileMatch] = []
    truncated = False

    for line in lines:
        if not line:
            continue

        if len(files) >= MATCH_LIMIT:
            truncated = True
            break

        # Resolve full path
        full_path = search_path_obj / line

        # Get file modification time
        try:
            stat_result = os.stat(full_path)
            mtime = stat_result.st_mtime
        except (FileNotFoundError, OSError):
            mtime = 0.0

        files.append(FileMatch(
            path=str(full_path),
            mtime=mtime
        ))

    # Sort by modification time (newest first)
    files.sort(key=lambda f: f.mtime, reverse=True)

    # Format output
    output_lines = []

    if len(files) == 0:
        output_lines.append("No files found")
    else:
        output_lines.extend([f.path for f in files])
        if truncated:
            output_lines.append("")
            output_lines.append("(Results are truncated. Consider using a more specific path or pattern.)")

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text="\n".join(output_lines)
            )
        ]
    )
