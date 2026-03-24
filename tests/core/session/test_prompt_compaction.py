import asyncio

import pytest

from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.core.agent.agent import AgentInfo
from we0_agent.core.session.helper.loop_helper import _should_compact_after_tool_results
from we0_agent.core.session.helper.loop_helper import filter_compacted
from we0_agent.core.session.helper.loop_helper import _MAX_STEPS
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    MessagePath,
    MessageModel,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeStartOnly,
    ToolPart,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.processor import PermissionRejectedError
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.storage.schema import SessionRow


@pytest.fixture(autouse=True)
def _stub_stream_reasoning_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.resolve_stream_reasoning_options",
        lambda **_kwargs: asyncio.sleep(0, result={}),
    )


@pytest.mark.asyncio
async def test_should_compact_after_tool_results_uses_combined_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def _fake_is_input_overflow(*, messages, provider_id, model_id, system):
        captured["messages"] = messages
        captured["provider_id"] = provider_id
        captured["model_id"] = model_id
        captured["system"] = system
        return True

    monkeypatch.setattr(
        "we0_agent.core.session.compaction.SessionCompaction.is_input_overflow",
        _fake_is_input_overflow,
    )

    result = await _should_compact_after_tool_results(
        model_messages=[{"role": "user", "content": "before"}],
        appended=[{"role": "tool", "content": "after"}],
        system_prompts=["system"],
        provider_id="provider",
        model_id="model",
    )

    assert result is True
    assert captured == {
        "messages": [
            {"role": "user", "content": "before"},
            {"role": "tool", "content": "after"},
        ],
        "provider_id": "provider",
        "model_id": "model",
        "system": ["system"],
    }


def test_filter_compacted_keeps_only_latest_completed_compaction_window() -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    messages = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="old user")],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="session-1",
                parent_id="u1",
                provider_id="provider",
                model_id="model",
                agent="build",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=2, completed=3),
                finish="stop",
            ),
            parts=[TextPart(id="p2", session_id="session-1", message_id="a1", text="old answer")],
        ),
        MessageWithParts(
            info=UserMessage(
                id="u2",
                session_id="session-1",
                time=TimeCreated(created=4),
                agent="build",
                model=model,
            ),
            parts=[CompactionPart(id="cp1", session_id="session-1", message_id="u2", auto=False)],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a2",
                session_id="session-1",
                parent_id="u2",
                provider_id="provider",
                model_id="model",
                agent="compaction",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=5, completed=6),
                finish="stop",
                summary=True,
            ),
            parts=[TextPart(id="p3", session_id="session-1", message_id="a2", text="summary")],
        ),
        MessageWithParts(
            info=UserMessage(
                id="u3",
                session_id="session-1",
                time=TimeCreated(created=7),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p4", session_id="session-1", message_id="u3", text="new user")],
        ),
    ]

    filtered = filter_compacted(messages)

    assert [mwp.info.id for mwp in filtered] == ["u2", "a2", "u3"]


