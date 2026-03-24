import asyncio
import base64
from collections.abc import Iterator, Mapping
from types import SimpleNamespace
from typing import Literal

import pytest

from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ChatHeadersHookInput,
    ChatHeadersHookOutput,
    ChatParamsHookInput,
    ChatParamsHookOutput,
    ExperimentalChatSystemTransformHookInput,
    ExperimentalChatSystemTransformHookOutput,
    PluginContext,
    SupportsChatHeadersHook,
    SupportsChatParamsHook,
    SupportsExperimentalChatSystemTransformHook,
)
from we0_agent.core.session import llm as llm_module
from we0_agent.core.session.message import MessageModel, UserMessage
from we0_agent.core.session.session import Session


class _EmptyStream:
    def __aiter__(self) -> "_EmptyStream":
        return self

    async def __anext__(self) -> object:
        raise StopAsyncIteration


class _UsageWrapper:
    def __init__(self, payload: Mapping[str, object]) -> None:
        self._payload = dict(payload)

    def model_dump(self) -> dict[str, object]:
        return dict(self._payload)


@pytest.fixture(autouse=True)
def _reset_plugin_manager() -> Iterator[None]:
    PluginManager.reset()
    yield
    PluginManager.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "provider_id",
        "model_id",
        "provider_family",
        "thinking",
        "reasoning_effort",
        "verbosity",
        "expected_key",
        "expected_value",
    ),
    [
        (
            "anthropic-like",
            "claude-sonnet-4-6",
            "anthropic",
            {"type": "enabled", "budget_tokens": 2048},
            None,
            None,
            "thinking",
            {"type": "enabled", "budget_tokens": 2048},
        ),
        (
            "openai-like",
            "gpt-5.4",
            "openai",
            None,
            "high",
            "low",
            "reasoning_effort",
            "high",
        ),
    ],
)
async def test_stream_passes_reasoning_controls_to_litellm(
    monkeypatch: pytest.MonkeyPatch,
    provider_id: str,
    model_id: str,
    provider_family: str,
    thinking: dict[str, object] | None,
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"] | None,
    verbosity: Literal["low", "medium", "high"] | None,
    expected_key: str,
    expected_value: object,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_acompletion(**kwargs: object) -> _EmptyStream:
        captured.update(kwargs)
        return _EmptyStream()

    def _fake_find_model(requested_model_id: str, requested_provider_id: str) -> ModelCard:
        assert requested_model_id == model_id
        assert requested_provider_id == provider_id
        return ModelCard(
            id=model_id,
            name=model_id,
            provider_id=provider_id,
            max_tokens=32000,
            context_window=200000,
        )

    def _fake_get_active_provider(requested_provider_id: str) -> object:
        assert requested_provider_id == provider_id
        return SimpleNamespace(
            family=provider_family,
            api_key="test-key",
            base_url="https://example.test",
        )

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=_fake_find_model,
            get_active_provider=_fake_get_active_provider,
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_: messages)
    monkeypatch.setattr(llm_module.litellm, "acompletion", _fake_acompletion)

    stream_input = llm_module.StreamInput(
        provider_id=provider_id,
        model_id=model_id,
        messages=[{"role": "user", "content": "hi"}],
        session_id="session-1",
        abort=asyncio.Event(),
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        verbosity=verbosity,
    )

    chunks = [chunk async for chunk in llm_module.stream(stream_input)]

    assert chunks == []
    assert captured["model"] == f"{provider_family}/{model_id}"
    assert captured[expected_key] == expected_value

    if provider_family == "anthropic":
        assert captured["extra_headers"] == {
            "anthropic-beta": ",".join(
                [
                    "claude-code-20250219",
                    "interleaved-thinking-2025-05-14",
                    "prompt-caching-scope-2026-01-05",
                    "advanced-tool-use-2025-11-20",
                    "effort-2025-11-24",
                ]
            )
        }
        assert captured["verbosity"] is None
        assert captured["reasoning_effort"] is None
    else:
        assert captured["verbosity"] == "low"
        assert captured["extra_headers"] == {}
        assert captured["thinking"] is None


