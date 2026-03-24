from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.types import TextContent
from fastmcp.exceptions import ToolError

from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.builtins.agent import agent_tool
from we0_agent.core.mcp.builtins.plan import plan_exit
from we0_agent.core.mcp.builtins.send_message import send_message
from we0_agent.core.mcp.builtins.team import team_create, team_delete
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.team.dispatcher import TeamMessageNotification, TeamMessageDispatcher, team_message_dispatcher
from we0_agent.core.team.mailbox import MailboxWakePrompt, TeamMailbox
from we0_agent.core.team.runtime import TeamRuntimeMember, TeamRuntimeRecovery, TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_loop import TeammateLoopConfig, TeammateLoopRunner
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.core.session.context_builder import ContextBuilder
from we0_agent.core.session.message import TextPart
from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage


def _make_ctx(session_id: str) -> ToolContext:
    return ToolContext(
        session_id=session_id,
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="build",
        mode=AgentMode.TUI,
    )


def _text_content_text(item: object) -> str:
    return cast(TextContent, item).text


@pytest.fixture(autouse=True)
def _reset_team_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    teammate_manager.unregister_team("demo")
    foreground_session_store.clear()
    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    yield
    foreground_session_store.clear()
    teammate_manager.unregister_team("demo")


@pytest.mark.asyncio
async def test_team_message_dispatcher_injects_teammate_message_turn_and_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_last_model(_session_id: str):
        from we0_agent.core.session.message import MessageModel

        return MessageModel(provider_id="openai", model_id="gpt-5.4")

    async def _fake_default_agent() -> str:
        return "build"

    async def _capture_message(message):
        captured["message"] = message
        return message

    async def _capture_part(part):
        captured["part"] = part
        return part

    async def _capture_loop(loop_input):
        captured["loop_input"] = loop_input
        return None

    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.get_last_model", _fake_last_model)
    monkeypatch.setattr("we0_agent.core.team.dispatcher._Agent.default_agent", _fake_default_agent)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_message", _capture_message)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_part", _capture_part)
    monkeypatch.setattr(
        "we0_agent.core.team.mailbox.TeamMailbox.unread_attachment",
        AsyncMock(return_value='<teammate-message teammate_id="alice">hello</teammate-message>'),
    )
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.loop", _capture_loop)

    dispatcher = TeamMessageDispatcher()
    payload = TeamMessageNotification(sender="alice", team_name="demo", count=2)
    await dispatcher.dispatch_now("lead-session", payload)

    loop_input = cast(LoopInput, captured["loop_input"])
    message = cast(Any, captured["message"])
    part = cast(TextPart, captured["part"])
    assert message.session_id == "lead-session"
    assert message.variant == "team_message"
    assert loop_input.session_id == "lead-session"
    assert loop_input.resume_existing is False
    assert part.synthetic is True
    assert part.metadata is not None
    assert part.metadata["source"] == "team_message"
    assert part.metadata["origin"] == "teammate"
    assert "<teammate-message teammate_id=\"alice\">hello</teammate-message>" == part.text


@pytest.mark.asyncio
async def test_team_message_dispatcher_skips_resume_when_inbox_attachment_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_last_model(_session_id: str):
        from we0_agent.core.session.message import MessageModel

        return MessageModel(provider_id="openai", model_id="gpt-5.4")

    async def _fake_default_agent() -> str:
        return "build"

    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.get_last_model", _fake_last_model)
    monkeypatch.setattr("we0_agent.core.team.dispatcher._Agent.default_agent", _fake_default_agent)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_message", AsyncMock())
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_part", AsyncMock())
    monkeypatch.setattr(
        "we0_agent.core.team.mailbox.TeamMailbox.unread_attachment",
        AsyncMock(return_value=None),
    )
    mocked_loop = AsyncMock()
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.loop", mocked_loop)

    dispatcher = TeamMessageDispatcher()
    await dispatcher.dispatch_now("lead-session", TeamMessageNotification(sender="alice", team_name="demo", count=1))

    mocked_loop.assert_not_awaited()


@pytest.mark.asyncio
async def test_team_message_dispatcher_injects_foreground_turn_without_auto_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_last_model(_session_id: str):
        from we0_agent.core.session.message import MessageModel

        return MessageModel(provider_id="openai", model_id="gpt-5.4")

    async def _fake_default_agent() -> str:
        return "build"

    async def _capture_message(message):
        captured["message"] = message
        return message

    async def _capture_part(part):
        captured["part"] = part
        return part

    mocked_loop = AsyncMock()

    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.get_last_model", _fake_last_model)
    monkeypatch.setattr("we0_agent.core.team.dispatcher._Agent.default_agent", _fake_default_agent)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_message", _capture_message)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.Session.update_part", _capture_part)
    monkeypatch.setattr(
        "we0_agent.core.team.mailbox.TeamMailbox.unread_attachment",
        AsyncMock(return_value='<teammate-message teammate_id="alice">hello</teammate-message>'),
    )
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.loop", mocked_loop)

    foreground_session_store.set("lead-session")
    dispatcher = TeamMessageDispatcher()
    await dispatcher.dispatch_now("lead-session", TeamMessageNotification(sender="alice", team_name="demo", count=1))

    assert cast(Any, captured["message"]).variant == "team_message"
    metadata = cast(TextPart, captured["part"]).metadata
    assert metadata is not None
    assert metadata["source"] == "team_message"
    mocked_loop.assert_not_awaited()


@pytest.mark.asyncio
async def test_team_message_dispatcher_idle_watcher_resumes_unread_lead_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.status import StatusIdle

    teammate_manager.register_lead("lead-session", "demo")

    unread_batches = [
        [InboxMessage(from_agent="alice", text="hello")],
        [],
    ]

    async def _fake_read_unread(agent_name: str, team_name: str):
        assert agent_name == "team-lead"
        assert team_name == "demo"
        return unread_batches.pop(0) if unread_batches else []

    captured: list[tuple[str, TeamMessageNotification]] = []

    async def _capture_dispatch(session_id: str, payload: TeamMessageNotification) -> None:
        captured.append((session_id, payload))

    monkeypatch.setattr("we0_agent.core.storage.inbox_storage.InboxStorage.read_unread", _fake_read_unread)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.SessionStatus.get", lambda _session_id: StatusIdle())
    monkeypatch.setattr(
        "we0_agent.core.background.session_dispatcher.SessionStatus.get",
        lambda _session_id: StatusIdle(),
    )

    dispatcher = TeamMessageDispatcher()
    monkeypatch.setattr(dispatcher, "dispatch_now", _capture_dispatch)

    dispatcher.ensure_lead_idle_watch("lead-session", poll_interval_seconds=0.01)
    try:
        await asyncio.sleep(0.12)
    finally:
        dispatcher.stop_lead_idle_watch("lead-session")

    assert len(captured) == 1
    session_id, payload = captured[0]
    assert session_id == "lead-session"
    assert payload.sender == "alice"
    assert payload.team_name == "demo"
    assert payload.count == 1


@pytest.mark.asyncio
async def test_send_message_routes_to_team_message_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)

    result = await send_message(
        ctx=_make_ctx("worker-session"),
        to="team-lead",
        message="Need review on task #3",
        summary="Need review on task #3",
    )

    assert json.loads(_text_content_text(result.content[0]))["success"] is True
    mocked_push.assert_awaited_once()
    args = cast(Any, mocked_push.await_args).args
    assert args[0] == "lead-session"
    assert isinstance(args[1], TeamMessageNotification)
    assert args[1].sender == "alice"
    assert args[1].team_name == "demo"


@pytest.mark.asyncio
async def test_team_config_store_concurrent_upserts_preserve_all_members() -> None:
    await TeamConfigStore.create(team_name="demo")

    await asyncio.gather(
        TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate"),
        TeamConfigStore.upsert_member(team_name="demo", agent_name="bob", agent_type="teammate"),
    )

    config = await TeamConfigStore.read("demo")
    assert config is not None
    assert sorted(member.name for member in config.members) == ["alice", "bob", "team-lead"]


