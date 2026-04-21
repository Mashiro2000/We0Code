import asyncio
import json
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

import litellm.exceptions as _lex
from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.provider.error import (
    APICallError,
    parse_api_call_error,
    parse_stream_error,
)


# --- Time Types ---

class TimeStartOnly(BaseModel):
    """Only {start}, used by ToolStateRunning"""
    start: float


class TimeStart(BaseModel):
    """{start, end?}, used by TextPart, ReasoningPart"""
    start: float
    end: Optional[float] = None


class TimeRange(BaseModel):
    """{start, end}, used by ToolStateError"""
    start: float
    end: float


class TimeRangeCompacted(BaseModel):
    """{start, end, compacted?}, used by ToolStateCompleted"""
    start: float
    end: float
    compacted: Optional[float] = None


class TimeCreated(BaseModel):
    """{created}, used by UserMessage, RetryPart"""
    created: float


class TimeCreatedCompleted(BaseModel):
    """{created, completed?}, used by AssistantMessage"""
    created: float
    completed: Optional[float] = None


# --- Part Base ---

class PartBase(BaseModel):
    id: str
    session_id: str
    message_id: str


# --- Text Part ---

class TextPart(PartBase):
    type: Literal["text"] = "text"
    text: str = ""
    synthetic: Optional[bool] = None
    ignored: Optional[bool] = None
    display_only: Optional[bool] = None
    time: Optional[TimeStart] = None
    metadata: Optional[Dict[str, Any]] = None


# --- Reasoning Part ---

class ReasoningPart(PartBase):
    type: Literal["reasoning"] = "reasoning"
    text: str = ""
    metadata: Optional[Dict[str, Any]] = None
    time: TimeStart = Field(default_factory=lambda: TimeStart(start=0))


# --- LSP Range ---

class Position(BaseModel):
    line: int
    character: int


class LSPRange(BaseModel):
    start: Position
    end: Position


# --- File Part Source ---

class FilePartSourceText(BaseModel):
    value: str
    start: int
    end: int


class FileSource(BaseModel):
    type: Literal["file"] = "file"
    text: FilePartSourceText
    path: str


class SymbolSource(BaseModel):
    type: Literal["symbol"] = "symbol"
    text: FilePartSourceText
    path: str
    range: LSPRange
    name: str
    kind: int


class ResourceSource(BaseModel):
    type: Literal["resource"] = "resource"
    text: FilePartSourceText
    client_name: str
    uri: str


FilePartSource = Union[FileSource, SymbolSource, ResourceSource]


# --- File Part ---

class FilePart(PartBase):
    type: Literal["file"] = "file"
    mime: str
    filename: Optional[str] = None
    display_ref_id: Optional[int] = None
    url: str
    source: Optional[FilePartSource] = None


# --- Tool States ---

class ToolStatePending(BaseModel):
    status: Literal["pending"] = "pending"
    input: Dict[str, Any] = Field(default_factory=dict)
    raw: str = ""


class ToolStateRunning(BaseModel):
    status: Literal["running"] = "running"
    input: Dict[str, Any] = Field(default_factory=dict)
    title: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    time: TimeStartOnly = Field(default_factory=lambda: TimeStartOnly(start=0))


class ToolStateCompleted(BaseModel):
    status: Literal["completed"] = "completed"
    input: Dict[str, Any] = Field(default_factory=dict)
    output: str = ""
    title: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    time: TimeRangeCompacted = Field(default_factory=lambda: TimeRangeCompacted(start=0, end=0))
    attachments: Optional[List[FilePart]] = None


class ToolStateError(BaseModel):
    status: Literal["error"] = "error"
    input: Dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    metadata: Optional[Dict[str, Any]] = None
    time: TimeRange = Field(default_factory=lambda: TimeRange(start=0, end=0))


ToolState = Union[ToolStatePending, ToolStateRunning, ToolStateCompleted, ToolStateError]


# --- Tool Part ---

class ToolPart(PartBase):
    type: Literal["tool"] = "tool"
    call_id: str
    tool: str
    state: Annotated[ToolState, Field(discriminator="status")]
    metadata: Optional[Dict[str, Any]] = None


# --- Step Parts ---

class StepStartPart(PartBase):
    type: Literal["step-start"] = "step-start"
    snapshot: Optional[str] = None


# --- Tokens ---

class CacheTokens(BaseModel):
    read: int = 0
    write: int = 0


class Tokens(BaseModel):
    total: Optional[int] = None
    input: int = 0
    output: int = 0
    reasoning: int = 0
    cache: CacheTokens = Field(default_factory=CacheTokens)