@pytest.mark.asyncio
async def test_prepare_call_downgrades_tool_references_when_model_lacks_defer_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_find_model(_requested_model_id: str, _requested_provider_id: str) -> ModelCard:
        return ModelCard(
            id="claude-haiku-4-5",
            name="claude-haiku-4-5",
            provider_id="anthropic-like",
            max_tokens=32000,
            context_window=200000,
            features=[],
        )

    def _fake_get_active_provider(_requested_provider_id: str) -> object:
        return SimpleNamespace(
            id="anthropic-like",
            name="Anthropic Like",
            family="anthropic",
            api_key="test-key",
            base_url="https://example.test",
        )

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=_fake_find_model,
            get_active_provider=_fake_get_active_provider,
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_args, **_kwargs: messages)

    prepared = await llm_module._prepare_call(
        llm_module.StreamInput(
            provider_id="anthropic-like",
            model_id="claude-haiku-4-5",
            messages=[
                {
                    "role": "tool",
                    "tool_call_id": "call-1",
                    "content": [
                        {"type": "tool_reference", "tool_name": "Read"},
                        {"type": "tool_reference", "tool_name": "Edit"},
                        {"type": "text", "text": "Fetched deferred tool schema."},
                    ],
                }
            ],
            session_id="session-1",
            abort=asyncio.Event(),
        )
    )

    assert prepared.messages == [
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "content": [
                {"type": "text", "text": "Activated deferred tools: Read, Edit"},
                {"type": "text", "text": "Fetched deferred tool schema."},
            ],
        }
    ]


@pytest.mark.asyncio
async def test_prepare_call_keeps_tool_references_for_supported_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_find_model(_requested_model_id: str, _requested_provider_id: str) -> ModelCard:
        return ModelCard(
            id="claude-sonnet-4-6",
            name="claude-sonnet-4-6",
            provider_id="anthropic-like",
            max_tokens=32000,
            context_window=200000,
            features=["defer_loading"],
        )

    def _fake_get_active_provider(_requested_provider_id: str) -> object:
        return SimpleNamespace(
            id="anthropic-like",
            name="Anthropic Like",
            family="anthropic",
            api_key="test-key",
            base_url="https://example.test",
        )

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=_fake_find_model,
            get_active_provider=_fake_get_active_provider,
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_args, **_kwargs: messages)

    original_messages = [
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "content": [
                {"type": "tool_reference", "tool_name": "Read"},
                {"type": "text", "text": "Fetched deferred tool schema."},
            ],
        }
    ]
    prepared = await llm_module._prepare_call(
        llm_module.StreamInput(
            provider_id="anthropic-like",
            model_id="claude-sonnet-4-6",
            messages=original_messages,
            session_id="session-1",
            abort=asyncio.Event(),
        )
    )

    assert prepared.messages == original_messages


@pytest.mark.asyncio
async def test_stream_applies_opencode_runtime_chat_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_acompletion(**kwargs: object) -> _EmptyStream:
        captured.update(kwargs)
        return _EmptyStream()

    def _fake_find_model(requested_model_id: str, requested_provider_id: str) -> ModelCard:
        assert requested_model_id == "claude-sonnet-4-6"
        assert requested_provider_id == "anthropic-like"
        return ModelCard(
            id=requested_model_id,
            name=requested_model_id,
            provider_id=requested_provider_id,
            max_tokens=32000,
            context_window=200000,
        )

    def _fake_get_active_provider(requested_provider_id: str) -> object:
        assert requested_provider_id == "anthropic-like"
        return SimpleNamespace(
            id="anthropic-like",
            name="Anthropic Like",
            family="anthropic",
            api_key="test-key",
            base_url="https://example.test",
        )

    class _Plugin(
        SupportsExperimentalChatSystemTransformHook,
        SupportsChatParamsHook,
        SupportsChatHeadersHook,
    ):
        async def experimental_chat_system_transform(
            self,
            input: ExperimentalChatSystemTransformHookInput,
            output: ExperimentalChatSystemTransformHookOutput,
        ) -> None:
            assert input.sessionID == "session-1"
            assert input.model.providerID == "anthropic-like"
            output.system.append("plugin system")

        async def chat_params(
            self,
            input: ChatParamsHookInput,
            output: ChatParamsHookOutput,
        ) -> None:
            assert input.message.id == "user-1"
            assert input.message.sessionID == "session-1"
            output.temperature = 0.7
            output.topP = 0.8
            output.options["trace_id"] = "runtime-plugin"

        async def chat_headers(
            self,
            input: ChatHeadersHookInput,
            output: ChatHeadersHookOutput,
        ) -> None:
            assert input.provider.info["family"] == "anthropic"
            output.headers["x-opencode-plugin"] = "enabled"

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    PluginManager.register(_plugin, name="runtime-plugin")

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=_fake_find_model,
            get_active_provider=_fake_get_active_provider,
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_: messages)
    monkeypatch.setattr(llm_module.litellm, "acompletion", _fake_acompletion)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        system=["base system"],
        messages=[{"role": "user", "content": "hi"}],
        session_id="session-1",
        user_message=UserMessage(
            id="user-1",
            session_id="session-1",
            agent="build",
            model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
        ),
        agent="build",
        abort=asyncio.Event(),
        temperature=0.2,
    )

    chunks = [chunk async for chunk in llm_module.stream(stream_input)]

    assert chunks == []
    assert captured["temperature"] == 0.7
    assert captured["top_p"] == 0.8
    assert captured["extra_body"] == {"trace_id": "runtime-plugin"}
    assert captured["extra_headers"] == {
        "anthropic-beta": ",".join(
            [
                "claude-code-20250219",
                "interleaved-thinking-2025-05-14",
                "prompt-caching-scope-2026-01-05",
                "advanced-tool-use-2025-11-20",
                "effort-2025-11-24",
            ]
        ),
        "x-opencode-plugin": "enabled",
    }
    assert captured["messages"] == [
        {"role": "system", "content": "base system"},
        {"role": "system", "content": "plugin system"},
        {"role": "user", "content": "hi"},
    ]


