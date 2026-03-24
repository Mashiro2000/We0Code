from __future__ import annotations

import asyncio
from collections.abc import Generator

import pytest
from fastmcp import FastMCP

from we0_agent.common.constants.constants import AgentMode, ChannelSource, ToolAccessSource
from we0_agent.core.mcp.builtins.tool_search import get_deferred_tools, tool_search
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.mcp_config_loader import BuiltinMCPServer, EnhancedMCPConfig, ToolAccessConfig
from we0_agent.core.mcp.mcp_manager import MCPServerManager


@pytest.fixture(autouse=True)
def _reset_mcp_manager() -> Generator[None, None, None]:
    MCPServerManager.reset()
    yield
    MCPServerManager.reset()


def _register_constant_tool(mcp: FastMCP, *, name: str, description: str) -> None:
    def _tool() -> str:
        return name

    _tool.__name__ = f"tool_{name.lower()}"
    mcp.tool(name=name, description=description)(_tool)


def _install_demo_tool_access_config(monkeypatch: pytest.MonkeyPatch) -> None:
    module_tasks = "demo.tasks:mcp"
    module_todo = "demo.todo:mcp"
    module_memory = "demo.memory:mcp"

    tasks_mcp = FastMCP(name="demo-tasks")
    todo_mcp = FastMCP(name="demo-todo")
    memory_mcp = FastMCP(name="demo-memory")

    task_names = ("TaskCreate", "TaskUpdate", "TaskList")
    todo_names = ("TodoWrite", "TodoRead")
    memory_names = ("Recall", "OperateMemory")

    for tool_name in task_names:
        _register_constant_tool(tasks_mcp, name=tool_name, description=f"{tool_name} description")
    for tool_name in todo_names:
        _register_constant_tool(todo_mcp, name=tool_name, description=f"{tool_name} description")
    for tool_name in memory_names:
        _register_constant_tool(memory_mcp, name=tool_name, description=f"{tool_name} description")

    MCPServerManager._builtin_cache[module_tasks] = tasks_mcp
    MCPServerManager._builtin_cache[module_todo] = todo_mcp
    MCPServerManager._builtin_cache[module_memory] = memory_mcp
    MCPServerManager._module_tool_names[module_tasks] = set(task_names)
    MCPServerManager._module_tool_names[module_todo] = set(todo_names)
    MCPServerManager._module_tool_names[module_memory] = set(memory_names)

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(
            mcpServers={
                "builtin-tasks": BuiltinMCPServer(
                    module=module_tasks,
                    enabled=True,
                    lazy=True,
                    tool_access={
                        name: ToolAccessConfig(sources=[ToolAccessSource.TUI])
                        for name in task_names
                    },
                ),
                "builtin-todo": BuiltinMCPServer(
                    module=module_todo,
                    enabled=True,
                    lazy=True,
                    tool_access={
                        name: ToolAccessConfig(sources=[ToolAccessSource.ACP])
                        for name in todo_names
                    },
                ),
                "builtin-memory": BuiltinMCPServer(
                    module=module_memory,
                    enabled=True,
                    lazy=True,
                    tool_access={
                        name: ToolAccessConfig(sources=[ToolAccessSource.IM])
                        for name in memory_names
                    },
                ),
            }
        ),
    )


def _build_ctx(*, mode: AgentMode, source: ChannelSource) -> ToolContext:
    return ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="build",
        mode=mode,
        source=source,
    )


def _result_text(result) -> str:
    return "\n".join(
        text
        for item in result.content
        if isinstance((text := getattr(item, "text", None)), str)
    )


@pytest.mark.asyncio
async def test_get_deferred_tools_respects_tui_acp_im_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_demo_tool_access_config(monkeypatch)

    tui_tools = await get_deferred_tools(_build_ctx(mode=AgentMode.TUI, source=ChannelSource.TUI))
    acp_tools = await get_deferred_tools(_build_ctx(mode=AgentMode.TUI, source=ChannelSource.ACP))
    im_tools = await get_deferred_tools(_build_ctx(mode=AgentMode.IM, source=ChannelSource.TELEGRAM))

    assert set(tui_tools) == {"TaskCreate", "TaskUpdate", "TaskList"}
    assert set(acp_tools) == {"TodoWrite", "TodoRead"}
    assert set(im_tools) == {"Recall", "OperateMemory"}


@pytest.mark.asyncio
async def test_tool_search_select_returns_context_specific_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_demo_tool_access_config(monkeypatch)

    async def _fake_ask(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr("we0_agent.core.permission.permission.PermissionNext.ask", _fake_ask)

    tui_ctx = _build_ctx(mode=AgentMode.TUI, source=ChannelSource.TUI)
    acp_ctx = _build_ctx(mode=AgentMode.TUI, source=ChannelSource.ACP)
    im_ctx = _build_ctx(mode=AgentMode.IM, source=ChannelSource.TELEGRAM)

    tui_result = await tool_search("select:TaskCreate,TaskUpdate,TaskList", tui_ctx)
    acp_result = await tool_search("select:TaskCreate,TaskUpdate,TaskList", acp_ctx)
    im_result = await tool_search("select:Recall,OperateMemory", im_ctx)

    assert tui_result.structured_content == {
        "tool_references": ["TaskCreate", "TaskUpdate", "TaskList"]
    }

    acp_text = _result_text(acp_result)
    assert acp_result.structured_content is None
    assert "Not found: TaskCreate, TaskUpdate, TaskList" in acp_text
    assert "TodoRead" in acp_text
    assert "TodoWrite" in acp_text

    assert im_result.structured_content == {
        "tool_references": ["Recall", "OperateMemory"]
    }
