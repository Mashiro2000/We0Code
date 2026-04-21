"""Per-session durable user-context cache.

Closer to Claude Code's conversation-duration memoized ``getUserContext()``
than to systemPromptSectionCache:

- values are cached per session
- not recomputed every turn
- cleared on compaction / session close / process restart
"""
from __future__ import annotations

from typing import Awaitable, Callable, Dict, Optional

from loguru import logger

_cache: Dict[str, Dict[str, Optional[str]]] = {}


class _UserContextSectionCache:
    def has(self, session_id: str, name: str) -> bool:
        return name in _cache.get(session_id, {})

    def get(self, session_id: str, name: str) -> Optional[str]:
        return _cache.get(session_id, {}).get(name)

    def set(self, session_id: str, name: str, value: Optional[str]) -> None:
        _cache.setdefault(session_id, {})[name] = value

    async def get_or_compute(
        self,
        session_id: str,
        name: str,
        compute: Callable[[], Awaitable[Optional[str]]],
    ) -> Optional[str]:
        if self.has(session_id, name):
            return self.get(session_id, name)
        value = await compute()
        self.set(session_id, name, value)
        return value

    def clear_session(self, session_id: str) -> None:
        _cache.pop(session_id, None)
        logger.debug("[UserContextCache] cleared session={}", session_id)

    def clear_all(self) -> None:
        _cache.clear()
        logger.debug("[UserContextCache] cleared all")

    def remove(self, session_id: str, name: str) -> None:
        bucket = _cache.get(session_id)
        if bucket is None:
            return
        bucket.pop(name, None)
        if not bucket:
            _cache.pop(session_id, None)


user_context_cache = _UserContextSectionCache()