@pytest.mark.asyncio
async def test_prompt_loop_compacts_oversized_tool_results_before_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[tuple[str, str]] = []
    model = MessageModel(provider_id="provider", model_id="model")
    first_user = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
        ),
        parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="start")],
    )
    compaction_user = MessageWithParts(
        info=UserMessage(
            id="u2",
            session_id="session-1",
            time=TimeCreated(created=2),
            agent="build",
            model=model,
        ),
        parts=[CompactionPart(id="cp1", session_id="session-1", message_id="u2", auto=True)],
    )
    responses = [
        [first_user],
        [first_user, compaction_user],
        [first_user, compaction_user],
    ]

    class _FakeResolved:
        litellm_tools = None

        async def execute(self, call_id: str, name: str, tool_input: dict):
            return type(
                "_ToolExecResult",
                (),
                {
                    "output": "oversized-output",
                    "title": "",
                    "metadata": {},
                    "permission_feedbacks": [],
                    "tool_references": None,
                },
            )()

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.tool_calls = {
                "call-1": ToolPart(
                    id="tp1",
                    session_id=session_id,
                    message_id=assistant_message.id,
                    call_id="call-1",
                    tool="Read",
                    state=ToolStateRunning(input={"path": "x"}, time=TimeStartOnly(start=1)),
                )
            }

        async def process(self, _stream_input):
            return "continue"

        async def handle_tool_result(self, *args, **kwargs):
            return None

        async def handle_tool_error(self, *args, **kwargs):
            return None

    async def _fake_stream_messages(_session_id: str):
        return responses.pop(0) if responses else [first_user, compaction_user]

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_update_message(message):
        return message

    async def _fake_agent_get(_agent: str):
        return AgentInfo(name="build", mode="primary")

    async def _fake_insert_reminders(msgs, *_args, **_kwargs):
        return msgs

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_snapshot_track():
        return None

    async def _fake_record_tool_batch_patch(**_kwargs):
        return None

    async def _fake_should_compact(**_kwargs):
        return True

    async def _fake_create(*, session_id: str, agent: str, model: MessageModel, auto: bool):
        order.append(("create", session_id))

    async def _fake_process(*, messages, parent_id: str, session_id: str, abort, auto: bool, prompt=None):
        _ = (messages, abort, auto, prompt)
        order.append(("process", parent_id))
        return "stop"

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.cancel", staticmethod(lambda _session_id: None))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.insert_reminders", _fake_insert_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", lambda *args, **kwargs: asyncio.sleep(0, result=[]))
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", lambda *args, **kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Snapshot.track", _fake_snapshot_track)
    monkeypatch.setattr("we0_agent.core.session.prompt.record_tool_batch_patch", _fake_record_tool_batch_patch)
    monkeypatch.setattr("we0_agent.core.session.prompt._should_compact_after_tool_results", _fake_should_compact)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.create", _fake_create)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.process", _fake_process)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])

    result = await SessionPrompt.loop(LoopInput(session_id="session-1", resume_existing=False))

    assert result is None
    assert order == [("process", "u2")]


@pytest.mark.asyncio
async def test_prompt_loop_stops_after_tui_permission_rejection_without_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    history = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="start")],
        )
    ]
    process_calls: list[str] = []
    tool_errors: list[str] = []

    class _FakeResolved:
        litellm_tools = None

        async def execute(self, call_id: str, name: str, tool_input: dict):
            _ = (call_id, name, tool_input)
            raise PermissionRejectedError("Permission rejected by user")

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.message = assistant_message
            self.tool_calls = {
                "call-1": ToolPart(
                    id="tp1",
                    session_id=session_id,
                    message_id=assistant_message.id,
                    call_id="call-1",
                    tool="Write",
                    state=ToolStateRunning(input={"path": "demo.txt"}, time=TimeStartOnly(start=1)),
                )
            }

        async def process(self, _stream_input):
            process_calls.append(self.message.id)
            return "continue"

        async def handle_tool_result(self, *args, **kwargs):
            return None

        async def handle_tool_error(self, tool_call_id: str, error: Exception, input_override=None):
            _ = (tool_call_id, input_override)
            tool_errors.append(str(error))
            return None

    async def _fake_stream_messages(_session_id: str):
        return list(history)

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_update_message(message):
        history.append(MessageWithParts(info=message, parts=[]))
        return message

    async def _fake_agent_get(_agent: str):
        return AgentInfo(name="build", mode="primary")

    async def _fake_insert_reminders(msgs, *_args, **_kwargs):
        return msgs

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_snapshot_track():
        return None

    async def _fake_record_tool_batch_patch(**_kwargs):
        return None

    async def _fake_should_compact(**_kwargs):
        return False

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.cancel", staticmethod(lambda _session_id: None))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.insert_reminders", _fake_insert_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", lambda *args, **kwargs: asyncio.sleep(0, result=[]))
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", lambda *args, **kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Snapshot.track", _fake_snapshot_track)
    monkeypatch.setattr("we0_agent.core.session.prompt.record_tool_batch_patch", _fake_record_tool_batch_patch)
    monkeypatch.setattr("we0_agent.core.session.prompt._should_compact_after_tool_results", _fake_should_compact)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])

    result = await SessionPrompt.loop(LoopInput(session_id="session-1", resume_existing=False))

    assert result is not None
    assert len(process_calls) == 1
    assert tool_errors == ["Permission rejected by user"]