@pytest.mark.asyncio
async def test_team_runtime_store_concurrent_upserts_preserve_all_teammates() -> None:
    await TeamRuntimeStore.create("demo", "lead-session")

    await asyncio.gather(
        TeamRuntimeStore.upsert_teammate(
            "demo",
            TeamRuntimeMember(session_id="worker-session-1", agent_name="alice"),
        ),
        TeamRuntimeStore.upsert_teammate(
            "demo",
            TeamRuntimeMember(session_id="worker-session-2", agent_name="bob"),
        ),
    )

    runtime = await TeamRuntimeStore.read("demo")
    assert runtime is not None
    assert sorted(member.agent_name for member in runtime.teammates) == ["alice", "bob"]


def test_teammate_manager_rejects_duplicate_teammate_registration() -> None:
    teammate_manager.register("worker-session-1", "demo", "alice")

    with pytest.raises(ValueError, match="already registered"):
        teammate_manager.register("worker-session-2", "demo", "alice")


@pytest.mark.asyncio
async def test_send_message_notifies_teammate_loop_instead_of_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    teammate_manager.register("reviewer-session", "demo", "bob")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="bob", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    mocked_notify = Mock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)
    monkeypatch.setattr(teammate_manager, "notify_message", mocked_notify)

    result = await send_message(
        ctx=_make_ctx("worker-session"),
        to="bob",
        message="Need help with task #2",
        summary="Need help with task #2",
    )

    assert json.loads(_text_content_text(result.content[0]))["success"] is True
    mocked_push.assert_not_awaited()
    mocked_notify.assert_called_once_with("reviewer-session")


@pytest.mark.asyncio
async def test_send_message_emits_team_message_sent_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, Any]] = []

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    unsub = Bus.on_event(lambda msg: captured.append((msg.type, msg.payload)))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", AsyncMock())
    try:
        await send_message(
            ctx=_make_ctx("worker-session"),
            to="team-lead",
            message="Need review on task #3",
            summary="Need review on task #3",
        )
    finally:
        unsub()

    sent_events = [payload for event_type, payload in captured if event_type == BusEvents.TeamMessageSent.type]
    assert len(sent_events) == 1
    payload = sent_events[0]
    assert payload.message_id
    assert payload.team_name == "demo"
    assert payload.recipient_agent == "team-lead"
    assert payload.from_agent == "alice"
    assert payload.summary == "Need review on task #3"
    assert payload.structured is False
    assert payload.message_type is None


def test_team_mailbox_renders_plan_approval_request_as_readable_message() -> None:
    rendered = TeamMailbox.render_messages([
        InboxMessage(
            from_agent="alice",
            color="blue",
            text=json.dumps({
                "type": "plan_approval_request",
                "requestId": "req-1",
                "planFilePath": "/tmp/plan.md",
                "planContent": "# Plan\n\n1. Do the work",
            }),
        )
    ])

    assert 'summary="Plan approval request"' in rendered
    assert "Plan approval requested." in rendered
    assert "request_id: req-1" in rendered
    assert "plan_file: /tmp/plan.md" in rendered
    assert "<plan>" in rendered
    assert '"type": "plan_approval_request"' not in rendered


def test_team_mailbox_renders_idle_notification_as_readable_message() -> None:
    rendered = TeamMailbox.render_messages([
        InboxMessage(
            from_agent="alice",
            color="blue",
            text=json.dumps({
                "type": "idle_notification",
                "completedTaskId": "3",
                "completedStatus": "completed",
                "summary": "[to reviewer] Shared test results",
            }),
        )
    ])

    assert 'summary="Idle notification"' in rendered
    assert "Idle and available for more work." in rendered
    assert "Completed task #3 (completed)." in rendered
    assert "Peer DM summary: [to reviewer] Shared test results" in rendered
    assert '"type": "idle_notification"' not in rendered


@pytest.mark.asyncio
async def test_team_message_dispatcher_queues_payload_while_dispatch_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.status import StatusIdle

    dispatcher = TeamMessageDispatcher()
    started = asyncio.Event()
    release = asyncio.Event()
    captured: list[tuple[str, TeamMessageNotification]] = []

    async def _slow_inject(session_id: str, payload: TeamMessageNotification) -> None:
        captured.append((session_id, payload))
        started.set()
        await release.wait()

    monkeypatch.setattr(dispatcher, "inject_as_user_turn", _slow_inject)
    monkeypatch.setattr("we0_agent.core.team.dispatcher.SessionStatus.get", lambda _session_id: StatusIdle())
    monkeypatch.setattr(
        "we0_agent.core.background.session_dispatcher.SessionStatus.get",
        lambda _session_id: StatusIdle(),
    )

    first = asyncio.create_task(
        dispatcher.push_or_resume("lead-session", TeamMessageNotification(sender="alice", team_name="demo", count=1))
    )
    await started.wait()

    await dispatcher.push_or_resume("lead-session", TeamMessageNotification(sender="bob", team_name="demo", count=1))

    assert len(captured) == 1
    assert dispatcher.pending_count("lead-session") == 1

    release.set()
    await first
    await dispatcher.drain_to_session("lead-session")

    assert len(captured) == 2
    assert captured[0][1].sender == "alice"
    assert captured[1][1].sender == "bob"


@pytest.mark.asyncio
async def test_send_message_rejects_unknown_teammate_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)

    with pytest.raises(ToolError, match="Unknown teammate 'bob'"):
        await send_message(
            ctx=_make_ctx("worker-session"),
            to="bob",
            message="Ping",
            summary="Ping bob",
        )


@pytest.mark.asyncio
async def test_shutdown_approval_requests_sender_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)

    result = await send_message(
        ctx=_make_ctx("worker-session"),
        to="team-lead",
        message={
            "type": "shutdown_response",
            "request_id": "req-1",
            "approve": True,
        },
    )

    assert json.loads(_text_content_text(result.content[0]))["success"] is True
    assert teammate_manager.consume_stop_request("worker-session") is True

    unread = await InboxStorage.read_unread("team-lead", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "shutdown_approved"
    assert payload["requestId"] == "req-1"
    assert payload["from"] == "alice"


@pytest.mark.asyncio
async def test_plan_approval_response_preserves_permission_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)

    await send_message(
        ctx=_make_ctx("lead-session"),
        to="alice",
        message={
            "type": "plan_approval_response",
            "request_id": "req-2",
            "approve": True,
            "permissionMode": "acceptEdits",
        },
    )

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "plan_approval_response"
    assert payload["requestId"] == "req-2"
    assert payload["approved"] is True
    assert payload["permissionMode"] == "acceptEdits"


@pytest.mark.asyncio
async def test_send_message_serializes_mode_set_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", AsyncMock())

    await send_message(
        ctx=_make_ctx("lead-session"),
        to="alice",
        message={
            "type": "mode_set_request",
            "mode": "plan",
        },
    )

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "mode_set_request"
    assert payload["from"] == "team-lead"
    assert payload["mode"] == "plan"
    assert isinstance(payload["timestamp"], str)


@pytest.mark.asyncio
async def test_send_message_serializes_team_permission_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", AsyncMock())

    updates = [
        {"type": "setMode", "mode": "acceptEdits"},
        {"type": "replaceRules", "rules": [{"toolName": "bash"}], "behavior": "deny"},
    ]
    await send_message(
        ctx=_make_ctx("lead-session"),
        to="alice",
        message={
            "type": "team_permission_update",
            "updates": updates,
        },
    )

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "team_permission_update"
    assert payload["from"] == "team-lead"
    assert payload["updates"] == updates
    assert isinstance(payload["timestamp"], str)


@pytest.mark.asyncio
async def test_send_message_rejects_lead_only_protocols_from_teammate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)

    with pytest.raises(ToolError, match='mode_set_request can only be sent by "team-lead"'):
        await send_message(
            ctx=_make_ctx("worker-session"),
            to="team-lead",
            message={"type": "mode_set_request", "mode": "plan"},
        )

    with pytest.raises(ToolError, match='plan_approval_response can only be sent by "team-lead"'):
        await send_message(
            ctx=_make_ctx("worker-session"),
            to="team-lead",
            message={"type": "plan_approval_response", "request_id": "req-1", "approve": True},
        )


