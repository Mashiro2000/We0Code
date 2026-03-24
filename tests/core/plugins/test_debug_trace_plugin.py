import pytest

from we0_agent.core.plugins.builtins import debug_trace as debug_trace_module
from we0_agent.core.plugins.builtins.debug_trace import DebugTracePlugin
from we0_agent.core.plugins.types import (
    ChatHeadersHookInput,
    ChatHeadersHookOutput,
    ChatParamsHookInput,
    ChatParamsHookOutput,
    PluginContext,
    ProviderContext,
    RuntimeModelRef,
    RuntimeUserMessage,
    SupportsChatHeadersHook,
    SupportsChatParamsHook,
    SupportsToolExecuteAfterHook,
    SupportsToolExecuteBeforeHook,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
)


@pytest.mark.asyncio
async def test_debug_trace_plugin_implements_runtime_protocols_and_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []

    def _fake_debug(message: str, *args) -> None:
        messages.append(message.format(*args))

    monkeypatch.setattr(debug_trace_module.logger, "debug", _fake_debug)

    plugin = DebugTracePlugin(PluginContext(directory="/tmp/project", worktree="/tmp/project"))
    runtime_model = RuntimeModelRef.from_model_card(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        provider_family="anthropic",
    )
    runtime_message = RuntimeUserMessage(
        sessionID="session-1",
        agent="build",
        model={"providerID": runtime_model.providerID, "modelID": runtime_model.modelID},
    )

    assert isinstance(plugin, SupportsChatParamsHook)
    assert isinstance(plugin, SupportsChatHeadersHook)
    assert isinstance(plugin, SupportsToolExecuteBeforeHook)
    assert isinstance(plugin, SupportsToolExecuteAfterHook)

    await plugin.chat_params(
        ChatParamsHookInput(
            sessionID="session-1",
            agent="build",
            model=runtime_model,
            provider=ProviderContext(source="config"),
            message=runtime_message,
        ),
        ChatParamsHookOutput(temperature=0.2, topP=0.9, options={"trace_id": "abc"}),
    )
    await plugin.chat_headers(
        ChatHeadersHookInput(
            sessionID="session-1",
            agent="build",
            model=runtime_model,
            provider=ProviderContext(source="config"),
            message=runtime_message,
        ),
        ChatHeadersHookOutput(headers={"x-request-id": "1"}),
    )
    await plugin.tool_execute_before(
        ToolExecuteBeforeHookInput(
            sessionID="session-1",
            messageID="message-1",
            callID="call-1",
            tool="Bash",
            agent="build",
        ),
        ToolExecuteBeforeHookOutput(args={"command": "echo hello"}),
    )
    await plugin.tool_execute_after(
        ToolExecuteAfterHookInput(
            sessionID="session-1",
            messageID="message-1",
            callID="call-1",
            tool="Bash",
            agent="build",
            args={"command": "echo hello"},
        ),
        ToolExecuteAfterHookOutput(output="hello", metadata={"ok": True}),
    )

    assert len(messages) == 5
    assert "initialized" in messages[0]
    assert "chat.params" in messages[1]
    assert "chat.headers" in messages[2]
    assert "tool.execute.before" in messages[3]
    assert "tool.execute.after" in messages[4]
