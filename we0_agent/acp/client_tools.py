from __future__ import annotations

import asyncio
import re
import shlex
import sys
from contextlib import suppress
from pathlib import Path
from textwrap import dedent
from typing import Any

import acp
from acp.schema import ClientCapabilities
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.file.time import FileTime
from we0_agent.core.mcp.builtins.bash import get_descendants_of_type, get_parser
from we0_agent.core.mcp.builtins.utils.diff_helpers import generate_diff
from we0_agent.core.mcp.builtins.utils.file_helpers import build_file_not_found_error
from we0_agent.core.mcp.builtins.utils.replacers import replace
from we0_agent.core.mcp.builtins.utils.shell_result import build_shell_result
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.arity import prefix as command_prefix
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance
from we0_agent.tui.tool_labels import first_command_line

DEFAULT_READ_LIMIT = 2000
DEFAULT_TIMEOUT_SECONDS = 120
MAX_TERMINAL_OUTPUT_BYTES = 50 * 1024

READ_DESCRIPTION = dedent("""Reads a file via the ACP client filesystem bridge.

Use this tool when the ACP client advertises `fs/read_text_file`. The path can be absolute or
relative to the current session working directory. Results are returned with 1-based line numbers.
Use `offset` for 0-based paging and `limit` to bound the number of lines returned.""").strip()

WRITE_DESCRIPTION = dedent("""Writes a file via the ACP client filesystem bridge.

Use this tool when the ACP client advertises `fs/write_text_file`. The path can be absolute or
relative to the current session working directory. Prefer reading a file before overwriting it.""").strip()

BASH_DESCRIPTION = dedent("""Executes a shell command via the ACP client terminal bridge.

Use this tool when the ACP client advertises terminal support. Commands run in the current session
working directory by default. Use the `cwd` parameter instead of `cd && ...` patterns when possible.""").strip()

EDIT_DESCRIPTION = dedent("""Edits a file via the ACP client filesystem bridge.

Use this tool when the ACP client advertises both `fs/read_text_file` and `fs/write_text_file`.
It preserves the normal Edit semantics: replace `old_string` with `new_string`, and use
`replace_all=true` only when every occurrence should change.""").strip()