@pytest.mark.asyncio
async def test_stream_omits_tool_choice_when_no_tools_are_provided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_acompletion(**kwargs: object) -> _EmptyStream:
        captured.update(kwargs)
        return _EmptyStream()

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=lambda *_args, **_kwargs: ModelCard(
                id="claude-sonnet-4-6",
                name="claude-sonnet-4-6",
                provider_id="anthropic-like",
                max_tokens=32000,
                context_window=200000,
            ),
            get_active_provider=lambda *_args, **_kwargs: SimpleNamespace(
                family="anthropic",
                api_key="test-key",
                base_url="https://example.test",
            ),
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_: messages)
    monkeypatch.setattr(llm_module.litellm, "acompletion", _fake_acompletion)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[{"role": "user", "content": "hi"}],
        session_id="session-1",
        abort=asyncio.Event(),
    )

    _ = [chunk async for chunk in llm_module.stream(stream_input)]

    assert "tools" not in captured
    assert "tool_choice" not in captured


@pytest.mark.asyncio
async def test_stream_preserves_explicit_empty_tools_without_tool_choice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_acompletion(**kwargs: object) -> _EmptyStream:
        captured.update(kwargs)
        return _EmptyStream()

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=lambda *_args, **_kwargs: ModelCard(
                id="claude-sonnet-4-6",
                name="claude-sonnet-4-6",
                provider_id="anthropic-like",
                max_tokens=32000,
                context_window=200000,
            ),
            get_active_provider=lambda *_args, **_kwargs: SimpleNamespace(
                family="anthropic",
                api_key="test-key",
                base_url="https://example.test",
            ),
        ),
    )
    monkeypatch.setattr(llm_module, "transform_message", lambda messages, *_: messages)
    monkeypatch.setattr(llm_module.litellm, "acompletion", _fake_acompletion)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[{"role": "user", "content": "hi"}],
        session_id="session-1",
        abort=asyncio.Event(),
        tools=[],
    )

    _ = [chunk async for chunk in llm_module.stream(stream_input)]

    assert captured["tools"] == []
    assert "tool_choice" not in captured
@pytest.mark.asyncio
async def test_full_stream_emits_reasoning_start_from_thinking_blocks_before_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_stream(_stream_input: llm_module.StreamInput):
        yield SimpleNamespace(
            id="chunk-1",
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        reasoning_content=None,
                        thinking_blocks=[{"type": "thinking"}],
                        content=None,
                        tool_calls=None,
                    ),
                    finish_reason=None,
                )
            ],
            provider_specific_fields=None,
            usage=None,
        )
        yield SimpleNamespace(
            id="chunk-2",
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        reasoning_content=None,
                        thinking_blocks=None,
                        content="Hello",
                        tool_calls=None,
                    ),
                    finish_reason="stop",
                )
            ],
            provider_specific_fields=None,
            usage=None,
        )

    monkeypatch.setattr(llm_module, "stream", _fake_stream)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[],
        session_id="session-1",
        abort=asyncio.Event(),
    )

    events = [event async for event in llm_module.full_stream(stream_input)]
    event_types = [event.type for event in events]

    assert event_types[:6] == [
        "start",
        "start-step",
        "reasoning-start",
        "reasoning-end",
        "text-start",
        "text-delta",
    ]


