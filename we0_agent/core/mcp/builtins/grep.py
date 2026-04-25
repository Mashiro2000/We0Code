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
from we0_agent.tui.tool_labels import format_grep_label

mcp = FastMCP()

MAX_LINE_LENGTH = 2000
MATCH_LIMIT = 100

description = dedent("""- Fast content search tool that works with any codebase size
- Searches file contents using regular expressions
- Supports full regex syntax (eg. "log.*Error", "function\\s+\\w+", etc.)
- Use the `path` parameter to choose the search root or target file; keep `pattern` for the content regex
- Filter files by pattern with the include parameter (eg. "*.js", "*.{ts,tsx}")
- Returns file paths and line numbers with at least one match sorted by modification time
- Use this tool when you need to find files containing specific patterns
- If you need to identify/count the number of matches within files, use the Bash tool with `rg` (ripgrep) directly. Do NOT use `grep`.
- When you are doing an open-ended search that may require multiple rounds of globbing and grepping, use the Task tool instead""").strip()


class GrepMatch(BaseModel):
    """Match result from ripgrep"""
    path: str
    mod_time: float
    line_num: int
    line_text: str


@mcp.tool(name=Constants.ToolNames.GREP, description=description)
async def grep(
        pattern: str,
        ctx: ToolContext,
        path: Optional[str] = None,
        include: Optional[str] = None
):
    if path:
        if Path(path).is_absolute():
            search_path_obj = Path(path).resolve()
        else:
            search_path_obj = (Path(Instance.directory()) / path).resolve()
    else:
        search_path_obj = Path(Instance.directory()).resolve()

    is_file_target = search_path_obj.is_file()

    if (
            not PermissionPatternResolver.is_project_path(search_path_obj)
            and not MemoryToolFilter.should_bypass_search_permission(Constants.ToolNames.GREP)
            and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, search_path_obj)
    ):
        if is_file_target:
            permission_pattern = PermissionPatternResolver.file_path(search_path_obj)
        else:
            permission_pattern = PermissionPatternResolver.directory_tree(search_path_obj)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.GREP,
            patterns=[permission_pattern],
            always=[permission_pattern],
            metadata={"pattern": pattern, "path": path, "include": include},
        )
    display_path = Instance.display_path(search_path_obj.as_posix()) if path else None
    await ctx.tool_metadata(
        title=format_grep_label(pattern, path=display_path, include=include)
    )

    # Build ripgrep command
    ripgrep_path = Constants.PathConstants.RipgrepPath
    if not ripgrep_path:
        raise ToolError("ripgrep (rg) is not installed or not found in PATH")

    args = [
        ripgrep_path,
        "-nH",
        "--hidden",
        "--follow",
        "--no-messages",
        "--field-match-separator=|",
        "--regexp",
        pattern,
    ]
    if include and not is_file_target:
        args.extend(["--glob", include])
    args.append(search_path_obj.as_posix())

    # Execute ripgrep
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()
    exit_code = proc.returncode

    output = stdout.decode('utf-8', errors='replace')
    error_output = stderr.decode('utf-8', errors='replace')

    # Exit codes: 0 = matches found, 1 = no matches, 2 = errors (but may still have matches)
    if exit_code == 1 or (exit_code == 2 and not output.strip()):
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text="No files found"
                )
            ]
        )

    if exit_code not in (0, 2):
        raise ToolError(f"ripgrep failed: {error_output}")

    has_errors = exit_code == 2

    # Parse output
    # Handle both Unix (\n) and Windows (\r\n) line endings
    lines = output.strip().split('\n')
    lines = [line.rstrip('\r') for line in lines]
    matches: List[GrepMatch] = []

    for line in lines:
        if not line:
            continue

        parts = line.split('|')
        if len(parts) < 3:
            continue

        file_path = parts[0]
        try:
            line_num = int(parts[1])
        except ValueError:
            continue

        line_text = '|'.join(parts[2:])

        # Get file modification time
        try:
            stat_result = os.stat(file_path)
            mod_time = stat_result.st_mtime
        except (FileNotFoundError, OSError):
            continue

        matches.append(GrepMatch(
            path=file_path,
            mod_time=mod_time,
            line_num=line_num,
            line_text=line_text
        ))

    # Sort by modification time (newest first)
    matches.sort(key=lambda m: m.mod_time, reverse=True)

    # Limit results
    truncated = len(matches) > MATCH_LIMIT
    final_matches = matches[:MATCH_LIMIT] if truncated else matches

    if not final_matches:
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text="No files found"
                )
            ]
        )

    # Format output
    output_lines = [f"Found {len(final_matches)} matches"]

    current_file = ""
    for match in final_matches:
        if current_file != match.path:
            if current_file != "":
                output_lines.append("")
            current_file = match.path
            output_lines.append(f"{match.path}:")

        # Truncate long lines
        truncated_line_text = (
            match.line_text[:MAX_LINE_LENGTH] + "..."
            if len(match.line_text) > MAX_LINE_LENGTH
            else match.line_text
        )
        output_lines.append(f"  Line {match.line_num}: {truncated_line_text}")

    if truncated:
        output_lines.append("")
        output_lines.append("(Results are truncated. Consider using a more specific path or pattern.)")

    if has_errors:
        output_lines.append("")
        output_lines.append("(Some paths were inaccessible and skipped)")

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text="\n".join(output_lines)
            )
        ]
    )
