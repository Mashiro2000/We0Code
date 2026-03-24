import asyncio
from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import AgentMode
from we0_agent.core.session import prompt_suggestion as prompt_suggestion_module
from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.session.llm import EventError, EventTextDelta
from we0_agent.core.session.message import AssistantMessage, CacheTokens, MessagePath, TimeCreatedCompleted, Tokens
from we0_agent.core.session.prompt import SessionEntry, SessionPrompt, SessionState
from we0_agent.core.session.session import SessionHistoryStats
from we0_agent.core.session.prompt_suggestion import (
    PromptSuggestionResult,
    PromptSuggestionRuntime,
    begin_prompt_suggestion_request,
    cancel_prompt_suggestion_request,
    clear_prompt_suggestion,
    get_prompt_suggestion,
    init_prompt_suggestion_enabled,
    is_cache_cold,
    is_suggestion_invalid,
    trigger_prompt_suggestion,
)
from we0_agent.core.session.session import MessageWithParts


def _assistant_with_cache(*, input_tokens: int, cache_read: int, cache_write: int) -> AssistantMessage:
    tokens = Tokens(input=input_tokens)
    tokens.cache.read = cache_read
    tokens.cache.write = cache_write
    return AssistantMessage(
        id="assistant-1",
        session_id="session-1",
        parent_id="user-1",
        model_id="claude-sonnet-4-6",
        provider_id="anthropic-like",
        agent="build",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=0),
        tokens=tokens,
    )


def _assistant_message_with_parts(
    message_id: str,
    *,
    input_tokens: int = 10,
    cache_read: int = 4,
    cache_write: int = 1,
) -> MessageWithParts:
    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="session-1",
            parent_id="user-1",
            model_id="claude-sonnet-4-6",
            provider_id="anthropic-like",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            time=TimeCreatedCompleted(created=0),
            tokens=Tokens(
                input=input_tokens,
                cache=CacheTokens(read=cache_read, write=cache_write),
            ),
        ),
        parts=[],
    )


def test_init_prompt_suggestion_enabled_reads_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SettingsStore.current",
        lambda: SimpleNamespace(runtime=SimpleNamespace(prompt_suggestions=False)),
    )
    assert init_prompt_suggestion_enabled() is False

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SettingsStore.current",
        lambda: SimpleNamespace(runtime=SimpleNamespace(prompt_suggestions=True)),
    )
    assert init_prompt_suggestion_enabled() is True


def test_is_cache_cold_detects_large_cache_write_share() -> None:
    cold = _assistant_with_cache(input_tokens=2, cache_read=1, cache_write=4)
    warm = _assistant_with_cache(input_tokens=6, cache_read=2, cache_write=1)

    assert is_cache_cold(cold) is True
    assert is_cache_cold(warm) is False


def test_is_suggestion_invalid_rejects_meta_text_and_accepts_natural_follow_up() -> None:
    assert is_suggestion_invalid("Suggestion: run the tests") == (True, "prefixed_label")
    assert is_suggestion_invalid("run the tests") == (False, "")
    assert is_suggestion_invalid("再读一下hello.md") == (False, "")


def test_prompt_suggestion_cache_strategy_marks_only_last_real_user() -> None:
    history = [
        {"role": "user", "content": "first request"},
        {"role": "assistant", "content": "first reply"},
        {"role": "user", "content": "second request"},
        {"role": "assistant", "content": "latest reply"},
    ]

    cached_history = transform_message(
        history,
        "anthropic-like",
        "claude-sonnet-4-6",
        cache_strategy="last_user_only",
    )

    assert cached_history[0]["content"] == "first request"
    assert cached_history[1]["content"] == "first reply"
    assert cached_history[2]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert cached_history[3]["content"] == "latest reply"


