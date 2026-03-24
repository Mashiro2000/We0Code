from __future__ import annotations

import asyncio
from collections.abc import Generator, Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastmcp import FastMCP

from we0_agent.core.mcp.mcp_config_loader import (
    BuiltinMCPServer,
    EnhancedMCPConfig,
    EnhancedStdioMCPServer,
    ToolAccessConfig,
    ToolFilterConfig,
)
from we0_agent.common.constants.constants import ToolAccessSource
from we0_agent.core.mcp.mcp_manager import MCPServerManager


@pytest.fixture(autouse=True)
def _reset_mcp_manager() -> Generator[None, None, None]:
    MCPServerManager.reset()
    yield
    MCPServerManager.reset()


def test_get_mount_prefix_keeps_builtin_unchanged() -> None:
    config = BuiltinMCPServer(
        module="we0_agent.core.mcp.builtins.read:mcp",
        enabled=True,
    )

    assert MCPServerManager.get_mount_prefix("builtin-read", config) is None


def test_get_mount_prefix_namespaces_external_server_without_user_prefix() -> None:
    config = EnhancedStdioMCPServer(
        command="npx",
        args=["-y", "@upstash/context7-mcp"],
        enabled=True,
    )

    assert MCPServerManager.get_mount_prefix("context7", config) == "mcp__context7_"
    assert MCPServerManager.get_tool_name_prefix("context7", config) == "mcp__context7__"


def test_get_mount_prefix_namespaces_external_server_with_user_prefix() -> None:
    config = EnhancedStdioMCPServer(
        command="npx",
        args=["-y", "@upstash/context7-mcp"],
        enabled=True,
        prefix="ctx7",
    )

    assert MCPServerManager.get_mount_prefix("context7", config) == "mcp__ctx7"
    assert MCPServerManager.get_tool_name_prefix("context7", config) == "mcp__ctx7_"


def test_get_lazy_tool_names_matches_auto_prefixed_external_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = EnhancedMCPConfig(
        mcpServers={
            "context7": EnhancedStdioMCPServer(
                command="npx",
                args=["-y", "@upstash/context7-mcp"],
                enabled=True,
                lazy=["query-docs"],
            )
        }
    )
    all_tools = [
        SimpleNamespace(name="mcp__context7__query-docs"),
        SimpleNamespace(name="mcp__context7__resolve-library-id"),
    ]

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )

    assert MCPServerManager.get_lazy_tool_names(all_tools) == {"mcp__context7__query-docs"}


def test_get_lazy_tool_names_excludes_filtered_builtin_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_spec = "we0_agent.core.mcp.builtins.lsp:mcp"
    config = EnhancedMCPConfig(
        mcpServers={
            "builtin-lsp": BuiltinMCPServer(
                module=module_spec,
                enabled=True,
                lazy=True,
                tool_filters=ToolFilterConfig(rejected=["LSP_DIAGNOSTICS", "LSP_HOVER"]),
            )
        }
    )
    all_tools = [
        SimpleNamespace(name="LSP"),
        SimpleNamespace(name="LSP_DIAGNOSTICS"),
        SimpleNamespace(name="LSP_HOVER"),
    ]

    MCPServerManager._module_tool_names[module_spec] = {t.name for t in all_tools}
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )

    assert MCPServerManager.get_lazy_tool_names(all_tools) == {"LSP"}


def test_builtin_server_access_for_tool_supports_empty_and_specific_sources() -> None:
    config = BuiltinMCPServer(
        module="we0_agent.core.mcp.builtins.todos:mcp",
        enabled=True,
        tool_access={
            "TodoWrite": ToolAccessConfig(sources=[ToolAccessSource.ACP]),
            "TodoRead": ToolAccessConfig(sources=[]),
        },
    )

    todo_write_access = config.access_for_tool("TodoWrite")
    todo_read_access = config.access_for_tool("TodoRead")
    shared_access = config.access_for_tool("TodoInspect")

    assert todo_write_access is not None
    assert todo_write_access.sources == (ToolAccessSource.ACP,)
    assert todo_read_access is not None
    assert todo_read_access.sources == ()
    assert shared_access is None


