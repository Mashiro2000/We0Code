"""Channel-specific prompt adapters for IM mode."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar, Optional

from we0_agent.common.constants.constants import ChannelSource, Constants
from we0_agent.core.session.prompt_registry import prompts



class ChannelPromptAdapter(ABC):
    """Render channel-specific prompt fragments."""

    SOURCE: ClassVar[ChannelSource]

    @classmethod
    def supports(cls, source: ChannelSource) -> bool:
        return cls.SOURCE == source

    @abstractmethod
    def render(self, **kwargs: Any) -> str:
        raise NotImplementedError


class TelegramPrivatePromptAdapter(ChannelPromptAdapter):
    SOURCE = ChannelSource.TELEGRAM

    def render(self, **kwargs: Any) -> str:
        return "\n\n".join([
            prompts.get(Constants.PromptKeys.WE0_TELEGRAM_CHANNEL),
            prompts.get(Constants.PromptKeys.WE0_PRIVATE_CHAT),
        ])


class TelegramGroupPromptAdapter(ChannelPromptAdapter):
    SOURCE = ChannelSource.TELEGRAM_GROUP

    def render(self, **kwargs: Any) -> str:
        return "\n\n".join([
            prompts.get(Constants.PromptKeys.WE0_TELEGRAM_CHANNEL),
            prompts.get_rendered(
                Constants.PromptKeys.WE0_GROUP_CHAT,
                owner_dm_command=kwargs.get("owner_dm_command", 'we0 dm <userId> "message"'),
                owner_reference=kwargs.get("owner_reference", "your owner"),
            ),
        ])


class ChannelPromptRegistry:
    """Resolve channel adapters without leaking channel logic into builders."""

    _ADAPTERS: ClassVar[tuple[ChannelPromptAdapter, ...]] = (
        TelegramPrivatePromptAdapter(),
        TelegramGroupPromptAdapter(),
    )

    @classmethod
    def resolve(cls, source: ChannelSource) -> Optional[ChannelPromptAdapter]:
        for adapter in cls._ADAPTERS:
            if adapter.supports(source):
                return adapter
        return None

    @classmethod
    def render(cls, source: Optional[ChannelSource], **kwargs: Any) -> Optional[str]:
        if source is None:
            return None
        adapter = cls.resolve(source)
        return adapter.render(**kwargs) if adapter else None
