import json
from enum import Enum
from pathlib import Path
from textwrap import dedent
from typing import Annotated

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
from we0_agent.core.mcp.context import ToolContext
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
    await ctx.tool_ask(
        permission=Constants.PermissionNames.LSP,
        patterns=["*"],
        always=["*"],
    )

    path_obj: Path | None = None
    file_path: str | None = None
    display: str | None = None
    if path:
        if Path(path).is_absolute():
            path_obj = Path(path).resolve()
        else:
            path_obj = (Path(Instance.directory()) / path).resolve()
        file_path = path_obj.as_posix()
        display = Instance.display_path(file_path)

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
            result = await Lsp.definition(position)
        case Operations.findReferences:
            result = await Lsp.references(position)
        case Operations.hover:
            result = await Lsp.hover(position)
        case Operations.documentSymbol:
            result = await Lsp.document_symbol(uri)
        case Operations.workspaceSymbol:
            result = await Lsp.workspace_symbol(query_text)
        case Operations.goToImplementation:
            result = await Lsp.implementation(position)
        case Operations.prepareCallHierarchy:
            result = await Lsp.prepare_call_hierarchy(position)
        case Operations.incomingCalls:
            result = await Lsp.incoming_calls(position)
        case Operations.outgoingCalls:
            result = await Lsp.outgoing_calls(position)
        case _:
            raise ToolError(f"Unknown operation: {operation}")

    # Convert LSP objects (0-based) to 1-based dict
    result_1based = convert_lsp_to_1based(result)

    # Log the result after conversion for debugging
    print(f"\n{'=' * 60}")
    print(f"LSP Result for {operation.value} (1-based):")
    print(f"{'=' * 60}")
    print(json.dumps(result_1based, indent=2, ensure_ascii=False))
    print(f"{'=' * 60}\n")

    if len(result) == 0:
        output = f"No results found for {operation.value}"
    else:
        output = json.dumps(result_1based, indent=2, ensure_ascii=False)

    display_prefix = query_text if operation == Operations.workspaceSymbol else display
    location_prefix = (
        f"{display_prefix}:{line}:{character}"
        if operation in POSITION_OPERATIONS
        else display_prefix
    )
    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=f"<lsp-result>\n{location_prefix}\n\n{output}\n</lsp-result>"
            )
        ]
    )


@mcp.tool(name=Constants.ToolNames.LSP_DIAGNOSTICS, description="do not use")
async def lsp_diagnostics(
        path: str = Field(..., description="The path to the file to get diagnostics.")
):
    if Path(path).is_absolute():
        path_obj = Path(path).resolve()
    else:
        path_obj = (Path(Instance.directory()) / path).resolve()

    file_path = path_obj.as_posix()
    display = Instance.display_path(file_path)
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

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=f"<lsp-diagnostics>\n{display}\n\n{output}\n</lsp-diagnostics>"
            )
        ]
    )


@mcp.tool(name=Constants.ToolNames.LSP_HOVER, description="do not use")
async def lsp_hover(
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

    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=f"<lsp-hover>\n{display}:{line}:{character}\n\n{output}\n</lsp-hover>"
            )
        ]
    )
