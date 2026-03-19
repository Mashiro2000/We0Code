"""Session status management."""
from __future__ import annotations

import asyncio
from typing import Dict, Literal, Union

from pydantic import BaseModel

from we0_agent.common.domain.entities.bus_message import SessionIdlePayload, SessionStatusPayload
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.project.instance import Instance


# ---------------------------------------------------------------------------
# SessionStatus.Info
# ---------------------------------------------------------------------------

class StatusIdle(BaseModel):
    type: Literal["idle"] = "idle"


class StatusRetry(BaseModel):
    type: Literal["retry"] = "retry"
    attempt: int
    message: str
    next: float  # ms timestamp


class StatusBusy(BaseModel):
    type: Literal["busy"] = "busy"


StatusInfo = Union[StatusIdle, StatusRetry, StatusBusy]


# ---------------------------------------------------------------------------
# Per-instance state
# ---------------------------------------------------------------------------

def _init_state() -> Dict[str, StatusInfo]:
    return {}


_state = Instance.state(init=_init_state)


# ---------------------------------------------------------------------------
# SessionStatus namespace
# ---------------------------------------------------------------------------

class SessionStatus:
    """Session status management."""

    @staticmethod
    def get(session_id: str) -> StatusInfo:
        """Get status for a session."""
        return _state().get(session_id, StatusIdle())

    @staticmethod
    def list() -> Dict[str, StatusInfo]:
        """List all session statuses."""
        return _state()

    @staticmethod
    def set(session_id: str, status: StatusInfo) -> None:
        """Set session status and publish event."""
        asyncio.get_event_loop().create_task(
            Bus.publish(BusEvents.SessionStatus,
                        SessionStatusPayload(session_id=session_id, status=status.model_dump()))
        )
        if status.type == "idle":
            asyncio.get_event_loop().create_task(
                Bus.publish(BusEvents.SessionIdle, SessionIdlePayload(session_id=session_id))
            )
            _state().pop(session_id, None)
            return
        _state()[session_id] = status
