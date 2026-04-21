"""MCP 工具管理器

负责加载、过滤和导入外部 MCP 服务器到主 FastMCP 实例
"""

from __future__ import annotations

import asyncio
import re
from typing import Dict, List

from fastmcp import FastMCP
from fastmcp.client import Client
from loguru import logger

from we0_agent.common.constants.constants import ToolAccess
from we0_agent.core.mcp.mcp_config_loader import (
    EnhancedMCPServerTypes,
    BuiltinMCPServer,
    ToolFilterConfig,
    get_mcp_config_loader,
)
from we0_agent.core.mcp.models import (
    MCPServerInstruction,
    MCPServerRuntimeState,
    MCPServerRuntimeStatus,
    SessionToolOverlay,
)


class MCPServerManager:
    """MCP 服务器管理器"""

    _LSP_BUILTIN_MODULE_SPEC = "we0_agent.core.mcp.builtins.lsp:mcp"
    _DEFAULT_EXTERNAL_LIST_TOOLS_TIMEOUT_SECONDS = 5.0

    # 类变量：module_spec → FastMCP 实例缓存（key: "module.path:attr"）
    _builtin_cache: Dict[str, FastMCP] = {}
    _main_mcp: FastMCP | None = None
    # initialize() 后缓存 builtin 工具名，供 get_lazy_tool_names() 区分 builtin/外部
    _builtin_tool_names: set[str] = set()
    # module_spec → 该模块注册的工具名集合（供 get_lazy_tool_names 按 server 精确匹配）
    _module_tool_names: Dict[str, set[str]] = {}
    _session_overlays: Dict[str, SessionToolOverlay] = {}
    _configured_tool_access: Dict[str, ToolAccess] = {}
    _external_transports: Dict[str, object] = {}
    _runtime_statuses: Dict[str, MCPServerRuntimeStatus] = {}
    _deferred_connect_task: asyncio.Task[None] | None = None

    @staticmethod
    def get_main_mcp() -> FastMCP:
        if MCPServerManager._main_mcp is None:
            MCPServerManager._main_mcp = FastMCP(name="we0-agent")
        return MCPServerManager._main_mcp

    @staticmethod
    def reset():
        """重置所有状态（用于测试或重新初始化）"""
        if MCPServerManager._deferred_connect_task is not None:
            MCPServerManager._deferred_connect_task.cancel()
            MCPServerManager._deferred_connect_task = None
        MCPServerManager._main_mcp = None
        MCPServerManager._builtin_cache.clear()
        MCPServerManager._builtin_tool_names.clear()
        MCPServerManager._module_tool_names.clear()
        MCPServerManager._session_overlays.clear()
        MCPServerManager._configured_tool_access.clear()
        MCPServerManager._external_transports.clear()
        MCPServerManager._runtime_statuses.clear()

    @staticmethod
    async def reload() -> None:
        """重新加载所有 MCP server（同步等待外部连接完成）。"""
        await MCPServerManager.close_external_transports()
        MCPServerManager.reset()
        await MCPServerManager.initialize()
        # reload 是用户主动操作（如 reconnect），等待后台连接完成
        await MCPServerManager.await_deferred_connect()

    @staticmethod
    async def close_external_transports() -> None:
        transports = list(MCPServerManager._external_transports.values())
        MCPServerManager._external_transports.clear()
        for transport in transports:
            close = getattr(transport, "close", None)
            if not callable(close):
                continue
            try:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                logger.debug("[mcp] failed to close external transport: {}", exc)

    @staticmethod
    def set_session_overlay(session_id: str, overlay: SessionToolOverlay) -> None:
        MCPServerManager._session_overlays[session_id] = overlay

    @staticmethod
    def clear_session_overlay(session_id: str) -> None:
        MCPServerManager._session_overlays.pop(session_id, None)

    @staticmethod
    def get_session_overlay(session_id: str) -> SessionToolOverlay | None:
        return MCPServerManager._session_overlays.get(session_id)

    @staticmethod
    def get_configured_tool_access(tool_name: str) -> ToolAccess | None:
        return MCPServerManager._configured_tool_access.get(tool_name)

    @staticmethod
    def get_runtime_status(server_name: str) -> MCPServerRuntimeStatus | None:
        return MCPServerManager._runtime_statuses.get(server_name)

    @staticmethod
    def list_runtime_statuses() -> dict[str, MCPServerRuntimeStatus]:
        return dict(MCPServerManager._runtime_statuses)

    @staticmethod
    def list_connected_server_instructions() -> list[MCPServerInstruction]:
        instructions: list[MCPServerInstruction] = []
        for server_name, status in MCPServerManager._runtime_statuses.items():
            if status.state != "connected":
                continue
            instruction_text = (status.instructions or "").strip()
            if not instruction_text:
                continue
            display_name = (
                status.server_info.name.strip()
                if status.server_info is not None and status.server_info.name.strip()
                else server_name
            )
            instructions.append(MCPServerInstruction(
                server_name=server_name,
                display_name=display_name,
                instructions=instruction_text,
            ))
        instructions.sort(key=lambda item: (item.display_name.casefold(), item.server_name.casefold()))
        return instructions

    @staticmethod
    def build_server_instructions_reminder() -> str | None:
        entries = MCPServerManager.list_connected_server_instructions()
        if not entries:
            return None

        blocks = [
            f"## {entry.display_name}\n{entry.instructions}"
            for entry in entries
        ]
        return "\n".join([
            "<system-reminder>",
            "# MCP Server Instructions",
            "",
            "The following MCP servers have provided instructions for how to use their tools and resources:",
            "",
            "\n\n".join(blocks),
            "</system-reminder>",
        ])

    @staticmethod
    def _set_runtime_status(
            server_name: str,
            *,
            state: MCPServerRuntimeState,
            active_tool_count: int = 0,
            total_tool_count: int = 0,
            error: str | None = None,
            protocol_version: str | int | None = None,
            server_info: MCPServerRuntimeStatus.ServerInfo | None = None,
            instructions: str | None = None,
    ) -> None:
        MCPServerManager._runtime_statuses[server_name] = MCPServerRuntimeStatus(
            state=state,
            active_tool_count=active_tool_count,
            total_tool_count=total_tool_count,
            error=error,
            protocol_version=protocol_version,
            server_info=server_info,
            instructions=instructions,
        )

    @staticmethod
    async def initialize():
        """初始化：加载所有 builtin + 外部 MCP 到主实例。

        Builtin 工具同步加载；外部 MCP server 在后台异步连接，不阻塞启动。
        """
        mcp = MCPServerManager.get_main_mcp()
        MCPServerManager._builtin_tool_names.clear()
        MCPServerManager._module_tool_names.clear()
        MCPServerManager._runtime_statuses.clear()
        await MCPServerManager.load_builtins_from_config(mcp)

        # 外部 MCP server: 先标记 connecting 状态，然后后台异步连接
        MCPServerManager._schedule_deferred_external_connect(mcp)

        builtin_configs_by_module = await MCPServerManager._get_effective_builtin_configs_by_module()
        # 缓存 builtin 工具名，initialize 后只需一次 list_tools
        for module_spec, mcp_instance in MCPServerManager._builtin_cache.items():
            if module_spec not in builtin_configs_by_module:
                continue
            tool_names: set[str] = set()
            for t in await mcp_instance.list_tools():
                MCPServerManager._builtin_tool_names.add(t.name)
                tool_names.add(t.name)
            MCPServerManager._module_tool_names[module_spec] = tool_names

        logger.info("MCPServerManager initialized (external servers connecting in background)")

    @staticmethod
    def _schedule_deferred_external_connect(target_mcp: FastMCP) -> None:
        """为所有 enabled 外部 server 设置 connecting 状态，然后启动后台连接 task。"""
        config = get_mcp_config_loader()
        external_servers = {
            name: server for name, server in config.get_enabled_servers().items()
            if not isinstance(server, BuiltinMCPServer)
        }
        if not external_servers:
            logger.info("  No external MCP servers to connect")
            return

        # 先给所有外部 server 标记为 connecting
        for name in external_servers:
            MCPServerManager._set_runtime_status(name, state="connecting")

        async def _connect_all() -> None:
            try:
                await MCPServerManager.load_servers_from_config(target_mcp)
            except Exception as exc:
                logger.error("[mcp] deferred external connect failed: {}", exc)

        MCPServerManager._deferred_connect_task = asyncio.create_task(_connect_all())

    @staticmethod
    async def await_deferred_connect() -> None:
        """等待后台外部 MCP 连接完成。由 reload() 等需要同步等待的场景调用。"""
        task = MCPServerManager._deferred_connect_task
        if task is None or task.done():
            return
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error("[mcp] await_deferred_connect error: {}", exc)

    @staticmethod
    def get_module_tool_names(module_spec: str) -> set[str]:
        """返回指定 builtin module 注册的工具名集合。"""
        return MCPServerManager._module_tool_names.get(module_spec, set())

    @staticmethod
    def get_mount_prefix(server_name: str, config: EnhancedMCPServerTypes) -> str | None:
        """Return the FastMCP mount prefix for a server.

        Builtins keep their configured prefix as-is.
        External servers are namespaced under ``mcp__`` and, when the user does
        not provide a prefix, default to ``<server_name>_`` so FastMCP produces
        names like ``mcp__context7__tool_name``.
        """
        if isinstance(config, BuiltinMCPServer):
            return config.prefix

        prefix = (config.prefix or "").strip()
        if not prefix:
            return f"mcp__{server_name}_"
        if prefix.startswith("mcp__"):
            return prefix
        return f"mcp__{prefix}"

    @staticmethod
    def get_tool_name_prefix(server_name: str, config: EnhancedMCPServerTypes) -> str:
        """Return the actual mounted tool-name prefix including FastMCP joiner."""
        prefix = MCPServerManager.get_mount_prefix(server_name, config)
        if not prefix:
            return ""
        return f"{prefix}_"

    @staticmethod
    async def _get_effective_builtin_configs_by_module() -> Dict[str, List[BuiltinMCPServer]]:
        """Group builtin configs by module after runtime-aware filtering."""
        config = get_mcp_config_loader()
        builtin_configs_by_module: Dict[str, List[BuiltinMCPServer]] = {}

        for server_name, server in config.mcpServers.items():
            if not isinstance(server, BuiltinMCPServer):
                continue
            if await MCPServerManager._builtin_skip_reason(server_name, server) is not None:
                continue
            builtin_configs_by_module.setdefault(server.module, []).append(server)

        return builtin_configs_by_module

    @staticmethod
    async def _builtin_skip_reason(
            server_name: str,
            server_config: BuiltinMCPServer,
    ) -> str | None:
        if not server_config.enabled:
            return "disabled"
        if server_config.module != MCPServerManager._LSP_BUILTIN_MODULE_SPEC:
            return None

        from we0_agent.core.lsp.lsp_config_loader import get_lsp_config_loader

        lsp_config = await get_lsp_config_loader()
        if lsp_config.is_disabled():
            return "disabled by lsp=false"
        return None

    @staticmethod
    def _get_enabled_external_configs() -> Dict[str, EnhancedMCPServerTypes]:
        """Return enabled external server configs keyed by server name."""
        config = get_mcp_config_loader()
        return {
            name: server
            for name, server in config.get_enabled_servers().items()
            if not isinstance(server, BuiltinMCPServer)
        }

    @staticmethod
    def get_lazy_tool_names(all_tools: List, session_id: str | None = None) -> set[str]:
        """从已有工具列表中，返回所有标记了 lazy 的工具名集合。

        接收 get_tools() 已返回的列表，避免重复 list_tools() IO。
        工具名以挂载后的实际名字（含 prefix）为准。
        """
        config = get_mcp_config_loader()
        lazy_names: set[str] = set()

        for server_name, server_config in config.get_enabled_servers().items():
            if server_config.lazy is False:
                continue

            mounted_prefix = MCPServerManager.get_tool_name_prefix(server_name, server_config)
            if isinstance(server_config, BuiltinMCPServer):
                # 用 module_spec 精确取该 server 自己注册的工具名，避免跨 server 污染
                own_names = MCPServerManager.get_module_tool_names(server_config.module)
                if mounted_prefix:
                    candidate_tools = [
                        t for t in all_tools
                        if t.name in own_names and t.name.startswith(mounted_prefix)
                    ]
                else:
                    candidate_tools = [t for t in all_tools if t.name in own_names]
            else:
                candidate_tools = [t for t in all_tools if t.name.startswith(mounted_prefix)]

            for tool in candidate_tools:
                bare_name = tool.name
                if mounted_prefix and bare_name.startswith(mounted_prefix):
                    bare_name = bare_name[len(mounted_prefix):]
                if not MCPServerManager.should_include_tool(bare_name, server_config.tool_filters):
                    continue
                if server_config.is_tool_lazy(bare_name):
                    lazy_names.add(tool.name)

        if session_id is not None and (overlay := MCPServerManager.get_session_overlay(session_id)) is not None:
            lazy_names.update(overlay.lazy_tool_names)

        return lazy_names

    @staticmethod
    async def get_tools(session_id: str | None = None) -> List:
        """返回所有可用工具列表。

        - builtin：从子 mcp 直接 list_tools() 拿原始 FunctionTool，
          保证 set_context(ToolContext) 注入能穿透到工具函数。
        - 外部 MCP：从主 mcp list_tools() 里筛出非 builtin 的工具（FastMCPProviderTool）。
        """
        MCPServerManager._configured_tool_access.clear()

        # builtin — 原始 FunctionTool（直接从子 mcp 收集）
        all_tools: List = []
        builtin_configs_by_module = await MCPServerManager._get_effective_builtin_configs_by_module()

        for module_spec, mcp_instance in MCPServerManager._builtin_cache.items():
            module_configs = builtin_configs_by_module.get(module_spec, [])
            if not module_configs:
                continue

            tools = await mcp_instance.list_tools()
            all_tools.extend([
                t for t in tools
                if any(
                    MCPServerManager.should_include_tool(t.name, server_config.tool_filters)
                    for server_config in module_configs
                )
            ])
            for tool in tools:
                for server_config in module_configs:
                    if not MCPServerManager.should_include_tool(tool.name, server_config.tool_filters):
                        continue
                    access = server_config.access_for_tool(tool.name)
                    if access is not None:
                        MCPServerManager._configured_tool_access[tool.name] = access

        # 外部 MCP — 按已启用 external server 的挂载前缀精确收集，避免 builtin 从 main_mcp 回流
        mounted_tools = await MCPServerManager.get_main_mcp().list_tools()
        external_configs = MCPServerManager._get_enabled_external_configs()
        for server_name, server_config in external_configs.items():
            mounted_prefix = MCPServerManager.get_tool_name_prefix(server_name, server_config)
            for tool in mounted_tools:
                if not tool.name.startswith(mounted_prefix):
                    continue

                bare_name = tool.name[len(mounted_prefix):]
                if not MCPServerManager.should_include_tool(bare_name, server_config.tool_filters):
                    continue

                all_tools.append(tool)
                access = server_config.access_for_tool(bare_name)
                if access is not None:
                    MCPServerManager._configured_tool_access[tool.name] = access

        if session_id is not None and (overlay := MCPServerManager.get_session_overlay(session_id)) is not None:
            if overlay.shadowed_tool_names:
                all_tools = [
                    tool for tool in all_tools
                    if tool.name not in overlay.shadowed_tool_names
                ]
            all_tools.extend(overlay.tools)

        return all_tools

    @staticmethod
    def _load_builtin_mcp(module_spec: str) -> FastMCP:
        if module_spec in MCPServerManager._builtin_cache:
            return MCPServerManager._builtin_cache[module_spec]

        if ":" not in module_spec:
            raise ValueError(f"Invalid module spec '{module_spec}': expected 'module.path:attr'")
        module_path, attr = module_spec.split(":", 1)

        # 基本安全校验：只允许合法的 Python 标识符和点号
        if not re.match(r'^[\w.]+$', module_path) or not re.match(r'^\w+$', attr):
            raise ValueError(f"Invalid module spec '{module_spec}': contains illegal characters")

        module = __import__(module_path, fromlist=[attr])
        mcp_instance = getattr(module, attr)

        if not isinstance(mcp_instance, FastMCP):
            raise TypeError(f"'{module_spec}' is not a FastMCP instance, got {type(mcp_instance).__name__}")

        MCPServerManager._builtin_cache[module_spec] = mcp_instance
        return mcp_instance

    @staticmethod
    async def list_builtin_tools_from_config(config: BuiltinMCPServer) -> List:
        """List tools from a builtin MCP config regardless of global enabled state."""
        mcp_instance = MCPServerManager._load_builtin_mcp(config.module)
        tools = await mcp_instance.list_tools()
        return [
            tool
            for tool in tools
            if MCPServerManager.should_include_tool(tool.name, config.tool_filters)
        ]

    @staticmethod
    async def _build_builtin_provider(config: BuiltinMCPServer):
        """Wrap a builtin FastMCP with per-mount visibility transforms."""
        from fastmcp.server.providers.fastmcp_provider import FastMCPProvider
        from fastmcp.server.transforms import Visibility

        module_mcp = MCPServerManager._load_builtin_mcp(config.module)
        provider = FastMCPProvider(module_mcp)
        tools = await module_mcp.list_tools()

        disabled_names = {
            tool.name
            for tool in tools
            if not MCPServerManager.should_include_tool(tool.name, config.tool_filters)
        }
        if disabled_names:
            provider = provider.wrap_transform(
                Visibility(False, names=disabled_names, components={"tool"})
            )

        return provider, len(tools), len(tools) - len(disabled_names)

    @staticmethod
    async def load_builtins_from_config(target_mcp: FastMCP):
        logger.info("【Stage 1】Loading builtin MCP tools...")
        config = get_mcp_config_loader()
        builtin_servers = {
            name: server for name, server in config.mcpServers.items()
            if isinstance(server, BuiltinMCPServer)
        }

        if not builtin_servers:
            logger.info("  No builtin servers configured")
            return

        for server_name, server_config in builtin_servers.items():
            skip_reason = await MCPServerManager._builtin_skip_reason(server_name, server_config)
            if skip_reason is not None:
                logger.debug(f"  ⊘ Skipped: {server_name} ({skip_reason})")
                state = "disabled" if skip_reason == "disabled" else "failed"
                MCPServerManager._set_runtime_status(
                    server_name,
                    state=state,
                    error=skip_reason if state == "failed" else None,
                )
                continue

            try:
                provider, total, active = await MCPServerManager._build_builtin_provider(server_config)
                target_mcp.add_provider(
                    provider,
                    namespace=MCPServerManager.get_mount_prefix(server_name, server_config) or "",
                )
                logger.info(f"  ✓ Loaded: {server_name} ({active}/{total} tools)")
                MCPServerManager._set_runtime_status(
                    server_name,
                    state="connected",
                    active_tool_count=active,
                    total_tool_count=total,
                )
            except (ImportError, AttributeError, TypeError, ValueError) as e:
                logger.error(f"  ✗ Failed to load '{server_name}': {e}")
                MCPServerManager._set_runtime_status(server_name, state="failed", error=str(e))

    @staticmethod
    def _matches_patterns(tool_name: str, patterns: list[str]) -> bool:
        for pattern in patterns:
            if pattern.startswith("regex:"):
                try:
                    if re.match(pattern[6:], tool_name):
                        return True
                except re.error as e:
                    logger.warning(f"Invalid regex pattern '{pattern}': {e}")
            elif pattern == tool_name:
                return True
        return False

    @staticmethod
    def should_include_tool(tool_name: str, filters: ToolFilterConfig | None) -> bool:
        if not filters:
            return True
        if filters.allowed and not MCPServerManager._matches_patterns(tool_name, filters.allowed):
            return False
        if filters.rejected and MCPServerManager._matches_patterns(tool_name, filters.rejected):
            return False
        return True

    @staticmethod
    def _external_server_timeout_seconds(config: EnhancedMCPServerTypes) -> float:
        raw_timeout = getattr(config, "timeout", None)
        if isinstance(raw_timeout, int | float) and raw_timeout > 0:
            return float(raw_timeout)
        return MCPServerManager._DEFAULT_EXTERNAL_LIST_TOOLS_TIMEOUT_SECONDS

    @staticmethod
    async def load_server(
            server_name: str,
            config: EnhancedMCPServerTypes,
            target_mcp: FastMCP,
    ):
        if isinstance(config, BuiltinMCPServer):
            raise TypeError(f"load_server only supports external MCP servers: {server_name}")
        transport = config.to_transport()
        client = Client(transport, name=server_name, init_timeout=MCPServerManager._external_server_timeout_seconds(config))
        try:
            from fastmcp.server import create_proxy
            timeout_seconds = MCPServerManager._external_server_timeout_seconds(config)
            async with client:
                init_result = client.initialize_result
                proxy_tools = await asyncio.wait_for(client.list_tools(), timeout=timeout_seconds)
                runtime_server_info = (
                    MCPServerRuntimeStatus.ServerInfo(
                        name=init_result.serverInfo.name,
                        version=init_result.serverInfo.version,
                    )
                    if init_result is not None
                    else None
                )
                protocol_version = init_result.protocolVersion if init_result is not None else None
                instructions = init_result.instructions if init_result is not None else None
            proxy = create_proxy(client)

            disabled_names: set[str] = set()
            if config.tool_filters:
                for tool in proxy_tools:
                    if not MCPServerManager.should_include_tool(tool.name, config.tool_filters):
                        disabled_names.add(tool.name)

            if disabled_names:
                proxy.disable(names=disabled_names)

            target_mcp.mount(proxy, namespace=MCPServerManager.get_mount_prefix(server_name, config))
            active = len(proxy_tools) - len(disabled_names)
            MCPServerManager._external_transports[server_name] = client
            MCPServerManager._set_runtime_status(
                server_name,
                state="connected",
                active_tool_count=active,
                total_tool_count=len(proxy_tools),
                protocol_version=protocol_version,
                server_info=runtime_server_info,
                instructions=instructions,
            )
            logger.info(f"  ✓ Loaded external: {server_name} ({active}/{len(proxy_tools)} tools)")
        except asyncio.TimeoutError:
            timeout_seconds = MCPServerManager._external_server_timeout_seconds(config)
            MCPServerManager._set_runtime_status(
                server_name,
                state="failed",
                error=f"timed out after {timeout_seconds:.1f}s",
            )
            logger.error(f"  ✗ Failed to load '{server_name}': timed out after {timeout_seconds:.1f}s")
        except Exception as e:
            MCPServerManager._set_runtime_status(server_name, state="failed", error=str(e))
            logger.error(f"  ✗ Failed to load '{server_name}': {e}")
        finally:
            if server_name not in MCPServerManager._external_transports:
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        result = close()
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as exc:
                        logger.debug("[mcp] failed to close transport for {}: {}", server_name, exc)

    @staticmethod
    async def load_servers_from_config(target_mcp: FastMCP):
        config = get_mcp_config_loader()
        external_servers = {
            name: server for name, server in config.get_enabled_servers().items()
            if not isinstance(server, BuiltinMCPServer)
        }

        if not external_servers:
            logger.info("  No external MCP servers found in config")
            return

        await asyncio.gather(*[
            MCPServerManager.load_server(name, cfg, target_mcp)
            for name, cfg in external_servers.items()
        ])