@pytest.mark.asyncio
async def test_full_stream_uses_thinking_blocks_text_when_reasoning_content_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_stream(_stream_input: llm_module.StreamInput):
        yield SimpleNamespace(
            id="chunk-1",
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        reasoning_content=None,
                        thinking_blocks=[{"type": "thinking", "thinking": "Step 1"}],
                        content=None,
                        tool_calls=None,
                    ),
                    finish_reason="stop",
                )
            ],
            provider_specific_fields=None,
            usage=None,
        )

    monkeypatch.setattr(llm_module, "stream", _fake_stream)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[],
        session_id="session-1",
        abort=asyncio.Event(),
    )

    events = [event async for event in llm_module.full_stream(stream_input)]
    reasoning_deltas = [
        event.text for event in events
        if isinstance(event, llm_module.EventReasoningDelta)
    ]

    assert reasoning_deltas == ["Step 1"]


@pytest.mark.asyncio
async def test_full_stream_reads_provider_metadata_from_delta_and_final_usage_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    final_usage = {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }

    async def _fake_stream(_stream_input: llm_module.StreamInput):
        yield SimpleNamespace(
            id="chunk-1",
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        reasoning_content=None,
                        thinking_blocks=None,
                        content="Hello",
                        tool_calls=None,
                        provider_specific_fields={"citation": {"title": "source"}},
                    ),
                    finish_reason="stop",
                )
            ],
            provider_specific_fields=None,
            usage=None,
        )
        yield SimpleNamespace(
            id="chunk-1",
            choices=[],
            provider_specific_fields=None,
            usage=_UsageWrapper(final_usage),
        )

    monkeypatch.setattr(llm_module, "stream", _fake_stream)

    stream_input = llm_module.StreamInput(
        provider_id="openai-like",
        model_id="gpt-5.4",
        messages=[],
        session_id="session-1",
        abort=asyncio.Event(),
    )

    events = [event async for event in llm_module.full_stream(stream_input)]

    text_start = next(event for event in events if isinstance(event, llm_module.EventTextStart))
    finish_step = next(event for event in events if isinstance(event, llm_module.EventFinishStep))
    finish = next(event for event in events if isinstance(event, llm_module.EventFinish))

    assert text_start.provider_metadata == {"citation": {"title": "source"}}
    assert finish_step.usage is None
    assert finish.total_usage == final_usage


@pytest.mark.asyncio
async def test_full_stream_emits_error_for_invalid_streamed_tool_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_stream(_stream_input: llm_module.StreamInput):
        yield SimpleNamespace(
            id="chunk-1",
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        reasoning_content=None,
                        thinking_blocks=None,
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                index=0,
                                id="call-1",
                                function=SimpleNamespace(name="weather", arguments='{"city":'),
                            )
                        ],
                        provider_specific_fields=None,
                    ),
                    finish_reason="tool_calls",
                )
            ],
            provider_specific_fields=None,
            usage=None,
        )

    monkeypatch.setattr(llm_module, "stream", _fake_stream)

    stream_input = llm_module.StreamInput(
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        messages=[],
        session_id="session-1",
        abort=asyncio.Event(),
    )

    events = [event async for event in llm_module.full_stream(stream_input)]
    event_types = [event.type for event in events]
    error_event = next(event for event in events if isinstance(event, llm_module.EventError))

    assert "tool-call" not in event_types
    assert event_types[-1] == "error"
    assert "Invalid streamed tool input" in str(error_event.error)


