import json
from enum import Enum
from pathlib import Path
from textwrap import dedent
from typing import Annotated
from urllib.parse import unquote, urlparse

import attrs
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from lsprotocol.types import Range, Position
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.lsp.client import path_to_uri
from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.mcp.builtins.utils.result_format import build_lsp_result
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance

mcp = FastMCP()

description = dedent(
    """Interact with Language Server Protocol (LSP) servers to get code intelligence features.

Supported operations:
- goToDefinition: Find where a symbol is defined
- findReferences: Find all references to a symbol
- hover: Get hover information (documentation, type info) for a symbol
- documentSymbol: Get all symbols (functions, classes, variables) in a document
- workspaceSymbol: Search for symbols across the entire workspace
- goToImplementation: Find implementations of an interface or abstract method
- prepareCallHierarchy: Get call hierarchy item at a position (functions/methods)
- incomingCalls: Find all functions/methods that call the function at a position
- outgoingCalls: Find all functions/methods called by the function at a position

Parameter requirements:
- goToDefinition / findReferences / hover / goToImplementation / prepareCallHierarchy / incomingCalls / outgoingCalls:
  require path + line + character
- documentSymbol:
  requires path only
- workspaceSymbol:
  requires query; path is optional and can be used to initialize a matching LSP client if needed

📍 COORDINATE SYSTEM:
  Position-based operations use 1-based coordinates to match the Read tool output.
  - First line: line=1
  - Second line: line=2
  - First character: character=1

  This makes it easy to use line numbers directly from Read tool output.
  (Internally converts to 0-based for LSP protocol)

Note: LSP servers must be configured for the file type. If no server is available, an error will be returned.""").strip()


class Operations(str, Enum):
    goToDefinition = 'goToDefinition'
    findReferences = 'findReferences'
    hover = 'hover'
    documentSymbol = 'documentSymbol'
    workspaceSymbol = 'workspaceSymbol'
    goToImplementation = 'goToImplementation'
    prepareCallHierarchy = 'prepareCallHierarchy'
    incomingCalls = 'incomingCalls'
    outgoingCalls = 'outgoingCalls'


POSITION_OPERATIONS = {
    Operations.goToDefinition,
    Operations.findReferences,
    Operations.hover,
    Operations.goToImplementation,
    Operations.prepareCallHierarchy,
    Operations.incomingCalls,
    Operations.outgoingCalls,
}


def convert_lsp_to_1based(obj):
    """
    Convert LSP objects (Hover, Location, etc.) to 1-based coordinate dict.

    Args:
        obj: LSP object or list of LSP objects (0-based coordinates)

    Returns:
        Dict or list of dicts with 1-based coordinates
    """
    if obj is None:
        return None

    # Handle Position object
    if isinstance(obj, Position):
        return {
            'line': obj.line + 1,
            'character': obj.character + 1
        }

    # Handle Range object
    if isinstance(obj, Range):
        return {
            'start': convert_lsp_to_1based(obj.start),
            'end': convert_lsp_to_1based(obj.end)
        }

    # Handle Hover and other attrs classes
    if attrs.has(obj.__class__):
        dict_obj = attrs.asdict(obj)
        return convert_dict_coords(dict_obj)

    # Handle list
    if isinstance(obj, list):
        return [convert_lsp_to_1based(item) for item in obj]

    # Handle dict (already converted by attrs.asdict)
    if isinstance(obj, dict):
        return convert_dict_coords(obj)

    return obj