def test_begin_prompt_suggestion_request_registers_abort_synchronously(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-sync"
    runtime = PromptSuggestionRuntime()
    monkeypatch.setattr("we0_agent.core.session.prompt_suggestion._state", lambda: runtime)
    first_abort = begin_prompt_suggestion_request(session_id, prompt_id="user-1")
    assert first_abort is not None
    assert first_abort.is_set() is False
    first_state = get_prompt_suggestion(session_id)
    assert first_state is not None
    assert first_state.prompt_id == "user-1"

    second_abort = begin_prompt_suggestion_request(session_id, prompt_id="user-2")

    assert second_abort is not None
    assert first_abort.is_set() is True
    second_state = get_prompt_suggestion(session_id)
    assert second_state is not None
    assert second_state.prompt_id == "user-2"
    cancel_prompt_suggestion_request(session_id, clear_state=True)


def test_finish_keeps_prompt_suggestion_request_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-finish"
    prompt_runtime = PromptSuggestionRuntime()
    session_runtime = SessionState(
        sessions={session_id: SessionEntry()},
    )
    monkeypatch.setattr("we0_agent.core.session.prompt_suggestion._state", lambda: prompt_runtime)
    monkeypatch.setattr("we0_agent.core.session.prompt._state", lambda: session_runtime)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionStatus.set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("we0_agent.core.session.prompt.notification_manager.has_pending", lambda *_args, **_kwargs: False)
    monkeypatch.setattr("we0_agent.core.session.prompt.cron_dispatcher.has_pending", lambda *_args, **_kwargs: False)

    abort = begin_prompt_suggestion_request(session_id, prompt_id="user-1")

    assert abort is not None
    SessionPrompt.finish(session_id)

    assert abort.is_set() is False
    assert session_id not in session_runtime.sessions
    state = get_prompt_suggestion(session_id)
    assert state is not None
    assert state.prompt_id == "user-1"
    cancel_prompt_suggestion_request(session_id, clear_state=True)


@pytest.mark.asyncio
async def test_trigger_prompt_suggestion_drops_stale_result_after_new_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-race"
    runtime = PromptSuggestionRuntime()
    monkeypatch.setattr("we0_agent.core.session.prompt_suggestion._state", lambda: runtime)
    async def _stable_history_stats(_session_id: str) -> SessionHistoryStats:
        return SessionHistoryStats(message_count=1, message_updated_at=1, part_count=1, part_updated_at=1)

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.history_stats",
        _stable_history_stats,
    )
    started = asyncio.Event()
    resume_fetch = asyncio.Event()

    async def _fake_fetch_prompt_suggestion(
        session_id: str,
        history: list[object],
        *,
        abort: asyncio.Event,
    ) -> PromptSuggestionResult | None:
        started.set()
        await resume_fetch.wait()
        return PromptSuggestionResult(suggestion="run the tests")

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.fetch_prompt_suggestion",
        _fake_fetch_prompt_suggestion,
    )

    old_abort = begin_prompt_suggestion_request(session_id, prompt_id="user-1")
    assert old_abort is not None
    task = asyncio.create_task(
        trigger_prompt_suggestion(
            session_id,
            [],
            abort=old_abort,
            prompt_id="user-1",
        )
    )
    await started.wait()

    new_abort = begin_prompt_suggestion_request(session_id, prompt_id="user-2")
    assert new_abort is not None
    resume_fetch.set()
    await task

    state = get_prompt_suggestion(session_id)
    assert state is not None
    assert state.prompt_id == "user-2"
    assert state.text is None
    cancel_prompt_suggestion_request(session_id, clear_state=True)
    clear_prompt_suggestion(session_id)


@pytest.mark.asyncio
async def test_trigger_prompt_suggestion_drops_result_when_history_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-history-change"
    runtime = PromptSuggestionRuntime()
    monkeypatch.setattr("we0_agent.core.session.prompt_suggestion._state", lambda: runtime)

    async def _fake_fetch_prompt_suggestion(
        _session_id: str,
        _history: list[object],
        *,
        abort: asyncio.Event,
    ) -> PromptSuggestionResult | None:
        assert abort.is_set() is False
        return PromptSuggestionResult(suggestion="run the tests")

    history_stats = iter(
        [
            SessionHistoryStats(message_count=1, message_updated_at=1, part_count=1, part_updated_at=1),
            SessionHistoryStats(message_count=2, message_updated_at=2, part_count=1, part_updated_at=1),
        ]
    )

    async def _fake_history_stats(_session_id: str) -> SessionHistoryStats:
        return next(history_stats)

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.fetch_prompt_suggestion",
        _fake_fetch_prompt_suggestion,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.history_stats",
        _fake_history_stats,
    )

    abort = begin_prompt_suggestion_request(session_id, prompt_id="user-1")
    assert abort is not None

    await trigger_prompt_suggestion(
        session_id,
        [],
        abort=abort,
        prompt_id="user-1",
    )

    state = get_prompt_suggestion(session_id)
    assert state is not None
    assert state.prompt_id == "user-1"
    assert state.text is None
    cancel_prompt_suggestion_request(session_id, clear_state=True)
    clear_prompt_suggestion(session_id)


