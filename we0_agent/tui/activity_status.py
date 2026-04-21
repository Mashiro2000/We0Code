from __future__ import annotations

import time
from typing import Literal

ActivityStatus = Literal["compacting", "processing", "responding"]
ActivityTokenDirection = Literal["input", "output"]

ACTIVITY_STATUS_INTERRUPT_HINT = "esc to interrupt"

_STATUS_LABELS: dict[ActivityStatus, str] = {
    "compacting": "Compacting…",
    "processing": "Processing…",
    "responding": "Responding…",
}

_STATUS_PRIORITY: dict[ActivityStatus, int] = {
    "compacting": 50,
    "processing": 40,
    "responding": 30,
}

_ACTIVITY_FRAMES = ("·", "✢", "✶", "✽", "✶", "✢", "·")


def resolve_activity_status(*states: ActivityStatus | None) -> ActivityStatus | None:
    candidates = [state for state in states if state is not None]
    if not candidates:
        return None
    return max(candidates, key=lambda state: _STATUS_PRIORITY[state])


def task_aware_activity_status(
        state: ActivityStatus | None,
        *,
        has_task_summary: bool = False,
) -> ActivityStatus | None:
    if not has_task_summary:
        return state
    return resolve_activity_status(state, "processing")


def activity_status_label(state: ActivityStatus | None) -> str:
    if state is None:
        return ""
    return _STATUS_LABELS[state]


def format_activity_duration(seconds: float | int) -> str:
    total_seconds = max(int(seconds), 0)
    if total_seconds < 60:
        return f"{total_seconds}s"

    days, rem = divmod(total_seconds, 86_400)
    hours, rem = divmod(rem, 3_600)
    minutes, secs = divmod(rem, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        return " ".join(parts)

    if hours:
        parts.append(f"{hours}h")
        if minutes:
            parts.append(f"{minutes}m")
        return " ".join(parts)

    parts.append(f"{minutes}m")
    if secs:
        parts.append(f"{secs}s")
    return " ".join(parts)


def format_activity_detail(
        elapsed_seconds: float | int,
        *,
        token_direction: ActivityTokenDirection | None = None,
        token_count: int | None = None,
) -> str:
    detail = format_activity_duration(elapsed_seconds)
    if token_direction is None or token_count is None or token_count <= 0:
        return detail
    arrow = "↑" if token_direction == "input" else "↓"
    return f"{detail} · {arrow} {token_count} tokens"


def activity_status_frame(*, now: float | None = None, speed: float = 8.0) -> str:
    current = time.monotonic() if now is None else now
    return _ACTIVITY_FRAMES[int(current * speed) % len(_ACTIVITY_FRAMES)]


def format_activity_status_detail(
        elapsed_seconds: float | int,
        *,
        token_direction: ActivityTokenDirection | None = None,
        token_count: int | None = None,
        interrupt_hint: str | None = None,
) -> str:
    parts: list[str] = []
    if interrupt_hint:
        parts.append(interrupt_hint)
    parts.append(
        format_activity_detail(
            elapsed_seconds,
            token_direction=token_direction,
            token_count=token_count,
        )
    )
    return " · ".join(part for part in parts if part)


def format_activity_status_text(
        label: str,
        elapsed_seconds: float | int,
        *,
        token_direction: ActivityTokenDirection | None = None,
        token_count: int | None = None,
        interrupt_hint: str | None = None,
        frame: str | None = None,
) -> str:
    head = format_activity_status_head(label, frame=frame)
    suffix = format_activity_status_suffix(
        elapsed_seconds,
        token_direction=token_direction,
        token_count=token_count,
        interrupt_hint=interrupt_hint,
    )
    return f"{head}{suffix}"


def format_activity_status_head(
        label: str,
        *,
        frame: str | None = None,
) -> str:
    prefix = frame or activity_status_frame()
    return f"{prefix} {label}"


def format_activity_status_suffix(
        elapsed_seconds: float | int,
        *,
        token_direction: ActivityTokenDirection | None = None,
        token_count: int | None = None,
        interrupt_hint: str | None = None,
) -> str:
    detail = format_activity_status_detail(
        elapsed_seconds,
        token_direction=token_direction,
        token_count=token_count,
        interrupt_hint=interrupt_hint,
    )
    if not detail:
        return ""
    return f" ({detail})"