@pytest.mark.asyncio
async def test_get_tools_excludes_filtered_builtin_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_spec = "we0_agent.core.mcp.builtins.lsp:mcp"
    config = EnhancedMCPConfig(
        mcpServers={
            "builtin-lsp": BuiltinMCPServer(
                module=module_spec,
                enabled=True,
                tool_filters=ToolFilterConfig(rejected=["LSP_DIAGNOSTICS", "LSP_HOVER"]),
            ),
            "context7": EnhancedStdioMCPServer(
                command="npx",
                args=["-y", "@upstash/context7-mcp"],
                enabled=True,
            ),
        }
    )
    builtin_tools = [
        SimpleNamespace(name="LSP"),
        SimpleNamespace(name="LSP_DIAGNOSTICS"),
        SimpleNamespace(name="LSP_HOVER"),
    ]
    mounted_tools = [
        SimpleNamespace(name="LSP"),
        SimpleNamespace(name="LSP_DIAGNOSTICS"),
        SimpleNamespace(name="LSP_HOVER"),
        SimpleNamespace(name="mcp__context7__query-docs"),
    ]

    MCPServerManager._builtin_cache[module_spec] = cast(
        FastMCP[Any],
        SimpleNamespace(list_tools=lambda: _list_tools(builtin_tools)),
    )
    MCPServerManager._main_mcp = cast(
        FastMCP[Any],
        SimpleNamespace(list_tools=lambda: _list_tools(mounted_tools)),
    )
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )
    monkeypatch.setattr(
        "we0_agent.core.lsp.lsp_config_loader.get_lsp_config_loader",
        lambda: _await_value(SimpleNamespace(is_disabled=lambda: False)),
    )

    tools = await MCPServerManager.get_tools()

    assert [t.name for t in tools] == ["LSP", "mcp__context7__query-docs"]


@pytest.mark.asyncio
async def test_load_builtins_from_config_hides_filtered_tools_on_main_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_spec = "fake.module:lsp"
    config = EnhancedMCPConfig(
        mcpServers={
            "builtin-lsp": BuiltinMCPServer(
                module=module_spec,
                enabled=True,
                tool_filters=ToolFilterConfig(rejected=["LSP_DIAGNOSTICS", "LSP_HOVER"]),
            )
        }
    )
    module_mcp = FastMCP(name="fake-lsp")

    @module_mcp.tool(name="LSP")
    def _lsp() -> str:
        return "ok"

    @module_mcp.tool(name="LSP_DIAGNOSTICS")
    def _lsp_diagnostics() -> str:
        return "ok"

    @module_mcp.tool(name="LSP_HOVER")
    def _lsp_hover() -> str:
        return "ok"

    target_mcp = FastMCP(name="main")
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )
    monkeypatch.setattr(
        "we0_agent.core.lsp.lsp_config_loader.get_lsp_config_loader",
        lambda: _await_value(SimpleNamespace(is_disabled=lambda: False)),
    )
    monkeypatch.setattr(
        MCPServerManager,
        "_load_builtin_mcp",
        staticmethod(lambda _module_spec: module_mcp),
    )

    await MCPServerManager.load_builtins_from_config(target_mcp)

    tools = await target_mcp.list_tools()

    assert [t.name for t in tools] == ["LSP"]


@pytest.mark.asyncio
async def test_load_builtins_from_config_skips_lsp_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_spec = "we0_agent.core.mcp.builtins.lsp:mcp"
    config = EnhancedMCPConfig(
        mcpServers={
            "builtin-lsp": BuiltinMCPServer(
                module=module_spec,
                enabled=True,
            )
        }
    )
    module_mcp = FastMCP(name="fake-lsp")

    @module_mcp.tool(name="LSP")
    def _lsp() -> str:
        return "ok"

    target_mcp = FastMCP(name="main")
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )
    monkeypatch.setattr(
        "we0_agent.core.lsp.lsp_config_loader.get_lsp_config_loader",
        lambda: _await_value(SimpleNamespace(is_disabled=lambda: True)),
    )
    monkeypatch.setattr(
        MCPServerManager,
        "_load_builtin_mcp",
        staticmethod(lambda _module_spec: module_mcp),
    )

    await MCPServerManager.load_builtins_from_config(target_mcp)

    tools = await target_mcp.list_tools()

    assert tools == []