@pytest.mark.asyncio
async def test_prompt_loop_exits_after_final_answer_without_extra_busy_for_prompt_suggestion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    user_message = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
        ),
        parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="hello")],
    )
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="a1",
            session_id="session-1",
            parent_id="u1",
            provider_id="provider",
            model_id="model",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            time=TimeCreatedCompleted(created=2, completed=3),
            finish="stop",
        ),
        parts=[TextPart(id="p2", session_id="session-1", message_id="a1", text="done")],
    )
    stream_call_count = 0
    status_types: list[str] = []
    queued_suggestions: list[tuple[str, str, int]] = []

    class _FakeResolved:
        litellm_tools = None

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.message = assistant_message
            self.tool_calls = {}

        async def process(self, _stream_input):
            self.message.finish = "stop"
            return "continue"

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_stream_messages(_session_id: str):
        nonlocal stream_call_count
        stream_call_count += 1
        if stream_call_count == 1:
            return [user_message]
        return [user_message, assistant_message]

    async def _fake_agent_get(_name: str):
        return None

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_update_message(_message):
        return None

    async def _fake_get_all_tasks(_session_id: str):
        return []

    async def _fake_build_system(self, *, selected_skills=None):
        _ = selected_skills
        return []

    async def _fake_trigger(*args, **kwargs):
        _ = kwargs
        return args[2]

    async def _fake_ensure_title(*args, **kwargs):
        return None

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    def _fake_queue_prompt_suggestion(
        session_id: str,
        *,
        last_user_id: str,
        last_user_variant: str | None = None,
        msgs,
    ) -> None:
        _ = last_user_variant
        queued_suggestions.append((session_id, last_user_id, len(msgs)))

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda _session_id, status: status_types.append(status.type))
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", _fake_build_system)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.prompt.CronStorageState.get_all_tasks", _fake_get_all_tasks)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt._queue_prompt_suggestion_if_enabled", _fake_queue_prompt_suggestion)

    result = await SessionPrompt.loop(
        LoopInput(
            session_id="session-1",
            resume_existing=False,
        )
    )

    assert result is not None
    assert result.info.id == "a1"
    assert status_types == ["busy"]
    assert queued_suggestions == [("session-1", "u1", 2)]


@pytest.mark.asyncio
async def test_prompt_loop_does_not_queue_prompt_suggestion_for_team_message_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    team_user_message = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
            variant="team_message",
        ),
        parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="lead replied")],
    )
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="a1",
            session_id="session-1",
            parent_id="u1",
            provider_id="provider",
            model_id="model",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            time=TimeCreatedCompleted(created=2, completed=3),
            finish="stop",
        ),
        parts=[TextPart(id="p2", session_id="session-1", message_id="a1", text="noted")],
    )
    stream_call_count = 0
    prompt_suggestion_calls: list[str] = []

    class _FakeResolved:
        litellm_tools = None

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.message = assistant_message
            self.tool_calls = {}

        async def process(self, _stream_input):
            self.message.finish = "stop"
            return "continue"

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_stream_messages(_session_id: str):
        nonlocal stream_call_count
        stream_call_count += 1
        if stream_call_count == 1:
            return [team_user_message]
        return [team_user_message, assistant_message]

    async def _fake_agent_get(_name: str):
        return None

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_update_message(_message):
        return None

    async def _fake_get_all_tasks(_session_id: str):
        return []

    async def _fake_build_system(self, *, selected_skills=None):
        _ = selected_skills
        return []

    async def _fake_trigger(*args, **kwargs):
        _ = kwargs
        return args[2]

    async def _fake_ensure_title(*args, **kwargs):
        return None

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    def _fake_begin_prompt_suggestion_request(
        session_id: str | None,
        *,
        prompt_id: str | None = None,
    ) -> asyncio.Event | None:
        prompt_suggestion_calls.append(f"{session_id}:{prompt_id}")
        return asyncio.Event()

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", _fake_build_system)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.prompt.CronStorageState.get_all_tasks", _fake_get_all_tasks)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.begin_prompt_suggestion_request",
        _fake_begin_prompt_suggestion_request,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.trigger_prompt_suggestion",
        lambda *args, **kwargs: asyncio.sleep(0),
    )

    result = await SessionPrompt.loop(
        LoopInput(
            session_id="session-1",
            resume_existing=False,
        )
    )

    assert result is not None
    assert prompt_suggestion_calls == []


