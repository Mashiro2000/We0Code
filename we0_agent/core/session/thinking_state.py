from __future__ import annotations

from we0_agent.common.settings.settings import SettingsStore

_thinking_enabled: bool | None = None


def set_thinking_enabled(enabled: bool, *, persist: bool = False) -> None:
    global _thinking_enabled
    _thinking_enabled = bool(enabled)
    if persist:
        SettingsStore.set_model_reasoning_enabled(_thinking_enabled)


def get_thinking_enabled() -> bool:
    global _thinking_enabled
    if _thinking_enabled is None:
        _thinking_enabled = bool(SettingsStore.current().model.reasoning.enabled)
    return _thinking_enabled


def toggle_thinking_enabled(*, persist: bool = False) -> bool:
    enabled = not get_thinking_enabled()
    set_thinking_enabled(enabled, persist=persist)
    return enabled
