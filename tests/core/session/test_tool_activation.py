from __future__ import annotations

import asyncio

import pytest

from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.agent.agent import AgentInfo
from we0_agent.core.session.message import (
    AssistantMessage,
    MessagePath,
    MessageModel,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeStartOnly,
    TimeRangeCompacted,
    ToolPart,
    ToolStateCompleted,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.context_builders.base import SelectionCandidate
from we0_agent.core.session.prompt import SessionPrompt, SessionState, _select_tools_for_turn
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.storage.schema import SessionRow
from we0_agent.core.session.tool_activation import ToolActivationManager
from we0_agent.core.session.tool_resolver import ResolvedTools


@pytest.mark.asyncio
async def test_tool_activation_restore_uses_metadata_and_skips_compacted() -> None:
    manager = ToolActivationManager()
    model = MessageModel(provider_id="provider", model_id="model")
    assistant_like = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
        ),
        parts=[
            ToolPart(
                id="tp1",
                session_id="session-1",
                message_id="u1",
                call_id="call-1",
                tool="search_tools",
                state=ToolStateCompleted(
                    input={"query": "weather"},
                    output="",
                    metadata={"tool_references": ["lazy_weather", "lazy_forecast"]},
                    time=TimeRangeCompacted(start=1, end=2),
                ),
            ),
            ToolPart(
                id="tp2",
                session_id="session-1",
                message_id="u1",
                call_id="call-2",
                tool="search_tools",
                state=ToolStateCompleted(
                    input={"query": "stale"},
                    output="",
                    metadata={"tool_references": ["stale_tool"]},
                    time=TimeRangeCompacted(start=2, end=3, compacted=4),
                ),
            ),
        ],
    )

    await manager.restore("session-1", messages=[assistant_like])

    assert manager.get_activated("session-1") == frozenset({"lazy_weather", "lazy_forecast"})

    await manager.restore(
        "session-1",
        messages=[
            MessageWithParts(
                info=assistant_like.info.model_copy(deep=True),
                parts=[TextPart(id="p1", session_id="session-1", message_id="u1", text="no refs")],
            )
        ],
    )

    assert manager.get_activated("session-1") == frozenset()


@pytest.mark.asyncio
async def test_prompt_loop_re_resolves_tools_after_activation_and_resume_fallback(
        monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    previous_assistant = MessageWithParts(
        info=AssistantMessage(
            id="a0",
            session_id="session-1",
            parent_id="u1",
            model_id="model",
            provider_id="provider",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            time=TimeCreatedCompleted(created=2),
        ),
        parts=[],
    )

    resolve_flags: list[bool] = []
    seen_tool_names: list[list[str]] = []

    class _FakeResolved:
        def __init__(self, tool_names: list[str]) -> None:
            self.litellm_tools = [
                {"type": "function", "function": {"name": name}}
                for name in tool_names
            ]

        async def execute(self, call_id: str, name: str, tool_input: dict):
            return type(
                "_ToolExecResult",
                (),
                {
                    "output": "",
                    "title": "",
                    "metadata": {},
                    "permission_feedbacks": [],
                    "tool_references": ["lazy_tool"],
                },
            )()

    class _FakeProcessor:
        process_count = 0

        def __init__(self, assistant_message, session_id, abort) -> None:
            self.tool_calls: dict[str, ToolPart] = {}
            self._session_id = session_id
            self._message_id = assistant_message.id

        async def process(self, stream_input):
            seen_tool_names.append([
                tool["function"]["name"]
                for tool in (stream_input.tools or [])
            ])
            _FakeProcessor.process_count += 1
            if _FakeProcessor.process_count == 1:
                self.tool_calls = {
                    "call-1": ToolPart(
                        id="tp1",
                        session_id=self._session_id,
                        message_id=self._message_id,
                        call_id="call-1",
                        tool="search_tools",
                        state=ToolStateRunning(
                            input={"query": "weather"},
                            time=TimeStartOnly(start=1),
                        ),
                    )
                }
                return "continue"
            self.tool_calls = {}
            return "stop"

        async def handle_tool_result(self, *args, **kwargs):
            return None

        async def handle_tool_error(self, *args, **kwargs):
            return None

    async def _fake_stream_messages(_session_id: str):
        return [first_user, previous_assistant]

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
        return msgs, None

    async def _fake_resolve(**kwargs):
        resolve_flags.append(kwargs["is_first_step"])
        if len(resolve_flags) == 1:
            return _FakeResolved(["search_tools"])
        return _FakeResolved(["search_tools", "lazy_tool"])

    async def _fake_environment(*_args, **_kwargs):
        return []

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

    async def _fake_drain_new_user_messages(_session_id: str, _seen_user_ids: set[str]):
        return []

    async def _fake_ensure_title(**_kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.resume", staticmethod(lambda _session_id: None))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.start", staticmethod(lambda _session_id: asyncio.Event()))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.cancel", staticmethod(lambda _session_id: None))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _fake_get_session)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.session.prompt.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.insert_reminders", _fake_insert_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.inject_system_reminders", _fake_inject_system_reminders)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.resolve", _fake_resolve)
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.supports_feature", staticmethod(lambda *_args: True))
    monkeypatch.setattr("we0_agent.core.session.prompt.ToolResolver.get_provider_family", staticmethod(lambda *_args: "anthropic"))
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Instance.worktree", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.prompt.Snapshot.track", _fake_snapshot_track)
    monkeypatch.setattr("we0_agent.core.session.prompt.record_tool_batch_patch", _fake_record_tool_batch_patch)
    monkeypatch.setattr("we0_agent.core.session.prompt._should_compact_after_tool_results", _fake_should_compact)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.is_overflow", _fake_is_overflow)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionCompaction.prune", _fake_prune)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.prompt.drain_new_user_messages_for_model", _fake_drain_new_user_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.ensure_title", _fake_ensure_title)

    await SessionPrompt.loop(
        LoopInput(
            session_id="session-1",
            resume_existing=True,
            mode=AgentMode.IM,
            source=ChannelSource.TELEGRAM,
        )
    )

    assert resolve_flags == [True, False]
    assert seen_tool_names == [
        ["search_tools"],
        ["search_tools", "lazy_tool"],
    ]


@pytest.mark.asyncio
async def test_select_tools_for_turn_filters_only_currently_resolved_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SessionState()
    monkeypatch.setattr("we0_agent.core.session.prompt._state", lambda: state)
    state.tool_activation.clear("session-select-tools")

    async def _execute(_call_id: str, _name: str, _tool_input: dict):
        raise AssertionError("tool execution should not run in this test")

    resolved = ResolvedTools(
        litellm_tools=[
            {"type": "function", "function": {"name": "ToolSearch"}},
        ],
        execute=_execute,
    )

    class _DummyBuilder:
        async def analyze_tools(
            self,
            user_text: str,
            available_tools: list[SelectionCandidate],
        ) -> list[str]:
            assert user_text == "write the profile file"
            assert {candidate.name for candidate in available_tools} == {"ToolSearch"}
            return ["ToolSearch"]

    selected = await _select_tools_for_turn(
        session_id="session-select-tools",
        ctx_builder=_DummyBuilder(),
        resolved=resolved,
        user_text="write the profile file",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    assert state.tool_activation.get_activated("session-select-tools") == frozenset()
    assert [tool["function"]["name"] for tool in (selected.litellm_tools or [])] == ["ToolSearch"]