class StepFinishPart(PartBase):
    type: Literal["step-finish"] = "step-finish"
    reason: str
    snapshot: Optional[str] = None
    cost: float = 0.0
    tokens: Tokens = Field(default_factory=Tokens)


# --- Snapshot / Patch Parts ---

class SnapshotPart(PartBase):
    type: Literal["snapshot"] = "snapshot"
    snapshot: str


class PatchPart(PartBase):
    type: Literal["patch"] = "patch"
    hash: str
    files: List[str] = Field(default_factory=list)


# --- Agent Part ---

class AgentPartSource(BaseModel):
    value: str
    start: int
    end: int


class AgentPart(PartBase):
    type: Literal["agent"] = "agent"
    name: str
    source: Optional[AgentPartSource] = None


# --- Compaction Part ---

class CompactionPart(PartBase):
    type: Literal["compaction"] = "compaction"
    auto: bool
    prompt: Optional[str] = None


# --- Subtask Part ---


# --- Error Types ---

class OutputLengthError(BaseModel):
    name: Literal["MessageOutputLengthError"] = "MessageOutputLengthError"


class AbortedError(BaseModel):
    name: Literal["MessageAbortedError"] = "MessageAbortedError"
    message: str


class StructuredOutputError(BaseModel):
    name: Literal["StructuredOutputError"] = "StructuredOutputError"
    message: str
    retries: int


class AuthError(BaseModel):
    name: Literal["ProviderAuthError"] = "ProviderAuthError"
    provider_id: str
    message: str


class APIError(BaseModel):
    name: Literal["APIError"] = "APIError"
    message: str
    status_code: Optional[int] = None
    is_retryable: bool = False
    response_headers: Optional[Dict[str, str]] = None
    response_body: Optional[str] = None
    metadata: Optional[Dict[str, str]] = None


class ContextOverflowError(BaseModel):
    name: Literal["ContextOverflowError"] = "ContextOverflowError"
    message: str
    response_body: Optional[str] = None


class UnknownError(BaseModel):
    name: Literal["UnknownError"] = "UnknownError"
    message: str


MessageError = Union[
    AuthError,
    UnknownError,
    OutputLengthError,
    AbortedError,
    StructuredOutputError,
    ContextOverflowError,
    APIError,
]


# --- Retry Part ---

class RetryPart(PartBase):
    type: Literal["retry"] = "retry"
    attempt: int
    error: APIError
    time: TimeCreated = Field(default_factory=lambda: TimeCreated(created=0))


# --- Output Format ---

class OutputFormatText(BaseModel):
    type: Literal["text"] = "text"


class OutputFormatJsonSchema(BaseModel):
    type: Literal["json_schema"] = "json_schema"
    schema_: Dict[str, Any] = Field(default_factory=dict, alias="schema")
    retry_count: int = 2


OutputFormat = Union[OutputFormatText, OutputFormatJsonSchema]


# --- FileDiff ---

class FileDiff(BaseModel):
    file: str
    before: str
    after: str
    additions: int
    deletions: int
    status: Optional[Literal["added", "deleted", "modified"]] = None


# --- Summary ---

