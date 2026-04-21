from pathlib import Path
from textwrap import dedent
from typing import Optional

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
from we0_agent.core.mcp.builtins.utils.file_helpers import build_file_not_found_error
from we0_agent.core.mcp.builtins.utils.replacers import replace
from we0_agent.core.mcp.builtins.utils.user_profile_guard import ensure_user_profile_write_allowed
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem

mcp = FastMCP()

MAX_DIAGNOSTICS_PER_FILE = 20

description = dedent(f"""Performs exact string replacements in files.

Usage:
- Use the `file_path` parameter for the target file path.
- You must use your `Read` tool at least once in the conversation before editing. This tool will error if you attempt an edit without reading the file.
- When editing text from Read tool output, ensure you preserve the exact indentation (tabs/spaces) as it appears AFTER the line number prefix. The line number prefix format is: spaces + line number + tab. Everything after that tab is the actual file content to match. Never include any part of the line number prefix in the old_string or new_string.
- ALWAYS prefer editing existing files in the codebase. NEVER write new files unless explicitly required.
- Only use emojis if the user explicitly requests it. Avoid adding emojis to files unless asked.
- The edit will FAIL if `old_string` is not found in the file with an error "old_string not found in content".
- The edit will FAIL if `old_string` is found multiple times in the file with an error "old_string found multiple times and requires more code context to uniquely identify the intended match". Either provide a larger string with more surrounding context to make it unique or use `replace_all` to change every instance of `old_string`.
- Use `replace_all` for replacing and renaming strings across the file. This parameter is useful if you want to rename a variable for instance.""").strip()


class EditInputSchema(BaseModel):
    file_path: str = Field(..., description="The absolute path to the file to modify")
    old_string: str = Field(..., description="The text to replace")
    new_string: str = Field(..., description="The text to replace it with (must be different from old_string)")
    replace_all: Optional[bool] = Field(
        default=False,
        description="Replace all occurrences of old_string (default false)"
    )