@pytest.mark.asyncio
async def test_prompt_loop_continues_when_latest_assistant_is_not_reply_to_last_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    history: list[MessageWithParts] = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="first")],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="session-1",
                parent_id="u1",
                provider_id="provider",
                model_id="model",
                agent="build",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=2, completed=3),
                finish="stop",
            ),
            parts=[TextPart(id="p2", session_id="session-1", message_id="a1", text="done")],
        ),
        MessageWithParts(
            info=UserMessage(
                id="u2",
                session_id="session-1",
                time=TimeCreated(created=4),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p3", session_id="session-1", message_id="u2", text="queued")],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a2",
                session_id="session-1",
                parent_id="u1",
                provider_id="provider",
                model_id="model",
                agent="build",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=5, completed=6),
                finish="stop",
            ),
            parts=[TextPart(id="p4", session_id="session-1", message_id="a2", text="still old reply")],
        ),
    ]
    process_calls: list[str] = []
    queued_suggestions: list[tuple[str, str, int]] = []

    class _FakeResolved:
        litellm_tools = None

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            del session_id, abort
            self.message = assistant_message
            self.tool_calls = {}

        async def process(self, _stream_input):
            self.message.finish = "stop"
            process_calls.append(self.message.parent_id or "")
            return "continue"

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_stream_messages(_session_id: str):
        return list(history)

    async def _fake_update_message(message):
        existing_ids = {item.info.id for item in history}
        if message.id not in existing_ids:
            history.append(MessageWithParts(info=message, parts=[]))
        return message

    async def _fake_agent_get(_name: str):
        return None

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_get_all_tasks(_session_id: str):
        return []

    async def _fake_build_system(self, *, selected_skills=None):
        del self, selected_skills
        return []

    async def _fake_trigger(*args, **kwargs):
        del kwargs
        return args[2]

    async def _fake_ensure_title(*args, **kwargs):
        return None

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    def _fake_queue_prompt_suggestion(
        session_id: str,
        *,
        last_user_id: str,
        last_user_variant: str | None = None,
        msgs,
    ) -> None:
        _ = last_user_variant
        queued_suggestions.append((session_id, last_user_id, len(msgs)))

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", _fake_build_system)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.prompt.CronStorageState.get_all_tasks", _fake_get_all_tasks)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt._queue_prompt_suggestion_if_enabled", _fake_queue_prompt_suggestion)

    result = await SessionPrompt.loop(LoopInput(session_id="session-1", resume_existing=False))

    assert result is not None
    assert process_calls == ["u2"]
    assert queued_suggestions == [("session-1", "u2", 5)]


