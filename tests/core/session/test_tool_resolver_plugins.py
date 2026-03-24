from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import TypedDict

import pytest

from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    PluginContext,
    SupportsToolExecuteAfterHook,
    SupportsToolExecuteBeforeHook,
    SupportsToolDefinitionHook,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
    ToolDefinitionHookInput,
    ToolDefinitionHookOutput,
)
from we0_agent.core.session.message import TimeStartOnly, ToolPart, ToolStateRunning
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.core.session import tool_resolver as tool_resolver_module


class _FakeFunctionToolBase:
    pass


class _FakeBuiltinTool(_FakeFunctionToolBase):
    def __init__(self) -> None:
        self.name = "demo"
        self.description = "demo tool"
        self.parameters = {"type": "object"}

    async def run(self, args: dict) -> object:
        return SimpleNamespace(
            content=[SimpleNamespace(text=args["value"])],
            structured_content={"seen": args["value"]},
        )


class _FakeExternalTool:
    def __init__(self) -> None:
        self.name = "demo_external"
        self.description = "external demo tool"
        self.parameters = {"type": "object"}

    async def run(self, args: dict) -> object:
        return SimpleNamespace(
            content=[SimpleNamespace(text=args["value"])],
            structured_content={"seen": args["value"]},
        )


class _FakeLazyTool(_FakeFunctionToolBase):
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"{name} tool"
        self.parameters = {"type": "object"}

    async def run(self, args: dict) -> object:
        return SimpleNamespace(
            content=[SimpleNamespace(text=str(args))],
            structured_content={},
        )


class _FakeProcessor:
    def __init__(self, part: ToolPart) -> None:
        self._part = part

    def part_from_tool_call(self, tool_call_id: str) -> ToolPart | None:
        if tool_call_id == self._part.call_id:
            return self._part
        return None


class _TruncateCall(TypedDict):
    text: str
    session_id: str | None
    tool_id: str | None


@pytest.fixture(autouse=True)
def _reset_plugin_manager() -> Iterator[None]:
    PluginManager.reset()
    yield
    PluginManager.reset()