@pytest.mark.asyncio
async def test_unread_attachment_applies_accept_edits_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", plan_mode_required=True)

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(
            from_agent="team-lead",
            text=json.dumps({
                "type": "plan_approval_response",
                "requestId": "req-accept",
                "approved": True,
                "permissionMode": "acceptEdits",
            }),
        ),
    )

    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", mocked_set_runtime_permission)

    attachment = await TeamMailbox.unread_attachment("worker-session")

    assert attachment is not None
    mocked_set_runtime_permission.assert_awaited_once()
    rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.READ, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.WORKTREE, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.EXTERNAL_DIRECTORY, "*", rules).action == "deny"


@pytest.mark.asyncio
async def test_unread_attachment_restores_plan_permissions_after_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", plan_mode_required=True)

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(
            from_agent="team-lead",
            text=json.dumps({
                "type": "plan_approval_response",
                "requestId": "req-reject",
                "approved": False,
                "feedback": "Add more detail",
            }),
        ),
    )

    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", mocked_set_runtime_permission)

    attachment = await TeamMailbox.unread_attachment("worker-session")

    assert attachment is not None
    mocked_set_runtime_permission.assert_awaited_once()
    rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.READ, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WORKTREE, "*", rules).action == "deny"


@pytest.mark.asyncio
async def test_unread_attachment_applies_mode_set_request_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(
            from_agent="team-lead",
            text=json.dumps({
                "type": "mode_set_request",
                "from": "team-lead",
                "mode": "plan",
            }),
        ),
    )

    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", mocked_set_runtime_permission)

    attachment = await TeamMailbox.unread_attachment("worker-session")

    assert attachment is not None
    mocked_set_runtime_permission.assert_awaited_once()
    rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.READ, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WORKTREE, "*", rules).action == "deny"

    wake = TeamMailbox.build_wake_prompt(
        "worker-session",
        [InboxMessage(from_agent="team-lead", text='{"type":"mode_set_request","from":"team-lead","mode":"plan"}')],
    )
    assert wake.agent == "plan"
    assert "mode switch to \"plan\"" in wake.prompt
    assert "Do not restate, acknowledge, or summarize it in plain text." in wake.prompt


@pytest.mark.asyncio
async def test_unread_attachment_applies_team_permission_update_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(
            from_agent="team-lead",
            text=json.dumps({
                "type": "team_permission_update",
                "updates": [
                    {
                        "type": "setMode",
                        "mode": "acceptEdits",
                    },
                    {
                        "type": "replaceRules",
                        "rules": [{"toolName": "bash"}],
                        "behavior": "deny",
                    },
                    {
                        "type": "addRules",
                        "rules": [{"toolName": "read", "ruleContent": "src/*"}],
                        "behavior": "allow",
                    },
                ],
            }),
        ),
    )

    monkeypatch.setattr(
        "we0_agent.core.team.mailbox.TeamMailbox._current_permission_rules",
        AsyncMock(return_value=[
            PermissionRule(permission=Constants.PermissionNames.BASH, pattern="*", action="allow"),
        ]),
    )
    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", mocked_set_runtime_permission)

    attachment = await TeamMailbox.unread_attachment("worker-session")

    assert attachment is not None
    mocked_set_runtime_permission.assert_awaited_once()
    rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.READ, "src/file.py", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.WORKTREE, "*", rules).action == "allow"

    wake = TeamMailbox.build_wake_prompt(
        "worker-session",
        [InboxMessage(from_agent="team-lead", text=json.dumps({
            "type": "team_permission_update",
            "updates": [{"type": "setMode", "mode": "plan"}],
        }))],
    )
    assert wake.agent == "plan"
    assert "permissions were updated" in wake.prompt
    assert "Do not restate, acknowledge, or summarize it in plain text." in wake.prompt


@pytest.mark.asyncio
async def test_lead_unread_attachment_applies_shutdown_approved_lifecycle_cleanup() -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")

    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.create("demo", "lead-session")
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(session_id="worker-session", agent_name="alice", color="blue"),
    )

    await InboxStorage.append(
        "team-lead",
        "demo",
        InboxMessage(
            from_agent="alice",
            text=json.dumps({
                "type": "shutdown_approved",
                "requestId": "req-1",
                "from": "alice",
                "timestamp": "2026-03-20T00:00:00Z",
            }),
            color="blue",
        ),
    )

    attachment = await TeamMailbox.unread_attachment("lead-session")

    assert attachment is not None
    assert "Shutdown approved." in attachment
    config = await TeamConfigStore.read("demo")
    assert config is not None
    assert [member.name for member in config.members] == ["team-lead"]
    runtime = await TeamRuntimeStore.read("demo")
    assert runtime is not None
    assert runtime.teammates == []
    assert teammate_manager.get_teammate("worker-session") is not None


@pytest.mark.asyncio
async def test_claim_next_teammate_message_prioritizes_shutdown_request_and_keeps_other_unread() -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="bob", text="peer update"),
    )
    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(
            from_agent="team-lead",
            text=json.dumps({
                "type": "shutdown_request",
                "requestId": "req-1",
                "reason": "wrap up",
            }),
        ),
    )

    claimed = await TeamMailbox.claim_next_teammate_message("worker-session")

    assert claimed is not None
    assert json.loads(claimed.text)["type"] == "shutdown_request"

    attachment = await TeamMailbox.unread_attachment("worker-session")
    assert attachment is not None
    assert "Shutdown requested." in attachment

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    assert unread[0].from_agent == "bob"
    assert unread[0].text == "peer update"


@pytest.mark.asyncio
async def test_claim_next_teammate_message_prioritizes_team_lead_over_peer_unread() -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="bob", text="peer update"),
    )
    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="team-lead", text="lead update"),
    )

    claimed = await TeamMailbox.claim_next_teammate_message("worker-session")

    assert claimed is not None
    assert claimed.from_agent == "team-lead"
    assert claimed.text == "lead update"

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    assert unread[0].from_agent == "bob"
    assert unread[0].text == "peer update"


@pytest.mark.asyncio
async def test_claim_next_teammate_message_emits_received_and_mode_changed_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, Any]] = []

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    unsub = Bus.on_event(lambda msg: captured.append((msg.type, msg.payload)))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", AsyncMock())
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", AsyncMock())
    try:
        await send_message(
            ctx=_make_ctx("lead-session"),
            to="alice",
            message={
                "type": "mode_set_request",
                "mode": "plan",
            },
        )

        claimed = await TeamMailbox.claim_next_teammate_message("worker-session")
    finally:
        unsub()

    assert claimed is not None
    received_events = [payload for event_type, payload in captured if event_type == BusEvents.TeamMessageReceived.type]
    assert len(received_events) == 1
    received = received_events[0]
    assert received.session_id == "worker-session"
    assert received.team_name == "demo"
    assert received.recipient_agent == "alice"
    assert received.from_agent == "team-lead"
    assert received.delivery == "claim"
    assert received.structured is True
    assert received.message_type == "mode_set_request"

    mode_events = [payload for event_type, payload in captured if event_type == BusEvents.AgentRuntimeModeChanged.type]
    assert len(mode_events) == 1
    mode_event = mode_events[0]
    assert mode_event.session_id == "worker-session"
    assert mode_event.mode == "plan"
    assert mode_event.agent == "plan"
    assert mode_event.trigger == "mode_set_request"


