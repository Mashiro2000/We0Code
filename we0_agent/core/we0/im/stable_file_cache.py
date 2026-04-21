"""Session-scoped cache for IM stable file snapshots.

This cache is intentionally separate from ``user_context_cache``:

- ``user_context_cache`` is used by durable user-side prefixes such as
  ``MEMORY.md`` and may be invalidated for memory-specific reasons.
- IM stable file snapshots must remain frozen for the lifetime of the
  session and only refresh on compaction, session close, or process restart.
"""
from __future__ import annotations

from typing import Awaitable, Callable, Dict, TypeVar, cast

from loguru import logger

T = TypeVar("T")

_cache: Dict[str, Dict[str, object]] = {}


class _IMStableFileCache:
    def has(self, session_id: str, name: str) -> bool:
        return name in _cache.get(session_id, {})

    def get(self, session_id: str, name: str) -> object | None:
        return _cache.get(session_id, {}).get(name)

    def set(self, session_id: str, name: str, value: object | None) -> None:
        _cache.setdefault(session_id, {})[name] = value

    async def get_or_compute(
        self,
        session_id: str,
        name: str,
        compute: Callable[[], Awaitable[T]],
    ) -> T:
        if self.has(session_id, name):
            return cast(T, self.get(session_id, name))
        value = await compute()
        self.set(session_id, name, value)
        return value

    def clear_session(self, session_id: str) -> None:
        _cache.pop(session_id, None)
        logger.debug("[IMStableFileCache] cleared session={}", session_id)

    def clear_all(self) -> None:
        _cache.clear()
        logger.debug("[IMStableFileCache] cleared all")


im_stable_file_cache = _IMStableFileCache()
