from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import shutil

import pytest

from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeSpawnedPayload,
    SessionInfo,
    SessionInfoPayload,
    SessionTime,
    SessionIdlePayload,
)
from we0_agent.common.domain.entities.permission import PermissionAskedPayload, PermissionToolRef
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins import opencode_bridge as bridge_module
from we0_agent.core.plugins.opencode_bridge import load_opencode_plugin
from we0_agent.core.plugins.plugin_config_loader import PluginConfig, PluginConfigEntry
from we0_agent.core.plugins.types import (
    ChatMessageHookInput,
    ChatMessageHookOutput,
    ChatParamsHookInput,
    ChatParamsHookOutput,
    PluginContext,
    ProviderContext,
    RuntimeModelRef,
    RuntimeUserMessage,
    ShellEnvHookInput,
    ShellEnvHookOutput,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
)
from we0_agent.core.project.project import ProjectInfo
from we0_agent.core.session.message import MessageModel, TextPart, UserMessage
from we0_agent.core.bus.bus import BusEvents, BusMessage
from we0_agent.core.plugins import manager as manager_module


@pytest.fixture(autouse=True)
def _reset_plugin_manager(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    PluginManager.reset()
    monkeypatch.setattr(manager_module, "get_plugin_config_loader", lambda: PluginConfig())
    yield
    PluginManager.reset()


@pytest.fixture
def _require_node() -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for opencode bridge tests")


def _write_opencode_plugin(tmp_path: Path) -> Path:
    plugin_path = tmp_path / "opencode-plugin.ts"
    plugin_path.write_text(
        """
import type { Plugin } from "@opencode-ai/plugin"

export const MyPlugin: Plugin = async ({ directory, worktree, client, $ }) => {
  return {
    "chat.message": async (input, output) => {
      await client.app.log("chat.message", input.sessionID)
      output.message.variant = `${input.variant ?? "none"}:hooked`
      output.parts[0].text = `${output.parts[0].text} @ ${directory}`
    },
    "chat.params": async (_input, output) => {
      output.temperature = 0.42
      output.options.directory = directory
      output.options.worktree = worktree
    },
    "tool.execute.before": async (input, output) => {
      const result = await $`printf %s ${input.tool}`
      output.args.pluginTool = result.stdout.trim()
    },
    "tool.execute.after": async (_input, output) => {
      const result = await $`printf bridge-after`
      output.metadata.shell = result.stdout.trim()
    },
    "shell.env": async (input, output) => {
      output.env.BRIDGE_CWD = input.cwd
    },
  }
}
        """.strip(),
        encoding="utf-8",
    )
    return plugin_path


def _write_stdout_noise_plugin(tmp_path: Path) -> Path:
    plugin_path = tmp_path / "stdout-noise-plugin.ts"
    plugin_path.write_text(
        """
import type { Plugin } from "@opencode-ai/plugin"

export const StdoutNoisePlugin: Plugin = async () => {
  return {
    "chat.message": async (_input, output) => {
      process.stdout.write("\\u001b]0;bridge-noise\\u0007")
      output.message.variant = "stdout-safe"
    },
  }
}
        """.strip(),
        encoding="utf-8",
    )
    return plugin_path


def _write_opencode_event_plugin(tmp_path: Path, log_path: Path) -> Path:
    plugin_path = tmp_path / "opencode-event-plugin.ts"
    plugin_path.write_text(
        f"""
import fs from "node:fs"
import type {{ Plugin }} from "@opencode-ai/plugin"

const logPath = {json.dumps(str(log_path))}

export const EventPlugin: Plugin = async () => {{
  return {{
    event: async (input) => {{
      const type = input?.event?.type
      if (type === "session.created" || type === "session.idle" || type === "permission.asked" || type === "agent.runtime.spawned") {{
        fs.appendFileSync(logPath, JSON.stringify({{ kind: "event", event: input.event }}) + "\\n")
      }}
    }},
  }}
}}
        """.strip(),
        encoding="utf-8",
    )
    return plugin_path


def test_resolve_js_runtime_prefers_bun_when_plugin_uses_bun_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_path = tmp_path / "bun-plugin.ts"
    plugin_path.write_text(
        """
export default async () => {
  Bun.spawn(["echo", "hi"])
  return {}
}
        """.strip(),
        encoding="utf-8",
    )

    monkeypatch.setattr(bridge_module, "_find_bun_binary", lambda: "/opt/homebrew/bin/bun")
    monkeypatch.setattr(bridge_module, "_find_node_binary", lambda: "/opt/homebrew/bin/node")

    runtime_name, runtime_binary = bridge_module._resolve_js_runtime(plugin_path)

    assert runtime_name == "bun"
    assert runtime_binary == "/opt/homebrew/bin/bun"


def test_resolve_js_runtime_requires_bun_when_plugin_uses_bun_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_path = tmp_path / "bun-plugin.ts"
    plugin_path.write_text("export default async () => { Bun.spawn([\"echo\"]); return {} }", encoding="utf-8")

    monkeypatch.setattr(bridge_module, "_find_bun_binary", lambda: None)
    monkeypatch.setattr(bridge_module, "_find_node_binary", lambda: "/opt/homebrew/bin/node")

    with pytest.raises(RuntimeError, match="bun is required"):
        bridge_module._resolve_js_runtime(plugin_path)


def test_build_bridge_command_uses_bun_without_node_flags() -> None:
    args = bridge_module._build_bridge_command(
        "bun",
        "/opt/homebrew/bin/bun",
        Path("/tmp/plugin.ts"),
    )

    assert args == [
        "/opt/homebrew/bin/bun",
        str(Path(bridge_module.__file__).with_name("opencode_bridge.mjs")),
    ]


def test_find_bun_binary_falls_back_to_standard_home_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bun_binary = tmp_path / ".bun" / "bin" / "bun"
    bun_binary.parent.mkdir(parents=True, exist_ok=True)
    bun_binary.write_text("", encoding="utf-8")

    monkeypatch.delenv("WE0_PLUGIN_BUN_BIN", raising=False)
    monkeypatch.delenv("BUN_INSTALL", raising=False)
    monkeypatch.setattr(bridge_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(bridge_module.Path, "home", staticmethod(lambda: tmp_path))

    assert bridge_module._find_bun_binary() == str(bun_binary)


@pytest.mark.asyncio
async def test_plugin_manager_accepts_noop_opencode_plugin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    plugin_path = tmp_path / "noop-plugin.ts"
    plugin_path.write_text(
        """
export default async () => ({})
        """.strip(),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-noop", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )

    PluginManager.register(load_opencode_plugin(plugin_path), name="noop-opencode")

    await PluginManager.init()

    assert "noop-opencode" in PluginManager.registered()


@pytest.mark.asyncio
async def test_opencode_bridge_invokes_runtime_hooks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    plugin_path = _write_opencode_plugin(tmp_path)
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-1", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )
    PluginManager.register(load_opencode_plugin(plugin_path, export_name="MyPlugin"), name="opencode-ts")

    message = UserMessage(
        id="message-1",
        session_id="session-1",
        agent="builder",
        model=MessageModel(provider_id="anthropic", model_id="claude-sonnet-4-6"),
        variant="original",
    )

    chat_message = await PluginManager.trigger(
        "chat.message",
        ChatMessageHookInput(
            sessionID="session-1",
            agent="builder",
            model=RuntimeUserMessage.from_user_message(message).model,
            messageID="message-1",
            variant="original",
        ),
        ChatMessageHookOutput(
            message=RuntimeUserMessage.from_user_message(message),
            parts=[TextPart(id="part-1", session_id="session-1", message_id="message-1", text="hello")],
        ),
    )
    assert chat_message.message.variant == "original:hooked"
    assert isinstance(chat_message.parts[0], TextPart)
    assert chat_message.parts[0].text == f"hello @ {tmp_path}"

    runtime_model = RuntimeModelRef.from_model_card(
        provider_id="anthropic",
        model_id="claude-sonnet-4-6",
        provider_family="anthropic",
    )
    chat_params = await PluginManager.trigger(
        "chat.params",
        ChatParamsHookInput(
            sessionID="session-1",
            agent="builder",
            model=runtime_model,
            provider=ProviderContext(source="config"),
            message=RuntimeUserMessage.from_user_message(message),
        ),
        ChatParamsHookOutput(temperature=None, topP=None, topK=None, options={}),
    )
    assert chat_params.temperature == pytest.approx(0.42)
    assert chat_params.options["directory"] == str(tmp_path)
    assert chat_params.options["worktree"] == str(tmp_path)

    tool_before = await PluginManager.trigger(
        "tool.execute.before",
        ToolExecuteBeforeHookInput(
            sessionID="session-1",
            callID="call-1",
            tool="Write",
            messageID="message-1",
            agent="builder",
        ),
        ToolExecuteBeforeHookOutput(args={"path": "README.md"}),
    )
    assert tool_before.args["pluginTool"] == "Write"

    tool_after = await PluginManager.trigger(
        "tool.execute.after",
        ToolExecuteAfterHookInput(
            sessionID="session-1",
            callID="call-1",
            tool="Write",
            args={"path": "README.md"},
            messageID="message-1",
            agent="builder",
        ),
        ToolExecuteAfterHookOutput(title="", output="", metadata={}, attachments=None),
    )
    assert tool_after.metadata["shell"] == "bridge-after"

    shell_env = await PluginManager.trigger(
        "shell.env",
        ShellEnvHookInput(
            cwd="/tmp/bridge",
            sessionID="session-1",
            callID="call-1",
        ),
        ShellEnvHookOutput(env={}),
    )
    assert shell_env.env["BRIDGE_CWD"] == "/tmp/bridge"


@pytest.mark.asyncio
async def test_opencode_bridge_ignores_plugin_stdout_noise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    plugin_path = _write_stdout_noise_plugin(tmp_path)
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-stdout", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )
    PluginManager.register(
        load_opencode_plugin(plugin_path, export_name="StdoutNoisePlugin"),
        name="stdout-noise",
    )

    message = UserMessage(
        id="message-stdout",
        session_id="session-stdout",
        agent="builder",
        model=MessageModel(provider_id="anthropic", model_id="claude-sonnet-4-6"),
        variant="original",
    )

    chat_message = await PluginManager.trigger(
        "chat.message",
        ChatMessageHookInput(
            sessionID="session-stdout",
            agent="builder",
            model=RuntimeUserMessage.from_user_message(message).model,
            messageID="message-stdout",
            variant="original",
        ),
        ChatMessageHookOutput(
            message=RuntimeUserMessage.from_user_message(message),
            parts=[TextPart(id="part-stdout", session_id="session-stdout", message_id="message-stdout", text="hello")],
        ),
    )

    assert chat_message.message.variant == "stdout-safe"


@pytest.mark.asyncio
async def test_plugin_manager_loads_opencode_entry_from_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    plugin_path = _write_opencode_plugin(tmp_path)
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-2", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )
    config = PluginConfig(
        plugins={
            "opencode-ts": PluginConfigEntry(
                enabled=True,
                entry=str(plugin_path),
                export="MyPlugin",
            )
        }
    )
    monkeypatch.setattr(
        "we0_agent.core.plugins.manager.get_plugin_config_loader",
        lambda: config,
    )

    await PluginManager.init()

    assert PluginManager.registered() == ["opencode-ts"]

    shell_env = await PluginManager.trigger(
        "shell.env",
        ShellEnvHookInput(cwd="/tmp/from-config", sessionID="session-2", callID=None),
        ShellEnvHookOutput(env={}),
    )
    assert shell_env.env["BRIDGE_CWD"] == "/tmp/from-config"


@pytest.mark.asyncio
async def test_opencode_bridge_dispatches_bus_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    plugin_log = tmp_path / "events.jsonl"
    plugin_path = _write_opencode_event_plugin(tmp_path, plugin_log)
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-events", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )

    def _fake_subscribe_all(callback):
        captured["callback"] = callback

        def _unsubscribe() -> None:
            captured["unsubscribed"] = True

        return _unsubscribe

    monkeypatch.setattr(manager_module.Bus, "subscribe_all", _fake_subscribe_all)
    PluginManager.register(load_opencode_plugin(plugin_path, export_name="EventPlugin"), name="opencode-events")

    await PluginManager.init()

    callback = captured.get("callback")
    assert callback is not None

    await callback(
        BusMessage(
            type=BusEvents.SessionCreated.type,
            payload=SessionInfoPayload(
                info=SessionInfo(
                    id="session-1",
                    slug="session-1",
                    project_id="project-1",
                    directory=str(tmp_path),
                    parent_id="parent-1",
                    title="Test Session",
                    version="1",
                    time=SessionTime(created=1.0, updated=2.0),
                )
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.SessionIdle.type,
            payload=SessionIdlePayload(session_id="session-1"),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.AgentRuntimeSpawned.type,
            payload=AgentRuntimeSpawnedPayload(
                session_id="agent-session-1",
                parent_session_id="session-1",
                kind="subagent",
                persistent=False,
                title="Research docs (@researcher subagent)",
                description="Research docs",
                agent_type="researcher",
                model={"provider_id": "anthropic", "model_id": "claude-sonnet-4-6"},
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.PermissionAsked.type,
            payload=PermissionAskedPayload(
                id="permission-1",
                session_id="session-1",
                permission="bash",
                patterns=["*"],
                metadata={"reason": "test"},
                tool=PermissionToolRef(message_id="message-1", call_id="call-1"),
            ),
        )
    )

    records = [
        json.loads(line)
        for line in plugin_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert records[0]["kind"] == "event"
    assert records[0]["event"]["type"] == "session.created"
    assert records[0]["event"]["properties"]["info"]["projectID"] == "project-1"
    assert records[0]["event"]["properties"]["info"]["parentID"] == "parent-1"
    assert records[1]["kind"] == "event"
    assert records[1]["event"]["type"] == "session.idle"
    assert records[1]["event"]["properties"]["sessionID"] == "session-1"
    assert records[2]["kind"] == "event"
    assert records[2]["event"]["type"] == "agent.runtime.spawned"
    assert records[2]["event"]["properties"]["sessionID"] == "agent-session-1"
    assert records[2]["event"]["properties"]["parentSessionID"] == "session-1"
    assert records[2]["event"]["properties"]["agentType"] == "researcher"
    assert records[3]["kind"] == "event"
    assert records[3]["event"]["type"] == "permission.asked"
    assert records[3]["event"]["properties"]["sessionID"] == "session-1"
    assert records[3]["event"]["properties"]["tool"]["messageID"] == "message-1"
    assert records[3]["event"]["properties"]["tool"]["callID"] == "call-1"

    PluginManager.reset()
    assert captured["unsubscribed"] is True
