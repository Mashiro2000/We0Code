from we0_agent.ui.activity_status import (
    ACTIVITY_STATUS_INTERRUPT_HINT,
    activity_status_label,
    activity_status_frame,
    format_activity_detail,
    format_activity_duration,
    format_activity_status_detail,
    format_activity_status_text,
    resolve_activity_status,
    task_aware_activity_status,
)


def test_resolve_activity_status_prefers_highest_priority_state() -> None:
    assert resolve_activity_status("responding", "processing") == "processing"
    assert resolve_activity_status("responding", "compacting", "processing") == "compacting"


def test_activity_status_label_exposes_all_user_facing_labels() -> None:
    assert activity_status_label("responding") == "Responding…"
    assert activity_status_label("processing") == "Processing…"
    assert activity_status_label("compacting") == "Compacting…"


def test_task_aware_activity_status_promotes_responding_when_tasks_exist() -> None:
    assert task_aware_activity_status("responding", has_task_summary=True) == "processing"
    assert task_aware_activity_status("processing", has_task_summary=True) == "processing"
    assert task_aware_activity_status("compacting", has_task_summary=True) == "compacting"


def test_format_activity_duration_uses_compact_units() -> None:
    assert format_activity_duration(8) == "8s"
    assert format_activity_duration(61) == "1m 1s"
    assert format_activity_duration(3660) == "1h 1m"
    assert format_activity_duration(90_061) == "1d 1h"


def test_format_activity_detail_includes_token_direction() -> None:
    assert format_activity_detail(8, token_direction="input", token_count=100) == "8s · ↑ 100 tokens"
    assert format_activity_detail(10, token_direction="output", token_count=200) == "10s · ↓ 200 tokens"


def test_format_activity_status_detail_can_prefix_interrupt_hint() -> None:
    assert format_activity_status_detail(
        8,
        token_direction="input",
        token_count=100,
        interrupt_hint=ACTIVITY_STATUS_INTERRUPT_HINT,
    ) == "esc to interrupt · 8s · ↑ 100 tokens"


def test_format_activity_status_text_includes_frame_and_parenthetical() -> None:
    assert format_activity_status_text(
        "Responding…",
        8,
        token_direction="output",
        token_count=200,
        interrupt_hint=ACTIVITY_STATUS_INTERRUPT_HINT,
        frame="✢",
    ) == "✢ Responding… (esc to interrupt · 8s · ↓ 200 tokens)"


def test_activity_status_frame_uses_shared_spinner_frames(monkeypatch) -> None:
    monkeypatch.setattr("we0_agent.ui.activity_status.time.monotonic", lambda: 0.25)
    assert activity_status_frame(speed=8.0) == "✶"
