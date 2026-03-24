import asyncio
from types import SimpleNamespace

import pytest

from we0_agent.core.session.llm import (
    EventFinish,
    EventFinishStep,
    EventReasoningDelta,
    EventReasoningEnd,
    EventReasoningStart,
    EventStart,
    EventStartStep,
    EventToolCall,
    EventToolInputDelta,
    EventToolInputEnd,
    EventToolInputStart,
    StreamInput,
)
from we0_agent.core.session.message import (
    AbortedError,
    AssistantMessage,
    MessagePath,
    StepFinishPart,
    TimeCreatedCompleted,
    Tokens,
)
from we0_agent.common.exceptions.exceptions import InferenceAbortedError
from we0_agent.core.session.processor import SessionProcessor


@pytest.mark.asyncio
async def test_processor_emits_reasoning_delta_field_for_reasoning_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted_deltas: list[tuple[str, str]] = []

    async def _fake_full_stream(_stream_input: StreamInput):
        yield EventStart()
        yield EventStartStep()
        yield EventReasoningStart(id="reasoning-1")
        yield EventReasoningDelta(id="reasoning-1", text="Step 1")
        yield EventReasoningEnd(id="reasoning-1")
        yield EventFinishStep(finish_reason="stop", usage={})
        yield EventFinish(finish_reason="stop", total_usage={})

    async def _noop_update_part(_part):
        return _part

    async def _noop_update_message(message):
        return message

    async def _noop_parts(_message_id: str):
        return []

    async def _noop_snapshot_track():
        return None

    async def _fake_is_overflow(*_args, **_kwargs) -> bool:
        return False

    monkeypatch.setattr("we0_agent.core.session.processor.llm.full_stream", _fake_full_stream)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_part", _noop_update_part)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_message", _noop_update_message)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.parts", _noop_parts)
    monkeypatch.setattr(
        "we0_agent.core.session.processor.Session.update_part_delta",
        lambda **kwargs: emitted_deltas.append((kwargs["field"], kwargs["delta"])) or asyncio.sleep(0),
    )
    monkeypatch.setattr(
        "we0_agent.core.session.processor.Session.get_usage",
        lambda **_kwargs: {"cost": 0.0, "tokens": Tokens()},
    )
    monkeypatch.setattr("we0_agent.core.session.processor.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.processor.Bus.publish", lambda *_args, **_kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.processor.Snapshot.track", _noop_snapshot_track)
    monkeypatch.setattr(
        "we0_agent.core.session.compaction.SessionCompaction.is_overflow",
        _fake_is_overflow,
    )

    assistant = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        model_id="claude-sonnet-4-6",
        provider_id="anthropic-like",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=1, completed=None),
    )
    processor = SessionProcessor(
        assistant_message=assistant,
        session_id="s1",
        abort=asyncio.Event(),
    )

    result = await processor.process(
        StreamInput(
            provider_id="anthropic-like",
            model_id="claude-sonnet-4-6",
            messages=[],
            session_id="s1",
            abort=asyncio.Event(),
        )
    )

    assert result == "continue"
    assert emitted_deltas == [("reasoning", "Step 1")]


@pytest.mark.asyncio
async def test_processor_uses_final_usage_chunk_when_finish_step_usage_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updated_messages: list[AssistantMessage] = []
    updated_parts: list[object] = []
    final_usage = {
        "prompt_tokens": 100,
        "completion_tokens": 12,
        "total_tokens": 112,
        "completion_tokens_details": {
            "text_tokens": 9,
            "reasoning_tokens": 3,
        },
    }

    async def _fake_full_stream(_stream_input: StreamInput):
        yield EventStart()
        yield EventStartStep()
        yield EventFinishStep(finish_reason="stop", usage=None)
        yield EventFinish(finish_reason="stop", total_usage=final_usage)

    async def _capture_update_part(part):
        updated_parts.append(part.model_copy(deep=True))
        return part

    async def _capture_update_message(message):
        updated_messages.append(message.model_copy(deep=True))
        return message

    async def _noop_parts(_message_id: str):
        return []

    async def _noop_snapshot_track():
        return None

    async def _fake_is_overflow(*_args, **_kwargs) -> bool:
        return False

    monkeypatch.setattr("we0_agent.core.session.processor.llm.full_stream", _fake_full_stream)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_part", _capture_update_part)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_message", _capture_update_message)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.parts", _noop_parts)
    monkeypatch.setattr(
        "we0_agent.core.session.processor.Session.update_part_delta",
        lambda **_kwargs: asyncio.sleep(0),
    )
    monkeypatch.setattr("we0_agent.core.session.processor.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.processor.Bus.publish", lambda *_args, **_kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.processor.Snapshot.track", _noop_snapshot_track)
    monkeypatch.setattr(
        "we0_agent.core.session.compaction.SessionCompaction.is_overflow",
        _fake_is_overflow,
    )

    assistant = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        model_id="gpt-5.4",
        provider_id="openai",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=1, completed=None),
    )
    processor = SessionProcessor(
        assistant_message=assistant,
        session_id="s1",
        abort=asyncio.Event(),
    )

    result = await processor.process(
        StreamInput(
            provider_id="openai",
            model_id="gpt-5.4",
            messages=[],
            session_id="s1",
            abort=asyncio.Event(),
        )
    )

    assert result == "continue"
    assert any((msg.tokens.total or 0) == 0 for msg in updated_messages)

    final_message = updated_messages[-1]
    assert final_message.finish == "stop"
    assert final_message.tokens.input == 100
    assert final_message.tokens.output == 9
    assert final_message.tokens.reasoning == 3
    assert final_message.tokens.cache.read == 0
    assert final_message.tokens.cache.write == 0
    assert final_message.tokens.total == 112

    step_finish = next(part for part in updated_parts if isinstance(part, StepFinishPart))
    assert (step_finish.tokens.total or 0) == 0


