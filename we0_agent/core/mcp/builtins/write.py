from pathlib import Path
from textwrap import dedent

import aiofiles
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent, Annotations
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.file.time import FileTime
from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.mcp.builtins.utils.diff_helpers import generate_diff
from we0_agent.core.mcp.builtins.utils.user_profile_guard import ensure_user_profile_write_allowed
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem

mcp = FastMCP()

description = dedent(f"""Writes a file to the local filesystem.

Usage:
- This tool will overwrite the existing file if there is one at the provided path.
- If the parent directory does not exist, it will be created automatically.
- Use the `file_path` parameter for the target file path.
- If this is an existing file, you MUST use the Read tool first to read the file's contents. This tool will fail if you did not read the file first.
- ALWAYS prefer editing existing files in the codebase. NEVER write new files unless explicitly required.
- NEVER proactively create documentation files (*.md) or README files. Only create documentation files if explicitly requested by the User.
- Only use emojis if the user explicitly requests it. Avoid writing emojis to files unless asked.""").strip()

MAX_DIAGNOSTICS_PER_FILE = 20
MAX_PROJECT_DIAGNOSTICS_FILES = 5


class WriteInputSchema(BaseModel):
    file_path: str = Field(..., description="The absolute path to the file to write (must be absolute, not relative)")
    content: str = Field(..., description="The content to write to the file")


@mcp.tool(name=Constants.ToolNames.WRITE, description=description)
async def write(file_path: str, content: str, ctx: ToolContext):
    if Path(file_path).is_absolute():
        file_path_obj = Path(file_path).resolve()
    else:
        file_path_obj = (Path(Instance.directory()) / file_path).resolve()

    # 目标路径是目录的处理逻辑
    if file_path_obj.is_dir():
        raise ToolError(f"Path is a directory, not a file: {file_path_obj}")

    await ensure_user_profile_write_allowed(ctx, file_path_obj)

    # 自动创建父目录
    parent_dir = file_path_obj.parent
    if not parent_dir.exists():
        parent_dir.mkdir(parents=True, exist_ok=True)

    exists = file_path_obj.exists()
    if exists:
        await FileTime.assert_read(ctx.tool_session_id, file_path_obj.as_posix())
        async with aiofiles.open(file=file_path_obj, mode="r", encoding="utf-8") as f:
            old_content = await f.read()
    else:
        old_content = ""

    diff_text = generate_diff(old_content, content, file_path_obj)

    # 权限检查 - 项目外文件用绝对路径
    display = Instance.display_path(file_path_obj.as_posix())
    if (
            not PermissionPatternResolver.is_project_path(file_path_obj)
            and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, file_path_obj)
    ):
        permission_pattern = PermissionPatternResolver.file_path(file_path_obj)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.WRITE,
            patterns=[permission_pattern],
            always=[permission_pattern],
            metadata={
                "filepath": file_path_obj.as_posix(),
                "diff": diff_text,
                "old_text": old_content or None,
                "new_text": content,
            },
        )
    await ctx.tool_metadata(title=display)

    final_content = content  # 默认使用原始内容

    # 写入新内容
    async with aiofiles.open(file_path_obj, "w", encoding="utf-8") as f:
        await f.write(final_content)

    # 写入后记录读取时间，使后续写入不需要再次读取
    FileTime.read(ctx.tool_session_id, file_path_obj.as_posix())

    output = "Wrote file successfully."

    await Lsp.touch_file(file_path_obj.as_posix(), wait_for_diagnostics=True)
    diagnostics = await Lsp.diagnostics()
    normalized_filepath = Filesystem.normalize_path(file_path_obj.as_posix())
    project_diagnostics_count = 0

    for file, issues in diagnostics.items():
        # 只关注错误（severity = 1）
        errors = [item for item in issues if item.severity == 1]
        if not errors:
            continue

        limited = errors[:MAX_DIAGNOSTICS_PER_FILE]
        suffix = f"\n... and {len(errors) - MAX_DIAGNOSTICS_PER_FILE} more" if len(
            errors) > MAX_DIAGNOSTICS_PER_FILE else ""

        if file == normalized_filepath:
            # 当前文件的错误
            diagnostics_text = "\n".join([Lsp.pretty_diagnostic(d) for d in limited])
            output += f'\n\nLSP errors detected in this file, please fix:\n<diagnostics file="{file_path_obj.as_posix()}">\n{diagnostics_text}{suffix}\n</diagnostics>'
            continue

        if project_diagnostics_count >= MAX_PROJECT_DIAGNOSTICS_FILES:
            continue

        project_diagnostics_count += 1
        # 其他文件的错误
        diagnostics_text = "\n".join([Lsp.pretty_diagnostic(d) for d in limited])
        output += f'\n\nLSP errors detected in other files:\n<diagnostics file="{file}">\n{diagnostics_text}{suffix}\n</diagnostics>'

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=output,
                annotations=Annotations(audience=["assistant"])
            ),
            TextContent(
                type="text",
                text=diff_text,
                annotations=Annotations(audience=["user"])
            )
        ],
        structured_content={
            "diff": diff_text,
            "filepath": file_path_obj.as_posix(),
            "old_text": old_content or None,
            "new_text": content,
        },
    )
