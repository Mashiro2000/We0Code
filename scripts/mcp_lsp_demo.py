#!/usr/bin/env python3
"""Minimal standalone MCP server that exposes only the LSP tool.

This demo is intentionally isolated from the main CLI. It binds one MCP server
process to one project directory and reuses the existing LSP core without the
internal ToolContext/session/permission flow used by the coding agent.

Examples:
  uv run python scripts/mcp_lsp_demo.py --project-dir /path/to/project
  uv run python scripts/mcp_lsp_demo.py --project-dir . --transport streamable-http --port 9000
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Annotated

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from lsprotocol.types import Position, Range
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.config.alma_init import ensure_alma_config
from we0_agent.core.lsp.client import path_to_uri
from we0_agent.core.lsp.lsp import Lsp, LSPState
from we0_agent.core.lsp.lsp_config_loader import clear_lsp_config_loader_cache
from we0_agent.core.project.instance import Instance


class Operations(str):
    goToDefinition = "goToDefinition"
    findReferences = "findReferences"
    hover = "hover"
    documentSymbol = "documentSymbol"
    workspaceSymbol = "workspaceSymbol"
    goToImplementation = "goToImplementation"
    prepareCallHierarchy = "prepareCallHierarchy"
    incomingCalls = "incomingCalls"
    outgoingCalls = "outgoingCalls"


POSITION_OPERATIONS = {
    Operations.goToDefinition,
    Operations.findReferences,
    Operations.hover,
    Operations.goToImplementation,
    Operations.prepareCallHierarchy,
    Operations.incomingCalls,
    Operations.outgoingCalls,
}


DESCRIPTION = """Interact with Language Server Protocol (LSP) servers to get code intelligence features.

Supported operations:
- goToDefinition: Find where a symbol is defined
- findReferences: Find all references to a symbol
- hover: Get hover information (documentation, type info) for a symbol
- documentSymbol: Get all symbols in a document
- workspaceSymbol: Search for symbols across the entire workspace
- goToImplementation: Find implementations of an interface or abstract method
- prepareCallHierarchy: Get call hierarchy item at a position
- incomingCalls: Find all callers of the symbol at a position
- outgoingCalls: Find all callees of the symbol at a position

