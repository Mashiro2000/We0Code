"""
Bus event payload entities — Instance / Session / Message related

Separated from question.py, stores common bus event payloads.
All payloads use strict Pydantic models, not bare dicts.
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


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
    name: Optional[str] = None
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
# Agent Runtime Events
# ---------------------------------------------------------------------------


class AgentRuntimeSpawnedPayload(BaseModel):
    """payload for agent.runtime.spawned"""
    session_id: str
    parent_session_id: str
    kind: Literal["subagent", "teammate"]
    persistent: bool
    title: str
    description: str
    agent_type: Optional[str] = None
    teammate_name: Optional[str] = None
    team_name: Optional[str] = None
    mode: Optional[str] = None
    plan_mode_required: Optional[bool] = None
    color: Optional[str] = None
    model: Dict[str, Any] = Field(default_factory=dict)


class AgentRuntimeClosedPayload(BaseModel):
    """payload for agent.runtime.closed"""
    session_id: str
    parent_session_id: Optional[str] = None
    kind: Literal["subagent", "teammate"]
    persistent: bool
    reason: str
    final_status: Optional[str] = None
    agent_type: Optional[str] = None
    teammate_name: Optional[str] = None
    team_name: Optional[str] = None


class AgentRuntimeModeChangedPayload(BaseModel):
    """payload for agent.runtime.mode_changed"""
    session_id: str
    parent_session_id: Optional[str] = None
    mode: str
    agent: Optional[str] = None
    trigger: str
    team_name: Optional[str] = None
    teammate_name: Optional[str] = None
    request_id: Optional[str] = None
    permission_mode: Optional[str] = None


class TeamMessageSentPayload(BaseModel):
    """payload for team.message.sent"""
    message_id: str
    team_name: str
    recipient_agent: str
    from_agent: str
    summary: Optional[str] = None
    structured: bool = False
    message_type: Optional[str] = None


class TeamMessageReceivedPayload(BaseModel):
    """payload for team.message.received"""
    message_id: str
    session_id: str
    team_name: str
    recipient_agent: str
    from_agent: str
    delivery: Literal["claim", "read"]
    summary: Optional[str] = None
    structured: bool = False
    message_type: Optional[str] = None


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
