from __future__ import annotations

from we0_agent.new_ui.runtime_state import (
    BackgroundJobKind,
    BackgroundJobState,
    InputBlockReason,
    InputBlocker,
    QueuedEvent,
    QueuedEventKind,
    SourceKind,
    SessionActivityKind,
    SessionMode,
    SessionRuntimeController,
    SurfaceKind,
)


def test_runtime_state_becomes_busy_with_running_job() -> None:
    controller = SessionRuntimeController(session_id="s1")

    snapshot = controller.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SUBAGENT,
            owner_session_id="s1",
            title="research",
            created_at_ms=10,
        )
    )

    assert snapshot.activity.kind == SessionActivityKind.BUSY
    assert snapshot.activity.reason == "subagent:research"
    assert snapshot.has_background_activity() is True


def test_runtime_state_blocker_overrides_busy_state() -> None:
    controller = SessionRuntimeController(session_id="s1")
    controller.mark_busy("streaming")

    snapshot = controller.push_input_blocker(
        InputBlocker(
            reason=InputBlockReason.OVERLAY,
            source_id="permission-1",
            message="permission pending",
            priority=80,
        )
    )

    assert snapshot.activity.kind == SessionActivityKind.BLOCKED
    assert snapshot.activity.reason == "permission pending"
    assert snapshot.is_input_blocked() is True


def test_runtime_state_queue_without_jobs_is_paused() -> None:
    controller = SessionRuntimeController(session_id="s1")

    snapshot = controller.queue_event(
        QueuedEvent(
            event_id="queued-1",
            kind=QueuedEventKind.USER_MESSAGE,
            source_session_id="s1",
            text="follow up",
        )
    )

    assert snapshot.activity.kind == SessionActivityKind.PAUSED
    assert snapshot.activity.reason == "queued:user_message"


def test_runtime_state_visible_task_previews_are_limited_to_running_jobs() -> None:
    controller = SessionRuntimeController(session_id="s1", mode=SessionMode.TEAM)
    controller.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SHELL,
            owner_session_id="s1",
            title="lint",
            created_at_ms=1,
        )
    )
    controller.add_background_job(
        BackgroundJobState(
            job_id="job-2",
            kind=BackgroundJobKind.SUBAGENT,
            owner_session_id="s1",
            title="implement",
            created_at_ms=2,
        )
    )
    controller.add_background_job(
        BackgroundJobState(
            job_id="job-3",
            kind=BackgroundJobKind.TASK,
            owner_session_id="s1",
            title="sync",
            created_at_ms=3,
        )
    )
    controller.finish_background_job("job-2")

    previews = controller.snapshot().visible_task_previews(limit=5)

    assert [item.job_id for item in previews] == ["job-1", "job-3"]


def test_runtime_state_tracks_active_turn_and_foreground_owner() -> None:
    controller = SessionRuntimeController(session_id="s1")
    controller.set_active_turn("turn-7")

    snapshot = controller.bind_foreground(
        foreground_session_id="lead",
        foreground_owner_session_id="owner-1",
        presenter_session_id="t2",
    )

    assert snapshot.active_turn_id == "turn-7"
    assert snapshot.foreground_session_id == "lead"
    assert snapshot.foreground_owner_session_id == "owner-1"
    assert snapshot.presenter_session_id == "t2"


def test_runtime_state_keeps_source_and_surface_as_independent_dimensions() -> None:
    controller = SessionRuntimeController(session_id="s1")

    snapshot = controller.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SHELL,
            owner_session_id="s1",
            title="lint",
            created_at_ms=1,
            source=SourceKind.BACKGROUND_SHELL,
            preferred_surface=SurfaceKind.FOOTER_BADGE,
        )
    )

    assert snapshot.activity.kind == SessionActivityKind.BUSY
    job = snapshot.background_jobs[0]
    assert job.source_kind() == SourceKind.BACKGROUND_SHELL
    assert job.surface_kind() == SurfaceKind.FOOTER_BADGE
    assert snapshot.visible_task_previews(limit=5) == ()


def test_queued_event_source_defaults_from_kind_without_affecting_activity() -> None:
    controller = SessionRuntimeController(session_id="s1")

    snapshot = controller.queue_event(
        QueuedEvent(
            event_id="queued-1",
            kind=QueuedEventKind.COMMAND,
            source_session_id="s1",
            text="/tasks",
        )
    )

    assert snapshot.activity.kind == SessionActivityKind.PAUSED
    assert snapshot.queued_events[0].source_kind() == SourceKind.USER
    assert snapshot.queued_events[0].surface_kind() == SurfaceKind.BODY_ITEM
