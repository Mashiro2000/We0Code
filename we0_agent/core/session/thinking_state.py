from __future__ import annotations

from os import PathLike
from typing import ClassVar

from we0_agent.common.settings.settings import SettingsStore


class ThinkingStateStore:
    _cache: ClassVar[dict[str, bool]] = {}

    @staticmethod
    def _cache_key(project_root: str | PathLike[str] | None = None) -> str:
        return str(SettingsStore.resolve_settings_path(project_root))

    @staticmethod
    def clear_cache() -> None:
        ThinkingStateStore._cache.clear()

    @staticmethod
    def set_enabled(
            enabled: bool,
            *,
            project_root: str | PathLike[str] | None = None,
            persist: bool = False,
    ) -> None:
        normalized = bool(enabled)
        ThinkingStateStore._cache[ThinkingStateStore._cache_key(project_root)] = normalized
        if persist:
            SettingsStore.set_chat_reasoning_enabled(normalized, project_root=project_root)

    @staticmethod
    def get_enabled(
            project_root: str | PathLike[str] | None = None,
    ) -> bool:
        key = ThinkingStateStore._cache_key(project_root)
        if key not in ThinkingStateStore._cache:
            settings = (
                SettingsStore.current()
                if project_root is None
                else SettingsStore.current(project_root)
            )
            ThinkingStateStore._cache[key] = bool(settings.common.chat.reasoning.enabled)
        return ThinkingStateStore._cache[key]

    @staticmethod
    def toggle_enabled(
            *,
            project_root: str | PathLike[str] | None = None,
            persist: bool = False,
    ) -> bool:
        enabled = not ThinkingStateStore.get_enabled(project_root)
        ThinkingStateStore.set_enabled(enabled, project_root=project_root, persist=persist)
        return enabled


def clear_thinking_state_cache() -> None:
    ThinkingStateStore.clear_cache()


def set_thinking_enabled(
        enabled: bool,
        *,
        project_root: str | PathLike[str] | None = None,
        persist: bool = False,
) -> None:
    ThinkingStateStore.set_enabled(enabled, project_root=project_root, persist=persist)


def get_thinking_enabled(
        project_root: str | PathLike[str] | None = None,
) -> bool:
    return ThinkingStateStore.get_enabled(project_root)


def toggle_thinking_enabled(
        *,
        project_root: str | PathLike[str] | None = None,
        persist: bool = False,
) -> bool:
    return ThinkingStateStore.toggle_enabled(project_root=project_root, persist=persist)
