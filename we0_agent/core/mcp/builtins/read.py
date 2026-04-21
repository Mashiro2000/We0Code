import base64
import json
import mimetypes
from pathlib import Path
from textwrap import dedent
from typing import Optional

import aiofiles
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent, ImageContent, EmbeddedResource, BlobResourceContents
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.file.time import FileTime
from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.mcp.builtins.utils.file_helpers import build_file_not_found_error
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance

mcp = FastMCP()

DEFAULT_READ_LIMIT = 2000
MAX_LINE_LENGTH = 2000
MAX_BYTES = 50 * 1024

description = dedent(f"""Reads a file from the local filesystem. You can access any file directly by using this tool.
Assume this tool is able to read all files on the machine. If the User provides a path to a file assume that path is valid. It is okay to read a file that does not exist; an error will be returned.

Usage:
- Use the `file_path` parameter. It must be an absolute path, not a relative path
- By default, it reads up to 2000 lines starting from the beginning of the file
- You can optionally specify a line offset and limit (especially handy for long files), but it's recommended to read the whole file by not providing these parameters
- Any lines longer than 2000 characters will be truncated
- Results are returned using cat -n format, with line numbers starting at 1
- You have the capability to call multiple tools in a single response. It is always better to speculatively read multiple files as a batch that are potentially useful.
- If you read a file that exists but has empty contents you will receive a system reminder warning in place of file contents.
- You can read image files using this tool.""").strip()


class ReadMetadataBuilder:
    @staticmethod
    def text_metadata(
            *,
            file_path: Path,
            num_lines: int,
            total_lines: int,
            content: str | None = None,
    ) -> dict[str, object]:
        metadata: dict[str, object] = {
            "read_output_type": "text",
            "num_lines": num_lines,
            "total_lines": total_lines,
            "file_path": file_path.as_posix(),
        }
        notebook_cell_count = ReadMetadataBuilder._notebook_cell_count(
            file_path=file_path,
            content=content or "",
        )
        if notebook_cell_count is not None:
            metadata["read_output_type"] = "notebook"
            metadata["num_cells"] = notebook_cell_count
        return metadata

    @staticmethod
    def _notebook_cell_count(*, file_path: Path, content: str) -> int | None:
        if file_path.suffix.lower() != ".ipynb":
            return None
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        cells = payload.get("cells")
        if not isinstance(cells, list):
            return 0
        return len(cells)


class ReadInputSchema(BaseModel):
    file_path: str = Field(..., description="Absolute path to the file to read")
    offset: Optional[int] = Field(default=None, description="The line number to start reading from (0-based)")
    limit: Optional[int] = Field(default=None, description="The number of lines to read (defaults to 2000)")