@pytest.mark.asyncio
async def test_fetch_prompt_suggestion_suppressed_for_teammate_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.teammate_manager.get_teammate",
        lambda _session_id: object(),
    )

    async def _unexpected_get(_session_id: str):
        raise AssertionError("Session.get should not run for teammate suppression")

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.get",
        _unexpected_get,
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "messages_to_model",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("messages_to_model should not run")),
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "full_stream",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("full_stream should not run")),
    )

    result = await prompt_suggestion_module.fetch_prompt_suggestion(
        "worker-session",
        [
            _assistant_message_with_parts("assistant-1"),
            _assistant_message_with_parts("assistant-2"),
        ],
        abort=asyncio.Event(),
    )

    assert result is None


@pytest.mark.asyncio
async def test_fetch_prompt_suggestion_suppressed_for_child_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.teammate_manager.get_teammate",
        lambda _session_id: None,
    )
    async def _fake_get(_session_id: str):
        return SimpleNamespace(parent_id="parent-session")

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.get",
        _fake_get,
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "messages_to_model",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("messages_to_model should not run")),
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "full_stream",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("full_stream should not run")),
    )

    result = await prompt_suggestion_module.fetch_prompt_suggestion(
        "child-session",
        [
            _assistant_message_with_parts("assistant-1"),
            _assistant_message_with_parts("assistant-2"),
        ],
        abort=asyncio.Event(),
    )

    assert result is None


@pytest.mark.asyncio
async def test_fetch_prompt_suggestion_uses_stream_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SettingsStore.current",
        lambda: SimpleNamespace(runtime=SimpleNamespace(prompt_suggestions=True)),
    )
    captured_include_tool_references: bool | None = None

    def _fake_messages_to_model(history, *, include_tool_references=True):
        del history
        nonlocal captured_include_tool_references
        captured_include_tool_references = include_tool_references
        return [{"role": "user", "content": "hello"}]

    monkeypatch.setattr(
        prompt_suggestion_module,
        "messages_to_model",
        _fake_messages_to_model,
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "transform_message",
        lambda messages, *_args, **_kwargs: messages,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.PermissionNext.list_pending",
        lambda: [],
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Question.list_pending",
        lambda: [],
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SessionStatus.get",
        lambda _session_id: SimpleNamespace(type="idle"),
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.teammate_manager.get_teammate",
        lambda _session_id: None,
    )
    async def _fake_get(_session_id: str):
        return SimpleNamespace(parent_id=None)

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.get",
        _fake_get,
    )

    captured_messages: list[dict[str, str]] = []
    captured_tools = None
    captured_tool_choice = None

    async def _fake_stream(stream_input):
        nonlocal captured_messages
        nonlocal captured_tools
        nonlocal captured_tool_choice
        captured_messages = stream_input.messages
        captured_tools = stream_input.tools
        captured_tool_choice = stream_input.tool_choice
        yield EventTextDelta(id="req-1", text="run the tests")

    monkeypatch.setattr(
        prompt_suggestion_module,
        "full_stream",
        _fake_stream,
    )
    side_tools = [{"type": "function", "function": {"name": "lazy_weather"}}]

    async def _fake_side_request_tools(**_kwargs):
        return side_tools
    monkeypatch.setattr(
        prompt_suggestion_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    result = await prompt_suggestion_module.fetch_prompt_suggestion(
        "session-1",
        [
            _assistant_message_with_parts("assistant-1"),
            _assistant_message_with_parts("assistant-2"),
        ],
        abort=asyncio.Event(),
    )

    assert result == PromptSuggestionResult(
        suggestion="run the tests",
        generation_request_id="req-1",
    )
    assert captured_messages[-1] == {"role": "user", "content": prompt_suggestion_module.SUGGESTION_SYSTEM_PROMPT}
    assert captured_include_tool_references is True
    assert captured_tools == side_tools
    assert captured_tool_choice == "none"


@pytest.mark.asyncio
async def test_fetch_prompt_suggestion_raises_stream_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SettingsStore.current",
        lambda: SimpleNamespace(runtime=SimpleNamespace(prompt_suggestions=True)),
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "messages_to_model",
        lambda history, *, include_tool_references=True: [{"role": "user", "content": "hello"}],
    )
    monkeypatch.setattr(
        prompt_suggestion_module,
        "transform_message",
        lambda messages, *_args, **_kwargs: messages,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.PermissionNext.list_pending",
        lambda: [],
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Question.list_pending",
        lambda: [],
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.SessionStatus.get",
        lambda _session_id: SimpleNamespace(type="idle"),
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.teammate_manager.get_teammate",
        lambda _session_id: None,
    )
    async def _fake_get(_session_id: str):
        return SimpleNamespace(parent_id=None)

    monkeypatch.setattr(
        "we0_agent.core.session.prompt_suggestion.Session.get",
        _fake_get,
    )

    async def _fake_stream(_stream_input):
        yield EventError(error=RuntimeError("provider_internal_server_error 500"))

    monkeypatch.setattr(
        prompt_suggestion_module,
        "full_stream",
        _fake_stream,
    )
    async def _fake_side_request_tools(**_kwargs):
        return []
    monkeypatch.setattr(
        prompt_suggestion_module.ToolResolver,
        "resolve_side_request_tools",
        _fake_side_request_tools,
    )

    with pytest.raises(RuntimeError, match="provider_internal_server_error 500"):
        await prompt_suggestion_module.fetch_prompt_suggestion(
            "session-1",
            [
                _assistant_message_with_parts("assistant-1"),
                _assistant_message_with_parts("assistant-2"),
            ],
            abort=asyncio.Event(),
        )


