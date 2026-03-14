"""
Bus event payload entities — Instance / Session / Message related

Separated from question.py, stores common bus event payloads.
All payloads use strict Pydantic models, not bare dicts.
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel


# ---------------------------------------------------------------------------
# Instance
# ---------------------------------------------------------------------------

class InstanceDisposedPayload(BaseModel):
    directory: str


# ---------------------------------------------------------------------------
# Session.Info
# ---------------------------------------------------------------------------

class SessionSummary(BaseModel):
    additions: int
    deletions: int
    files: int
    diffs: Optional[List[Dict[str, Any]]] = None


class SessionShare(BaseModel):
    url: str


class SessionTime(BaseModel):
    created: float
    updated: float
    compacting: Optional[float] = None
    archived: Optional[float] = None


class SessionRevert(BaseModel):
    message_id: str
    part_id: Optional[str] = None
    mode: Literal["conversation", "both"] = "both"
    snapshot: Optional[str] = None
    diff: Optional[str] = None


class SessionInfo(BaseModel):
    """Session information model"""
    id: str
    slug: str
    project_id: str
    directory: str
    parent_id: Optional[str] = None
    title: str
    version: str
    summary: Optional[SessionSummary] = None
    share: Optional[SessionShare] = None
    time: SessionTime
    permission: Optional[Any] = None
    revert: Optional[SessionRevert] = None


# ---------------------------------------------------------------------------
# Session Events
# ---------------------------------------------------------------------------

class SessionInfoPayload(BaseModel):
    """payload for session.created / session.updated / session.deleted"""
    info: SessionInfo


class SessionDiffPayload(BaseModel):
    """payload for session.diff"""
    session_id: str
    diff: List[Dict[str, Any]]


class SessionErrorPayload(BaseModel):
    """payload for session.error — sessionID 是 optional"""
    session_id: Optional[str] = None
    error: Dict[str, Any]


# ---------------------------------------------------------------------------
# SessionStatus Events
# ---------------------------------------------------------------------------

class SessionStatusPayload(BaseModel):
    """payload for session.status"""
    session_id: str
    status: Dict[str, Any]  # StatusInfo: {type: idle/busy/retry, ...}


class SessionIdlePayload(BaseModel):
    """payload for session.idle (deprecated)"""
    session_id: str


class SessionCompactedPayload(BaseModel):
    """payload for session.compacted"""
    session_id: str


# ---------------------------------------------------------------------------
# Message Events
# ---------------------------------------------------------------------------

from pydantic import ConfigDict
from we0_agent.core.session.message import Message, Part


class MessageUpdatedPayload(BaseModel):
    """payload for message.updated — info 是完整 Message 对象"""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    info: Message


class MessageRemovedPayload(BaseModel):
    """payload for message.removed"""
    session_id: str
    message_id: str


class MessagePartUpdatedPayload(BaseModel):
    """payload for message.part.updated — part 是完整 Part 对象"""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    part: Part


class MessagePartDeltaPayload(BaseModel):
    """payload for message.part.delta"""
    session_id: str
    message_id: str
    part_id: str
    field: str
    delta: str


class MessagePartRemovedPayload(BaseModel):
    """payload for message.part.removed"""
    session_id: str
    message_id: str
    part_id: str