@pytest.mark.asyncio
async def test_teammate_loop_skips_idle_notification_after_shutdown_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.message import MessageModel
    captured: list[tuple[str, Any]] = []

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice")

    claimed_messages = [
        InboxMessage(from_agent="team-lead", text='{"type":"shutdown_request","requestId":"req-1"}'),
        None,
    ]

    async def _fake_run_turn(**kwargs):
        teammate_manager.request_stop("worker-session")
        return SimpleNamespace(parts=[], info=SimpleNamespace(error=None))

    async def _fake_claim_next_message(session_id: str):
        assert session_id == "worker-session"
        return claimed_messages.pop(0) if claimed_messages else None

    async def _fail_idle(*args, **kwargs):
        raise AssertionError("idle notification should not be sent after shutdown approval")

    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run_turn", _fake_run_turn)
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.claim_next_teammate_message",
        _fake_claim_next_message,
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.build_wake_prompt",
        lambda session_id, unread: MailboxWakePrompt(prompt="shutdown", agent=None),
    )
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamMailbox.send_idle_notification", _fail_idle)
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamConfigStore.remove_member", AsyncMock())
    unsub = Bus.on_event(lambda msg: captured.append((msg.type, msg.payload)))
    try:
        await TeammateLoopRunner.run(TeammateLoopConfig(
            session_id="worker-session",
            team_name="demo",
            agent_name="alice",
            initial_prompt="",
            initial_agent="build",
            initial_model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            mode=AgentMode.TUI,
            source=None,
            user_id=None,
            poll_interval_seconds=0.01,
        ))
    finally:
        unsub()

    assert teammate_manager.get_teammate("worker-session") is None
    closed_events = [payload for event_type, payload in captured if event_type == BusEvents.AgentRuntimeClosed.type]
    assert len(closed_events) == 1
    closed = closed_events[0]
    assert closed.session_id == "worker-session"
    assert closed.kind == "teammate"
    assert closed.persistent is True
    assert closed.reason == "shutdown_requested"
    assert closed.final_status == "completed"


@pytest.mark.asyncio
async def test_plan_exit_to_approval_to_teammate_build_wake_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n\n1. Implement safely\n", encoding="utf-8")

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", plan_mode_required=True, color="blue")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.plan.Session.get",
        AsyncMock(return_value=SimpleNamespace(time_created=123, slug="demo-plan")),
    )
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Session.plan", lambda _session: str(plan_file))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Instance.display_path", lambda path: path)

    exit_result = await plan_exit(ctx=_make_ctx("worker-session"))
    request_id = cast(dict[str, Any], cast(dict[str, Any], exit_result.structured_content)["metadata"])["requestId"]

    await send_message(
        ctx=_make_ctx("lead-session"),
        to="alice",
        message={
            "type": "plan_approval_response",
            "request_id": request_id,
            "approve": True,
            "permissionMode": "acceptEdits",
        },
    )

    async def _fake_run_turn(**kwargs):
        captured["turn"] = kwargs
        teammate_manager.request_stop("worker-session")
        return SimpleNamespace(parts=[], info=SimpleNamespace(error=None))

    async def _noop_idle(*args, **kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run_turn", _fake_run_turn)
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamMailbox.send_idle_notification", _noop_idle)
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamConfigStore.remove_member", AsyncMock())
    monkeypatch.setattr("we0_agent.core.team.mailbox.Session.set_runtime_permission", AsyncMock())

    from we0_agent.core.session.message import MessageModel

    await TeammateLoopRunner.run(TeammateLoopConfig(
        session_id="worker-session",
        team_name="demo",
        agent_name="alice",
        initial_prompt="",
        initial_agent="plan",
        initial_model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        mode=AgentMode.TUI,
        source=None,
        user_id=None,
        poll_interval_seconds=0.01,
    ))

    turn = cast(dict[str, Any], captured["turn"])
    assert turn["agent"] == "build"
    parts = cast(list[TextPart], turn["parts"])
    assert any(
        part.metadata is not None
        and part.metadata.get("source") == "team_wake_prompt"
        and "plan approval request was approved" in part.text.lower()
        for part in parts
    )


@pytest.mark.asyncio
async def test_shutdown_lifecycle_allows_team_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage
    from we0_agent.core.session.message import MessageModel

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", AsyncMock())

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")

    await send_message(
        ctx=_make_ctx("lead-session"),
        to="alice",
        message={"type": "shutdown_request", "reason": "All work is complete"},
    )

    unread = await InboxStorage.read_unread("alice", "demo")
    assert len(unread) == 1
    shutdown_request = json.loads(unread[0].text)
    assert shutdown_request["type"] == "shutdown_request"
    request_id = shutdown_request["requestId"]

    with pytest.raises(ToolError, match="still has active teammates: alice"):
        await team_delete(ctx=_make_ctx("lead-session"))

    await send_message(
        ctx=_make_ctx("worker-session"),
        to="team-lead",
        message={
            "type": "shutdown_response",
            "request_id": request_id,
            "approve": True,
        },
    )

    await TeammateLoopRunner.run(TeammateLoopConfig(
        session_id="worker-session",
        team_name="demo",
        agent_name="alice",
        initial_prompt="",
        initial_agent="build",
        initial_model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        mode=AgentMode.TUI,
        source=None,
        user_id=None,
        poll_interval_seconds=0.01,
    ))

    assert teammate_manager.get_teammate("worker-session") is None

    delete_result = await team_delete(ctx=_make_ctx("lead-session"))
    assert "Deleted team 'demo'" in _text_content_text(delete_result.content[0])
    assert not (tmp_path / "teams" / "demo").exists()
    assert not (tmp_path / "tasks" / "demo").exists()


@pytest.mark.asyncio
async def test_agent_tool_spawns_persistent_teammate_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _capture_ask(self, *args, **kwargs):
        captured["ask"] = kwargs
        return None

    async def _capture_metadata(self, *args, **kwargs):
        captured["metadata_call"] = kwargs
        return None

    async def _fake_select_model(**kwargs):
        captured["select_model"] = kwargs
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        captured["session_create"] = kwargs
        return SimpleNamespace(id="worker-session")

    async def _fake_upsert_member(**kwargs):
        captured["upsert_member"] = kwargs
        return None

    async def _fake_loop(config: TeammateLoopConfig):
        cast(asyncio.Future[None], config.startup_barrier).set_result(None)
        captured["loop"] = config
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _capture_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission",
        mocked_set_runtime_permission,
    )
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeamConfigStore.upsert_member", _fake_upsert_member)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _fake_loop)

    result = await agent_tool(
        description="Worker teammate",
        prompt="Investigate the code path",
        ctx=_make_ctx("lead-session"),
        name="alice",
        team_name="demo",
        plan_mode_required=True,
        color="blue",
    )

    await asyncio.sleep(0)

    assert "Started teammate 'alice'" in _text_content_text(result.content[0])
    structured = cast(dict[str, Any], result.structured_content)
    assert structured["persistent"] is True
    assert structured["plan_mode_required"] is True
    assert structured["team_name"] == "demo"
    assert structured["teammate_name"] == "alice"
    assert cast(dict[str, Any], captured["ask"])["patterns"] == ["alice"]
    assert cast(dict[str, Any], captured["ask"])["always"] == ["alice"]

    teammate = teammate_manager.get_teammate("worker-session")
    assert teammate is not None
    assert teammate.agent_name == "alice"
    assert teammate.color == "blue"
    assert teammate.plan_mode_required is True

    permission_rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.READ, "*", permission_rules).action == "allow"
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", permission_rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", permission_rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", permission_rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WORKTREE, "*", permission_rules).action == "deny"

    loop_config = cast(TeammateLoopConfig, captured["loop"])
    assert loop_config.session_id == "worker-session"
    assert loop_config.team_name == "demo"
    assert loop_config.agent_name == "alice"
    assert loop_config.initial_prompt == "Investigate the code path"
    assert loop_config.initial_agent == "plan"
    assert loop_config.mode == AgentMode.TUI