@pytest.mark.asyncio
async def test_get_tools_excludes_lsp_builtin_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_spec = "we0_agent.core.mcp.builtins.lsp:mcp"
    config = EnhancedMCPConfig(
        mcpServers={
            "builtin-lsp": BuiltinMCPServer(
                module=module_spec,
                enabled=True,
            ),
            "context7": EnhancedStdioMCPServer(
                command="npx",
                args=["-y", "@upstash/context7-mcp"],
                enabled=True,
            ),
        }
    )
    builtin_tools = [SimpleNamespace(name="LSP")]
    mounted_tools = [SimpleNamespace(name="mcp__context7__query-docs")]

    MCPServerManager._builtin_cache[module_spec] = cast(
        FastMCP[Any],
        SimpleNamespace(list_tools=lambda: _list_tools(builtin_tools)),
    )
    MCPServerManager._main_mcp = cast(
        FastMCP[Any],
        SimpleNamespace(list_tools=lambda: _list_tools(mounted_tools)),
    )
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: config,
    )
    monkeypatch.setattr(
        "we0_agent.core.lsp.lsp_config_loader.get_lsp_config_loader",
        lambda: _await_value(SimpleNamespace(is_disabled=lambda: True)),
    )

    tools = await MCPServerManager.get_tools()

    assert [t.name for t in tools] == ["mcp__context7__query-docs"]


@pytest.mark.asyncio
async def test_load_server_mounts_external_proxy_with_namespaced_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy = SimpleNamespace(
        list_tools=lambda: _list_tools([SimpleNamespace(name="query-docs")]),
        disable=lambda names: None,
    )
    mount_calls: list[tuple[object, str | None]] = []
    create_proxy_targets: list[object] = []

    class _Target:
        def mount(self, tool_proxy: object, prefix: str | None = None) -> None:
            mount_calls.append((tool_proxy, prefix))

    def _fake_create_proxy(target: object, **_kwargs: object) -> object:
        create_proxy_targets.append(target)
        return proxy

    monkeypatch.setattr("fastmcp.server.create_proxy", _fake_create_proxy)

    config = EnhancedStdioMCPServer(
        command="npx",
        args=["-y", "@upstash/context7-mcp"],
        enabled=True,
    )

    await MCPServerManager.load_server("context7", config, cast(FastMCP[Any], _Target()))

    assert mount_calls == [(proxy, "mcp__context7_")]
    assert len(create_proxy_targets) == 1
    transport = create_proxy_targets[0]
    assert transport.__class__.__name__ == "StdioTransport"
    assert getattr(transport, "log_file", None) is not None


@pytest.mark.asyncio
async def test_load_server_times_out_external_proxy_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def _never_list_tools() -> list[Any]:
        events.append("list_tools")
        await asyncio.sleep(60)
        return []

    proxy = SimpleNamespace(
        list_tools=_never_list_tools,
        disable=lambda names: None,
    )

    class _Target:
        def mount(self, tool_proxy: object, prefix: str | None = None) -> None:
            events.append(f"mount:{prefix}")

    monkeypatch.setattr("fastmcp.server.create_proxy", lambda *_args, **_kwargs: proxy)
    monkeypatch.setattr("we0_agent.core.mcp.mcp_manager.logger.error", lambda message: events.append(str(message)))
    monkeypatch.setattr(
        MCPServerManager,
        "_external_server_timeout_seconds",
        staticmethod(lambda _config: 0.01),
    )

    config = EnhancedStdioMCPServer(
        command="npx",
        args=["-y", "@upstash/context7-mcp"],
        enabled=True,
        timeout=1,
    )

    await MCPServerManager.load_server("context7", config, cast(FastMCP[Any], _Target()))

    assert events[0] == "list_tools"
    assert not any(event.startswith("mount:") for event in events)
    assert any("timed out after 0.0s" in event for event in events[1:])


async def _list_tools(items: Sequence[Any]) -> list[Any]:
    return list(items)


async def _await_value(value: Any) -> Any:
    return value
