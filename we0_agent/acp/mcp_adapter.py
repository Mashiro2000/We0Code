from __future__ import annotations

import re
from typing import Any

import acp
from acp.schema import ClientCapabilities
from acp.schema import HttpHeader, HttpMcpServer, McpServerStdio, SseMcpServer
from fastmcp import FastMCP
from fastmcp.mcp_config import RemoteMCPServer, StdioMCPServer
from fastmcp.server import create_proxy
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.mcp.models import SessionToolOverlay
from .client_tools import ACPClientToolMount, build_client_tool_mount
from .models import McpServer

_SERVER_NAME_RE = re.compile(r"[^a-z0-9]+")


class SessionMCPMount(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    server_names: list[str] = Field(default_factory=list)
    tool_names: list[str] = Field(default_factory=list)
    tools: list[Any] = Field(default_factory=list)
    mcp: FastMCP


class SessionOverlayAttachment(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    mcp_mount: SessionMCPMount | None = None
    client_tool_mount: ACPClientToolMount | None = None


def _normalize_server_name(name: str, *, index: int) -> str:
    normalized = _SERVER_NAME_RE.sub("_", name.strip().lower()).strip("_")
    return normalized or f"server_{index}"


def _headers_to_dict(headers: list[HttpHeader]) -> dict[str, str]:
    return {header.name: header.value for header in headers}


def _env_to_dict(server: McpServerStdio) -> dict[str, str]:
    return {item.name: item.value for item in server.env}


def _mount_namespace(server_name: str) -> str:
    return f"mcp__{server_name}_"


def _to_fastmcp_config(server: McpServer) -> RemoteMCPServer | StdioMCPServer:
    if isinstance(server, HttpMcpServer):
        return RemoteMCPServer(
            url=server.url,
            transport="http",
            headers=_headers_to_dict(server.headers),
        )
    if isinstance(server, SseMcpServer):
        return RemoteMCPServer(
            url=server.url,
            transport="sse",
            headers=_headers_to_dict(server.headers),
        )
    if isinstance(server, McpServerStdio):
        return StdioMCPServer(
            command=server.command,
            args=list(server.args),
            env=_env_to_dict(server),
        )
    raise TypeError(f"Unsupported MCP server type: {type(server).__name__}")


async def build_session_mcp_mount(session_id: str, servers: list[McpServer]) -> SessionMCPMount:
    target = FastMCP(name=f"we0-acp-session-{session_id}")
    normalized_names: list[str] = []

    for index, server in enumerate(servers, start=1):
        normalized_name = _normalize_server_name(server.name, index=index)
        if normalized_name in normalized_names:
            raise ValueError(f"Duplicate ACP MCP server name: {server.name}")

        proxy = create_proxy({
            "mcpServers": {
                normalized_name: _to_fastmcp_config(server).model_dump(exclude_none=True),
            }
        })
        target.mount(proxy, namespace=_mount_namespace(normalized_name))
        normalized_names.append(normalized_name)

    tools = list(await target.list_tools())
    tool_names = [tool.name for tool in tools]
    if len(tool_names) != len(set(tool_names)):
        raise ValueError("ACP MCP tool names must be unique within a session")

    return SessionMCPMount(
        session_id=session_id,
        server_names=normalized_names,
        tool_names=tool_names,
        tools=tools,
        mcp=target,
    )


async def bind_session_mcp_servers(session_id: str, servers: list[McpServer]) -> None:
    if not servers:
        MCPServerManager.clear_session_overlay(session_id)
        return

    mount = await build_session_mcp_mount(session_id, servers)
    global_names = {tool.name for tool in await MCPServerManager.get_tools()}
    conflicts = sorted(global_names.intersection(mount.tool_names))
    if conflicts:
        raise ValueError(f"ACP MCP tool names conflict with existing tools: {', '.join(conflicts)}")

    MCPServerManager.set_session_overlay(
        session_id,
        SessionToolOverlay(
            tools=mount.tools,
            attachment=mount,
        ),
    )


async def bind_session_overlay(
        *,
        session_id: str,
        cwd: str,
        servers: list[McpServer],
        client: acp.Client,
        client_capabilities: ClientCapabilities | dict[str, Any] | None,
) -> None:
    mcp_mount = await build_session_mcp_mount(session_id, servers) if servers else None
    client_tool_mount = await build_client_tool_mount(
        client=client,
        capabilities=client_capabilities,
        session_id=session_id,
        cwd=cwd,
    )

    if mcp_mount is None and client_tool_mount is None:
        MCPServerManager.clear_session_overlay(session_id)
        return

    global_names = {tool.name for tool in await MCPServerManager.get_tools()}
    if mcp_mount is not None:
        conflicts = sorted(global_names.intersection(mcp_mount.tool_names))
        if conflicts:
            raise ValueError(f"ACP MCP tool names conflict with existing tools: {', '.join(conflicts)}")

    overlay_tools: list[Any] = []
    overlay_names: list[str] = []
    shadowed_tool_names: set[str] = set()

    if mcp_mount is not None:
        overlay_tools.extend(mcp_mount.tools)
        overlay_names.extend(mcp_mount.tool_names)

    if client_tool_mount is not None:
        overlay_tools.extend(client_tool_mount.tools)
        overlay_names.extend(client_tool_mount.tool_names)
        shadowed_tool_names.update(client_tool_mount.shadowed_tool_names)

    if len(overlay_names) != len(set(overlay_names)):
        raise ValueError("ACP session tool names must be unique")

    MCPServerManager.set_session_overlay(
        session_id,
        SessionToolOverlay(
            tools=overlay_tools,
            shadowed_tool_names=shadowed_tool_names,
            attachment=SessionOverlayAttachment(
                session_id=session_id,
                mcp_mount=mcp_mount,
                client_tool_mount=client_tool_mount,
            ),
        ),
    )