@pytest.mark.asyncio
async def test_prompt_loop_serializes_latest_user_after_late_old_assistant_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="provider", model_id="model")
    history: list[MessageWithParts] = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="send hello")],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="session-1",
                parent_id="u1",
                provider_id="provider",
                model_id="model",
                agent="build",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=2, completed=3),
                finish="stop",
            ),
            parts=[TextPart(id="p2", session_id="session-1", message_id="a1", text="sent")],
        ),
        MessageWithParts(
            info=UserMessage(
                id="u2",
                session_id="session-1",
                time=TimeCreated(created=4),
                agent="build",
                model=model,
                variant="team_message",
            ),
            parts=[TextPart(id="p3", session_id="session-1", message_id="u2", text="lead replied")],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a2",
                session_id="session-1",
                parent_id="u1",
                provider_id="provider",
                model_id="model",
                agent="build",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=5, completed=6),
                finish="stop",
            ),
            parts=[TextPart(id="p4", session_id="session-1", message_id="a2", text="hello from buddy")],
        ),
    ]
    captured_messages: list[list[dict[str, object]]] = []

    class _FakeResolved:
        litellm_tools = None

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            del session_id, abort
            self.message = assistant_message
            self.tool_calls = {}

        async def process(self, stream_input):
            captured_messages.append(list(stream_input.messages))
            self.message.finish = "stop"
            return "stop"

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_stream_messages(_session_id: str):
        return list(history)

    async def _fake_update_message(message):
        existing_ids = {item.info.id for item in history}
        if message.id not in existing_ids:
            history.append(MessageWithParts(info=message, parts=[]))
        return message

    async def _fake_agent_get(_name: str):
        return None

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_build_system(self, *, selected_skills=None):
        del self, selected_skills
        return []

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_trigger(*args, **kwargs):
        del kwargs
        return args[2]

    async def _fake_ensure_title(*args, **kwargs):
        return None

    async def _fake_get_all_tasks(_session_id: str):
        return []

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", _fake_build_system)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.prompt.CronStorageState.get_all_tasks", _fake_get_all_tasks)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")

    result = await SessionPrompt.loop(LoopInput(session_id="session-1", resume_existing=False))

    assert result is not None
    assert isinstance(result.info, AssistantMessage)
    assert result.info.parent_id == "u2"
    assert captured_messages == [[
        {"role": "user", "content": "send hello"},
        {"role": "assistant", "content": "sent"},
        {"role": "assistant", "content": "hello from buddy"},
        {"role": "user", "content": "lead replied"},
    ]]


@pytest.mark.asyncio
async def test_prompt_loop_moves_max_steps_guard_into_system_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6")
    history = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=model,
            ),
            parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="please finish the task")],
        ),
    ]
    captured_messages: list[list[dict[str, object]]] = []
    captured_system: list[list[str]] = []

    class _FakeResolved:
        litellm_tools = [{"type": "function", "function": {"name": "Read", "parameters": {}}}]

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            del session_id, abort
            self.message = assistant_message
            self.tool_calls = {}

        async def process(self, stream_input):
            captured_messages.append(list(stream_input.messages))
            captured_system.append(list(stream_input.system))
            self.message.finish = "stop"
            return "stop"

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-1",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_stream_messages(_session_id: str):
        return list(history)

    async def _fake_update_message(message):
        existing_ids = {item.info.id for item in history}
        if message.id not in existing_ids:
            history.append(MessageWithParts(info=message, parts=[]))
        return message

    async def _fake_agent_get(_name: str):
        return AgentInfo(name="build", mode="primary", steps=1)

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_build_system(self, *, selected_skills=None):
        del self, selected_skills
        return ["base-system"]

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    async def _fake_trigger(*args, **kwargs):
        del kwargs
        return args[2]

    async def _fake_ensure_title(*args, **kwargs):
        return None

    async def _fake_get_all_tasks(_session_id: str):
        return []

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ContextBuilder.build_system", _fake_build_system)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.prompt.CronStorageState.get_all_tasks", _fake_get_all_tasks)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")

    result = await SessionPrompt.loop(LoopInput(session_id="session-1", resume_existing=False))

    assert result is not None
    assert captured_messages == [[
        {"role": "user", "content": "please finish the task"},
    ]]
    assert captured_system == [["base-system", _MAX_STEPS]]
