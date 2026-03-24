from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import AgentMode, ChannelSource, ToolAccess, ToolAccessSource
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.core.mcp.mcp_config_loader import BuiltinMCPServer, EnhancedMCPConfig, ToolAccessConfig
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.session.tool_resolver import ToolResolver
from fastmcp import FastMCP


def test_tool_access_filters_by_mode_and_source() -> None:
    tools = [
        SimpleNamespace(name="Read"),
        SimpleNamespace(
            name="Recall",
            tool_access=ToolAccess(
                sources=(ToolAccessSource.IM,),
            ),
        ),
        SimpleNamespace(
            name="OperateMemory",
            tool_access=ToolAccess(
                sources=(ToolAccessSource.IM,),
            ),
        ),
        SimpleNamespace(name="WebSearch"),
    ]

    tui_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            tools,
            mode=AgentMode.TUI,
            source=ChannelSource.TUI,
        )
    ]
    im_telegram_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            tools,
            mode=AgentMode.IM,
            source=ChannelSource.TELEGRAM,
        )
    ]
    im_discord_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            tools,
            mode=AgentMode.IM,
            source=ChannelSource.DISCORD,
        )
    ]

    assert tui_names == ["Read", "WebSearch"]
    assert im_telegram_names == ["Read", "Recall", "OperateMemory", "WebSearch"]
    assert im_discord_names == ["Read", "Recall", "OperateMemory", "WebSearch"]


@pytest.mark.asyncio
async def test_configured_tool_access_filters_tools_by_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp = FastMCP(name="todo-demo")

    @mcp.tool(name="TodoWrite")
    def _todo_write() -> str:
        return "write"

    @mcp.tool(name="TodoRead")
    def _todo_read() -> str:
        return "read"

    @mcp.tool(name="TodoInspect")
    def _todo_inspect() -> str:
        return "inspect"

    MCPServerManager.reset()
    MCPServerManager._builtin_cache["demo.todo:mcp"] = mcp

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={
            "builtin-todo": BuiltinMCPServer(
                module="demo.todo:mcp",
                enabled=True,
                tool_access={
                    "TodoWrite": ToolAccessConfig(sources=[ToolAccessSource.ACP]),
                    "TodoRead": ToolAccessConfig(sources=[]),
                },
            ),
        }),
    )

    tools = await MCPServerManager.get_tools()

    acp_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            tools,
            mode=AgentMode.TUI,
            source=ChannelSource.ACP,
        )
    ]
    tui_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            tools,
            mode=AgentMode.TUI,
            source=ChannelSource.TUI,
        )
    ]

    assert acp_names == ["TodoWrite", "TodoInspect"]
    assert tui_names == ["TodoInspect"]


@pytest.mark.asyncio
async def test_loop_input_normalization_recovers_mode_source_and_user_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _get_mode(_session_id: str) -> AgentMode:
        return AgentMode.IM

    async def _get_source(_session_id: str) -> ChannelSource:
        return ChannelSource.TELEGRAM_GROUP

    async def _get_user_id(_session_id: str) -> str:
        return "telegram:42"

    monkeypatch.setattr(Session, "get_last_user_mode", _get_mode)
    monkeypatch.setattr(Session, "get_last_user_source", _get_source)
    monkeypatch.setattr(Session, "get_last_user_user_id", _get_user_id)

    normalized = await SessionPrompt._normalize_loop_input(LoopInput(session_id="session-1"))

    assert normalized.mode == AgentMode.IM
    assert normalized.source == ChannelSource.TELEGRAM_GROUP
    assert normalized.user_id == "telegram:42"


@pytest.mark.asyncio
async def test_loop_input_normalization_defaults_tui_source_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _get_mode(_session_id: str) -> AgentMode:
        return AgentMode.TUI

    async def _get_source(_session_id: str) -> ChannelSource | None:
        return None

    async def _get_user_id(_session_id: str) -> str | None:
        return None

    monkeypatch.setattr(Session, "get_last_user_mode", _get_mode)
    monkeypatch.setattr(Session, "get_last_user_source", _get_source)
    monkeypatch.setattr(Session, "get_last_user_user_id", _get_user_id)

    normalized = await SessionPrompt._normalize_loop_input(LoopInput(session_id="session-1"))

    assert normalized.mode == AgentMode.TUI
    assert normalized.source == ChannelSource.TUI
    assert normalized.user_id is None
