from __future__ import annotations

from typing import Literal

ActivityStatus = Literal["compacting", "thinking", "processing", "responding", "waiting"]

_STATUS_LABELS: dict[ActivityStatus, str] = {
    "compacting": "Compacting…",
    "thinking": "Thinking…",
    "processing": "Processing…",
    "responding": "Responding…",
    "waiting": "Waiting…",
}

_STATUS_PRIORITY: dict[ActivityStatus, int] = {
    "compacting": 50,
    "thinking": 40,
    "processing": 30,
    "responding": 20,
    "waiting": 10,
}


def resolve_activity_status(*states: ActivityStatus | None) -> ActivityStatus | None:
    candidates = [state for state in states if state is not None]
    if not candidates:
        return None
    return max(candidates, key=lambda state: _STATUS_PRIORITY[state])


def activity_status_label(state: ActivityStatus | None) -> str:
    if state is None:
        return ""
    return _STATUS_LABELS[state]