@pytest.mark.asyncio
async def test_agent_tool_team_mode_plan_maps_to_plan_mode_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    async def _fake_select_model(**kwargs):
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        captured["session_create"] = kwargs
        return SimpleNamespace(id="worker-session")

    async def _fake_upsert_member(**kwargs):
        return None

    async def _fake_loop(config: TeammateLoopConfig):
        cast(asyncio.Future[None], config.startup_barrier).set_result(None)
        captured["loop"] = config
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission",
        mocked_set_runtime_permission,
    )
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeamConfigStore.upsert_member", _fake_upsert_member)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _fake_loop)

    result = await agent_tool(
        description="Planner teammate",
        prompt="Plan the implementation",
        ctx=_make_ctx("lead-session"),
        name="alice",
        team_name="demo",
        mode="plan",
        color="blue",
    )

    await asyncio.sleep(0)

    structured = cast(dict[str, Any], result.structured_content)
    assert structured["mode"] == "plan"
    assert structured["plan_mode_required"] is True

    teammate = teammate_manager.get_teammate("worker-session")
    assert teammate is not None
    assert teammate.plan_mode_required is True

    permission_rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", permission_rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", permission_rules).action == "deny"

    loop_config = cast(TeammateLoopConfig, captured["loop"])
    assert loop_config.initial_agent == "plan"


@pytest.mark.asyncio
async def test_agent_tool_teammate_mode_rejects_subagent_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _noop_ask(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)

    with pytest.raises(ToolError, match="subagent_type is not supported when spawning a teammate"):
        await agent_tool(
            description="Invalid teammate",
            prompt="Investigate the code path",
            ctx=_make_ctx("lead-session"),
            name="alice",
            team_name="demo",
            subagent_type="explore",
        )


@pytest.mark.asyncio
async def test_agent_tool_teammate_spawn_surfaces_startup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")
    await TeamRuntimeStore.create("demo", "lead-session")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    async def _fake_select_model(**kwargs):
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        return SimpleNamespace(id="worker-session")

    async def _failing_loop(config: TeammateLoopConfig):
        startup_barrier = cast(asyncio.Future[None], config.startup_barrier)
        startup_barrier.set_exception(RuntimeError("missing SendMessage tool"))
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _failing_loop)

    with pytest.raises(ToolError, match="missing SendMessage tool"):
        await agent_tool(
            description="Broken teammate",
            prompt="Investigate the code path",
            ctx=_make_ctx("lead-session"),
            name="alice",
            team_name="demo",
        )

    config = await TeamConfigStore.read("demo")
    runtime = await TeamRuntimeStore.read("demo")
    assert config is not None
    assert runtime is not None
    assert [member.name for member in config.members] == ["team-lead"]
    assert runtime.teammates == []
    assert teammate_manager.get_teammate("worker-session") is None


@pytest.mark.asyncio
async def test_agent_tool_inherits_current_team_name_for_teammate_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    async def _fake_select_model(**kwargs):
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        return SimpleNamespace(id="worker-session")

    async def _fake_upsert_member(**kwargs):
        captured["upsert_member"] = kwargs
        return None

    async def _fake_loop(config: TeammateLoopConfig):
        cast(asyncio.Future[None], config.startup_barrier).set_result(None)
        captured["loop"] = config
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeamConfigStore.upsert_member", _fake_upsert_member)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _fake_loop)

    result = await agent_tool(
        description="Inherited team teammate",
        prompt="Investigate the code path",
        ctx=_make_ctx("lead-session"),
        name="alice",
    )

    await asyncio.sleep(0)

    structured = cast(dict[str, Any], result.structured_content)
    assert structured["team_name"] == "demo"
    assert cast(dict[str, Any], captured["upsert_member"])["team_name"] == "demo"
    assert cast(TeammateLoopConfig, captured["loop"]).team_name == "demo"


@pytest.mark.asyncio
async def test_agent_tool_teammate_mode_accepts_run_in_background_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    async def _fake_select_model(**kwargs):
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        return SimpleNamespace(id="worker-session")

    async def _fake_upsert_member(**kwargs):
        captured["upsert_member"] = kwargs
        return None

    async def _fake_loop(config: TeammateLoopConfig):
        cast(asyncio.Future[None], config.startup_barrier).set_result(None)
        captured["loop"] = config
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeamConfigStore.upsert_member", _fake_upsert_member)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _fake_loop)

    result = await agent_tool(
        description="Background teammate",
        prompt="Investigate the code path",
        ctx=_make_ctx("lead-session"),
        name="alice",
        team_name="demo",
        run_in_background=True,
    )

    await asyncio.sleep(0)

    structured = cast(dict[str, Any], result.structured_content)
    assert structured["persistent"] is True
    assert structured["team_name"] == "demo"
    assert cast(dict[str, Any], captured["upsert_member"])["agent_name"] == "alice"
    assert cast(TeammateLoopConfig, captured["loop"]).agent_name == "alice"


@pytest.mark.asyncio
async def test_agent_tool_rejects_background_subagent_inside_team_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    await TeamConfigStore.create(team_name="demo")

    async def _noop_ask(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)

    with pytest.raises(
        ToolError,
        match="In-process teammates cannot spawn background agents",
    ):
        await agent_tool(
            description="Background helper",
            prompt="Investigate the code path",
            ctx=_make_ctx("lead-session"),
            subagent_type="build",
            run_in_background=True,
        )


