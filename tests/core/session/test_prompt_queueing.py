import asyncio

import pytest

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.agent.agent import AgentInfo
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeStartOnly,
    ToolPart,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.storage.schema import SessionRow


@pytest.fixture(autouse=True)
def _stub_stream_reasoning_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.resolve_stream_reasoning_options",
        lambda **_kwargs: asyncio.sleep(0, result={}),
    )


@pytest.mark.asyncio
async def test_active_loop_restarts_on_new_user_turn_instead_of_inlining_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-queue-restart"
    model = MessageModel(provider_id="provider", model_id="model")
    messages: list[MessageWithParts] = []
    tool_started = asyncio.Event()
    release_tool = asyncio.Event()
    seen_user_ids: list[str] = []

    async def _fake_plugin_trigger(_name, _hook_input, output):
        return output

    async def _fake_get_session(_session_id: str):
        return SessionRow(
            id=_session_id,
            project_id="project-1",
            parent_id=None,
            slug="session-queue-restart",
            directory="/tmp",
            title="session",
            version="1.0.0",
        )

    async def _fake_update_message(message):
        for index, mwp in enumerate(messages):
            if mwp.info.id == message.id:
                messages[index] = MessageWithParts(info=message, parts=mwp.parts)
                break
        else:
            messages.append(MessageWithParts(info=message, parts=[]))
        return message

    async def _fake_update_part(part):
        for index, mwp in enumerate(messages):
            if mwp.info.id == part.message_id:
                parts = [existing for existing in mwp.parts if existing.id != part.id]
                parts.append(part)
                messages[index] = MessageWithParts(info=mwp.info, parts=parts)
                return part
        raise AssertionError(f"message not found for part {part.message_id}")

    async def _fake_stream_messages(_session_id: str):
        return list(messages)

    async def _fake_touch(_session_id: str):
        return None

    async def _fake_agent_get(_agent: str):
        return AgentInfo(name="build", mode="primary")

    async def _fake_insert_reminders(msgs, *_args, **_kwargs):
        return msgs

    async def _fake_inject_system_reminders(msgs, *_args, **_kwargs):
        return msgs, []

    async def _fake_snapshot_track():
        return None

    async def _fake_record_tool_batch_patch(**_kwargs):
        return None

    async def _fake_is_overflow(*_args, **_kwargs):
        return False

    async def _fake_prune(_session_id: str):
        return None

    async def _fake_ensure_title(**_kwargs):
        return None

    class _FakeResolved:
        litellm_tools = [{"type": "function", "function": {"name": "SendMessage"}}]

        async def execute(self, call_id: str, name: str, tool_input: dict):
            _ = (call_id, name, tool_input)
            tool_started.set()
            await release_tool.wait()
            return type(
                "_ToolExecResult",
                (),
                {
                    "output": "sent",
                    "title": "",
                    "metadata": {},
                    "permission_feedbacks": [],
                    "tool_references": None,
                },
            )()

    class _FakeProcessor:
        process_count = 0

        def __init__(self, assistant_message, session_id, abort) -> None:
            _ = abort
            self._assistant_message = assistant_message
            self._session_id = session_id
            self.tool_calls: dict[str, ToolPart] = {}

        @property
        def message(self) -> AssistantMessage:
            return self._assistant_message

        async def process(self, stream_input):
            seen_user_ids.append(stream_input.user_message.id)
            _FakeProcessor.process_count += 1
            if _FakeProcessor.process_count == 1:
                self.tool_calls = {
                    "call-1": ToolPart(
                        id="tool-part-1",
                        session_id=self._session_id,
                        message_id=self._assistant_message.id,
                        call_id="call-1",
                        tool="SendMessage",
                        state=ToolStateRunning(
                            input={"to": "team-lead"},
                            time=TimeStartOnly(start=1),
                        ),
                    )
                }
                return "continue"
            self.tool_calls = {}
            self._assistant_message.finish = "stop"
            self._assistant_message.time = TimeCreatedCompleted(created=1, completed=2)
            await _fake_update_message(self._assistant_message)
            return "continue"

        async def handle_tool_result(self, *args, **kwargs):
            return None

        async def handle_tool_error(self, *args, **kwargs):
            return None

    async def _fake_resolve(**_kwargs):
        return _FakeResolved()

    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.PluginManager.trigger", _fake_plugin_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.PluginManager.trigger", _fake_plugin_trigger)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.touch", _fake_touch)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.insert_reminders", _fake_insert_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.ContextBuilder.build_system",
        lambda self, selected_skills=None: asyncio.sleep(0, result=[]),
    )
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Snapshot.track", _fake_snapshot_track)
    monkeypatch.setattr("we0_agent.core.session.prompt.record_tool_batch_patch", _fake_record_tool_batch_patch)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Agent.default_agent", lambda: asyncio.sleep(0, result="build"))
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.get_last_model", lambda _session_id: asyncio.sleep(0, result=model))
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_part", _fake_update_part)

    first_prompt = PromptInput(
        session_id=session_id,
        message_id="user-1",
        model=model,
        agent="build",
        mode=AgentMode.TUI,
        source=ChannelSource.TUI,
        parts=[TextPart(id="", message_id="", session_id="", text="startup work")],
    )
    second_prompt = PromptInput(
        session_id=session_id,
        message_id="user-2",
        model=model,
        agent="build",
        mode=AgentMode.TUI,
        source=ChannelSource.TUI,
        parts=[TextPart(id="", message_id="", session_id="", text="send a message now")],
    )

    first_task = asyncio.create_task(SessionPrompt.prompt(first_prompt))
    await asyncio.wait_for(tool_started.wait(), timeout=1.0)

    second_task = asyncio.create_task(SessionPrompt.prompt(second_prompt))
    for _ in range(20):
        if any(isinstance(mwp.info, UserMessage) and mwp.info.id == "user-2" for mwp in messages):
            break
        await asyncio.sleep(0)
    else:
        raise AssertionError("second user message was not persisted while first loop was active")

    release_tool.set()
    first_result, second_result = await asyncio.gather(first_task, second_task)

    assert first_result is not None
    assert second_result is not None
    assert isinstance(first_result.info, AssistantMessage)
    assert isinstance(second_result.info, AssistantMessage)
    assert first_result.info.parent_id == "user-2"
    assert second_result.info.parent_id == "user-2"
    assert seen_user_ids == ["user-1", "user-2"]
