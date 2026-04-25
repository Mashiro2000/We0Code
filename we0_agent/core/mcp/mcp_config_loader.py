from __future__ import annotations

from typing import Optional, Dict, List

from fastmcp.mcp_config import MCPConfig, StdioMCPServer, RemoteMCPServer
from fastmcp.utilities.types import FastMCPBaseModel
from pydantic import BaseModel, Field, field_validator

from we0_agent.common.constants.constants import Constants, ToolAccess, ToolAccessSource
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.log.log import current_log_file


class ToolFilterConfig(BaseModel):
    allowed: Optional[List[str]] = Field(
        default=None,
        description="Allowlist: only load these tools (supports regex, prefix with 'regex:')",
    )
    rejected: Optional[List[str]] = Field(
        default=None,
        description="Blocklist: exclude these tools (supports regex, prefix with 'regex:')",
    )


class ToolAccessConfig(BaseModel):
    sources: Optional[List[ToolAccessSource]] = Field(
        default=None,
        description="Allowlist of access sources (im/tui/acp). Omit to inherit default visibility; empty list denies all sources.",
    )

    def to_tool_access(self) -> ToolAccess:
        return ToolAccess(
            sources=None if self.sources is None else tuple(self.sources),
        )


class _EnhancedMCPServerMixin(FastMCPBaseModel):
    enabled: bool = Field(
        default=True,
        description="Whether to enable this server",
    )

    prefix: str | None = Field(
        default=None,
        description="Tool prefix when importing the server",
    )

    tool_filters: Optional[ToolFilterConfig] = Field(
        default=None,
        description="Tool filter configuration",
    )

    tool_access: Optional[Dict[str, ToolAccessConfig]] = Field(
        default=None,
        description="Per-tool access overrides keyed by tool name.",
    )

    lazy: bool | List[str] = Field(
        default=False,
        description=(
            "Deferred loading control. "
            "false = all tools load immediately (default); "
            "true = all tools deferred; "
            '["tool_a", "tool_b"] = only those tools deferred'
        ),
    )

    @field_validator("lazy")
    @classmethod
    def _validate_lazy(cls, v: bool | List[str]) -> bool | List[str]:
        if isinstance(v, list) and len(v) == 0:
            raise ValueError("lazy list must not be empty; use false to disable deferred loading")
        return v

    def is_tool_lazy(self, tool_name: str) -> bool:
        """判断指定工具是否应该 defer_loading"""
        if self.lazy is False:
            return False
        if self.lazy is True:
            return True
        # list[str]：只有列表中的工具才 deferred
        return tool_name in self.lazy

    def to_standard_mcp_server(self):
        """转换为标准 MCP 服务器配置对象（移除增强字段）"""
        config = self.model_dump(
            exclude={"enabled", "prefix", "tool_filters", "tool_access", "lazy"},
            exclude_none=True
        )

        if isinstance(self, EnhancedStdioMCPServer):
            return StdioMCPServer.model_validate(config)
        elif isinstance(self, EnhancedRemoteMCPServer):
            return RemoteMCPServer.model_validate(config)
        else:
            raise TypeError(f"Unknown config type: {type(self).__name__}")

    def access_for_tool(self, tool_name: str) -> ToolAccess | None:
        if not self.tool_access:
            return None
        access = self.tool_access.get(tool_name)
        if access is None:
            return None
        return access.to_tool_access()


class EnhancedStdioMCPServer(_EnhancedMCPServerMixin, StdioMCPServer):
    def to_transport(self):
        from fastmcp.client.transports import StdioTransport

        return StdioTransport(
            command=self.command,
            args=self.args,
            env=self.env,
            cwd=self.cwd,
            keep_alive=self.keep_alive,
            log_file=current_log_file(),
        )


class EnhancedRemoteMCPServer(_EnhancedMCPServerMixin, RemoteMCPServer):
    ...


class BuiltinMCPServer(_EnhancedMCPServerMixin):
    """内置 MCP 服务器配置"""
    type: str = Field(default="builtin", description="Server type (builtin)")
    module: str = Field(
        description="Python module path (e.g., 'we0_agent.core.mcp.builtins.todos:mcp')"
    )


EnhancedMCPServerTypes = EnhancedStdioMCPServer | EnhancedRemoteMCPServer | BuiltinMCPServer


class EnhancedMCPConfig(MCPConfig):
    mcpServers: Dict[str, EnhancedMCPServerTypes] = Field(
        default_factory=dict)  # pyright: ignore[reportIncompatibleVariableOverride]

    def get_server(self, name: str) -> Optional[EnhancedMCPServerTypes]:
        return self.mcpServers.get(name)

    def get_active_servers(self) -> List[EnhancedMCPServerTypes]:
        return [s for s in self.mcpServers.values() if s.enabled]

    def get_enabled_servers(self) -> Dict[str, EnhancedMCPServerTypes]:
        return {name: s for name, s in self.mcpServers.items() if s.enabled}


class MCPRuntimeConfigLoader:
    _CACHE: dict[str, EnhancedMCPConfig] = {}

    @staticmethod
    def get() -> EnhancedMCPConfig:
        paths = MCPRuntimeConfigLoader._config_paths()
        key = LayeredConfigHelper.cache_key(paths)
        cached = MCPRuntimeConfigLoader._CACHE.get(key)
        if cached is not None:
            return cached

        merged_servers: dict[str, object] = {}
        for path in paths:
            merged_servers = LayeredConfigHelper.deep_merge_mapping(
                merged_servers,
                LayeredConfigHelper.load_named_mapping(path, Constants.PathConstants.mcp_servers_section_name),
            )

        config = EnhancedMCPConfig.from_dict({"mcpServers": merged_servers})
        MCPRuntimeConfigLoader._CACHE[key] = config
        return config

    @staticmethod
    def clear_cache() -> None:
        MCPRuntimeConfigLoader._CACHE.clear()

    @staticmethod
    def _config_paths():
        return LayeredConfigHelper.settings_paths()


def get_mcp_config_loader() -> EnhancedMCPConfig:
    return MCPRuntimeConfigLoader.get()


def clear_mcp_config_loader_cache() -> None:
    MCPRuntimeConfigLoader.clear_cache()