@pytest.mark.asyncio
async def test_tui_context_builder_injects_unread_teammate_mailbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    teammate_manager.register_lead("lead-session", "demo")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")

    await InboxStorage.append(
        "team-lead",
        "demo",
        InboxMessage(
            from_agent="alice",
            text="hello from teammate",
            color="blue",
            summary="Alice update",
        ),
    )

    builder = ContextBuilder(
        session_id="lead-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()
    assert "<teammate-message teammate_id=\"alice\" color=\"blue\" summary=\"Alice update\">" in system_prompt
    assert "hello from teammate" in system_prompt

    unread_after = await InboxStorage.read_unread("team-lead", "demo")
    assert unread_after == []


@pytest.mark.asyncio
async def test_tui_context_builder_injects_official_like_teammate_team_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")

    builder = ContextBuilder(
        session_id="worker-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()

    assert "<system-reminder>" in system_prompt
    assert '# Team Coordination' in system_prompt
    assert 'You are a teammate in team "demo".' in system_prompt
    assert "- Name: alice" in system_prompt
    assert f"- Team config: {tmp_path / 'teams' / 'demo' / 'config.json'}" in system_prompt
    assert f"- Task list: {tmp_path / 'tasks' / 'demo'}" in system_prompt
    assert 'The team lead\'s name is "team-lead".' in system_prompt
    assert '"to": "team-lead"' in system_prompt
    assert 'Use the SendMessage tool with `to: "<name>"`' in system_prompt
    assert 'Use the SendMessage tool with `to: "*"` sparingly' in system_prompt
    assert "Just writing a response in text is not visible to others on your team" in system_prompt
    assert "Do not restate, acknowledge, or summarize it in plain text." in system_prompt
    assert "The user interacts primarily with the team lead." in system_prompt


@pytest.mark.asyncio
async def test_teammate_loop_sends_failure_notification_after_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.create("demo", "lead-session")
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(session_id="worker-session", agent_name="alice", color="blue"),
    )

    startup_barrier: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    mocked_push = AsyncMock()
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.claim_next_teammate_message",
        AsyncMock(return_value=InboxMessage(from_agent="team-lead", text="Please continue", summary="Continue")),
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeammateLoopRunner.run_turn",
        AsyncMock(side_effect=RuntimeError("missing SendMessage tool")),
    )
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)

    await TeammateLoopRunner.run(TeammateLoopConfig(
        session_id="worker-session",
        team_name="demo",
        agent_name="alice",
        initial_prompt="",
        initial_agent="build",
        initial_model=SimpleNamespace(provider_id="openai", model_id="gpt-5.4"),
        mode=AgentMode.TUI,
        source=None,
        user_id=None,
        poll_interval_seconds=0.01,
        startup_barrier=startup_barrier,
    ))

    assert startup_barrier.done() is True
    assert startup_barrier.cancelled() is False
    assert startup_barrier.exception() is None

    unread = await InboxStorage.read_unread("team-lead", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "failure_notification"
    assert payload["from"] == "alice"
    assert payload["phase"] == "runtime"
    assert payload["reason"] == "missing SendMessage tool"
    assert teammate_manager.get_teammate("worker-session") is None
    mocked_push.assert_awaited_once()


@pytest.mark.asyncio
async def test_tui_context_builder_for_teammate_does_not_inline_mailbox_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")

    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="bob", text="peer update", color="green", summary="Peer update"),
    )
    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="team-lead", text="lead update", color="blue", summary="Lead update"),
    )

    builder = ContextBuilder(
        session_id="worker-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()

    assert "<teammate-message" not in system_prompt
    assert "lead update" not in system_prompt
    assert "peer update" not in system_prompt

    unread_after = await InboxStorage.read_unread("alice", "demo")
    assert len(unread_after) == 2
    assert {message.from_agent for message in unread_after} == {"bob", "team-lead"}


@pytest.mark.asyncio
async def test_tui_context_builder_for_teammate_inlines_mailbox_messages_for_foreground_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.message import MessageModel, TimeCreated, UserMessage
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.TeamMailbox.unread_attachment",
        AsyncMock(return_value='<teammate-message teammate_id="team-lead">hello</teammate-message>'),
    )
    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.Session.stream_messages",
        AsyncMock(side_effect=AssertionError("stream_messages should not be used here")),
    )

    async def _fake_last_user_message(_session_id: str):
        return UserMessage(
            id="user-1",
            session_id="worker-session",
            time=TimeCreated(created=1),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        )

    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.Session.get_last_user_message",
        _fake_last_user_message,
    )

    builder = ContextBuilder(
        session_id="worker-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()

    assert '<teammate-message teammate_id="team-lead">hello</teammate-message>' in system_prompt


@pytest.mark.asyncio
async def test_tui_context_builder_skips_mailbox_inline_for_teammate_wake_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.message import MessageModel, TimeCreated, UserMessage
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")
    unread_attachment = AsyncMock(return_value='<teammate-message teammate_id="team-lead">hello</teammate-message>')
    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.TeamMailbox.unread_attachment",
        unread_attachment,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.Session.stream_messages",
        AsyncMock(side_effect=AssertionError("stream_messages should not be used here")),
    )

    async def _fake_last_user_message(_session_id: str):
        return UserMessage(
            id="user-1",
            session_id="worker-session",
            time=TimeCreated(created=1),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            variant="team_message",
        )

    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.tui.Session.get_last_user_message",
        _fake_last_user_message,
    )

    builder = ContextBuilder(
        session_id="worker-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()

    unread_attachment.assert_not_awaited()
    assert '<teammate-message teammate_id="team-lead">hello</teammate-message>' not in system_prompt


@pytest.mark.asyncio
async def test_teammate_loop_wake_turn_uses_synthetic_team_message_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.message import MessageModel

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")

    captured: dict[str, Any] = {}
    claimed_messages = [
        InboxMessage(from_agent="team-lead", text="Please continue", color="blue", summary="Lead update"),
        None,
    ]

    async def _fake_run_turn(**kwargs):
        captured.update(kwargs)
        teammate_manager.request_stop("worker-session")
        return SimpleNamespace(parts=[], info=SimpleNamespace(error=None))

    async def _fake_claim_next_message(session_id: str):
        assert session_id == "worker-session"
        return claimed_messages.pop(0) if claimed_messages else None

    async def _fail_idle(*args, **kwargs):
        raise AssertionError("idle notification should not be sent after stop request")

    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run_turn", _fake_run_turn)
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.claim_next_teammate_message",
        _fake_claim_next_message,
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.build_wake_prompt",
        lambda session_id, unread: MailboxWakePrompt(
            prompt="You have new teammate messages. Review the injected teammate messages and continue.",
            agent=None,
        ),
    )
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamMailbox.send_idle_notification", _fail_idle)
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamConfigStore.remove_member", AsyncMock())

    await TeammateLoopRunner.run(TeammateLoopConfig(
        session_id="worker-session",
        team_name="demo",
        agent_name="alice",
        initial_prompt="",
        initial_agent="build",
        initial_model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        mode=AgentMode.TUI,
        source=None,
        user_id=None,
        poll_interval_seconds=0.01,
    ))

    assert captured["variant"] == "team_message"
    parts = cast(list[TextPart], captured["parts"])
    assert len(parts) == 2
    assert all(part.synthetic for part in parts)
    assert parts[0].metadata is not None
    assert parts[0].metadata["source"] == "team_message"
    assert parts[0].metadata["origin"] == "teammate"
    assert parts[0].metadata["sender"] == "team-lead"
    assert "<teammate-message teammate_id=\"team-lead\" color=\"blue\" summary=\"Lead update\">" in parts[0].text
    assert parts[1].metadata is not None
    assert parts[1].metadata["source"] == "team_wake_prompt"
    assert parts[1].text.startswith("You have new teammate messages. Review the injected teammate messages and continue.")


@pytest.mark.asyncio
async def test_teammate_loop_clears_claimed_message_after_wake_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.message import MessageModel

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    teammate_manager.set_claimed_message(
        "worker-session",
        InboxMessage(from_agent="team-lead", text="Hello once", color="blue", summary="Lead update"),
    )

    run_turn_calls = 0

    async def _fake_run_turn(**kwargs):
        nonlocal run_turn_calls
        run_turn_calls += 1
        return SimpleNamespace(parts=[], info=SimpleNamespace(error=None))

    async def _fake_claim_next_message(session_id: str):
        assert session_id == "worker-session"
        return teammate_manager.peek_claimed_message(session_id)

    async def _fake_wait_for_message(session_id: str, timeout: float):
        assert session_id == "worker-session"
        assert timeout == 0.01
        teammate_manager.request_stop(session_id)
        return False

    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run_turn", _fake_run_turn)
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.claim_next_teammate_message",
        _fake_claim_next_message,
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.build_wake_prompt",
        lambda session_id, unread: MailboxWakePrompt(prompt="reply once", agent=None),
    )
    monkeypatch.setattr(
        teammate_manager,
        "wait_for_message",
        _fake_wait_for_message,
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeamMailbox.send_idle_notification",
        AsyncMock(),
    )
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeamConfigStore.remove_member", AsyncMock())

    await TeammateLoopRunner.run(TeammateLoopConfig(
        session_id="worker-session",
        team_name="demo",
        agent_name="alice",
        initial_prompt="",
        initial_agent="build",
        initial_model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        mode=AgentMode.TUI,
        source=None,
        user_id=None,
        poll_interval_seconds=0.01,
    ))

    assert run_turn_calls == 1
    assert teammate_manager.peek_claimed_message("worker-session") is None


@pytest.mark.asyncio
async def test_tui_context_builder_injects_lead_team_prompt_with_idle_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.context_builders.tui import TUIContextBuilder

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    teammate_manager.register_lead("lead-session", "demo")
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV")

    builder = ContextBuilder(
        session_id="lead-session",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )

    [system_prompt] = await builder.build_system()

    assert 'You are the team lead for team "demo".' in system_prompt
    assert f"- Team config: {tmp_path / 'teams' / 'demo' / 'config.json'}" in system_prompt
    assert f"- Task list: {tmp_path / 'tasks' / 'demo'}" in system_prompt
    assert "Messages from teammates are automatically delivered to you." in system_prompt
    assert "Teammates go idle after every turn" in system_prompt
    assert "Idle teammates can receive messages." in system_prompt
    assert "Peer DM visibility." in system_prompt


