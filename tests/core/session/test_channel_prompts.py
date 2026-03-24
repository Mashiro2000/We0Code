from we0_agent.common.constants.constants import ChannelSource
from we0_agent.core.session.context_builders.channels import ChannelPromptRegistry


def test_telegram_private_prompt_only_claims_supported_native_capabilities() -> None:
    prompt = ChannelPromptRegistry.render(ChannelSource.TELEGRAM)

    assert prompt is not None
    assert "MESSAGE LINKS" in prompt
    assert "DIRECT MESSAGES" in prompt
    assert "EMOJI REACTIONS" in prompt
    assert "STICKERS" in prompt
    assert "Use the Chat ID and Message ID from the IM Context block." in prompt
    assert "TTS" not in prompt
    assert "PRIVATE CHAT FOCUS" in prompt


def test_telegram_group_prompt_keeps_group_rules_honest() -> None:
    prompt = ChannelPromptRegistry.render(ChannelSource.TELEGRAM_GROUP)

    assert prompt is not None
    assert "PRIVACY FIREWALL" in prompt
    assert "GROUP CHAT AWARENESS" in prompt
    assert "alma group leave <chatId>" in prompt
    assert "alma group pin <chatId> <messageId>" in prompt
    assert "alma group unpin <chatId> [messageId]" in prompt
    assert "alma msg react <chatId> <messageId> <emoji>" in prompt
    assert 'alma dm <userId> "message"' in prompt
    assert "alma group history <chatId> [limit]" in prompt
    assert "alma group context <chatId>" in prompt
    assert "alma group search <keyword>" in prompt
    assert 'alma group rules add <chatId> "the rule"' in prompt
    assert "PEOPLE OBSERVATION" in prompt
    assert "Each chat context is a sealed room" in prompt
    assert "PRIVATE ESCALATION" not in prompt
