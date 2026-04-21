"""Centralized prompt registry — single source of truth for all prompt strings.

Usage:

    from we0_agent.core.session.prompt_registry import prompts

    # Register (module-level, at import time)
    prompts.register("core.anthropic", "You are We0 ...")

    # Retrieve raw
    text = prompts.get("core.anthropic")

    # Retrieve with variable interpolation
    text = prompts.get_rendered("env.info", model_id="claude-4", platform="macOS")
"""

from __future__ import annotations

from typing import Dict, Optional


class Permissive(dict):
    """Dict subclass that returns ``{key}`` for missing keys so
    ``str.format_map`` never raises on unreferenced placeholders."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class PromptRegistry:
    """Module-level singleton that holds all prompt templates.

    Prompts are plain strings, optionally containing ``{variable}`` placeholders
    that are expanded by :meth:`get_rendered`.

    The registry auto-initializes on first ``get()`` call, so consumers
    never need to worry about import ordering or manual bootstrap.
    """

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}
        self._initialized: bool = False

    # ------------------------------------------------------------------
    # Auto-init
    # ------------------------------------------------------------------

    def _ensure_initialized(self) -> None:
        """Lazily call ``register_all_prompts()`` on first read access."""
        if self._initialized:
            return
        self._initialized = True
        from we0_agent.core.session.prompts.register import register_all_prompts
        register_all_prompts()

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def register(self, key: str, template: str) -> None:
        """Register a prompt template under *key* (dot-separated namespace).

        Overwrites silently if the key already exists — this allows hot-reload
        or test overrides without ceremony.
        """
        self._store[key] = template

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, key: str) -> str:
        """Return the raw template string.  Raises ``KeyError`` if missing."""
        self._ensure_initialized()
        return self._store[key]

    def get_optional(self, key: str) -> Optional[str]:
        """Return the raw template string, or ``None`` if not registered."""
        self._ensure_initialized()
        return self._store.get(key)

    def get_rendered(self, key: str, **kwargs: object) -> str:  # noqa: ANN401
        """Return the template with ``{placeholders}`` filled in.

        Uses :meth:`str.format_map` so only referenced keys need to be
        supplied — unused placeholders are left as-is via a permissive
        default dict.
        """
        self._ensure_initialized()
        template = self._store[key]
        if not kwargs:
            return template
        return template.format_map(Permissive(kwargs))

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def keys(self) -> list[str]:
        """List all registered prompt keys (sorted)."""
        self._ensure_initialized()
        return sorted(self._store)

    def __contains__(self, key: str) -> bool:
        self._ensure_initialized()
        return key in self._store

    def __len__(self) -> int:
        self._ensure_initialized()
        return len(self._store)

    def __repr__(self) -> str:
        return f"PromptRegistry({len(self._store)} prompts)"


# ======================================================================
# Module-level singleton
# ======================================================================

prompts = PromptRegistry()