def convert_dict_coords(obj):
    """
    Recursively convert coordinate fields in dict from 0-based to 1-based.
    """
    if isinstance(obj, dict):
        return {
            k: (v + 1 if k in ('line', 'character') and isinstance(v, int)
                else convert_dict_coords(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [convert_dict_coords(item) for item in obj]
    return obj


def _file_uri_to_path(uri: str) -> str | None:
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return None
    parsed = urlparse(uri)
    path = unquote(parsed.path or "")
    if not path:
        return None
    if parsed.netloc:
        return f"//{parsed.netloc}{path}"
    return path


def _lsp_location_from_dict(obj: dict) -> dict[str, int | str] | None:
    uri = obj.get("uri") or obj.get("targetUri")
    path = _file_uri_to_path(uri) if isinstance(uri, str) else None
    if not path:
        return None

    range_obj = None
    for key in ("range", "targetSelectionRange", "selectionRange"):
        value = obj.get(key)
        if isinstance(value, dict):
            range_obj = value
            break

    line = None
    if isinstance(range_obj, dict):
        start = range_obj.get("start")
        if isinstance(start, dict):
            start_line = start.get("line")
            if isinstance(start_line, int):
                line = start_line

    location: dict[str, int | str] = {"path": path}
    if isinstance(line, int):
        location["line"] = line
    return location


def extract_lsp_locations(value: object, *, limit: int = 5) -> list[dict[str, int | str]]:
    locations: list[dict[str, int | str]] = []
    seen: set[tuple[str, int | None]] = set()

    def _visit(node: object) -> None:
        if len(locations) >= limit:
            return
        if isinstance(node, dict):
            if location := _lsp_location_from_dict(node):
                key = (
                    str(location["path"]),
                    int(location["line"]) if isinstance(location.get("line"), int) else None,
                )
                if key not in seen:
                    seen.add(key)
                    locations.append(location)
                    if len(locations) >= limit:
                        return
            for value in node.values():
                _visit(value)
        elif isinstance(node, list):
            for item in node:
                _visit(item)

    _visit(value)
    return locations


@mcp.tool(name=Constants.ToolNames.LSP, description=description)
async def lsp(
        ctx: ToolContext,
        operation: Annotated[Operations, Field(description="The LSP operation to perform")],
        path: Annotated[
            str | None,
            Field(description="Required for file-based operations. Optional for workspaceSymbol."),
        ] = None,
        line: Annotated[
            int | None,
            Field(ge=1, description="Required for position-based operations. 1-based."),
        ] = None,
        character: Annotated[
            int | None,
            Field(ge=1, description="Required for position-based operations. 1-based."),
        ] = None,
        query: Annotated[
            str | None,
            Field(description="Required for workspaceSymbol."),
        ] = None,
):
    path_obj: Path | None = None
    file_path: str | None = None
    display: str | None = None
    position: dict[str, int | str] | None = None
    uri: str | None = None
    query_text: str | None = None
    if path:
        if Path(path).is_absolute():
            path_obj = Path(path).resolve()
        else:
            path_obj = (Path(Instance.directory()) / path).resolve()
        file_path = path_obj.as_posix()
        display = Instance.display_path(file_path)

    if file_path is not None and not PermissionPatternResolver.is_project_path(file_path):
        permission_pattern = PermissionPatternResolver.file_path(file_path)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.LSP,
            patterns=[permission_pattern],
            always=[permission_pattern],
        )

    if operation in POSITION_OPERATIONS:
        if path_obj is None or file_path is None or display is None:
            raise ToolError(f"{operation.value} requires path")
        if line is None or character is None:
            raise ToolError(f"{operation.value} requires line and character")
        if not path_obj.exists():
            raise ToolError(f"File not found: {file_path}")
        available = await Lsp.has_clients(file_path)
        if not available:
            raise ToolError("No LSP server available for this file type.")
        await ctx.tool_metadata(title=f"{operation.value} {display}:{line}:{character}")
        await Lsp.touch_file(file_path, wait_for_diagnostics=True)
        position = {
            "file": file_path,
            "line": line - 1,
            "character": character - 1,
        }
    elif operation == Operations.documentSymbol:
        if path_obj is None or file_path is None or display is None:
            raise ToolError("documentSymbol requires path")
        if not path_obj.exists():
            raise ToolError(f"File not found: {file_path}")
        available = await Lsp.has_clients(file_path)
        if not available:
            raise ToolError("No LSP server available for this file type.")
        await ctx.tool_metadata(title=f"{operation.value} {display}")
        await Lsp.touch_file(file_path, wait_for_diagnostics=True)
        uri = path_to_uri(file_path)
    elif operation == Operations.workspaceSymbol:
        query_text = (query or "").strip()
        if not query_text:
            raise ToolError("workspaceSymbol requires query")
        if path_obj is not None and file_path is not None:
            if not path_obj.exists():
                raise ToolError(f"File not found: {file_path}")
            available = await Lsp.has_clients(file_path)
            if not available:
                raise ToolError("No LSP server available for this file type.")
            await Lsp.touch_file(file_path, wait_for_diagnostics=False)
        elif not Lsp.lsp_state.clients:
            raise ToolError("workspaceSymbol requires path when no LSP client is active")
        await ctx.tool_metadata(title=f"{operation.value} {query_text}")
    else:
        raise ToolError(f"Unknown operation: {operation.value}")

    result = []
    match operation:
        case Operations.goToDefinition:
            assert position is not None
            result = await Lsp.definition(position)
        case Operations.findReferences:
            assert position is not None
            result = await Lsp.references(position)
        case Operations.hover:
            assert position is not None
            result = await Lsp.hover(position)
        case Operations.documentSymbol:
            assert uri is not None
            result = await Lsp.document_symbol(uri)
        case Operations.workspaceSymbol:
            assert query_text is not None
            result = await Lsp.workspace_symbol(query_text)
        case Operations.goToImplementation:
            assert position is not None
            result = await Lsp.implementation(position)
        case Operations.prepareCallHierarchy:
            assert position is not None
            result = await Lsp.prepare_call_hierarchy(position)
        case Operations.incomingCalls:
            assert position is not None
            result = await Lsp.incoming_calls(position)
        case Operations.outgoingCalls:
            assert position is not None
            result = await Lsp.outgoing_calls(position)
        case _:
            raise ToolError(f"Unknown operation: {operation}")

    result_1based = convert_lsp_to_1based(result)

    if len(result) == 0:
        output = f"No results found for {operation.value}"
    else:
        output = json.dumps(result_1based, indent=2, ensure_ascii=False)

    display_prefix = query_text if operation == Operations.workspaceSymbol else display
    assert display_prefix is not None
    location_prefix = (
        f"{display_prefix}:{line}:{character}"
        if operation in POSITION_OPERATIONS
        else display_prefix
    )
    final_output, result_metadata = build_lsp_result(
        operation=operation.value,
        target=location_prefix,
        body=output,
        metadata={
            **({"filepath": file_path} if file_path is not None else {}),
            **({"line": line, "character": character} if operation in POSITION_OPERATIONS else {}),
            **({"query": query_text} if operation == Operations.workspaceSymbol else {}),
            **({"locations": extract_lsp_locations(result_1based)} if result_1based is not None else {}),
            "result_count": len(result),
        },
    )
    return ToolResult(
        content=[TextContent(type="text", text=final_output)],
        structured_content=result_metadata,
    )


@mcp.tool(name=Constants.ToolNames.LSP_DIAGNOSTICS, description="do not use")
async def lsp_diagnostics(
        ctx: ToolContext,
        path: str = Field(..., description="The path to the file to get diagnostics.")
):
    if Path(path).is_absolute():
        path_obj = Path(path).resolve()
    else:
        path_obj = (Path(Instance.directory()) / path).resolve()

    file_path = path_obj.as_posix()
    display = Instance.display_path(file_path)
    if not PermissionPatternResolver.is_project_path(file_path):
        permission_pattern = PermissionPatternResolver.file_path(file_path)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.LSP,
            patterns=[permission_pattern],
            always=[permission_pattern],
        )
    if not path_obj.exists():
        raise ToolError(f"File not found: {file_path}")

    available = await Lsp.has_clients(file_path)
    if not available:
        raise ToolError("No LSP server available for this file type.")

    await Lsp.touch_file(file_path, wait_for_diagnostics=True)
    diagnostics = await Lsp.diagnostics()
    diagnostic_infos = diagnostics.get(file_path, [])

    if errors := [Lsp.pretty_diagnostic(info) for info in diagnostic_infos]:
        output = "\n".join(errors)
    else:
        output = "No errors found"
    final_output, result_metadata = build_lsp_result(
        operation="diagnostics",
        target=display,
        body=output,
        metadata={
            "filepath": file_path,
            "result_count": len(diagnostic_infos),
        },
    )

    return ToolResult(
        content=[TextContent(type="text", text=final_output)],
        structured_content=result_metadata,
    )


@mcp.tool(name=Constants.ToolNames.LSP_HOVER, description="do not use")
async def lsp_hover(
        ctx: ToolContext,
        path: str = Field(..., description="The path to the file to get hover information."),
        line: int = Field(..., ge=1, description="The line number (1-based. First line is 1)."),
        character: int = Field(..., ge=1,
                               description="The character offset (1-based. First character is 1)."),
):
    if Path(path).is_absolute():
        path_obj = Path(path).resolve()
    else:
        path_obj = (Path(Instance.directory()) / path).resolve()

    file_path = path_obj.as_posix()
    display = Instance.display_path(file_path)
    if not PermissionPatternResolver.is_project_path(file_path):
        permission_pattern = PermissionPatternResolver.file_path(file_path)
        await ctx.tool_ask(
            permission=Constants.PermissionNames.LSP,
            patterns=[permission_pattern],
            always=[permission_pattern],
        )
    if not path_obj.exists():
        raise ToolError(f"File not found: {file_path}")

    available = await Lsp.has_clients(file_path)
    if not available:
        raise ToolError("No LSP server available for this file type.")

    await Lsp.touch_file(file_path, wait_for_diagnostics=True)

    # Convert 1-based to 0-based for LSP protocol
    lsp_line = line - 1
    lsp_character = character - 1

    result = await Lsp.hover({
        "file": file_path,
        "line": lsp_line,
        "character": lsp_character,
    })

    # Convert to 1-based dict
    result_1based = convert_lsp_to_1based(result)

    if result and any(result):
        output = json.dumps(result_1based, indent=2, ensure_ascii=False)
    else:
        output = "No hover information available"
    final_output, result_metadata = build_lsp_result(
        operation="hover",
        target=f"{display}:{line}:{character}",
        body=output,
        metadata={
            "filepath": file_path,
            "line": line,
            "character": character,
            "result_count": len(result),
        },
    )

    return ToolResult(
        content=[TextContent(type="text", text=final_output)],
        structured_content=result_metadata,
    )
