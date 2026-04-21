from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from we0_agent.core.we0.im.base import BaseIMChannel

IMChannelFactory = Callable[[BaseModel | dict[str, Any]], BaseIMChannel]


class IMChannelRegistry:
    """Small factory registry for optional IM adapters."""

    _factories: dict[str, IMChannelFactory] = {}

    @classmethod
    def register(cls, platform: str, factory: IMChannelFactory) -> None:
        key = platform.strip().lower()
        if not key:
            raise ValueError("IM platform name cannot be empty")
        cls._factories[key] = factory

    @classmethod
    def create(
            cls,
            platform: str,
            config: BaseModel | dict[str, Any],
    ) -> BaseIMChannel:
        key = platform.strip().lower()
        factory = cls._factories.get(key)
        if factory is None:
            known = ", ".join(sorted(cls._factories)) or "<none>"
            raise KeyError(f"Unknown IM platform: {platform}. Known platforms: {known}")
        return factory(config)

    @classmethod
    def platforms(cls) -> tuple[str, ...]:
        return tuple(sorted(cls._factories))