@pytest.mark.asyncio
async def test_tool_hooks_can_mutate_args_and_result(monkeypatch: pytest.MonkeyPatch) -> None:
    updated_parts: list[ToolPart] = []

    class _Plugin(SupportsToolExecuteBeforeHook, SupportsToolExecuteAfterHook):
        async def tool_execute_before(
            self,
            input: ToolExecuteBeforeHookInput,
            output: ToolExecuteBeforeHookOutput,
        ) -> None:
            assert input.tool == "demo"
            output.args["value"] = output.args["value"].upper()

        async def tool_execute_after(
            self,
            input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
        ) -> None:
            assert input.args["value"] == "HELLO"
            output.title = "hooked"
            output.output += "!"
            output.metadata["hooked"] = True

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    async def _fake_get_tools(*, session_id: str):
        assert session_id == "session-1"
        return [_FakeBuiltinTool()]

    async def _fake_update_part(part: ToolPart) -> ToolPart:
        updated_parts.append(part.model_copy(deep=True))
        return part

    monkeypatch.setattr(tool_resolver_module, "FunctionTool", _FakeFunctionToolBase)
    monkeypatch.setattr(tool_resolver_module, "build_description", _fake_build_description)
    monkeypatch.setattr(tool_resolver_module.MCPServerManager, "get_tools", _fake_get_tools)
    monkeypatch.setattr(tool_resolver_module.ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    monkeypatch.setattr(tool_resolver_module.Session, "update_part", _fake_update_part)

    PluginManager.register(_plugin, name="test-plugin")

    tool_part = ToolPart(
        id="part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="demo",
        state=ToolStateRunning(
            input={"value": "hello"},
            time=TimeStartOnly(start=1),
        ),
    )
    processor = _FakeProcessor(tool_part)

    resolved = await ToolResolver.resolve(
        session_id="session-1",
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=processor,
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
    )

    result = await resolved.execute("call-1", "demo", {"value": "hello"})

    assert result.output == "HELLO!"
    assert result.title == "hooked"
    assert result.metadata == {"seen": "HELLO", "hooked": True, "truncated": False}
    part = processor.part_from_tool_call("call-1")
    assert part is not None
    assert part.state.input == {"value": "HELLO"}
    assert updated_parts
    assert updated_parts[-1].state.input == {"value": "HELLO"}


@pytest.mark.asyncio
async def test_builtin_tool_output_is_truncated_after_after_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: _TruncateCall = {"text": "", "session_id": None, "tool_id": None}

    class _Plugin(SupportsToolExecuteAfterHook):
        async def tool_execute_after(
            self,
            input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
        ) -> None:
            output.output = "after-hook-output"
            output.metadata["hooked"] = True

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    async def _fake_get_tools(*, session_id: str):
        assert session_id == "session-1"
        return [_FakeBuiltinTool()]

    async def _fake_update_part(part: ToolPart) -> ToolPart:
        return part

    async def _fake_truncate_output(
        text: str,
        agent: object | None = None,
        session_id: str | None = None,
        tool_id: str | None = None,
    ) -> object:
        captured["text"] = text
        captured["session_id"] = session_id
        captured["tool_id"] = tool_id
        return SimpleNamespace(content="TRUNCATED", truncated=True, output_path="/tmp/tool-output.txt")

    monkeypatch.setattr(tool_resolver_module, "FunctionTool", _FakeFunctionToolBase)
    monkeypatch.setattr(tool_resolver_module, "build_description", _fake_build_description)
    monkeypatch.setattr(tool_resolver_module.MCPServerManager, "get_tools", _fake_get_tools)
    monkeypatch.setattr(tool_resolver_module.ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    monkeypatch.setattr(tool_resolver_module.Session, "update_part", _fake_update_part)
    monkeypatch.setattr(tool_resolver_module, "truncate_output", _fake_truncate_output)

    PluginManager.register(_plugin, name="truncate-plugin")

    tool_part = ToolPart(
        id="part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="demo",
        state=ToolStateRunning(
            input={"value": "hello"},
            time=TimeStartOnly(start=1),
        ),
    )
    processor = _FakeProcessor(tool_part)

    resolved = await ToolResolver.resolve(
        session_id="session-1",
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=processor,
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
    )

    result = await resolved.execute("call-1", "demo", {"value": "hello"})

    assert captured["text"] == "after-hook-output"
    assert captured["session_id"] == "session-1"
    assert captured["tool_id"] == "call-1"
    assert result.output == "TRUNCATED"
    assert result.metadata == {
        "seen": "hello",
        "hooked": True,
        "truncated": True,
        "output_path": "/tmp/tool-output.txt",
    }


@pytest.mark.asyncio
async def test_external_tool_output_is_truncated_after_after_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: _TruncateCall = {"text": "", "session_id": None, "tool_id": None}

    class _Plugin(SupportsToolExecuteAfterHook):
        async def tool_execute_after(
            self,
            input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
        ) -> None:
            output.output = "after-hook-output"
            output.metadata["hooked"] = True

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    async def _fake_get_tools(*, session_id: str):
        assert session_id == "session-1"
        return [_FakeExternalTool()]

    async def _fake_update_part(part: ToolPart) -> ToolPart:
        return part

    async def _fake_ask(self, permission, patterns=None, always=None, metadata=None, message=None):
        return None

    async def _fake_truncate_output(
        text: str,
        agent: object | None = None,
        session_id: str | None = None,
        tool_id: str | None = None,
    ) -> object:
        captured["text"] = text
        captured["session_id"] = session_id
        captured["tool_id"] = tool_id
        return SimpleNamespace(content="TRUNCATED", truncated=True, output_path="/tmp/tool-output.txt")

    monkeypatch.setattr(tool_resolver_module, "FunctionTool", _FakeFunctionToolBase)
    monkeypatch.setattr(tool_resolver_module, "build_description", _fake_build_description)
    monkeypatch.setattr(tool_resolver_module.MCPServerManager, "get_tools", _fake_get_tools)
    monkeypatch.setattr(tool_resolver_module.ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    monkeypatch.setattr(tool_resolver_module.Session, "update_part", _fake_update_part)
    monkeypatch.setattr(tool_resolver_module.ToolContext, "tool_ask", _fake_ask)
    monkeypatch.setattr(tool_resolver_module, "truncate_output", _fake_truncate_output)

    PluginManager.register(_plugin, name="truncate-plugin")

    tool_part = ToolPart(
        id="part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="demo_external",
        state=ToolStateRunning(
            input={"value": "hello"},
            time=TimeStartOnly(start=1),
        ),
    )
    processor = _FakeProcessor(tool_part)

    resolved = await ToolResolver.resolve(
        session_id="session-1",
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=processor,
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
    )

    result = await resolved.execute("call-1", "demo_external", {"value": "hello"})

    assert captured["text"] == "after-hook-output"
    assert captured["session_id"] == "session-1"
    assert captured["tool_id"] == "call-1"
    assert result.output == "TRUNCATED"
    assert result.metadata == {
        "seen": "hello",
        "hooked": True,
        "truncated": True,
        "output_path": "/tmp/tool-output.txt",
    }


@pytest.mark.asyncio
async def test_tool_search_is_never_treated_as_deferred_even_if_lazy_configured(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    async def _fake_get_tools(*, session_id: str):
        assert session_id == "session-1"
        return [
            _FakeLazyTool("ToolSearch"),
            _FakeLazyTool("lazy_demo"),
        ]

    async def _fake_update_part(part: ToolPart) -> ToolPart:
        return part

    monkeypatch.setattr(tool_resolver_module, "FunctionTool", _FakeFunctionToolBase)
    monkeypatch.setattr(tool_resolver_module, "build_description", _fake_build_description)
    monkeypatch.setattr(tool_resolver_module.MCPServerManager, "get_tools", _fake_get_tools)
    monkeypatch.setattr(
        tool_resolver_module.MCPServerManager,
        "get_lazy_tool_names",
        staticmethod(lambda _tools, *, session_id: {"ToolSearch", "lazy_demo"}),
    )
    monkeypatch.setattr(tool_resolver_module.ToolResolver, "supports_feature", staticmethod(lambda *_args: True))
    monkeypatch.setattr(tool_resolver_module.Session, "update_part", _fake_update_part)

    tool_part = ToolPart(
        id="part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="ToolSearch",
        state=ToolStateRunning(
            input={"value": "hello"},
            time=TimeStartOnly(start=1),
        ),
    )
    processor = _FakeProcessor(tool_part)

    resolved = await ToolResolver.resolve(
        session_id="session-1",
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=processor,
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
    )

    assert resolved.litellm_tools == [
        {
            "type": "function",
            "function": {
                "name": "ToolSearch",
                "description": "ToolSearch tool",
                "parameters": {"type": "object"},
            },
        }
    ]


@pytest.mark.asyncio
async def test_tool_definition_hook_can_mutate_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Plugin(SupportsToolDefinitionHook):
        async def tool_definition(
            self,
            input: ToolDefinitionHookInput,
            output: ToolDefinitionHookOutput,
        ) -> None:
            assert input.toolID == "demo"
            output.description = "hooked description"
            output.parameters = {"type": "object", "properties": {"value": {"type": "string"}}}

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    async def _fake_get_tools(*, session_id: str):
        assert session_id == "session-1"
        return [_FakeBuiltinTool()]

    async def _fake_update_part(part: ToolPart) -> ToolPart:
        return part

    monkeypatch.setattr(tool_resolver_module, "FunctionTool", _FakeFunctionToolBase)
    monkeypatch.setattr(tool_resolver_module, "build_description", _fake_build_description)
    monkeypatch.setattr(tool_resolver_module.MCPServerManager, "get_tools", _fake_get_tools)
    monkeypatch.setattr(tool_resolver_module.ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    monkeypatch.setattr(tool_resolver_module.Session, "update_part", _fake_update_part)

    PluginManager.register(_plugin, name="tool-definition-plugin")

    tool_part = ToolPart(
        id="part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="demo",
        state=ToolStateRunning(
            input={"value": "hello"},
            time=TimeStartOnly(start=1),
        ),
    )
    processor = _FakeProcessor(tool_part)

    resolved = await ToolResolver.resolve(
        session_id="session-1",
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=processor,
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
    )

    assert resolved.litellm_tools == [
        {
            "type": "function",
            "function": {
                "name": "demo",
                "description": "hooked description",
                "parameters": {"type": "object", "properties": {"value": {"type": "string"}}},
            },
        }
    ]