class UserSummary(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None
    diffs: List[FileDiff] = Field(default_factory=list)


FILE_ATTACHMENT_READ_CALL_SOURCE = "file_attachment_read_call"
FILE_ATTACHMENT_CONTENT_SOURCE = "file_attachment_content"


class CompactionPreservedTail(BaseModel):
    message_ids: List[str] = Field(default_factory=list)


class CompactionPreservedSegment(BaseModel):
    head_message_id: str
    anchor_message_id: str
    tail_message_id: str
    message_ids: List[str] = Field(default_factory=list)


class CompactionSummaryMetadata(BaseModel):
    preserved_tail: Optional[CompactionPreservedTail] = None
    preserved_segment: Optional[CompactionPreservedSegment] = None
    pre_compact_discovered_tools: Optional[List[str]] = None
    messages_summarized: Optional[int] = None
    true_post_compact_token_count: Optional[int] = None


class MicrocompactBoundaryMetadata(BaseModel):
    trigger: Literal["auto"] = "auto"
    pre_tokens: int = 0
    tokens_saved: int = 0
    compacted_tool_ids: List[str] = Field(default_factory=list)
    cleared_attachment_ids: List[str] = Field(default_factory=list)


class PostCompactTaskStatusMetadata(BaseModel):
    source: Literal["post_compact_task_status"] = "post_compact_task_status"
    task_id: str
    agent_type: str
    status: Literal["running", "completed", "failed", "cancelled"]
    output_file: Optional[str] = None
    team_name: Optional[str] = None
    teammate_name: Optional[str] = None


# --- Path ---

class MessagePath(BaseModel):
    cwd: str
    root: str


# --- Part Union ---

Part = Union[
    TextPart,
    ReasoningPart,
    ToolPart,
    StepStartPart,
    StepFinishPart,
    SnapshotPart,
    PatchPart,
    FilePart,
    AgentPart,
    CompactionPart,
    RetryPart,
]


# --- Messages ---

class MessageModel(BaseModel):
    provider_id: str
    model_id: str


class UserMessage(BaseModel):
    id: str
    session_id: str
    role: Literal["user"] = "user"
    time: TimeCreated = Field(default_factory=lambda: TimeCreated(created=0))
    agent: str
    model: MessageModel
    system: Optional[str] = None
    tools: Optional[Dict[str, bool]] = None
    variant: Optional[str] = None
    format: Optional[OutputFormat] = None
    summary: Optional[UserSummary] = None
    mode: AgentMode = AgentMode.TUI
    source: Optional[ChannelSource] = None
    user_id: Optional[str] = None


class AssistantMessage(BaseModel):
    id: str
    session_id: str
    role: Literal["assistant"] = "assistant"
    time: TimeCreatedCompleted = Field(default_factory=lambda: TimeCreatedCompleted(created=0))
    error: Optional[MessageError] = None
    parent_id: str
    model_id: str
    provider_id: str
    agent: str
    path: MessagePath
    cost: float = 0.0
    tokens: Tokens = Field(default_factory=Tokens)
    finish: Optional[str] = None
    mode: str = ""  # deprecated
    summary: Optional[bool] = None
    structured: Optional[Any] = None
    variant: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


Message = Union[UserMessage, AssistantMessage]


# ---------------------------------------------------------------------------
# from_error
# ---------------------------------------------------------------------------

def from_error(e: Exception, provider_id: str) -> MessageError:
    """Convert raw exception to standardized MessageError type."""

    # AbortError
    if isinstance(e, asyncio.CancelledError):
        return AbortedError(message=str(e) or "Aborted")

    # OutputLengthError — 已是标准化类型，直接返回
    if isinstance(e, OutputLengthError):
        return e

    # All litellm API exceptions
    # litellm has no unified base class, enumerate to cover all network/API exceptions
    try:

        _LITELLM_API_ERRORS = (
            _lex.APIError,
            _lex.APIConnectionError,
            _lex.APIResponseValidationError,
            _lex.AuthenticationError,
            _lex.BadRequestError,
            _lex.BadGatewayError,
            _lex.RateLimitError,
            _lex.ServiceUnavailableError,
            _lex.InternalServerError,
            _lex.NotFoundError,
            _lex.PermissionDeniedError,
            _lex.UnprocessableEntityError,
            _lex.ContextWindowExceededError,
        )
        if isinstance(e, _LITELLM_API_ERRORS):
            api_err = APICallError.from_exception(e)
            parsed = parse_api_call_error(provider_id, api_err)
            if parsed["type"] == "context_overflow":
                return ContextOverflowError(
                    message=parsed["message"],
                    response_body=parsed.get("response_body"),
                )
            return APIError(
                message=parsed["message"],
                status_code=parsed.get("status_code"),
                is_retryable=parsed["is_retryable"],
                response_headers=parsed.get("response_headers"),
                response_body=parsed.get("response_body"),
                metadata=parsed.get("metadata"),
            )
    except ImportError:
        pass

    # Standard Exception
    if isinstance(e, Exception):
        # Try parseStreamError
        try:
            parsed_stream = parse_stream_error(str(e))
            if parsed_stream:
                if parsed_stream["type"] == "context_overflow":
                    return ContextOverflowError(
                        message=parsed_stream["message"],
                        response_body=parsed_stream.get("response_body"),
                    )
                return APIError(
                    message=parsed_stream["message"],
                    is_retryable=parsed_stream.get("is_retryable", False),
                    response_body=parsed_stream.get("response_body"),
                )
        except Exception as inner_e:
            logger.warning(f"{type(inner_e).__name__}: {inner_e}")
        return UnknownError(message=str(e))

    # fallback
    try:
        return UnknownError(message=json.dumps(e))
    except Exception as inner_e:
        logger.warning(f"{type(inner_e).__name__}: {inner_e}")
        return UnknownError(message=str(e))


# --- WithParts ---

class WithParts(BaseModel):
    info: Message
    parts: List[Part] = Field(default_factory=list)
