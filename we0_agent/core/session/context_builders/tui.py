"""TUI-specific context builder."""
from __future__ import annotations

from typing import List, Optional

from loguru import logger

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.session.language_preference import LanguagePreferencePrompt
from we0_agent.core.session.session import Session
from we0_agent.core.memory.prompt_builder import MemoryPromptBuilder
from we0_agent.core.memory.system_prompt_cache import system_prompt_cache
from we0_agent.core.memory.user_context_cache import user_context_cache
from we0_agent.core.team.mailbox import TeamMailbox
from .base import BaseContextBuilder

_CACHE_KEY_MEMORY = "memory"
_CACHE_KEY_MEMORY_PREFIX = "memory_prefix"


def _resolve_memory_dir() -> str:
    """Return the project-level memory directory path.

    CC uses ``~/.claude/projects/<hash>/memory/``.
    We use ``~/.we0claw/projects/<project_id>/memory/``.
    """
    from we0_agent.common.constants.constants import Constants

    return Constants.PathConstants.project_namespace_dir("memory").as_posix()


class TUIContextBuilder(BaseContextBuilder):
    """Pure coding-agent prompt assembly."""

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        parts = [
            self._select_provider_prompt(),
            self._render_env_info(),
            await self._build_team_system_prompt(),
            LanguagePreferencePrompt.render_for_current(),
        ]

        # CC-style auto-memory mechanics section.
        # MEMORY.md entrypoint content is injected separately as a durable
        # user-context prefix; the system section stays mechanics-only.
        memory_section = await self._build_auto_memory_section()
        if memory_section:
            parts.append(memory_section)

        return ["\n\n".join(part for part in parts if part)]

    async def _build_auto_memory_section(self) -> str | None:
        """Build the auto-memory system prompt section if enabled.

        1:1 with CC's ``WF("memory", () => Vi_())`` — uses section cache
        (``cacheBreak: false``), so MEMORY.md is only read once per process.

        Align with the current CC source semantics:
          - ``auto_memory.enabled`` gates whether the memory section exists
          - ``extract_mode`` gates the background extract runner, not the
            main-agent memory prompt. The main agent keeps full save
            instructions in both cases.
        """
        settings = SettingsStore.current()
        if not settings.code.memory.enabled:
            return None

        return await system_prompt_cache.get_or_compute(
            _CACHE_KEY_MEMORY,
            self._compute_memory_section,
            cache_break=False,
        )

    async def build_user_context_prefix(self) -> str | None:
        settings = SettingsStore.current()
        memory_prefix: str | None = None
        if settings.code.memory.enabled:
            memory_prefix = await user_context_cache.get_or_compute(
                self.session_id,
                _CACHE_KEY_MEMORY_PREFIX,
                self._compute_memory_user_context_prefix,
            )
        team_mailbox_prefix = await self._build_teammate_mailbox_prefix()
        parts = [part for part in (memory_prefix, team_mailbox_prefix) if part]
        if not parts:
            return None
        return "\n\n".join(parts)

    async def _compute_memory_section(self) -> str | None:
        """Actually build the memory section (called only on cache miss)."""
        try:
            memory_dir = _resolve_memory_dir()
            return await MemoryPromptBuilder.build(memory_dir)
        except Exception as exc:
            logger.warning("[AutoMemory] failed to build system prompt section: {}", exc)
            return None

    async def _compute_memory_user_context_prefix(self) -> str | None:
        try:
            memory_dir = _resolve_memory_dir()
            return await MemoryPromptBuilder.build_user_context_prefix(memory_dir)
        except Exception as exc:
            logger.warning("[AutoMemory] failed to build durable user-context prefix: {}", exc)
            return None

    async def _build_team_system_prompt(self) -> str | None:
        try:
            return TeamMailbox.system_prompt(self.session_id)
        except Exception as exc:
            logger.warning("[TeamContext] failed to build team system prompt: {}", exc)
            return None

    async def _build_teammate_mailbox_prefix(self) -> str | None:
        try:
            last_user_message = await Session.get_last_user_message(self.session_id)
        except Exception as exc:
            logger.warning("[TeamContext] failed to inspect last user message: {}", exc)
            last_user_message = None

        if last_user_message is not None and last_user_message.variant == "team_message":
            return None

        try:
            return await TeamMailbox.unread_attachment(self.session_id)
        except Exception as exc:
            logger.warning("[TeamContext] failed to build teammate mailbox prefix: {}", exc)
            return None
