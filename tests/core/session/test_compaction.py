import asyncio
from types import SimpleNamespace
from typing import Iterator

import pytest

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.session.compaction import SessionCompaction
from we0_agent.core.session.llm import StreamInput
from we0_agent.core.session.message import (
    CacheTokens,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    Tokens,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts


@pytest.fixture(autouse=True)
def _reset_compaction_config() -> Iterator[None]:
    compaction = SettingsStore.current().runtime.compaction
    old_auto = compaction.auto
    old_reserved = compaction.reserved
    try:
        yield
    finally:
        compaction.auto = old_auto
        compaction.reserved = old_reserved


@pytest.mark.asyncio
async def test_is_input_overflow_uses_current_model_input(monkeypatch: pytest.MonkeyPatch) -> None:
    compaction = SettingsStore.current().runtime.compaction
    compaction.auto = True
    compaction.reserved = 20

    monkeypatch.setattr(
        "we0_agent.core.session.compaction.model_card_manager",
        SimpleNamespace(
            find_model_with_fallback=lambda model_id, provider_id: SimpleNamespace(
                context_window=120,
                max_tokens=40,
            )
        ),
    )

    result = await SessionCompaction.is_input_overflow(
        messages=[{"role": "tool", "content": "x" * 800}],
        system=["system prompt"],
        provider_id="provider",
        model_id="model",
    )

    assert result is True


@pytest.mark.asyncio
async def test_is_overflow_uses_finished_assistant_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    compaction = SettingsStore.current().runtime.compaction
    compaction.auto = True
    compaction.reserved = 20

    monkeypatch.setattr(
        "we0_agent.core.session.compaction.model_card_manager",
        SimpleNamespace(
            find_model_with_fallback=lambda model_id, provider_id: SimpleNamespace(
                context_window=120,
                max_tokens=40,
            )
        ),
    )

    result = await SessionCompaction.is_overflow(
        Tokens(total=110, input=0, output=0, reasoning=0, cache=CacheTokens(read=0, write=0)),
        provider_id="provider",
        model_id="model",
    )

    assert result is True


@pytest.mark.asyncio
async def test_session_compaction_process_sends_summary_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, StreamInput] = {}

    async def _fake_get(_name: str):
        return SimpleNamespace(model=None)

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.assistant_message = assistant_message
            self.message = assistant_message
            self.session_id = session_id
            self.abort = abort

        async def process(self, stream_input):
            captured["stream_input"] = stream_input
            return "stop"

    async def _fake_update_message(message):
        return message

    monkeypatch.setattr("we0_agent.core.session.compaction.Agent.get", _fake_get)
    monkeypatch.setattr("we0_agent.core.session.compaction.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.session.Session.update_message", _fake_update_message)
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.messages_to_model",
        lambda _messages, **_kwargs: [{"role": "user", "content": "history"}],
    )
    monkeypatch.setattr("we0_agent.core.session.compaction.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.compaction.Instance.worktree", lambda: "/tmp")

    result = await SessionCompaction.process(
        messages=[
            MessageWithParts(
                info=UserMessage(
                    id="u1",
                    session_id="session-1",
                    time=TimeCreated(created=1),
                    agent="build",
                    model=MessageModel(provider_id="provider", model_id="model"),
                ),
                parts=[
                    TextPart(
                        id="p1",
                        session_id="session-1",
                        message_id="u1",
                        text="hello",
                    )
                ],
            )
        ],
        parent_id="u1",
        session_id="session-1",
        abort=asyncio.Event(),
        auto=False,
    )

    assert result == "continue"
    stream_input = captured["stream_input"]
    assert stream_input.messages[:-1] == [{"role": "user", "content": "history"}]
    assert stream_input.messages[-1]["role"] == "user"
    assert "Provide a detailed prompt for continuing our conversation above." in stream_input.messages[-1]["content"][0]["text"]
    assert stream_input.tools == []


@pytest.mark.asyncio
async def test_session_compaction_process_appends_custom_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, StreamInput] = {}

    async def _fake_get(_name: str):
        return SimpleNamespace(model=None)

    class _FakeProcessor:
        def __init__(self, assistant_message, session_id, abort) -> None:
            self.assistant_message = assistant_message
            self.message = assistant_message
            self.session_id = session_id
            self.abort = abort

        async def process(self, stream_input):
            captured["stream_input"] = stream_input
            return "stop"

    async def _fake_update_message(message):
        return message

    monkeypatch.setattr("we0_agent.core.session.compaction.Agent.get", _fake_get)
    monkeypatch.setattr("we0_agent.core.session.compaction.SessionProcessor", _FakeProcessor)
    monkeypatch.setattr("we0_agent.core.session.session.Session.update_message", _fake_update_message)
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.messages_to_model",
        lambda _messages, **_kwargs: [{"role": "user", "content": "history"}],
    )
    monkeypatch.setattr("we0_agent.core.session.compaction.Instance.directory", lambda: "/tmp")
    monkeypatch.setattr("we0_agent.core.session.compaction.Instance.worktree", lambda: "/tmp")

    result = await SessionCompaction.process(
        messages=[
            MessageWithParts(
                info=UserMessage(
                    id="u1",
                    session_id="session-1",
                    time=TimeCreated(created=1),
                    agent="build",
                    model=MessageModel(provider_id="provider", model_id="model"),
                ),
                parts=[
                    TextPart(
                        id="p1",
                        session_id="session-1",
                        message_id="u1",
                        text="hello",
                    )
                ],
            )
        ],
        parent_id="u1",
        session_id="session-1",
        abort=asyncio.Event(),
        auto=False,
        prompt="Keep blockers and next steps explicit.",
    )

    assert result == "continue"
    stream_input = captured["stream_input"]
    final_prompt = stream_input.messages[-1]["content"][0]["text"]
    assert stream_input.tools == []
    assert "Provide a detailed prompt for continuing our conversation above." in final_prompt
    assert "Additional instructions for this summary:" in final_prompt
    assert "Keep blockers and next steps explicit." in final_prompt
