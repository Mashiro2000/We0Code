from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Protocol, TypeAlias, get_args, \
    runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.project.project import ProjectInfo

HookName = Literal[
    "llm.params",
    "llm.headers",
    "llm.response",
    "tool.execute.before",
    "tool.execute.after",
]

SUPPORTED_HOOK_NAMES: frozenset[str] = frozenset(get_args(HookName))


class PluginContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    directory: Optional[str] = None
    worktree: Optional[str] = None
    project: Optional[ProjectInfo] = None


class LLMParamsHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    provider_id: str
    provider_family: Optional[str] = None
    model_id: str
    agent: Optional[str] = None
    stream: Any
    messages: List[Dict[str, Any]]


class LLMParamsHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    temperature: Optional[float] = None
    top_p: Optional[float] = None
    max_tokens: Optional[int] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[str] = None
    reasoning_effort: Optional[
        Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"]
    ] = None
    verbosity: Optional[Literal["low", "medium", "high"]] = None
    thinking: Optional[Dict[str, Any]] = None
    extra_body: Dict[str, Any] = Field(default_factory=dict)


class LLMHeadersHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    provider_id: str
    provider_family: Optional[str] = None
    model_id: str
    agent: Optional[str] = None
    stream: Any
    messages: List[Dict[str, Any]]


class LLMHeadersHookOutput(BaseModel):
    headers: Dict[str, str] = Field(default_factory=dict)


class LLMResponseHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    message_id: str
    provider_id: str
    model_id: str
    agent: Optional[str] = None
    finish_reason: Optional[str] = None
    error: Optional[Any] = None


class LLMResponseHookOutput(BaseModel):
    total_tokens: Optional[int] = None
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost: float = 0.0


class ToolExecuteBeforeHookInput(BaseModel):
    session_id: str
    message_id: str
    call_id: str
    tool_name: str
    agent: Optional[str] = None


class ToolExecuteBeforeHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    args: Dict[str, Any] = Field(default_factory=dict)


class ToolExecuteAfterHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    message_id: str
    call_id: str
    tool_name: str
    agent: Optional[str] = None
    args: Dict[str, Any] = Field(default_factory=dict)


class ToolExecuteAfterHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    title: str = ""
    output: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    attachments: Optional[List[Any]] = None


HookResult: TypeAlias = None | Awaitable[None]


@runtime_checkable
class SupportsLLMParamsHook(Protocol):
    def llm_params(self, input: LLMParamsHookInput, output: LLMParamsHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsLLMHeadersHook(Protocol):
    def llm_headers(self, input: LLMHeadersHookInput, output: LLMHeadersHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsLLMResponseHook(Protocol):
    def llm_response(self, input: LLMResponseHookInput, output: LLMResponseHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsToolExecuteBeforeHook(Protocol):
    def tool_execute_before(
            self,
            input: ToolExecuteBeforeHookInput,
            output: ToolExecuteBeforeHookOutput,
    ) -> HookResult: ...


@runtime_checkable
class SupportsToolExecuteAfterHook(Protocol):
    def tool_execute_after(
            self,
            input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
    ) -> HookResult: ...


PluginInstance: TypeAlias = (
        SupportsLLMParamsHook
        | SupportsLLMHeadersHook
        | SupportsLLMResponseHook
        | SupportsToolExecuteBeforeHook
        | SupportsToolExecuteAfterHook
)

Plugin = Callable[[PluginContext], PluginInstance | Awaitable[PluginInstance]]