class ACPClientToolMount(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    tool_names: list[str] = Field(default_factory=list)
    tools: list[Any] = Field(default_factory=list)
    shadowed_tool_names: set[str] = Field(default_factory=set)
    mcp: FastMCP


def normalize_client_capabilities(raw: ClientCapabilities | dict[str, Any] | None) -> ClientCapabilities:
    if isinstance(raw, ClientCapabilities):
        return raw
    return ClientCapabilities.model_validate(raw or {})


def has_client_tool_overrides(capabilities: ClientCapabilities | dict[str, Any] | None) -> bool:
    normalized = normalize_client_capabilities(capabilities)
    fs = normalized.fs
    return bool(
        normalized.terminal
        or (fs and fs.read_text_file)
        or (fs and fs.write_text_file)
    )


def _resolve_path(cwd: str, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    return (Path(cwd) / path).resolve()


def _append_range_title(title: str, *, offset: int | None, limit: int | None) -> str:
    parts: list[str] = []
    if offset is not None:
        parts.append(f"L{offset}")
    if limit is not None:
        parts.append(f"+{limit}")
    if not parts:
        return title
    return f"{title} [{','.join(parts)}]"


def _format_read_output(content: str, *, offset: int | None, limit: int | None) -> str:
    if not content:
        return "<file>\n\n(Empty file)\n</file>"

    start_line = (offset or 0) + 1
    lines = content.splitlines()
    formatted_lines = [
        f"{start_line + index}| {line}"
        for index, line in enumerate(lines)
    ]

    output = "<file>\n"
    output += "\n".join(formatted_lines)

    last_line = start_line + len(lines) - 1
    if limit is not None and len(lines) >= limit:
        output += f"\n\n(Response may have more lines. Use 'offset' to read beyond line {last_line})"
    else:
        output += f"\n\n(Returned {len(lines)} lines)"

    output += "\n</file>"
    return output


def _external_path_permission_pattern(path: str | Path) -> str:
    path_obj = Path(path).resolve()
    if path_obj.exists() and path_obj.is_dir():
        return PermissionPatternResolver.directory_tree(path_obj)
    return PermissionPatternResolver.file_path(path_obj)


async def _collect_bash_permission_requirements(
        *,
        command: str,
        cwd: str,
) -> tuple[set[str], list[str], bool]:
    tree = get_parser().parse(bytes(command, "utf8"))
    if not tree:
        raise ToolError("Failed to parse command")

    external_patterns: set[str] = set()
    if not PermissionPatternResolver.is_project_path(cwd):
        external_patterns.add(_external_path_permission_pattern(cwd))

    requires_bash_permission = False
    command_patterns: list[str] = []

    def _append_command_pattern(pattern: str) -> None:
        normalized = pattern.strip()
        if not normalized:
            return
        if normalized not in command_patterns:
            command_patterns.append(normalized)

    for node in get_descendants_of_type(tree.root_node, "command"):
        parsed_command: list[str] = []
        for index in range(node.child_count):
            child = node.child(index)
            if child is None:
                continue
            if child.type not in {
                "command_name",
                "word",
                "string",
                "raw_string",
                "concatenation",
            }:
                continue
            if child.text:
                parsed_command.append(child.text.decode("utf8"))

        if parsed_command and parsed_command[0] in {"cd", "rm", "cp", "mv", "mkdir", "touch", "chmod", "chown", "cat"}:
            for arg in parsed_command[1:]:
                if arg.startswith("-") or (parsed_command[0] == "chmod" and arg.startswith("+")):
                    continue

                proc = await asyncio.create_subprocess_shell(
                    f"realpath {shlex.quote(arg)}",
                    cwd=cwd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                resolved = stdout.decode("utf8").strip()
                if not resolved:
                    continue

                if sys.platform == "win32" and re.match(r"^/[a-z]/", resolved):
                    normalized = re.sub(
                        r"^/([a-z])/",
                        lambda match: f"{match.group(1).upper()}:\\",
                        resolved,
                    ).replace("/", "\\")
                else:
                    normalized = resolved

                if not PermissionPatternResolver.is_project_path(normalized):
                    external_patterns.add(_external_path_permission_pattern(normalized))

        if parsed_command and parsed_command[0] != "cd":
            requires_bash_permission = True
            prefixed_tokens = command_prefix(parsed_command)
            if prefixed_tokens:
                _append_command_pattern(" ".join(prefixed_tokens))
            else:
                _append_command_pattern(parsed_command[0])

    return external_patterns, command_patterns, requires_bash_permission


async def build_client_tool_mount(
        *,
        client: acp.Client,
        capabilities: ClientCapabilities | dict[str, Any] | None,
        session_id: str,
        cwd: str,
) -> ACPClientToolMount | None:
    normalized = normalize_client_capabilities(capabilities)
    fs = normalized.fs
    can_read = bool(fs and fs.read_text_file)
    can_write = bool(fs and fs.write_text_file)
    can_terminal = bool(normalized.terminal)

    if not any((can_read, can_write, can_terminal)):
        return None

    toolset = FastMCP(name=f"we0-acp-client-{session_id}")
    session_cwd = cwd
    shadowed_tool_names: set[str] = set()

    if can_read:
        shadowed_tool_names.add(Constants.ToolNames.READ)

        @toolset.tool(name=Constants.ToolNames.READ, description=READ_DESCRIPTION)
        async def read(
                filepath: str,
                ctx: ToolContext,
                offset: int | None = Field(default=None, ge=0, description="0-based line offset"),
                limit: int | None = Field(default=None, gt=0, description="Maximum number of lines to read"),
        ) -> ToolResult:
            effective_limit = limit if limit is not None else DEFAULT_READ_LIMIT
            resolved_path = _resolve_path(session_cwd, filepath)
            resolved = resolved_path.as_posix()
            if not PermissionPatternResolver.is_project_path(resolved):
                permission_pattern = PermissionPatternResolver.file_path(resolved)
                await ctx.tool_ask(
                    permission=Constants.PermissionNames.READ,
                    patterns=[permission_pattern],
                    always=[permission_pattern],
                )
            await ctx.tool_metadata(
                title=_append_range_title(
                    Instance.display_path(resolved),
                    offset=offset,
                    limit=limit,
                ),
            )

            try:
                response = await client.read_text_file(
                    path=resolved,
                    session_id=ctx.tool_session_id,
                    line=(offset + 1) if offset is not None else None,
                    limit=effective_limit,
                )
            except Exception as exc:  # pragma: no cover - transport/runtime failures
                raise ToolError(f"ACP client read failed: {exc}") from exc

            FileTime.read(ctx.tool_session_id, resolved)
            return ToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=_format_read_output(
                            response.content,
                            offset=offset,
                            limit=effective_limit,
                        ),
                    )
                ]
            )

    if can_write:
        shadowed_tool_names.add(Constants.ToolNames.WRITE)

        @toolset.tool(name=Constants.ToolNames.WRITE, description=WRITE_DESCRIPTION)
        async def write(filepath: str, content: str, ctx: ToolContext) -> ToolResult:
            resolved_path = _resolve_path(session_cwd, filepath)
            resolved = resolved_path.as_posix()
            display = Instance.display_path(resolved)

            if resolved_path.exists():
                try:
                    await FileTime.assert_read(ctx.tool_session_id, resolved)
                except RuntimeError as exc:
                    raise ToolError(str(exc)) from exc

            if not PermissionPatternResolver.is_project_path(resolved):
                permission_pattern = PermissionPatternResolver.file_path(resolved)
                await ctx.tool_ask(
                    permission=Constants.PermissionNames.WRITE,
                    patterns=[permission_pattern],
                    always=[permission_pattern],
                    metadata={
                        "filepath": resolved,
                        "old_text": None,
                        "new_text": content,
                    },
                )
            await ctx.tool_metadata(title=display)

            try:
                await client.write_text_file(
                    content=content,
                    path=resolved,
                    session_id=ctx.tool_session_id,
                )
            except Exception as exc:  # pragma: no cover - transport/runtime failures
                raise ToolError(f"ACP client write failed: {exc}") from exc

            FileTime.read(ctx.tool_session_id, resolved)
            return ToolResult(
                content=[TextContent(type="text", text="Wrote file successfully.")],
                structured_content={
                    "filepath": resolved,
                    "old_text": None,
                    "new_text": content,
                },
            )

    if can_read and can_write:
        shadowed_tool_names.add(Constants.ToolNames.EDIT)

        @toolset.tool(name=Constants.ToolNames.EDIT, description=EDIT_DESCRIPTION)
        async def edit(
                filepath: str,
                old_string: str,
                new_string: str,
                ctx: ToolContext,
                replace_all: bool | None = Field(default=False),
        ) -> ToolResult:
            if old_string == new_string:
                raise ToolError("old_string and new_string must be different")

            resolved_path = _resolve_path(session_cwd, filepath)
            resolved = resolved_path.as_posix()
            display = Instance.display_path(resolved)

            if resolved_path.is_dir():
                raise ToolError(f"Path is a directory, not a file: {resolved}")

            await ctx.tool_metadata(title=display)

            if old_string == "":
                if resolved_path.exists():
                    try:
                        existing_response = await client.read_text_file(
                            path=resolved,
                            session_id=ctx.tool_session_id,
                        )
                    except Exception as exc:  # pragma: no cover - transport/runtime failures
                        raise ToolError(f"ACP client read failed: {exc}") from exc
                    if existing_response.content:
                        raise ToolError(
                            "old_string is empty but target file is not empty. "
                            "Refusing to overwrite existing content."
                        )

                diff = generate_diff("", new_string, resolved_path)
                if not PermissionPatternResolver.is_project_path(resolved):
                    permission_pattern = PermissionPatternResolver.file_path(resolved)
                    await ctx.tool_ask(
                        permission=Constants.PermissionNames.EDIT,
                        patterns=[permission_pattern],
                        always=[permission_pattern],
                        metadata={
                            "filepath": resolved,
                            "diff": diff,
                            "old_text": None,
                            "new_text": new_string,
                        },
                    )
                try:
                    await client.write_text_file(
                        content=new_string,
                        path=resolved,
                        session_id=ctx.tool_session_id,
                    )
                except Exception as exc:  # pragma: no cover - transport/runtime failures
                    raise ToolError(f"ACP client write failed: {exc}") from exc
                FileTime.read(ctx.tool_session_id, resolved)
                return ToolResult(
                    content=[TextContent(type="text", text="File created successfully.")],
                    structured_content={
                        "diff": diff,
                        "filepath": resolved,
                        "old_text": None,
                        "new_text": new_string,
                    },
                )

            try:
                await FileTime.assert_read(ctx.tool_session_id, resolved)
            except RuntimeError as exc:
                raise ToolError(str(exc)) from exc

            try:
                response = await client.read_text_file(
                    path=resolved,
                    session_id=ctx.tool_session_id,
                )
            except Exception as exc:  # pragma: no cover - transport/runtime failures
                if not resolved_path.exists():
                    raise ToolError(build_file_not_found_error(resolved_path)) from exc
                raise ToolError(f"ACP client read failed: {exc}") from exc

            content_old = response.content
            try:
                content_new = replace(content_old, old_string, new_string, replace_all or False)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

            diff = generate_diff(content_old, content_new, resolved_path)
            if not PermissionPatternResolver.is_project_path(resolved):
                permission_pattern = PermissionPatternResolver.file_path(resolved)
                await ctx.tool_ask(
                    permission=Constants.PermissionNames.EDIT,
                    patterns=[permission_pattern],
                    always=[permission_pattern],
                    metadata={
                        "filepath": resolved,
                        "diff": diff,
                        "old_text": content_old,
                        "new_text": content_new,
                    },
                )
            try:
                await client.write_text_file(
                    content=content_new,
                    path=resolved,
                    session_id=ctx.tool_session_id,
                )
            except Exception as exc:  # pragma: no cover - transport/runtime failures
                raise ToolError(f"ACP client write failed: {exc}") from exc

            FileTime.read(ctx.tool_session_id, resolved)
            return ToolResult(
                content=[TextContent(type="text", text="Edit applied successfully.")],
                structured_content={
                    "diff": diff,
                    "filepath": resolved,
                    "old_text": content_old,
                    "new_text": content_new,
                },
            )

    if can_terminal:
        shadowed_tool_names.add(Constants.ToolNames.BASH)

        @toolset.tool(name=Constants.ToolNames.BASH, description=BASH_DESCRIPTION)
        async def bash(
                command: str,
                description: str,
                ctx: ToolContext,
                timeout: int | None = Field(default=DEFAULT_TIMEOUT_SECONDS, gt=0),
                cwd: str | None = Field(default=None, description="Working directory for the command"),
                run_in_background: bool | None = Field(default=False),
        ) -> ToolResult:
            if run_in_background:
                from we0_agent.core.mcp.builtins.bash import bash as builtin_bash

                return await builtin_bash(
                    command=command,
                    description=description,
                    ctx=ctx,
                    timeout=timeout,
                    cwd=cwd,
                    run_in_background=True,
                )

            working_dir_path = _resolve_path(session_cwd, cwd) if cwd else Path(session_cwd).resolve()
            working_dir = working_dir_path.as_posix()
            external_patterns, command_patterns, requires_bash_permission = await _collect_bash_permission_requirements(
                command=command,
                cwd=working_dir,
            )
            if external_patterns:
                await ctx.tool_ask(
                    permission=Constants.PermissionNames.EXTERNAL_DIRECTORY,
                    patterns=list(external_patterns),
                    always=list(external_patterns),
                )

            if requires_bash_permission and external_patterns:
                bash_patterns = command_patterns if command_patterns else ["*"]
                await ctx.tool_ask(
                    permission=Constants.PermissionNames.BASH,
                    patterns=bash_patterns,
                    always=bash_patterns,
                    metadata={
                        "command": command,
                        "cwd": working_dir,
                        "description": description,
                        "run_in_background": False,
                    },
                )
            await ctx.tool_metadata(
                title=first_command_line(command) or description,
                metadata={"detail_kind": "shell", "transport": "acp-terminal"},
            )

            terminal_id: str | None = None
            timed_out = False
            exit_code: int | None = None
            signal: str | None = None
            output_response = None

            try:
                create_response = await client.create_terminal(
                    command="/bin/zsh",
                    args=["-lc", command],
                    cwd=working_dir,
                    output_byte_limit=MAX_TERMINAL_OUTPUT_BYTES,
                    session_id=ctx.tool_session_id,
                )
                terminal_id = create_response.terminal_id
                await ctx.tool_metadata(
                    title=first_command_line(command) or description,
                    metadata={
                        "detail_kind": "shell",
                        "transport": "acp-terminal",
                        "terminal_id": terminal_id,
                    },
                )

                wait_task = asyncio.create_task(client.wait_for_terminal_exit(
                    session_id=ctx.tool_session_id,
                    terminal_id=terminal_id,
                ))
                abort_task = asyncio.create_task(ctx.tool_abort.wait())
                exit_response = None

                try:
                    done, _ = await asyncio.wait(
                        {wait_task, abort_task},
                        timeout=timeout or DEFAULT_TIMEOUT_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if not done:
                        timed_out = True
                        wait_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await wait_task
                        await client.kill_terminal(
                            session_id=ctx.tool_session_id,
                            terminal_id=terminal_id,
                        )
                        exit_response = await asyncio.wait_for(
                            client.wait_for_terminal_exit(
                                session_id=ctx.tool_session_id,
                                terminal_id=terminal_id,
                            ),
                            timeout=5.0,
                        )
                    elif abort_task in done:
                        wait_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await wait_task
                        await client.kill_terminal(
                            session_id=ctx.tool_session_id,
                            terminal_id=terminal_id,
                        )
                        exit_response = await asyncio.wait_for(
                            client.wait_for_terminal_exit(
                                session_id=ctx.tool_session_id,
                                terminal_id=terminal_id,
                            ),
                            timeout=5.0,
                        )
                    else:
                        exit_response = await wait_task
                finally:
                    abort_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await abort_task

                if exit_response is not None:
                    exit_code = exit_response.exit_code
                    signal = exit_response.signal

                output_response = await client.terminal_output(
                    session_id=ctx.tool_session_id,
                    terminal_id=terminal_id,
                )
            except Exception as exc:  # pragma: no cover - transport/runtime failures
                raise ToolError(f"ACP terminal execution failed: {exc}") from exc
            finally:
                if terminal_id is not None:
                    with suppress(Exception):
                        await client.release_terminal(
                            session_id=ctx.tool_session_id,
                            terminal_id=terminal_id,
                        )

            if output_response is None:
                raise ToolError("ACP terminal execution failed: missing terminal output")

            final_output, result_metadata = build_shell_result(
                output_response.output,
                transport="acp-terminal",
                timed_out=timed_out,
                timeout_seconds=timeout,
                exit_code=exit_code,
                signal=signal,
                transport_output_truncated=output_response.truncated,
                transport_output_byte_limit=MAX_TERMINAL_OUTPUT_BYTES,
            )
            result_metadata.update({
                "terminal_id": terminal_id,
                "terminal_output_data": output_response.output,
            })
            return ToolResult(
                content=(
                    [TextContent(type="text", text=final_output)]
                    if final_output
                    else None
                ),
                structured_content=result_metadata,
            )

    tools = list(await toolset.list_tools())
    return ACPClientToolMount(
        session_id=session_id,
        tool_names=[tool.name for tool in tools],
        tools=tools,
        shadowed_tool_names=shadowed_tool_names,
        mcp=toolset,
    )
