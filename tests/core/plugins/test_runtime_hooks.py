from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from we0_agent.core.mcp.builtins import bash as bash_module
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ChatMessageHookInput,
    ChatMessageHookOutput,
    PluginContext,
    ShellEnvHookInput,
    ShellEnvHookOutput,
    SupportsChatMessageHook,
    SupportsShellEnvHook,
)
from we0_agent.core.session.helper.loop_helper import PromptInput, create_user_message
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.helper import loop_helper as loop_helper_module


@pytest.fixture(autouse=True)
def _reset_plugin_manager() -> Iterator[None]:
    PluginManager.reset()
    yield
    PluginManager.reset()


@pytest.mark.asyncio
async def test_chat_message_hook_can_mutate_message_and_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: dict[str, object] = {}

    class _Plugin(SupportsChatMessageHook):
        async def chat_message(
            self,
            input: ChatMessageHookInput,
            output: ChatMessageHookOutput,
        ) -> None:
            assert input.sessionID == "session-1"
            assert input.agent == "build"
            assert input.messageID == "user-1"
            output.message.variant = "hooked"
            first = output.parts[0]
            assert isinstance(first, TextPart)
            first.text = "HELLO"

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_get(_agent_name: str):
        return SimpleNamespace(model=None)

    async def _fake_update_message(message):
        saved["message"] = message
        return message

    async def _fake_update_part(part):
        saved.setdefault("parts", []).append(part)
        return part

    PluginManager.register(_plugin, name="chat-message-plugin")
    monkeypatch.setattr(loop_helper_module.Agent, "get", _fake_get)
    monkeypatch.setattr(loop_helper_module.Session, "update_message", _fake_update_message)
    monkeypatch.setattr(loop_helper_module.Session, "update_part", _fake_update_part)

    result = await create_user_message(
        PromptInput(
            session_id="session-1",
            message_id="user-1",
            agent="build",
            model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
            variant="original",
            parts=[TextPart(id="", message_id="", session_id="", text="hello")],
        )
    )

    assert result.info.variant == "hooked"
    assert result.parts[0].text == "HELLO"
    assert saved["message"].variant == "hooked"
    assert saved["parts"][0].text == "HELLO"


class _FakeStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _size: int) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


class _FakeProcess:
    def __init__(self) -> None:
        self.stdout = _FakeStream([b"ok"])
        self.stderr = _FakeStream([])
        self.returncode: int | None = None
        self.pid = 12345

    async def wait(self) -> int:
        self.returncode = 0
        return 0


@pytest.mark.asyncio
async def test_shell_env_hook_injects_env_into_bash(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _Plugin(SupportsShellEnvHook):
        async def shell_env(
            self,
            input: ShellEnvHookInput,
            output: ShellEnvHookOutput,
        ) -> None:
            assert input.cwd == "/tmp"
            assert input.sessionID == "session-1"
            output.env["OPENCODE_TEST_ENV"] = "enabled"

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    async def _fake_tool_ask(self, *args, **kwargs):
        return None

    async def _fake_create_subprocess_shell(command: str, **kwargs):
        captured["command"] = command
        captured["env"] = dict(kwargs.get("env") or {})
        return _FakeProcess()

    PluginManager.register(_plugin, name="shell-env-plugin")
    monkeypatch.setattr(bash_module.ToolContext, "tool_ask", _fake_tool_ask)
    monkeypatch.setattr(bash_module, "contains_path", lambda _path: True)
    monkeypatch.setattr(bash_module.asyncio, "create_subprocess_shell", _fake_create_subprocess_shell)

    result = await bash_module.bash(
        command="printf ok",
        description="print ok",
        ctx=ToolContext(
            session_id="session-1",
            message_id="message-1",
            call_id=None,
            abort=asyncio.Event(),
            agent="build",
        ),
        timeout=1,
        cwd="/tmp",
        run_in_background=False,
    )

    assert captured["command"] == "printf ok"
    assert captured["env"]["OPENCODE_TEST_ENV"] == "enabled"
    assert result.content is not None
    assert "ok" in result.content[0].text
