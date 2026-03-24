from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
import shutil

import pytest

from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeClosedPayload,
    AgentRuntimeModeChangedPayload,
    AgentRuntimeSpawnedPayload,
    SessionInfo,
    SessionInfoPayload,
    SessionStatusPayload,
    SessionTime,
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.common.domain.entities.permission import (
    PermissionAskedPayload,
    PermissionRepliedPayload,
    PermissionToolRef,
)
from we0_agent.core.bus.bus import BusEvents, BusMessage
from we0_agent.core.plugins import manager as manager_module
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.opencode_bridge import load_opencode_plugin
from we0_agent.core.plugins.plugin_config_loader import PluginConfig
from we0_agent.core.plugins.types import (
    PluginContext,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
)
from we0_agent.core.project.project import ProjectInfo


@pytest.fixture(autouse=True)
def _reset_plugin_manager(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    PluginManager.reset()
    monkeypatch.setattr(manager_module, "get_plugin_config_loader", lambda: PluginConfig())
    yield
    PluginManager.reset()


@pytest.fixture
def _require_node() -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for pixel office bridge tests")


def _plugin_path() -> Path:
    return Path(__file__).resolve().parents[3] / "plugins" / "opencode" / "pixel-office-bridge.ts"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.asyncio
async def test_pixel_office_bridge_tracks_runtime_agent_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    output_dir = tmp_path / "pixel-office"
    captured: dict[str, object] = {}

    monkeypatch.setenv("WE0_PIXEL_OFFICE_DIR", str(output_dir))
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-runtime", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )

    def _fake_subscribe_all(callback):
        captured["callback"] = callback

        def _unsubscribe() -> None:
            captured["unsubscribed"] = True

        return _unsubscribe

    monkeypatch.setattr(manager_module.Bus, "subscribe_all", _fake_subscribe_all)
    PluginManager.register(
        load_opencode_plugin(_plugin_path(), export_name="PixelOfficeBridge"),
        name="pixel-office-bridge",
    )

    await PluginManager.init()

    callback = captured.get("callback")
    assert callback is not None

    await callback(
        BusMessage(
            type=BusEvents.AgentRuntimeSpawned.type,
            payload=AgentRuntimeSpawnedPayload(
                session_id="child-sub-1",
                parent_session_id="parent-1",
                kind="subagent",
                persistent=False,
                title="Investigate flaky test (@researcher subagent)",
                description="Investigate flaky test",
                agent_type="researcher",
                model={"provider_id": "anthropic", "model_id": "claude-sonnet-4-6"},
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.SessionStatus.type,
            payload=SessionStatusPayload(session_id="child-sub-1", status={"type": "busy"}),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.PermissionAsked.type,
            payload=PermissionAskedPayload(
                id="permission-1",
                session_id="child-sub-1",
                permission="bash",
                patterns=["*"],
                tool=PermissionToolRef(message_id="message-1", call_id="call-1"),
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.PermissionReplied.type,
            payload=PermissionRepliedPayload(
                session_id="child-sub-1",
                request_id="permission-1",
                reply="once",
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.AgentRuntimeClosed.type,
            payload=AgentRuntimeClosedPayload(
                session_id="child-sub-1",
                parent_session_id="parent-1",
                kind="subagent",
                persistent=False,
                reason="completed",
                final_status="completed",
                agent_type="researcher",
            ),
        )
    )

    await callback(
        BusMessage(
            type=BusEvents.SessionCreated.type,
            payload=SessionInfoPayload(
                info=SessionInfo(
                    id="child-team-1",
                    slug="child-team-1",
                    project_id="project-runtime",
                    directory=str(tmp_path),
                    parent_id="parent-1",
                    title="Draft release note (alice@alpha teammate)",
                    version="1",
                    time=SessionTime(created=3.0, updated=4.0),
                )
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.SessionStatus.type,
            payload=SessionStatusPayload(session_id="child-team-1", status={"type": "busy"}),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.SessionStatus.type,
            payload=SessionStatusPayload(session_id="child-team-1", status={"type": "idle"}),
        )
    )

    records = _read_jsonl(output_dir / "events.jsonl")
    assert [record["type"] for record in records] == [
        "agentCreated",
        "agentStatus",
        "agentToolPermission",
        "agentToolPermissionClear",
        "agentClosed",
        "agentCreated",
        "agentStatus",
        "agentStatus",
    ]

    subagent_create = records[0]
    assert subagent_create["kind"] == "subagent"
    assert subagent_create["persistent"] is False
    assert subagent_create["label"] == "Investigate flaky test"
    assert subagent_create["folderName"] == "researcher"
    assert subagent_create["reason"] == "agent.runtime.spawned"

    teammate_create = records[5]
    assert teammate_create["kind"] == "teammate"
    assert teammate_create["persistent"] is True
    assert teammate_create["folderName"] == "alice"

    state = _read_json(output_dir / "state.json")
    assert [agent["sessionId"] for agent in state["agents"]] == ["child-team-1"]
    assert state["agents"][0]["persistent"] is True
    assert state["agents"][0]["status"] == "idle"

    PluginManager.reset()
    assert captured["unsubscribed"] is True


@pytest.mark.asyncio
async def test_pixel_office_bridge_backfills_from_agent_tool_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    output_dir = tmp_path / "pixel-office"

    monkeypatch.setenv("WE0_PIXEL_OFFICE_DIR", str(output_dir))
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-backfill", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )

    PluginManager.register(
        load_opencode_plugin(_plugin_path(), export_name="PixelOfficeBridge"),
        name="pixel-office-bridge",
    )

    await PluginManager.init()

    result = await PluginManager.trigger(
        "tool.execute.after",
        ToolExecuteAfterHookInput(
            sessionID="parent-2",
            messageID="message-2",
            callID="call-2",
            tool="Agent",
            agent="build",
            args={
                "description": "Plan the refactor",
                "subagent_type": "planner",
            },
        ),
        ToolExecuteAfterHookOutput(
            title="",
            output="",
            metadata={
                "sessionId": "child-backfill-1",
                "agent_type": "planner",
                "model": {
                    "provider_id": "anthropic",
                    "model_id": "claude-sonnet-4-6",
                },
            },
            attachments=None,
        ),
    )

    assert result.metadata["sessionId"] == "child-backfill-1"

    records = _read_jsonl(output_dir / "events.jsonl")
    assert len(records) == 1
    assert records[0]["type"] == "agentCreated"
    assert records[0]["sessionId"] == "child-backfill-1"
    assert records[0]["folderName"] == "planner"

    state = _read_json(output_dir / "state.json")
    assert state["agents"][0]["label"] == "Plan the refactor"
    assert state["agents"][0]["meta"]["agentType"] == "planner"


@pytest.mark.asyncio
async def test_pixel_office_bridge_tracks_mode_and_team_messages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _require_node: None,
) -> None:
    output_dir = tmp_path / "pixel-office"
    captured: dict[str, object] = {}

    monkeypatch.setenv("WE0_PIXEL_OFFICE_DIR", str(output_dir))
    monkeypatch.setattr(
        PluginManager,
        "_current_context",
        staticmethod(
            lambda: PluginContext(
                directory=str(tmp_path),
                worktree=str(tmp_path),
                project=ProjectInfo(id="project-team", worktree=str(tmp_path), vcs="git"),
            )
        ),
    )

    def _fake_subscribe_all(callback):
        captured["callback"] = callback

        def _unsubscribe() -> None:
            captured["unsubscribed"] = True

        return _unsubscribe

    monkeypatch.setattr(manager_module.Bus, "subscribe_all", _fake_subscribe_all)
    PluginManager.register(
        load_opencode_plugin(_plugin_path(), export_name="PixelOfficeBridge"),
        name="pixel-office-bridge",
    )

    await PluginManager.init()

    callback = captured.get("callback")
    assert callback is not None

    await callback(
        BusMessage(
            type=BusEvents.AgentRuntimeSpawned.type,
            payload=AgentRuntimeSpawnedPayload(
                session_id="child-team-2",
                parent_session_id="parent-2",
                kind="teammate",
                persistent=True,
                title="Review API changes (alice@alpha teammate)",
                description="Review API changes",
                teammate_name="alice",
                team_name="alpha",
                mode="default",
                model={"provider_id": "anthropic", "model_id": "claude-sonnet-4-6"},
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.AgentRuntimeModeChanged.type,
            payload=AgentRuntimeModeChangedPayload(
                session_id="child-team-2",
                parent_session_id="parent-2",
                mode="plan",
                agent="lead",
                trigger="mode_set_request",
                team_name="alpha",
                teammate_name="alice",
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.TeamMessageSent.type,
            payload=TeamMessageSentPayload(
                message_id="team-msg-1",
                team_name="alpha",
                recipient_agent="lead",
                from_agent="alice",
                summary="Shared review checklist",
                structured=True,
                message_type="status_update",
            ),
        )
    )
    await callback(
        BusMessage(
            type=BusEvents.TeamMessageReceived.type,
            payload=TeamMessageReceivedPayload(
                message_id="team-msg-2",
                session_id="child-team-2",
                team_name="alpha",
                recipient_agent="alice",
                from_agent="lead",
                delivery="claim",
                summary="Please inspect auth flow",
                structured=True,
                message_type="review_request",
            ),
        )
    )

    records = _read_jsonl(output_dir / "events.jsonl")
    assert [record["type"] for record in records] == [
        "agentCreated",
        "agentModeChanged",
        "teamMessageSent",
        "teamMessageReceived",
    ]
    assert records[1]["mode"] == "plan"
    assert records[2]["fromAgent"] == "alice"
    assert records[3]["recipientAgent"] == "alice"

    state = _read_json(output_dir / "state.json")
    assert len(state["agents"]) == 1
    agent = state["agents"][0]
    assert agent["mode"] == "plan"
    assert agent["messageSentCount"] == 1
    assert agent["messageReceivedCount"] == 1
    assert agent["lastMessageDirection"] == "received"
    assert agent["lastMessageSummary"] == "Please inspect auth flow"
    assert agent["lastMessageType"] == "review_request"
    assert agent["meta"]["mode"] == "plan"

    PluginManager.reset()
    assert captured["unsubscribed"] is True
