from __future__ import annotations

from types import SimpleNamespace

import pytest

from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.session import Session
from we0_agent.core.session.session_config import SessionConfig, SessionConfigResolver


@pytest.mark.asyncio
async def test_session_config_resolver_uses_project_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback_model = MessageModel(
        provider_id="zenmux",
        model_id="claude-sonnet-4-6",
    )

    monkeypatch.setattr(
        SessionConfigResolver,
        "_defaults_for_project",
        staticmethod(lambda **_kwargs: SessionConfig(
            model=fallback_model,
            thinking_enabled=True,
            permission_mode="bypass",
            reasoning_visibility="hide",
            usage_updates="off",
        )),
    )

    resolved = await SessionConfigResolver.resolve()

    assert resolved.model == fallback_model
    assert resolved.thinking_enabled is True
    assert resolved.permission_mode == "bypass"
    assert resolved.reasoning_visibility == "hide"
    assert resolved.usage_updates == "off"


@pytest.mark.asyncio
async def test_get_config_reads_project_defaults_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback_model = MessageModel(provider_id="openai", model_id="gpt-5-mini")

    async def _fake_get(_session_id: str):
        return SimpleNamespace(directory="/tmp/project")

    monkeypatch.setattr(Session, "get", _fake_get)
    monkeypatch.setattr(
        SessionConfigResolver,
        "_defaults_for_project",
        staticmethod(lambda **_kwargs: SessionConfig(
            model=fallback_model,
            thinking_enabled=False,
            permission_mode="ask",
            reasoning_visibility="show",
            usage_updates="on",
        )),
    )

    config = await Session.get_config("session-1")

    assert config.model == fallback_model
    assert config.thinking_enabled is False
    assert config.permission_mode == "ask"
    assert config.reasoning_visibility == "show"
    assert config.usage_updates == "on"