@pytest.mark.asyncio
async def test_processor_records_anthropic_cache_tokens_from_finish_step_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updated_messages: list[AssistantMessage] = []
    updated_parts: list[object] = []
    anthropic_usage = {
        "prompt_tokens": 125,
        "completion_tokens": 10,
        "total_tokens": 135,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 5,
        "prompt_tokens_details": {
            "cached_tokens": 20,
            "cache_creation_tokens": 5,
        },
        "completion_tokens_details": {
            "text_tokens": 7,
            "reasoning_tokens": 3,
        },
    }

    async def _fake_full_stream(_stream_input: StreamInput):
        yield EventStart()
        yield EventStartStep()
        yield EventFinishStep(finish_reason="stop", usage=anthropic_usage)
        yield EventFinish(finish_reason="stop", total_usage=anthropic_usage)

    async def _capture_update_part(part):
        updated_parts.append(part.model_copy(deep=True))
        return part

    async def _capture_update_message(message):
        updated_messages.append(message.model_copy(deep=True))
        return message

    async def _noop_parts(_message_id: str):
        return []

    async def _noop_snapshot_track():
        return None

    async def _fake_is_overflow(*_args, **_kwargs) -> bool:
        return False

    monkeypatch.setattr("we0_agent.core.session.processor.llm.full_stream", _fake_full_stream)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_part", _capture_update_part)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_message", _capture_update_message)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.parts", _noop_parts)
    monkeypatch.setattr(
        "we0_agent.core.session.processor.Session.update_part_delta",
        lambda **_kwargs: asyncio.sleep(0),
    )
    monkeypatch.setattr("we0_agent.core.session.processor.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.processor.Bus.publish", lambda *_args, **_kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.processor.Snapshot.track", _noop_snapshot_track)
    monkeypatch.setattr(
        "we0_agent.core.session.compaction.SessionCompaction.is_overflow",
        _fake_is_overflow,
    )

    assistant = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        model_id="claude-haiku-4-5",
        provider_id="anthropic-like",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=1, completed=None),
    )
    processor = SessionProcessor(
        assistant_message=assistant,
        session_id="s1",
        abort=asyncio.Event(),
    )

    result = await processor.process(
        StreamInput(
            provider_id="anthropic-like",
            model_id="claude-haiku-4-5",
            messages=[],
            session_id="s1",
            abort=asyncio.Event(),
        )
    )

    assert result == "continue"

    final_message = updated_messages[-1]
    assert final_message.tokens.input == 100
    assert final_message.tokens.output == 7
    assert final_message.tokens.reasoning == 3
    assert final_message.tokens.cache.read == 20
    assert final_message.tokens.cache.write == 5
    assert final_message.tokens.total == 135

    step_finish = next(part for part in updated_parts if isinstance(part, StepFinishPart))
    assert step_finish.tokens.input == 100
    assert step_finish.tokens.output == 7
    assert step_finish.tokens.reasoning == 3
    assert step_finish.tokens.cache.read == 20
    assert step_finish.tokens.cache.write == 5
    assert step_finish.tokens.total == 135


@pytest.mark.asyncio
async def test_processor_marks_interrupted_turn_as_finished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updated_messages: list[AssistantMessage] = []
    updated_parts: list[object] = []

    async def _fake_full_stream(_stream_input: StreamInput):
        yield EventStart()
        yield EventStartStep()
        raise InferenceAbortedError()

    async def _capture_update_part(part):
        updated_parts.append(part.model_copy(deep=True))
        return part

    async def _capture_update_message(message):
        updated_messages.append(message.model_copy(deep=True))
        return message

    async def _noop_parts(_message_id: str):
        return []

    async def _noop_snapshot_track():
        return None

    monkeypatch.setattr("we0_agent.core.session.processor.llm.full_stream", _fake_full_stream)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_part", _capture_update_part)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.update_message", _capture_update_message)
    monkeypatch.setattr("we0_agent.core.session.processor.Session.parts", _noop_parts)
    monkeypatch.setattr(
        "we0_agent.core.session.processor.Session.update_part_delta",
        lambda **_kwargs: asyncio.sleep(0),
    )
    monkeypatch.setattr("we0_agent.core.session.processor.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.processor.Bus.publish", lambda *_args, **_kwargs: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.session.processor.Snapshot.track", _noop_snapshot_track)

    assistant = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        model_id="claude-sonnet-4-6",
        provider_id="anthropic-like",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=1, completed=None),
    )
    processor = SessionProcessor(
        assistant_message=assistant,
        session_id="s1",
        abort=asyncio.Event(),
    )

    result = await processor.process(
        StreamInput(
            provider_id="anthropic-like",
            model_id="claude-sonnet-4-6",
            messages=[],
            session_id="s1",
            abort=asyncio.Event(),
        )
    )

    assert result == "stop"
    final_message = updated_messages[-1]
    assert final_message.finish == "interrupted"
    assert isinstance(final_message.error, AbortedError)
    assert any(getattr(part, "text", None) == "[Request interrupted by user]" for part in updated_parts)