@mcp.tool(name=Constants.ToolNames.READ, description=description)
async def read(file_path: str, ctx: ToolContext, offset: Optional[int] = None, limit: Optional[int] = None):
    if Path(file_path).is_absolute():
        file_path_obj = Path(file_path).resolve()
    else:
        file_path_obj = (Path(Instance.directory()) / file_path).resolve()
    # 目标路径是目录的处理逻辑
    if file_path_obj.is_dir():
        raise ToolError(f"Path is a directory, not a file: {file_path_obj}")

    # 目标路径不存在的处理逻辑
    if not file_path_obj.exists():
        error_msg = build_file_not_found_error(file_path_obj)
        raise ToolError(error_msg)

    # 检测文件类型
    mime_type, _ = mimetypes.guess_type(file_path_obj.as_posix())

    # 判断是否是图片（排除 SVG 和 FlatBuffers）
    is_image = (
            mime_type and
            mime_type.startswith("image/") and
            mime_type not in ["image/svg+xml", "image/vnd.fastbidsheet"]
    )

    # 项目内文件默认视为安全目录，不再单独询问路径权限。
    if (
            not PermissionPatternResolver.is_project_path(file_path_obj)
            and not MemoryToolFilter.should_bypass_path_permission(ctx.tool_session_id, file_path_obj)
    ):
        permission_pattern = PermissionPatternResolver.file_path(file_path_obj)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.READ,
            patterns=[permission_pattern],
            always=[permission_pattern],
        )
    # 更新 title - 项目外文件用绝对路径
    title = Instance.display_path(file_path_obj.as_posix())
    if offset or limit:
        parts = []
        if offset:
            parts.append(f"L{offset}")
        if limit:
            parts.append(f"+{limit}")
        title += f" [{','.join(parts)}]"
    await ctx.tool_metadata(title=title)

    # 判断是否是 PDF
    is_pdf = mime_type == "application/pdf"

    # 如果是图片或 PDF，返回 base64 编码
    if is_image or is_pdf:
        async with aiofiles.open(file_path_obj, 'rb') as f:
            file_bytes = await f.read()
            base64_data = base64.b64encode(file_bytes).decode('utf-8')

        FileTime.read(ctx.tool_session_id, file_path_obj.as_posix())

        if is_image:
            # 图片使用 ImageContent
            return ToolResult(
                content=[
                    ImageContent(
                        type="image",
                        data=base64_data,
                        mimeType=mime_type  # type: ignore
                    )
                ],
                structured_content={
                    "read_output_type": "image",
                    "original_size": len(file_bytes),
                    "file_path": file_path_obj.as_posix(),
                },
            )
        else:
            # PDF 使用 EmbeddedResource
            return ToolResult(
                content=[
                    EmbeddedResource(
                        type="resource",
                        resource=BlobResourceContents(
                            uri=file_path_obj.as_uri(),  # type: ignore
                            mimeType=mime_type,
                            blob=base64_data
                        )
                    )
                ],
                structured_content={
                    "read_output_type": "pdf",
                    "original_size": len(file_bytes),
                    "file_path": file_path_obj.as_posix(),
                },
            )
    # 检测二进制文件（Git 风格：检查前 8000 字节是否包含 NUL）
    async with aiofiles.open(file_path_obj, 'rb') as f:
        chunk = await f.read(8000)
        if b'\x00' in chunk:
            raise ToolError(f"Cannot read binary file: {file_path_obj}")

    # 读取文本文件
    async with aiofiles.open(file_path_obj, 'r', encoding='utf-8', errors='replace') as f:
        content = await f.read()

    # 空文件处理
    if not content:
        output = "<file>\n\n(Empty file)\n</file>"
        FileTime.read(ctx.tool_session_id, file_path_obj.as_posix())
        await Lsp.touch_file(file_path_obj.as_posix(), wait_for_diagnostics=False)
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text=output
                )
            ],
            structured_content=ReadMetadataBuilder.text_metadata(
                file_path=file_path_obj,
                num_lines=0,
                total_lines=0,
                content="",
            ),
        )

    lines = content.splitlines(keepends=True)

    # 处理 offset 和 limit
    offset = offset or 0
    limit = limit if limit is not None else DEFAULT_READ_LIMIT

    # 格式化输出，同时检查字节数限制
    raw_lines = []
    total_bytes = 0
    truncated_by_bytes = False

    for i in range(offset, min(len(lines), offset + limit)):
        line = lines[i]

        # 截断过长的行
        if len(line) > MAX_LINE_LENGTH:
            line = line[:MAX_LINE_LENGTH] + "..."

        # 计算这一行的字节数（包括换行符）
        line_bytes = len(line.encode('utf-8')) + (1 if raw_lines else 0)

        # 检查是否超过字节数限制
        if total_bytes + line_bytes > MAX_BYTES:
            truncated_by_bytes = True
            break

        raw_lines.append(line)
        total_bytes += line_bytes

    # 格式化为带行号的内容
    formatted_lines = [
        f"{index + offset + 1}| {line}"
        for index, line in enumerate(raw_lines)
    ]

    # 构建输出
    output = "<file>\n"
    output += '\n'.join(formatted_lines)

    total_lines = len(lines)
    last_read_line = offset + len(raw_lines)
    has_more_lines = total_lines > last_read_line

    if truncated_by_bytes:
        output += f"\n\n(Output truncated at {MAX_BYTES} bytes. Use 'offset' parameter to read beyond line {last_read_line})"
    elif has_more_lines:
        output += f"\n\n(File has more lines. Use 'offset' parameter to read beyond line {last_read_line})"
    else:
        output += f"\n\n(End of file - total {total_lines} lines)"

    output += "\n</file>"

    # 记录文件读取时间
    FileTime.read(ctx.tool_session_id, file_path_obj.as_posix())

    # 预热 LSP 客户端（不等待诊断）
    await Lsp.touch_file(file_path_obj.as_posix(), wait_for_diagnostics=False)

    # 返回结果
    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=output
            )
        ],
        structured_content=ReadMetadataBuilder.text_metadata(
            file_path=file_path_obj,
            num_lines=len(raw_lines),
            total_lines=total_lines,
            content=content,
        ),
    )
