from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SessionMode(str, Enum):
    DEFAULT = "default"
    PLAN = "plan"
    ACCEPT_EDITS = "accept_edits"
    SHELL = "shell"
    TEAM = "team"


class SessionActivityKind(str, Enum):
    IDLE = "idle"
    BUSY = "busy"
    PAUSED = "paused"
    BLOCKED = "blocked"


class SourceKind(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    BACKGROUND_SHELL = "background_shell"
    BACKGROUND_AGENT = "background_agent"
    TEAM = "team"
    SYSTEM = "system"


class SurfaceKind(str, Enum):
    BODY_ITEM = "body_item"
    PANEL = "panel"
    OVERLAY = "overlay"
    MODAL = "modal"
    FOOTER_BADGE = "footer_badge"
    TOAST = "toast"


class BackgroundJobKind(str, Enum):
    SUBAGENT = "subagent"
    SHELL = "shell"
    TASK = "task"
    TOOL = "tool"
    TEAM = "team"


class QueuedEventKind(str, Enum):
    USER_MESSAGE = "user_message"
    FOLLOW_UP = "follow_up"
    COMMAND = "command"
    SYSTEM = "system"


class InputBlockReason(str, Enum):
    OVERLAY = "overlay"
    PANEL = "panel"
    MODAL = "modal"
    EXTERNAL_INIT = "external_init"
    RUNTIME_LOCK = "runtime_lock"


class RuntimeClassification:
    @staticmethod
    def job_source(kind: BackgroundJobKind) -> SourceKind:
        if kind == BackgroundJobKind.SUBAGENT:
            return SourceKind.BACKGROUND_AGENT
        if kind == BackgroundJobKind.SHELL:
            return SourceKind.BACKGROUND_SHELL
        if kind == BackgroundJobKind.TOOL:
            return SourceKind.TOOL
        if kind == BackgroundJobKind.TEAM:
            return SourceKind.TEAM
        return SourceKind.SYSTEM

    @staticmethod
    def queued_event_source(kind: QueuedEventKind) -> SourceKind:
        if kind in {QueuedEventKind.USER_MESSAGE, QueuedEventKind.COMMAND}:
            return SourceKind.USER
        if kind == QueuedEventKind.FOLLOW_UP:
            return SourceKind.ASSISTANT
        return SourceKind.SYSTEM


@dataclass(frozen=True, slots=True)
class BackgroundJobState:
    job_id: str
    kind: BackgroundJobKind
    owner_session_id: str
    title: str
    preview: str = ""
    running: bool = True
    created_at_ms: int = 0
    source: SourceKind | None = None
    preferred_surface: SurfaceKind = SurfaceKind.BODY_ITEM

    def source_kind(self) -> SourceKind:
        return self.source or RuntimeClassification.job_source(self.kind)

    def surface_kind(self) -> SurfaceKind:
        return self.preferred_surface


@dataclass(frozen=True, slots=True)
class QueuedEvent:
    event_id: str
    kind: QueuedEventKind
    source_session_id: str
    text: str
    created_at_ms: int = 0
    source: SourceKind | None = None
    preferred_surface: SurfaceKind = SurfaceKind.BODY_ITEM

    def source_kind(self) -> SourceKind:
        return self.source or RuntimeClassification.queued_event_source(self.kind)

    def surface_kind(self) -> SurfaceKind:
        return self.preferred_surface


@dataclass(frozen=True, slots=True)
class InputBlocker:
    reason: InputBlockReason
    source_id: str = ""
    message: str = ""
    priority: int = 0


@dataclass(frozen=True, slots=True)
class ActivityState:
    kind: SessionActivityKind
    reason: str = ""


@dataclass(frozen=True, slots=True)
class SessionRuntimeSnapshot:
    session_id: str
    mode: SessionMode
    activity: ActivityState
    active_turn_id: str | None = None
    background_jobs: tuple[BackgroundJobState, ...] = ()
    queued_events: tuple[QueuedEvent, ...] = ()
    input_blockers: tuple[InputBlocker, ...] = ()
    foreground_session_id: str | None = None
    foreground_owner_session_id: str | None = None
    presenter_session_id: str | None = None

    def primary_blocker(self) -> InputBlocker | None:
        if not self.input_blockers:
            return None
        return max(self.input_blockers, key=lambda item: item.priority)

    def is_input_blocked(self) -> bool:
        return self.primary_blocker() is not None

    def has_background_activity(self) -> bool:
        return any(job.running for job in self.background_jobs)

    def visible_task_previews(self, *, limit: int = 3) -> tuple[BackgroundJobState, ...]:
        if limit <= 0:
            return tuple()
        running = [
            job
            for job in self.background_jobs
            if job.running and job.surface_kind() == SurfaceKind.BODY_ITEM
        ]
        running.sort(key=lambda item: (item.created_at_ms, item.job_id))
        return tuple(running[:limit])


@dataclass(slots=True)
class SessionRuntimeController:
    session_id: str
    mode: SessionMode = SessionMode.DEFAULT
    _manual_busy_reason: str | None = None
    _active_turn_id: str | None = None
    _background_jobs: dict[str, BackgroundJobState] = field(default_factory=dict)
    _queued_events: dict[str, QueuedEvent] = field(default_factory=dict)
    _input_blockers: dict[tuple[InputBlockReason, str], InputBlocker] = field(default_factory=dict)
    _foreground_session_id: str | None = None
    _foreground_owner_session_id: str | None = None
    _presenter_session_id: str | None = None

    def set_mode(self, mode: SessionMode) -> SessionRuntimeSnapshot:
        self.mode = mode
        return self.snapshot()

    def mark_busy(self, reason: str) -> SessionRuntimeSnapshot:
        self._manual_busy_reason = reason.strip() or "busy"
        return self.snapshot()

    def mark_idle(self) -> SessionRuntimeSnapshot:
        self._manual_busy_reason = None
        return self.snapshot()

    def set_active_turn(self, turn_id: str | None) -> SessionRuntimeSnapshot:
        value = (turn_id or "").strip()
        self._active_turn_id = value or None
        return self.snapshot()

    def add_background_job(self, job: BackgroundJobState) -> SessionRuntimeSnapshot:
        self._background_jobs[job.job_id] = job
        return self.snapshot()

    def finish_background_job(self, job_id: str) -> SessionRuntimeSnapshot:
        job = self._background_jobs.get(job_id)
        if job is not None:
            self._background_jobs[job_id] = BackgroundJobState(
                job_id=job.job_id,
                kind=job.kind,
                owner_session_id=job.owner_session_id,
                title=job.title,
                preview=job.preview,
                running=False,
                created_at_ms=job.created_at_ms,
                source=job.source,
                preferred_surface=job.preferred_surface,
            )
        return self.snapshot()

    def remove_background_job(self, job_id: str) -> SessionRuntimeSnapshot:
        self._background_jobs.pop(job_id, None)
        return self.snapshot()

    def queue_event(self, event: QueuedEvent) -> SessionRuntimeSnapshot:
        self._queued_events[event.event_id] = event
        return self.snapshot()

    def dequeue_event(self, event_id: str) -> SessionRuntimeSnapshot:
        self._queued_events.pop(event_id, None)
        return self.snapshot()

    def push_input_blocker(self, blocker: InputBlocker) -> SessionRuntimeSnapshot:
        key = (blocker.reason, blocker.source_id)
        self._input_blockers[key] = blocker
        return self.snapshot()

    def clear_input_blocker(
            self,
            *,
            reason: InputBlockReason,
            source_id: str = "",
    ) -> SessionRuntimeSnapshot:
        self._input_blockers.pop((reason, source_id), None)
        return self.snapshot()

    def bind_foreground(
            self,
            *,
            foreground_session_id: str | None,
            foreground_owner_session_id: str | None = None,
            presenter_session_id: str | None = None,
    ) -> SessionRuntimeSnapshot:
        self._foreground_session_id = foreground_session_id
        self._foreground_owner_session_id = foreground_owner_session_id or foreground_session_id
        self._presenter_session_id = presenter_session_id or foreground_session_id
        return self.snapshot()

    def snapshot(self) -> SessionRuntimeSnapshot:
        background_jobs = tuple(self._background_jobs.values())
        queued_events = tuple(self._queued_events.values())
        input_blockers = tuple(self._input_blockers.values())
        return SessionRuntimeSnapshot(
            session_id=self.session_id,
            mode=self.mode,
            activity=ActivityState(
                kind=self._derive_activity_kind(background_jobs, queued_events, input_blockers),
                reason=self._derive_activity_reason(background_jobs, queued_events, input_blockers),
            ),
            active_turn_id=self._active_turn_id,
            background_jobs=background_jobs,
            queued_events=queued_events,
            input_blockers=input_blockers,
            foreground_session_id=self._foreground_session_id,
            foreground_owner_session_id=self._foreground_owner_session_id,
            presenter_session_id=self._presenter_session_id,
        )

    def _derive_activity_kind(
            self,
            background_jobs: tuple[BackgroundJobState, ...],
            queued_events: tuple[QueuedEvent, ...],
            input_blockers: tuple[InputBlocker, ...],
    ) -> SessionActivityKind:
        if input_blockers:
            return SessionActivityKind.BLOCKED
        if self._manual_busy_reason or any(job.running for job in background_jobs):
            return SessionActivityKind.BUSY
        if queued_events:
            return SessionActivityKind.PAUSED
        return SessionActivityKind.IDLE

    def _derive_activity_reason(
            self,
            background_jobs: tuple[BackgroundJobState, ...],
            queued_events: tuple[QueuedEvent, ...],
            input_blockers: tuple[InputBlocker, ...],
    ) -> str:
        if input_blockers:
            blocker = max(input_blockers, key=lambda item: item.priority)
            return blocker.message or blocker.reason.value
        if self._manual_busy_reason:
            return self._manual_busy_reason
        for job in background_jobs:
            if job.running:
                return f"{job.kind.value}:{job.title}"
        if queued_events:
            return f"queued:{queued_events[0].kind.value}"
        return ""
