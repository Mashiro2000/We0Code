from __future__ import annotations

import we0_agent.core.session.context_builders.channels as channel_module

from we0_agent.common.constants.constants import ChannelSource
from we0_agent.core.session.context_builders.channels import ChannelPromptRegistry


def test_channel_prompt_registry_renders_private_telegram(monkeypatch) -> None:
    monkeypatch.setattr(channel_module.prompts, "get", lambda key: key)

    rendered = ChannelPromptRegistry.render(ChannelSource.TELEGRAM)

    assert rendered is not None
    assert "alma.telegram_channel" in rendered
    assert "alma.private_chat" in rendered


def test_channel_prompt_registry_renders_group_telegram(monkeypatch) -> None:
    monkeypatch.setattr(channel_module.prompts, "get", lambda key: key)

    rendered = ChannelPromptRegistry.render(ChannelSource.TELEGRAM_GROUP)

    assert rendered is not None
    assert "alma.telegram_channel" in rendered
    assert "alma.group_chat" in rendered
