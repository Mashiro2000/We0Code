from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from we0_agent.new_ui.spec import LiveOverlayKind


@dataclass(frozen=True, slots=True)
class OverlayTicket:
    overlay_id: str
    kind: LiveOverlayKind
    owner_session_id: str
    scope_session_id: str
    created_at_ms: int


@dataclass(frozen=True, slots=True)
class OverlayLaneState:
    active: OverlayTicket | None = None
    queued: tuple[OverlayTicket, ...] = ()


@dataclass(slots=True)
class OverlayLane:
    _active: OverlayTicket | None = None
    _queue: deque[OverlayTicket] = field(default_factory=deque)

    @property
    def active(self) -> OverlayTicket | None:
        return self._active

    @property
    def queued(self) -> tuple[OverlayTicket, ...]:
        return tuple(self._queue)

    def snapshot(self) -> OverlayLaneState:
        return OverlayLaneState(active=self._active, queued=tuple(self._queue))

    def enqueue(self, ticket: OverlayTicket) -> OverlayLaneState:
        if self._active is None:
            self._active = ticket
            return self.snapshot()
        self._queue.append(ticket)
        return self.snapshot()

    def close_active(self) -> OverlayLaneState:
        if self._queue:
            self._active = self._queue.popleft()
        else:
            self._active = None
        return self.snapshot()

    def clear(self) -> OverlayLaneState:
        self._active = None
        self._queue.clear()
        return self.snapshot()