@pytest.mark.asyncio
async def test_tool_resolver_side_request_tools_reuses_restored_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.tool_resolver import ToolResolver, ResolvedTools
    from we0_agent.core.session.message import (
        MessageModel,
        TextPart,
        TimeCreated,
        TimeRangeCompacted,
        ToolPart,
        ToolStateCompleted,
        UserMessage,
    )
    from we0_agent.core.session.session import MessageWithParts

    history = [
        MessageWithParts(
            info=UserMessage(
                id="u1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="build",
                model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
            ),
            parts=[
                TextPart(id="p1", session_id="session-1", message_id="u1", text="hi"),
                ToolPart(
                    id="tp1",
                    session_id="session-1",
                    message_id="u1",
                    call_id="call-1",
                    tool="search_tools",
                    state=ToolStateCompleted(
                        input={"query": "weather"},
                        output="",
                        metadata={"tool_references": ["lazy_weather"]},
                        time=TimeRangeCompacted(start=1, end=2),
                    ),
                ),
            ],
        )
    ]

    captured: dict[str, object] = {}

    async def _fake_resolve(**kwargs):
        captured.update(kwargs)
        assert kwargs["is_first_step"] is True
        await kwargs["activation"].restore(kwargs["session_id"], messages=kwargs["messages"])
        assert kwargs["activation"].get_activated("session-1") == frozenset({"lazy_weather"})
        return ResolvedTools(
            litellm_tools=[{"type": "function", "function": {"name": "lazy_weather"}}],
            execute=lambda *_args, **_kwargs: None,
        )

    monkeypatch.setattr(ToolResolver, "resolve", _fake_resolve)

    tools = await ToolResolver.resolve_side_request_tools(
        session_id="session-1",
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=history,
    )

    assert tools == [{"type": "function", "function": {"name": "lazy_weather"}}]
    assert captured["agent_name"] == "build"
    assert captured["mode"] == AgentMode.TUI


@pytest.mark.asyncio
async def test_tool_resolver_side_request_tools_returns_none_without_tool_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from we0_agent.core.session.tool_resolver import ToolResolver

    async def _unexpected_resolve(**_kwargs):
        raise AssertionError("resolve should not be called without tool history")

    monkeypatch.setattr(ToolResolver, "resolve", _unexpected_resolve)

    tools = await ToolResolver.resolve_side_request_tools(
        session_id="session-1",
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[],
    )

    assert tools is None