@pytest.mark.asyncio
async def test_plan_exit_requests_team_lead_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.storage.inbox_storage import InboxStorage

    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", plan_mode_required=True)

    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n\n1. Do the work\n", encoding="utf-8")

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.plan.Session.get",
        AsyncMock(return_value=SimpleNamespace(time_created=123, slug="demo-plan")),
    )
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Session.plan", lambda _session: str(plan_file))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Instance.display_path", lambda path: path)

    result = await plan_exit(ctx=_make_ctx("worker-session"))

    structured = cast(dict[str, Any], result.structured_content)
    metadata = cast(dict[str, Any], structured["metadata"])
    assert metadata["teamName"] == "demo"
    assert metadata["planFilePath"].endswith("plan.md")

    unread = await InboxStorage.read_unread("team-lead", "demo")
    assert len(unread) == 1
    payload = json.loads(unread[0].text)
    assert payload["type"] == "plan_approval_request"
    assert payload["from"] == "alice"
    assert payload["planFilePath"] == str(plan_file)
    assert payload["planContent"] == "# Plan\n\n1. Do the work\n"
    assert payload["requestId"] == metadata["requestId"]

    mocked_push.assert_awaited_once()
    args = cast(Any, mocked_push.await_args).args
    assert args[0] == "lead-session"
    assert args[1].sender == "alice"


@pytest.mark.asyncio
async def test_plan_exit_for_teammate_skips_local_permission_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", plan_mode_required=True)

    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n\n1. Do the work\n", encoding="utf-8")

    mocked_ask = AsyncMock()
    mocked_push = AsyncMock()
    monkeypatch.setattr(ToolContext, "tool_ask", mocked_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", AsyncMock())
    monkeypatch.setattr(team_message_dispatcher, "push_or_resume", mocked_push)
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.plan.Session.get",
        AsyncMock(return_value=SimpleNamespace(time_created=123, slug="demo-plan")),
    )
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Session.plan", lambda _session: str(plan_file))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.plan.Instance.display_path", lambda path: path)

    await plan_exit(ctx=_make_ctx("worker-session"))

    mocked_ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_teammate_permission_request_routes_to_lead_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teammate_manager.register_lead("lead-session", "demo")
    teammate_manager.register("worker-session", "demo", "alice", color="blue")

    captured: dict[str, Any] = {}

    async def _fake_publish(event: str, payload: Any) -> None:
        if event == BusEvents.PermissionAsked:
            captured["payload"] = payload
            await PermissionNext.reply(payload.id, "once")

    monkeypatch.setattr(Bus, "publish", _fake_publish)

    await Instance.provide(
        str(tmp_path),
        lambda: PermissionNext.ask(
            session_id="worker-session",
            permission=Constants.PermissionNames.READ,
            patterns=["src/team.py"],
            metadata={"filepath": "src/team.py"},
            always=["src/team.py"],
            request_id="perm-team-1",
        ),
    )

    payload = captured["payload"]
    assert payload.session_id == "lead-session"
    assert payload.metadata["team_name"] == "demo"
    assert payload.metadata["requesting_agent_name"] == "alice"
    assert payload.metadata["requesting_agent_color"] == "blue"
    assert payload.metadata["filepath"] == "src/team.py"


@pytest.mark.asyncio
async def test_team_create_and_delete_manage_team_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    create_result = await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )

    assert "Created team 'demo'" in _text_content_text(create_result.content[0])
    assert teammate_manager.get_lead("demo") is not None
    assert (tmp_path / "teams" / "demo" / "config.json").exists()
    assert (tmp_path / "tasks" / "demo").exists()

    delete_result = await team_delete(ctx=_make_ctx("lead-session"))

    assert "Deleted team 'demo'" in _text_content_text(delete_result.content[0])
    assert teammate_manager.get_lead("demo") is None
    assert not (tmp_path / "teams" / "demo").exists()
    assert not (tmp_path / "tasks" / "demo").exists()


@pytest.mark.asyncio
async def test_team_delete_recovers_lead_context_after_process_loss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.unregister_team("demo")

    delete_result = await team_delete(ctx=_make_ctx("lead-session"))

    assert "Deleted team 'demo'" in _text_content_text(delete_result.content[0])
    assert not (tmp_path / "teams" / "demo").exists()
    assert not (tmp_path / "tasks" / "demo").exists()


@pytest.mark.asyncio
async def test_team_create_reattaches_existing_team_for_followup_teammate_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    async def _fake_select_model(**kwargs):
        captured["select_model"] = kwargs
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        captured["session_create"] = kwargs
        return SimpleNamespace(id="worker-session")

    async def _fake_upsert_member(**kwargs):
        captured["upsert_member"] = kwargs
        return None

    async def _fake_loop(config: TeammateLoopConfig):
        cast(asyncio.Future[None], config.startup_barrier).set_result(None)
        captured["loop"] = config
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.unregister_team("demo")

    create_result = await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )

    assert "Reattached current session to existing team 'demo'" in _text_content_text(create_result.content[0])
    lead = teammate_manager.get_lead("demo")
    assert lead is not None
    assert lead.session_id == "lead-session"

    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeamConfigStore.upsert_member", _fake_upsert_member)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.TeammateLoopRunner.run", _fake_loop)

    result = await agent_tool(
        description="Worker teammate",
        prompt="Investigate the code path",
        ctx=_make_ctx("lead-session"),
        name="alice",
        team_name="demo",
    )

    await asyncio.sleep(0)

    assert "Started teammate 'alice'" in _text_content_text(result.content[0])


@pytest.mark.asyncio
async def test_team_create_reattach_reports_recovered_teammates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        del self, args, kwargs
        return None

    async def _noop_metadata(self, *args, **kwargs):
        del self, args, kwargs
        return None

    async def _fake_session_get(session_id: str):
        return SimpleNamespace(id=session_id)

    async def _fake_loop(_config: TeammateLoopConfig):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.team.runtime.Session.get", _fake_session_get)
    monkeypatch.setattr("we0_agent.core.team.runtime.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run", _fake_loop)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    await TeamConfigStore.upsert_member(
        team_name="demo",
        agent_name="alice",
        agent_type="teammate",
        color="blue",
    )
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(
            session_id="worker-session",
            agent_name="alice",
            color="blue",
        ),
    )
    teammate_manager.unregister_team("demo")

    create_result = await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )

    text = _text_content_text(create_result.content[0])
    assert "Reattached current session to existing team 'demo'." in text
    assert "Recovered teammates: alice." in text
    assert "resumes prior team state rather than creating a clean team" in text
    structured = cast(dict[str, Any], create_result.structured_content)
    assert structured["configured_teammates"] == ["alice"]
    assert structured["runtime_teammates"] == ["alice"]