@pytest.mark.asyncio
async def test_completion_full_applies_stream_routing_and_returns_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_acompletion(**kwargs: object) -> object:
        captured.update(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="done",
                        provider_specific_fields={"anthropic": {"cacheCreationInputTokens": 8}},
                    )
                )
            ],
            usage=_UsageWrapper(
                {
                    "prompt_tokens": 40,
                    "completion_tokens": 12,
                    "total_tokens": 52,
                }
            ),
            provider_specific_fields=None,
        )

    def _fake_find_model(requested_model_id: str, requested_provider_id: str) -> ModelCard:
        assert requested_model_id == "claude-sonnet-4-6"
        assert requested_provider_id == "anthropic-like"
        return ModelCard(
            id=requested_model_id,
            name=requested_model_id,
            provider_id=requested_provider_id,
            max_tokens=32000,
            context_window=200000,
        )

    def _fake_get_active_provider(requested_provider_id: str) -> object:
        assert requested_provider_id == "anthropic-like"
        return SimpleNamespace(
            family="anthropic",
            api_key="test-key",
            base_url="https://example.test",
        )

    class _Plugin(SupportsChatParamsHook, SupportsChatHeadersHook):
        async def chat_params(self, input: ChatParamsHookInput, output: ChatParamsHookOutput) -> None:
            assert input.sessionID == "completion-1"
            assert input.agent == "memory"
            output.temperature = 0.5
            output.topP = 0.75
            output.options["trace_id"] = "completion-trace"

        async def chat_headers(self, input: ChatHeadersHookInput, output: ChatHeadersHookOutput) -> None:
            assert input.provider.info["family"] == "anthropic"
            output.headers["x-plugin-header"] = "enabled"

    async def _plugin(_ctx: PluginContext) -> _Plugin:
        return _Plugin()

    PluginManager.register(_plugin, name="test-plugin")

    monkeypatch.setattr(
        llm_module,
        "model_card_manager",
        SimpleNamespace(
            find_model=_fake_find_model,
            get_active_provider=_fake_get_active_provider,
        ),
    )
    monkeypatch.setattr(
        llm_module,
        "transform_message",
        lambda messages, *_: messages + [{"role": "system", "content": "transformed"}],
    )
    monkeypatch.setattr(llm_module.litellm, "acompletion", _fake_acompletion)

    result = await llm_module.completion_full(
        llm_module.CompletionInput(
            provider_id="anthropic-like",
            model_id="claude-sonnet-4-6",
            session_id="completion-1",
            agent="memory",
            messages=[{"role": "user", "content": "hi"}],
            system=["You are concise."],
            temperature=0.2,
        )
    )

    assert result.text == "done"
    assert result.usage == {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52}
    assert result.provider_metadata == {"anthropic": {"cacheCreationInputTokens": 8}}
    assert captured["model"] == "anthropic/claude-sonnet-4-6"
    assert captured["messages"] == [
        {"role": "system", "content": "You are concise."},
        {"role": "user", "content": "hi"},
        {"role": "system", "content": "transformed"},
    ]
    assert captured["temperature"] == 0.5
    assert captured["max_tokens"] is None
    assert captured["top_p"] == 0.75
    assert captured["extra_body"] == {"trace_id": "completion-trace"}
    assert captured["extra_headers"] == {
        "anthropic-beta": ",".join(
            [
                "claude-code-20250219",
                "interleaved-thinking-2025-05-14",
                "prompt-caching-scope-2026-01-05",
                "advanced-tool-use-2025-11-20",
                "effort-2025-11-24",
            ]
        ),
        "x-plugin-header": "enabled",
    }
    assert captured["stream"] is False

def test_session_get_usage_supports_openai_snake_case_reasoning_and_cached_tokens() -> None:
    result = Session.get_usage(
        model=None,
        usage={
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 20},
            "completion_tokens_details": {"reasoning_tokens": 7, "text_tokens": 23},
        },
    )

    tokens = result["tokens"]
    assert tokens.total == 150
    assert tokens.input == 100
    assert tokens.output == 23
    assert tokens.reasoning == 7
    assert tokens.cache.read == 20
    assert tokens.cache.write == 0


def test_session_get_usage_supports_anthropic_cache_creation_tokens_from_usage() -> None:
    result = Session.get_usage(
        model=None,
        usage={
            "prompt_tokens": 125,
            "completion_tokens": 40,
            "total_tokens": 165,
            "cache_read_input_tokens": 20,
            "cache_creation_input_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 20, "cache_creation_tokens": 5},
            "completion_tokens_details": {"reasoning_tokens": 10, "text_tokens": 30},
        },
    )

    tokens = result["tokens"]
    assert tokens.total == 165
    assert tokens.input == 100
    assert tokens.output == 30
    assert tokens.reasoning == 10
    assert tokens.cache.read == 20
    assert tokens.cache.write == 5
