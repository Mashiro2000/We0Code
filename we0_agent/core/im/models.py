from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class IMConversationRef(BaseModel):
    """Stable address for one IM conversation or thread."""

    platform: str
    chat_id: str
    thread_id: Optional[str] = None

    def key(self) -> str:
        parts = [self.platform.strip(), self.chat_id.strip()]
        if self.thread_id:
            parts.append(self.thread_id.strip())
        return ":".join(parts)


class IMAttachment(BaseModel):
    """Normalized inbound/outbound IM attachment."""

    kind: Literal["image", "audio", "video", "file"] = "file"
    mime: str = "application/octet-stream"
    path: str
    filename: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMAction(BaseModel):
    """Platform-agnostic interactive reply action."""

    kind: Literal["reply"] = "reply"
    id: str
    label: str
    value: str
    style: Literal["default", "primary", "danger"] = "default"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMInboundMessage(BaseModel):
    """Normalized inbound IM message."""

    conversation: IMConversationRef
    sender_id: str
    sender_name: Optional[str] = None
    text: str = ""
    attachments: List[IMAttachment] = Field(default_factory=list)
    message_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMOutboundMessage(BaseModel):
    """Normalized outbound IM message."""

    conversation: IMConversationRef
    text: str = ""
    attachments: List[IMAttachment] = Field(default_factory=list)
    actions: List[IMAction] = Field(default_factory=list)
    reply_to_message_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMSendResult(BaseModel):
    """Normalized outbound delivery metadata returned by IM channels."""

    message_ids: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMConversationBinding(BaseModel):
    """Persistent binding from IM conversation to project/session."""

    conversation_key: str
    platform: str
    chat_id: str
    thread_id: Optional[str] = None
    project_dir: str
    session_id: str
    created_at: float
    updated_at: float
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IMRoute(BaseModel):
    """Resolved route for one inbound IM message."""

    binding: IMConversationBinding
    created_session: bool = False

    @property
    def conversation(self) -> IMConversationRef:
        return IMConversationRef(
            platform=self.binding.platform,
            chat_id=self.binding.chat_id,
            thread_id=self.binding.thread_id,
        )

    @property
    def project_dir(self) -> str:
        return self.binding.project_dir

    @property
    def session_id(self) -> str:
        return self.binding.session_id


class IMRouteOverride(BaseModel):
    """Static route override resolved before entering the runtime."""

    project_dir: Optional[str] = None
    session_id: Optional[str] = None
    title: Optional[str] = None


class IMPendingQuestion(BaseModel):
    """Pending AskUserQuestion request waiting for IM reply."""

    type: Literal["question"] = "question"
    request_id: str
    session_id: str
    project_dir: str
    requester_id: str | None = None
    requester_name: str | None = None
    expires_at: float | None = None
    questions: List[Dict[str, Any]]
    prompt_message_ids: List[str] = Field(default_factory=list)


class IMPendingPermission(BaseModel):
    """Pending permission request waiting for IM reply."""

    type: Literal["permission"] = "permission"
    request_id: str
    session_id: str
    project_dir: str
    requester_id: str | None = None
    requester_name: str | None = None
    expires_at: float | None = None
    permission: str
    patterns: List[str]
    message: Optional[str] = None
    always: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    prompt_message_ids: List[str] = Field(default_factory=list)


IMPendingRequest = IMPendingQuestion | IMPendingPermission


class IMHandleResult(BaseModel):
    """Return value for IM inbound processing."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    route: Optional[IMRoute] = None
    mode: Literal["message", "question_reply", "permission_reply", "invalid_reply"] = "message"
    response_text: Optional[str] = None
