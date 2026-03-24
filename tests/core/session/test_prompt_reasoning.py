from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from we0_agent.core.session.helper.loop_helper import resolve_stream_reasoning_options
from we0_agent.core.session.thinking_state import set_thinking_enabled


@pytest.fixture(autouse=True)
def _reset_thinking_state() -> Iterator[None]:
    set_thinking_enabled(False)
    yield
    set_thinking_enabled(False)


@pytest.mark.asyncio
async def test_resolve_stream_reasoning_options_defaults_to_no_thinking_when_toggle_is_off(monkeypatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.tool_resolver.ToolResolver.get_provider_family",
        lambda provider_id: "anthropic" if provider_id == "anthropic-like" else None,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.SettingsStore.current",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                reasoning=SimpleNamespace(
                    budget_tokens=2048,
                    reasoning_effort=None,
                    verbosity=None,
                )
            )
        ),
    )

    resolved = await resolve_stream_reasoning_options(agent=None, provider_id="anthropic-like")

    assert resolved == {}


@pytest.mark.asyncio
async def test_resolve_stream_reasoning_options_enables_anthropic_thinking_when_toggle_is_on(monkeypatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.tool_resolver.ToolResolver.get_provider_family",
        lambda provider_id: "anthropic" if provider_id == "anthropic-like" else None,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.SettingsStore.current",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                reasoning=SimpleNamespace(
                    budget_tokens=4096,
                    reasoning_effort=None,
                    verbosity=None,
                )
            )
        ),
    )
    set_thinking_enabled(True)

    resolved = await resolve_stream_reasoning_options(agent=None, provider_id="anthropic-like")

    assert resolved == {
        "thinking": {
            "type": "enabled",
            "budget_tokens": 4096,
        }
    }


@pytest.mark.asyncio
async def test_resolve_stream_reasoning_options_prefers_agent_overrides(monkeypatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.tool_resolver.ToolResolver.get_provider_family",
        lambda _provider_id: "anthropic",
    )
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.SettingsStore.current",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                reasoning=SimpleNamespace(
                    budget_tokens=2048,
                    reasoning_effort="medium",
                    verbosity="low",
                )
            )
        ),
    )

    resolved = await resolve_stream_reasoning_options(
        agent=SimpleNamespace(
            options={
                "thinking": {"type": "enabled", "budget_tokens": 4096},
                "verbosity": "high",
            }
        ),
        provider_id="anthropic-like",
    )

    assert resolved == {
        "thinking": {"type": "enabled", "budget_tokens": 4096},
        "verbosity": "high",
    }


@pytest.mark.asyncio
async def test_resolve_stream_reasoning_options_uses_settings_for_openai_style_reasoning(monkeypatch) -> None:
    monkeypatch.setattr(
        "we0_agent.core.session.tool_resolver.ToolResolver.get_provider_family",
        lambda _provider_id: "openai",
    )
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.SettingsStore.current",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(
                reasoning=SimpleNamespace(
                    budget_tokens=2048,
                    reasoning_effort="high",
                    verbosity="medium",
                )
            )
        ),
    )
    set_thinking_enabled(True)

    resolved = await resolve_stream_reasoning_options(agent=None, provider_id="openai")

    assert resolved == {
        "reasoning_effort": "high",
        "verbosity": "medium",
    }
