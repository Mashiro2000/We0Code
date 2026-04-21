"""Process-level system prompt section cache.

1:1 with Claude Code's ``G_.systemPromptSectionCache`` — a plain Map
that caches computed system prompt sections within a single process.

Key behaviours:
  - ``WF(name, compute)`` → ``cacheBreak: false``: cached after first call
  - ``n99(name, compute)`` → ``cacheBreak: true``: recomputed every call
  - ``uo()`` → clear all cached sections (called on compact / worktree switch)

In CC, ``qJ()`` (getSystemPrompt) registers each section with WF/n99 and
``r99()`` executes them — returning cached values for non-breaking sections.

Usage::

    from we0_agent.core.memory.system_prompt_cache import system_prompt_cache

    # Build memory section (cached after first call within process)
    section = await system_prompt_cache.get_or_compute("memory", build_fn)

    # Clear on compact
    system_prompt_cache.clear()
"""
from __future__ import annotations

from typing import Awaitable, Callable, Dict, Optional

from loguru import logger

# Process-global cache — survives across turns, cleared on compact/worktree
_cache: Dict[str, Optional[str]] = {}


class _SystemPromptSectionCache:
    """Singleton-style cache for system prompt sections.

    1:1 with CC's ``G_.systemPromptSectionCache`` (Map) + ``r99()`` executor.
    """

    def has(self, name: str) -> bool:
        return name in _cache

    def get(self, name: str) -> Optional[str]:
        return _cache.get(name)

    def set(self, name: str, value: Optional[str]) -> None:
        _cache[name] = value

    async def get_or_compute(
        self,
        name: str,
        compute: Callable[[], Awaitable[Optional[str]]],
        *,
        cache_break: bool = False,
    ) -> Optional[str]:
        """Return cached section or compute and cache it.

        1:1 with CC's ``r99()`` logic:
          - ``cache_break=False`` (WF): use cache if present
          - ``cache_break=True`` (n99): always recompute
        """
        if not cache_break and name in _cache:
            return _cache[name]
        value = await compute()
        _cache[name] = value
        return value

    def clear(self) -> None:
        """Clear all cached sections. 1:1 with CC's ``uo()`` → ``Nt_()``.

        Called on compact and worktree switch.
        """
        _cache.clear()
        logger.debug("[SystemPromptCache] cleared")

    def remove(self, name: str) -> None:
        """Remove a single cached section."""
        _cache.pop(name, None)


system_prompt_cache = _SystemPromptSectionCache()
"""Process-global system prompt section cache instance."""