Coordinates are 1-based:
- First line: line=1
- First character: character=1
""".strip()


def convert_lsp_to_1based(obj):
    """Convert LSP protocol objects from 0-based to 1-based coordinates."""
    if obj is None:
        return None
    if isinstance(obj, Position):
        return {"line": obj.line + 1, "character": obj.character + 1}
    if isinstance(obj, Range):
        return {
            "start": convert_lsp_to_1based(obj.start),
            "end": convert_lsp_to_1based(obj.end),
        }
    if isinstance(obj, list):
        return [convert_lsp_to_1based(item) for item in obj]
    if isinstance(obj, dict):
        converted = {}
        for key, value in obj.items():
            if key in {"line", "character"} and isinstance(value, int):
                converted[key] = value + 1
            else:
                converted[key] = convert_lsp_to_1based(value)
        return converted
    try:
        import attrs

        if attrs.has(obj.__class__):
            return convert_lsp_to_1based(attrs.asdict(obj))
    except Exception:
        pass
    return obj


async def _bootstrap_lsp_only() -> None:
    # Keep the demo isolated from the main runtime: only settings + LSP.
    ensure_alma_config()
    SettingsStore.clear_cache()
    SettingsStore.refresh()
    clear_lsp_config_loader_cache()
    Lsp.lsp_state = LSPState()
    await Lsp.init()


def create_server(project_dir: str) -> FastMCP:
    server = FastMCP(name="we0-lsp-demo")
    resolved_project_dir = str(Path(project_dir).expanduser().resolve())

    @server.tool(name="LSP", description=DESCRIPTION)
    async def lsp_tool(
        operation: Annotated[str, Field(description="The LSP operation to perform")],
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
    ) -> ToolResult:
        async def _run() -> ToolResult:
            operation_name = (operation or "").strip()
            if operation_name not in {
                Operations.goToDefinition,
                Operations.findReferences,
                Operations.hover,
                Operations.documentSymbol,
                Operations.workspaceSymbol,
                Operations.goToImplementation,
                Operations.prepareCallHierarchy,
                Operations.incomingCalls,
                Operations.outgoingCalls,
            }:
                raise ToolError(f"Unknown operation: {operation_name}")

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

            if operation_name in POSITION_OPERATIONS:
                if path_obj is None or file_path is None or display is None:
                    raise ToolError(f"{operation_name} requires path")
                if line is None or character is None:
                    raise ToolError(f"{operation_name} requires line and character")
                if not path_obj.exists():
                    raise ToolError(f"File not found: {file_path}")
                if not await Lsp.has_clients(file_path):
                    raise ToolError("No LSP server available for this file type.")
                await Lsp.touch_file(file_path, wait_for_diagnostics=True)
                position = {
                    "file": file_path,
                    "line": line - 1,
                    "character": character - 1,
                }
            elif operation_name == Operations.documentSymbol:
                if path_obj is None or file_path is None or display is None:
                    raise ToolError("documentSymbol requires path")
                if not path_obj.exists():
                    raise ToolError(f"File not found: {file_path}")
                if not await Lsp.has_clients(file_path):
                    raise ToolError("No LSP server available for this file type.")
                await Lsp.touch_file(file_path, wait_for_diagnostics=True)
                uri = path_to_uri(file_path)
            elif operation_name == Operations.workspaceSymbol:
                query_text = (query or "").strip()
                if not query_text:
                    raise ToolError("workspaceSymbol requires query")
                if path_obj is not None and file_path is not None:
                    if not path_obj.exists():
                        raise ToolError(f"File not found: {file_path}")
                    if not await Lsp.has_clients(file_path):
                        raise ToolError("No LSP server available for this file type.")
                    await Lsp.touch_file(file_path, wait_for_diagnostics=False)
                elif not Lsp.lsp_state.clients:
                    raise ToolError("workspaceSymbol requires path when no LSP client is active")
            else:
                raise ToolError(f"Unknown operation: {operation_name}")

            match operation_name:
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
                    raise ToolError(f"Unknown operation: {operation_name}")

            result_1based = convert_lsp_to_1based(result)
            if len(result) == 0:
                output = f"No results found for {operation_name}"
            else:
                import json

                output = json.dumps(result_1based, indent=2, ensure_ascii=False)

            display_prefix = query_text if operation_name == Operations.workspaceSymbol else display
            location_prefix = (
                f"{display_prefix}:{line}:{character}"
                if operation_name in POSITION_OPERATIONS
                else display_prefix
            )
            return ToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=f"<lsp-result>\n{location_prefix}\n\n{output}\n</lsp-result>",
                    )
                ]
            )

        return await Instance.provide(resolved_project_dir, _run, init=_bootstrap_lsp_only)

    return server


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Standalone LSP-only MCP demo server")
    parser.add_argument("--project-dir", required=True, help="Workspace directory to bind this server to")
    parser.add_argument(
        "--transport",
        default="stdio",
        choices=["stdio", "http", "sse", "streamable-http"],
        help="MCP transport to serve",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host when using an HTTP transport")
    parser.add_argument("--port", default=8000, type=int, help="HTTP port when using an HTTP transport")
    parser.add_argument("--path", default="/mcp", help="HTTP path when using an HTTP transport")
    parser.add_argument("--log-level", default="info", help="FastMCP log level")
    parser.add_argument("--show-banner", action="store_true", help="Show FastMCP banner on startup")
    return parser.parse_args()


async def warm_up(project_dir: str) -> None:
    await Instance.provide(project_dir, lambda: None, init=_bootstrap_lsp_only)


def main() -> None:
    args = parse_args()
    project_dir = str(Path(args.project_dir).expanduser().resolve())

    asyncio.run(warm_up(project_dir))

    server = create_server(project_dir)
    if args.transport == "stdio":
        server.run(
            transport="stdio",
            show_banner=args.show_banner,
            log_level=args.log_level,
        )
        return

    server.run(
        transport=args.transport,
        show_banner=args.show_banner,
        host=args.host,
        port=args.port,
        path=args.path,
        log_level=args.log_level,
    )


if __name__ == "__main__":
    main()
