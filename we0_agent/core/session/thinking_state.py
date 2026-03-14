from __future__ import annotations

_thinking_enabled: bool = False


def set_thinking_enabled(enabled: bool) -> None:
    global _thinking_enabled
    _thinking_enabled = bool(enabled)


def get_thinking_enabled() -> bool:
    return _thinking_enabled


def toggle_thinking_enabled() -> bool:
    enabled = not _thinking_enabled
    set_thinking_enabled(enabled)
    return enabled