@pytest.mark.asyncio
async def test_team_create_rejects_cross_session_reuse_of_existing_team(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        del self, args, kwargs
        return None

    async def _noop_metadata(self, *args, **kwargs):
        del self, args, kwargs
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.unregister_team("demo")

    with pytest.raises(ToolError, match="TeamCreate does not reuse prior team state across sessions"):
        await team_create(
            team_name="demo",
            description="Demo team",
            agent_type="team-lead",
            ctx=_make_ctx("other-session"),
        )


@pytest.mark.asyncio
async def test_team_delete_force_deletes_single_stale_team_without_team_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.unregister_team("demo")

    delete_result = await team_delete(ctx=_make_ctx("fresh-session"), force=True)

    assert "Force deleted team 'demo'" in _text_content_text(delete_result.content[0])
    structured = cast(dict[str, Any], delete_result.structured_content)
    assert structured["force"] is True
    assert not (tmp_path / "teams" / "demo").exists()
    assert not (tmp_path / "tasks" / "demo").exists()


@pytest.mark.asyncio
async def test_team_delete_force_rejects_ambiguous_stale_team_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    try:
        await team_create(
            team_name="demo",
            description="Demo team",
            agent_type="team-lead",
            ctx=_make_ctx("lead-session"),
        )
        teammate_manager.unregister_team("demo")

        await TeamConfigStore.create(team_name="other")
        TeamConfigStore.team_tasks_dir("other").mkdir(parents=True, exist_ok=True)
        await TeamRuntimeStore.create("other", "other-lead-session")

        with pytest.raises(ToolError, match="force delete is ambiguous"):
            await team_delete(ctx=_make_ctx("fresh-session"), force=True)
    finally:
        teammate_manager.unregister_team("demo")
        teammate_manager.unregister_team("other")


@pytest.mark.asyncio
async def test_team_delete_force_can_target_named_stale_team(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    try:
        await team_create(
            team_name="demo",
            description="Demo team",
            agent_type="team-lead",
            ctx=_make_ctx("lead-session"),
        )
        teammate_manager.unregister_team("demo")

        await TeamConfigStore.create(team_name="other")
        TeamConfigStore.team_tasks_dir("other").mkdir(parents=True, exist_ok=True)
        await TeamRuntimeStore.create("other", "other-lead-session")

        delete_result = await team_delete(
            ctx=_make_ctx("fresh-session"),
            force=True,
            team_name="demo",
        )

        assert "Force deleted team 'demo'" in _text_content_text(delete_result.content[0])
        assert not (tmp_path / "teams" / "demo").exists()
        assert (tmp_path / "teams" / "other").exists()
    finally:
        teammate_manager.unregister_team("demo")
        teammate_manager.unregister_team("other")


@pytest.mark.asyncio
async def test_team_delete_force_cancels_active_teammate_loops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_ask(self, *args, **kwargs):
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "TeamsPath", str(tmp_path / "teams"))
    monkeypatch.setattr(Constants.PathConstants, "We0TasksPath", str(tmp_path / "tasks"))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)

    await team_create(
        team_name="demo",
        description="Demo team",
        agent_type="team-lead",
        ctx=_make_ctx("lead-session"),
    )
    teammate_manager.register("worker-session", "demo", "alice", color="blue")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")

    cancelled = asyncio.Event()

    async def _loop_sleep() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    loop_task = asyncio.create_task(_loop_sleep())
    teammate_manager.set_loop_task("worker-session", loop_task)
    await asyncio.sleep(0)

    delete_result = await team_delete(ctx=_make_ctx("lead-session"), force=True)

    assert "Force deleted team 'demo'" in _text_content_text(delete_result.content[0])
    assert cancelled.is_set()
    assert teammate_manager.get_teammate("worker-session") is None
    assert not (tmp_path / "teams" / "demo").exists()
    assert not (tmp_path / "tasks" / "demo").exists()


@pytest.mark.asyncio
async def test_team_runtime_recovery_rehydrates_lead_and_teammates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    await TeamConfigStore.create(team_name="demo")
    await TeamRuntimeStore.create("demo", "lead-session")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(
            session_id="worker-session",
            agent_name="alice",
            color="blue",
            plan_mode_required=True,
            initial_prompt="Investigate the repo",
            initial_agent="plan",
            provider_id="openai",
            model_id="gpt-5.4",
        ),
    )

    async def _fake_session_get(session_id: str):
        if session_id == "worker-session":
            return SimpleNamespace(id=session_id)
        return None

    async def _fake_stream_messages(_session_id: str):
        return []

    async def _fake_loop(config: TeammateLoopConfig):
        captured["loop"] = config
        return None

    monkeypatch.setattr("we0_agent.core.team.runtime.Session.get", _fake_session_get)
    mocked_set_runtime_permission = AsyncMock()
    monkeypatch.setattr(
        "we0_agent.core.team.runtime.Session.set_runtime_permission",
        mocked_set_runtime_permission,
    )
    monkeypatch.setattr("we0_agent.core.team.runtime.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.team.teammate_loop.TeammateLoopRunner.run", _fake_loop)

    restored = await TeamRuntimeRecovery.recover_for_session("lead-session")
    await asyncio.sleep(0)

    assert restored is True
    lead = teammate_manager.get_lead("demo")
    teammate = teammate_manager.get_teammate("worker-session")
    assert lead is not None
    assert lead.session_id == "lead-session"
    assert teammate is not None
    assert teammate.agent_name == "alice"
    assert teammate.plan_mode_required is True
    mocked_set_runtime_permission.assert_awaited_once()
    restored_rules = cast(Any, mocked_set_runtime_permission.await_args).args[1]
    assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", restored_rules).action == "deny"
    assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", restored_rules).action == "deny"

    loop_config = cast(TeammateLoopConfig, captured["loop"])
    assert loop_config.session_id == "worker-session"
    assert loop_config.team_name == "demo"
    assert loop_config.agent_name == "alice"
    assert loop_config.initial_prompt == "Investigate the repo"
    assert loop_config.initial_agent == "plan"
    assert loop_config.mode == AgentMode.TUI


@pytest.mark.asyncio
async def test_team_runtime_recovery_enqueues_unread_lead_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.create("demo", "lead-session")
    await InboxStorage.append(
        "team-lead",
        "demo",
        InboxMessage(
            from_agent="alice",
            text="Need review on task #2",
            color="blue",
        ),
    )

    mocked_push = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.dispatcher.team_message_dispatcher.push_or_resume", mocked_push)

    restored = await TeamRuntimeRecovery.recover_for_session("lead-session")

    assert restored is True
    mocked_push.assert_awaited_once()
    args = cast(Any, mocked_push.await_args).args
    assert args[0] == "lead-session"
    assert isinstance(args[1], TeamMessageNotification)
    assert args[1].sender == "alice"
    assert args[1].team_name == "demo"
    assert args[1].count == 1


@pytest.mark.asyncio
async def test_team_runtime_recovery_applies_unread_shutdown_approved_before_rehydrating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await TeamConfigStore.create(team_name="demo")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.create("demo", "lead-session")
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(
            session_id="worker-session",
            agent_name="alice",
            color="blue",
            initial_prompt="Investigate the repo",
        ),
    )
    await InboxStorage.append(
        "team-lead",
        "demo",
        InboxMessage(
            from_agent="alice",
            text=json.dumps({
                "type": "shutdown_approved",
                "requestId": "req-1",
                "from": "alice",
            }),
            color="blue",
        ),
    )

    mocked_push = AsyncMock()
    monkeypatch.setattr("we0_agent.core.team.dispatcher.team_message_dispatcher.push_or_resume", mocked_push)
    monkeypatch.setattr(
        "we0_agent.core.team.runtime.Session.get",
        AsyncMock(side_effect=AssertionError("pruned teammate must not be rehydrated")),
    )
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_loop.TeammateLoopRunner.run",
        AsyncMock(side_effect=AssertionError("pruned teammate loop must not start")),
    )

    restored = await TeamRuntimeRecovery.recover_for_session("lead-session")

    assert restored is True
    config = await TeamConfigStore.read("demo")
    assert config is not None
    assert [member.name for member in config.members] == ["team-lead"]
    runtime = await TeamRuntimeStore.read("demo")
    assert runtime is not None
    assert runtime.teammates == []
    assert teammate_manager.get_teammate("worker-session") is None
    mocked_push.assert_awaited_once()


@pytest.mark.asyncio
async def test_team_runtime_recovery_prunes_missing_teammate_session() -> None:
    from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage

    await TeamConfigStore.create(team_name="demo")
    await TeamRuntimeStore.create("demo", "lead-session")
    await TeamConfigStore.upsert_member(team_name="demo", agent_name="alice", agent_type="teammate", color="blue")
    await TeamRuntimeStore.upsert_teammate(
        "demo",
        TeamRuntimeMember(
            session_id="missing-worker-session",
            agent_name="alice",
            color="blue",
        ),
    )
    await InboxStorage.append(
        "alice",
        "demo",
        InboxMessage(from_agent="team-lead", text="stale inbox message"),
    )

    async def _fake_session_get(_session_id: str):
        return None

    from pytest import MonkeyPatch
    monkeypatch = MonkeyPatch()
    monkeypatch.setattr("we0_agent.core.team.runtime.Session.get", _fake_session_get)

    try:
        restored = await TeamRuntimeRecovery.recover_for_session("lead-session")
    finally:
        monkeypatch.undo()

    assert restored is True
    runtime_state = await TeamRuntimeStore.read("demo")
    assert runtime_state is not None
    assert runtime_state.teammates == []

    config = await TeamConfigStore.read("demo")
    assert config is not None
    assert [member.name for member in config.members] == ["team-lead"]

    unread = await InboxStorage.read_unread("alice", "demo")
    assert unread == []