@mcp.tool(name=Constants.ToolNames.EDIT, description=description)
async def edit(
        file_path: str,
        old_string: str,
        new_string: str,
        ctx: ToolContext,
        replace_all: Optional[bool] = False
):
    # 参数校验
    if old_string == new_string:
        raise ToolError("old_string and new_string must be different")

    if Path(file_path).is_absolute():
        file_path_obj = Path(file_path).resolve()
    else:
        file_path_obj = (Path(Instance.directory()) / file_path).resolve()

    # 目标路径是目录的处理逻辑
    if file_path_obj.is_dir():
        raise ToolError(f"Path is a directory, not a file: {file_path_obj}")

    await ensure_user_profile_write_allowed(ctx, file_path_obj)

    await ctx.tool_metadata(title=Instance.display_path(file_path_obj.as_posix()))

    content_old = ""

    # 分支1: old_string 为空 - 仅允许创建新文件或写入空文件
    if old_string == "":
        if file_path_obj.exists():
            async with aiofiles.open(file_path_obj, "r", encoding="utf-8") as f:
                existing_content = await f.read()
            if existing_content:
                raise ToolError(
                    "old_string is empty but target file is not empty. "
                    "Refusing to overwrite existing content."
                )
        content_new = new_string

        # 生成 diff
        diff = generate_diff(content_old, content_new, file_path_obj)

        if (
                not PermissionPatternResolver.is_project_path(file_path_obj)
                and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, file_path_obj)
        ):
            permission_pattern = PermissionPatternResolver.file_path(file_path_obj)
            await ctx.tool_ask(
                permission=Constants.PermissionNames.EDIT,
                patterns=[permission_pattern],
                always=[permission_pattern],
                metadata={
                    "filepath": file_path_obj.as_posix(),
                    "diff": diff,
                    "old_text": None,
                    "new_text": content_new,
                },
            )

        # 写入文件
        async with aiofiles.open(file_path_obj, "w", encoding="utf-8") as f:
            await f.write(content_new)

        # 写入后记录读取时间
        FileTime.read(ctx.tool_session_id, file_path_obj.as_posix())

        # 返回结果
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text="File created successfully.",
                    annotations=Annotations(audience=["assistant"])
                ),
                TextContent(
                    type="text",
                    text=diff,
                    annotations=Annotations(audience=["user"])
                )
            ],
            structured_content={
                "diff": diff,
                "filepath": file_path_obj.as_posix(),
                "old_text": None,
                "new_text": content_new,
            },
        )

    # 分支2: old_string 不为空 - 编辑现有文件
    # 检查文件是否存在
    if not file_path_obj.exists():
        error_msg = build_file_not_found_error(file_path_obj)
        raise ToolError(error_msg)

    posix_path = file_path_obj.as_posix()

    async def _do_edit() -> ToolResult:
        # 锁内先断言文件已读取且未被外部修改
        await FileTime.assert_read(ctx.tool_session_id, posix_path)

        # 读取旧内容
        async with aiofiles.open(file_path_obj, "r", encoding="utf-8") as f:
            content_old = await f.read()

        # 执行智能替换
        try:
            content_new = replace(content_old, old_string, new_string,
                                  replace_all or False)
        except ValueError as e:
            raise ToolError(str(e))

        # 生成 diff
        diff = generate_diff(content_old, content_new, file_path_obj)

        if (
                not PermissionPatternResolver.is_project_path(file_path_obj)
                and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, file_path_obj)
        ):
            permission_pattern = PermissionPatternResolver.file_path(file_path_obj)
            await ctx.tool_ask(
                permission=Constants.PermissionNames.EDIT,
                patterns=[permission_pattern],
                always=[permission_pattern],
                metadata={
                    "filepath": file_path_obj.as_posix(),
                    "diff": diff,
                    "old_text": content_old,
                    "new_text": content_new,
                },
            )

        # 写入文件
        async with aiofiles.open(file_path_obj, "w", encoding="utf-8") as f:
            await f.write(content_new)

        # 写入后记录读取时间
        FileTime.read(ctx.tool_session_id, posix_path)

        # 重新读取文件，验证实际写入的内容
        async with aiofiles.open(file_path_obj, "r", encoding="utf-8") as f:
            content_new = await f.read()

        # 重新生成 diff（基于实际写入的内容）
        diff = generate_diff(content_old, content_new, file_path_obj)

        output = "Edit applied successfully."

        # 后验证：检查 LSP 诊断信息（只显示当前文件的错误）
        await Lsp.touch_file(file_path_obj.as_posix(), wait_for_diagnostics=True)
        diagnostics = await Lsp.diagnostics()
        normalized_filepath = Filesystem.normalize_path(file_path_obj.as_posix())

        issues = diagnostics.get(normalized_filepath, [])
        errors = [item for item in issues if item.severity == 1]

        if errors:
            limited = errors[:MAX_DIAGNOSTICS_PER_FILE]
            suffix = f"\n... and {len(errors) - MAX_DIAGNOSTICS_PER_FILE} more" if len(
                errors) > MAX_DIAGNOSTICS_PER_FILE else ""
            diagnostics_text = "\n".join([Lsp.pretty_diagnostic(d) for d in limited])
            output += f'\n\nLSP errors detected in this file, please fix:\n<diagnostics file="{file_path_obj.as_posix()}">\n{diagnostics_text}{suffix}\n</diagnostics>'

        # 返回结果
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text=output,
                    annotations=Annotations(audience=["assistant"])
                ),
                TextContent(
                    type="text",
                    text=diff,
                    annotations=Annotations(audience=["user"])
                )
            ],
            structured_content={
                "diff": diff,
                "filepath": file_path_obj.as_posix(),
                "old_text": content_old,
                "new_text": content_new,
            },
        )

    return await FileTime.with_lock(posix_path, _do_edit)
