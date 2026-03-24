from __future__ import annotations

from typing import Any

from we0_agent.core.session.message import (
    Tokens,
    ToolState,
    ToolStateCompleted,
    ToolStateError,
    ToolStateRunning,
)


class TokenUsageReader:
    @staticmethod
    def score(tokens: Tokens | None) -> int:
        if tokens is None:
            return 0

        total = tokens.total
        if isinstance(total, (int, float)) and total > 0:
            return int(total)

        return max(
            int(tokens.input or 0)
            + int(tokens.output or 0)
            + int(tokens.reasoning or 0)
            + int(tokens.cache.read or 0)
            + int(tokens.cache.write or 0),
            0,
        )

    @staticmethod
    def visible_total(tokens: Tokens | None) -> int:
        if tokens is None:
            return 0

        cache_read = int(tokens.cache.read or 0)
        cache_write = int(tokens.cache.write or 0)
        total = tokens.total
        if isinstance(total, (int, float)) and total > 0:
            reduced = int(total) - cache_read
            if reduced > 0:
                return reduced
            return int(total)

        reduced = (
                int(tokens.input or 0)
                + int(tokens.output or 0)
                + int(tokens.reasoning or 0)
                + cache_write
        )
        if reduced > 0:
            return reduced
        return 0

    @staticmethod
    def response_total(tokens: Tokens | None) -> int:
        if tokens is None:
            return 0
        return int(tokens.output or 0) + int(tokens.reasoning or 0)

    @staticmethod
    def is_cache_cold(tokens: Tokens | None) -> bool:
        if tokens is None:
            return False

        cache_write = int(tokens.cache.write or 0)
        total = int(tokens.input or 0) + int(tokens.cache.read or 0) + cache_write
        if total == 0:
            return False
        return (cache_write / total) > 0.5


class ToolStateReader:
    @staticmethod
    def input_dict(state: ToolState) -> dict[str, Any]:
        return dict(state.input or {})

    @staticmethod
    def metadata_dict(state: ToolState) -> dict[str, Any]:
        if isinstance(state, ToolStateCompleted):
            return dict(state.metadata)
        if isinstance(state, (ToolStateRunning, ToolStateError)):
            return dict(state.metadata or {})
        return {}

    @staticmethod
    def is_completed(state: ToolState) -> bool:
        return isinstance(state, ToolStateCompleted)
