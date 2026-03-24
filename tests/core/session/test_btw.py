import asyncio

import pytest

from we0_agent.core.session import btw as btw_module
from we0_agent.core.session.btw import ask_btw
from we0_agent.core.session.llm import EventError, EventTextDelta
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts


def _user(message_id: str, text: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
        ),
        parts=[
            TextPart(
                id=f"{message_id}-text",
                session_id="s1",
                message_id=message_id,
                text=text,
            )
        ],
    )


def _team_user(message_id: str, text: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
            variant="team_message",
        ),
        parts=[
            TextPart(
                id=f"{message_id}-text",
                session_id="s1",
                message_id=message_id,
                text=text,
            )
        ],
    )


def _assistant(
    message_id: str,
    parent_id: str,
    *,
    text: str = "",
    finish: str | None = "stop",
) -> MessageWithParts:
    parts = []
    if text:
        parts.append(
            TextPart(
                id=f"{message_id}-text",
                session_id="s1",
                message_id=message_id,
                text=text,
            )
        )
    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreatedCompleted(created=1, completed=2 if finish is not None else None),
            parent_id=parent_id,
            model_id="claude-sonnet-4-6",
            provider_id="anthropic-like",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish=finish,
        ),
        parts=parts,
    )


@pytest.mark.asyncio
async def test_ask_btw_trims_trailing_unfinished_assistant_history(monkeypatch: pytest.MonkeyPatch) -> None:
    history_ids: list[str] = []
    included_tool_references = True
    request_messages: list[dict[str, str]] = []
    request_system: list[str] | None = None
    request_tools: list[dict[str, object]] | list[object] | None = None
    request_tool_choice: str | None = None

    def _fake_messages_to_model(
        msgs: list[MessageWithParts],
        *,
        include_tool_references: bool = True,
    ) -> list[dict[str, str]]:
        nonlocal history_ids
        nonlocal included_tool_references
        history_ids = [m.info.id for m in msgs]
        included_tool_references = include_tool_references
        return [{"role": "user", "content": "current request"}]

    async def _fake_completion(
        stream_input: btw_module.StreamInput,
    ):
        nonlocal request_messages
        nonlocal request_system
        nonlocal request_tools
        nonlocal request_tool_choice
        request_messages = stream_input.messages
        request_system = stream_input.system
        request_tools = stream_input.tools
        request_tool_choice = stream_input.tool_choice
        yield EventTextDelta(id="evt-1", text="side answer")

    monkeypatch.setattr(btw_module, "messages_to_model", _fake_messages_to_model)
    monkeypatch.setattr(btw_module, "transform_message", lambda messages, *_args, **_kwargs: messages)
    monkeypatch.setattr(btw_module, "full_stream", _fake_completion)
    side_tools = [{"type": "function", "function": {"name": "lazy_weather"}}]

    async def _fake_side_request_tools(**_kwargs):
        return side_tools
    monkeypatch.setattr(
        btw_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    history = [
        _user("u1", "hello"),
        _assistant("a1", "u1", text="world", finish="stop"),
        _user("u2", "please inspect tool output"),
        _assistant("a2", "u2", text="partial", finish=None),
    ]

    result = await ask_btw("what happened?", "s1", history)

    assert result.answer == "side answer"
    assert result.error is None
    assert history_ids == ["u1", "a1", "u2"]
    assert included_tool_references is True
    assert request_messages[-1] == {
        "role": "user",
        "content": f"{btw_module._BTW_SYSTEM_REMINDER}\n\nwhat happened?",
    }
    assert request_system is None
    assert request_tools == side_tools
    assert request_tool_choice == "none"


@pytest.mark.asyncio
async def test_ask_btw_reports_provider_500_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _failing_completion(_completion_input, *, abort=None):
        del abort
        raise RuntimeError("provider_internal_server_error 500")
        yield  # pragma: no cover

    monkeypatch.setattr(
        btw_module,
        "messages_to_model",
        lambda msgs, *, include_tool_references=True: [{"role": "user", "content": "hello"}],
    )
    monkeypatch.setattr(btw_module, "transform_message", lambda messages, *_args, **_kwargs: messages)
    monkeypatch.setattr(btw_module, "full_stream", _failing_completion)
    async def _fake_side_request_tools(**_kwargs):
        return []
    monkeypatch.setattr(
        btw_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    result = await ask_btw(
        "what happened?",
        "s1",
        [_user("u1", "hello"), _assistant("a1", "u1", text="done", finish="stop")],
    )

    assert result.answer is None
    assert result.error == "Anthropic temporary error (500). Try /btw again."


@pytest.mark.asyncio
async def test_ask_btw_maps_stream_error_events_to_provider_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _failing_completion(_completion_input):
        yield EventError(error=RuntimeError("provider_internal_server_error 500"))

    monkeypatch.setattr(
        btw_module,
        "messages_to_model",
        lambda msgs, *, include_tool_references=True: [{"role": "user", "content": "hello"}],
    )
    monkeypatch.setattr(btw_module, "transform_message", lambda messages, *_args, **_kwargs: messages)
    monkeypatch.setattr(btw_module, "full_stream", _failing_completion)
    async def _fake_side_request_tools(**_kwargs):
        return []
    monkeypatch.setattr(
        btw_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    result = await ask_btw(
        "what happened?",
        "s1",
        [_user("u1", "hello"), _assistant("a1", "u1", text="done", finish="stop")],
    )

    assert result.answer is None
    assert result.error == "Anthropic temporary error (500). Try /btw again."


@pytest.mark.asyncio
async def test_ask_btw_uses_latest_unfinished_assistant_model_with_stable_user_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history_ids: list[str] = []
    provider_id: str | None = None
    model_id: str | None = None

    def _fake_messages_to_model(
        msgs: list[MessageWithParts],
        *,
        include_tool_references: bool = True,
    ) -> list[dict[str, str]]:
        del include_tool_references
        nonlocal history_ids
        history_ids = [m.info.id for m in msgs]
        return [{"role": "user", "content": "hello"}]

    async def _fake_completion(
        stream_input: btw_module.StreamInput,
    ):
        nonlocal provider_id, model_id
        provider_id = stream_input.provider_id
        model_id = stream_input.model_id
        yield EventTextDelta(id="evt-1", text="side answer")

    monkeypatch.setattr(btw_module, "messages_to_model", _fake_messages_to_model)
    monkeypatch.setattr(btw_module, "transform_message", lambda messages, *_args, **_kwargs: messages)
    monkeypatch.setattr(btw_module, "full_stream", _fake_completion)
    async def _fake_side_request_tools(**_kwargs):
        return []
    monkeypatch.setattr(
        btw_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    result = await ask_btw(
        "what happened?",
        "s1",
        [_user("u1", "hello"), _assistant("a1", "u1", text="partial", finish=None)],
    )

    assert result.answer == "side answer"
    assert result.error is None
    assert history_ids == ["u1"]
    assert provider_id == "anthropic-like"
    assert model_id == "claude-sonnet-4-6"


@pytest.mark.asyncio
async def test_ask_btw_ignores_team_message_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    history_ids: list[str] = []
    provider_id: str | None = None
    model_id: str | None = None

    def _fake_messages_to_model(
        msgs: list[MessageWithParts],
        *,
        include_tool_references: bool = True,
    ) -> list[dict[str, str]]:
        del include_tool_references
        nonlocal history_ids
        history_ids = [m.info.id for m in msgs]
        return [{"role": "user", "content": "hello"}]

    async def _fake_completion(
        stream_input: btw_module.StreamInput,
    ):
        nonlocal provider_id, model_id
        provider_id = stream_input.provider_id
        model_id = stream_input.model_id
        yield EventTextDelta(id="evt-1", text="side answer")

    monkeypatch.setattr(btw_module, "messages_to_model", _fake_messages_to_model)
    monkeypatch.setattr(btw_module, "transform_message", lambda messages, *_args, **_kwargs: messages)
    monkeypatch.setattr(btw_module, "full_stream", _fake_completion)
    async def _fake_side_request_tools(**_kwargs):
        return []
    monkeypatch.setattr(
        btw_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    result = await ask_btw(
        "what happened?",
        "s1",
        [
            _user("u1", "hello"),
            _assistant("a1", "u1", text="done", finish="stop"),
            _team_user("u2", "<teammate-message>idle</teammate-message>"),
            _assistant("a2", "u2", text="Noted.", finish="stop"),
        ],
    )

    assert result.answer == "side answer"
    assert result.error is None
    assert history_ids == ["u1", "a1"]
    assert provider_id == "anthropic-like"
    assert model_id == "claude-sonnet-4-6"
