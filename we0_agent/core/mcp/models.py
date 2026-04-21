from __future__ import annotations

from typing import Any, Callable, Awaitable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CanUseToolResult(BaseModel):
    """Result of a ``can_use_tool`` runtime check.

    1:1 with Claude Code's canUseTool return type.
    """
    behavior: Literal["allow", "deny"]
    message: str | None = None
    updated_input: dict[str, Any] | None = None
    decision_reason: dict[str, str] | None = None


# Callable type: async (tool_name: str, tool_input: dict) -> CanUseToolResult
CanUseToolCallback = Callable[[str, dict[str, Any]], Awaitable[CanUseToolResult]]


MCPServerRuntimeState = Literal["connected", "connecting", "disabled", "failed", "unknown"]


class SessionToolOverlay(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    tools: list[Any] = Field(default_factory=list)
    lazy_tool_names: set[str] = Field(default_factory=set)
    shadowed_tool_names: set[str] = Field(default_factory=set)
    trusted_roots: set[str] = Field(default_factory=set)
    attachment: Any = None
    can_use_tool: CanUseToolCallback | None = Field(default=None, exclude=True)
    """Runtime tool interceptor (1:1 with CC's canUseTool).

    When set, called before every tool execution. If it returns ``deny``,
    the tool call is rejected with the provided message — but the tool
    **remains visible** in the schema (preserving prompt cache).
    """


class MCPServerRuntimeStatus(BaseModel):
    class ServerInfo(BaseModel):
        name: str
        version: str

    state: MCPServerRuntimeState = "unknown"
    active_tool_count: int = 0
    total_tool_count: int = 0
    error: str | None = None
    protocol_version: str | int | None = None
    server_info: ServerInfo | None = None
    instructions: str | None = None


class MCPServerInstruction(BaseModel):
    server_name: str
    display_name: str
    instructions: str
