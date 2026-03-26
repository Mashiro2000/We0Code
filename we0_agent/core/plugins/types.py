from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Dict, List, Literal, Optional, Protocol, TypeAlias, get_args, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.project.project import ProjectInfo

RuntimeHookName = Literal[
    "chat.message",
    "chat.params",
    "chat.headers",
    "command.execute.before",
    "tool.execute.before",
    "tool.execute.after",
    "shell.env",
    "tool.definition",
    "experimental.chat.messages.transform",
    "experimental.chat.system.transform",
    "experimental.session.compacting",
    "experimental.text.complete",
]

HookName = Literal[
    "chat.message",
    "chat.params",
    "chat.headers",
    "command.execute.before",
    "tool.execute.before",
    "tool.execute.after",
    "shell.env",
    "tool.definition",
    "experimental.chat.messages.transform",
    "experimental.chat.system.transform",
    "experimental.session.compacting",
    "experimental.text.complete",
]

SUPPORTED_HOOK_NAMES: frozenset[str] = frozenset(get_args(HookName))


class PluginContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    directory: Optional[str] = None
    worktree: Optional[str] = None
    project: Optional[ProjectInfo] = None


class RuntimeMessageModelRef(BaseModel):
    providerID: Optional[str] = None
    modelID: Optional[str] = None

    @classmethod
    def from_message_model(
            cls,
            model: Any | None,
            *,
            provider_id: str | None = None,
            model_id: str | None = None,
    ) -> "RuntimeMessageModelRef":
        if model is None:
            return cls(providerID=provider_id, modelID=model_id)
        return cls(
            providerID=getattr(model, "provider_id", None) or provider_id,
            modelID=getattr(model, "model_id", None) or model_id,
        )


class RuntimeUserMessage(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: str = ""
    sessionID: str = ""
    agent: Optional[str] = None
    model: RuntimeMessageModelRef = Field(default_factory=RuntimeMessageModelRef)
    system: Optional[str] = None
    tools: Optional[Dict[str, bool]] = None
    variant: Optional[str] = None
    mode: Any = None
    source: Any = None
    userID: Optional[str] = None

    @classmethod
    def from_user_message(
            cls,
            message: Any | None,
            *,
            session_id: str | None = None,
            agent: str | None = None,
            provider_id: str | None = None,
            model_id: str | None = None,
            variant: str | None = None,
    ) -> "RuntimeUserMessage":
        if message is None:
            return cls(
                sessionID=session_id or "",
                agent=agent,
                model=RuntimeMessageModelRef(providerID=provider_id, modelID=model_id),
                variant=variant,
            )
        return cls(
            id=getattr(message, "id", "") or "",
            sessionID=getattr(message, "session_id", "") or session_id or "",
            agent=getattr(message, "agent", None) or agent,
            model=RuntimeMessageModelRef.from_message_model(
                getattr(message, "model", None),
                provider_id=provider_id,
                model_id=model_id,
            ),
            system=getattr(message, "system", None),
            tools=getattr(message, "tools", None),
            variant=getattr(message, "variant", None) or variant,
            mode=getattr(message, "mode", None),
            source=getattr(message, "source", None),
            userID=getattr(message, "user_id", None),
        )

    def to_user_message(self, current: Any) -> Any:
        from we0_agent.core.session.message import MessageModel

        model = MessageModel(
            provider_id=self.model.providerID or current.model.provider_id,
            model_id=self.model.modelID or current.model.model_id,
        )
        return current.model_copy(
            update={
                "id": self.id or current.id,
                "session_id": self.sessionID or current.session_id,
                "agent": self.agent or current.agent,
                "model": model,
                "system": self.system,
                "tools": self.tools,
                "variant": self.variant,
                "mode": self.mode if self.mode is not None else current.mode,
                "source": self.source if self.source is not None else current.source,
                "user_id": self.userID,
            }
        )


class RuntimeModelAPI(BaseModel):
    id: str
    npm: Optional[str] = None


class RuntimeModelCapabilities(BaseModel):
    temperature: bool = True
    reasoning: bool = False


class RuntimeModelLimit(BaseModel):
    output: Optional[int] = None
    context: Optional[int] = None


class RuntimeModelRef(BaseModel):
    providerID: str
    modelID: str
    id: str
    api: RuntimeModelAPI
    capabilities: RuntimeModelCapabilities = Field(default_factory=RuntimeModelCapabilities)
    options: Dict[str, Any] = Field(default_factory=dict)
    headers: Dict[str, str] = Field(default_factory=dict)
    limit: RuntimeModelLimit = Field(default_factory=RuntimeModelLimit)

    @classmethod
    def from_model_card(
            cls,
            *,
            provider_id: str,
            model_id: str,
            model_card: ModelCard | None = None,
            provider_family: str | None = None,
    ) -> "RuntimeModelRef":
        api_id = model_card.id if model_card is not None else model_id
        output_limit = model_card.get_max_tokens() if model_card is not None else None
        context_limit = model_card.get_context_window() if model_card is not None else None
        return cls(
            providerID=provider_id,
            modelID=model_id,
            id=model_id,
            api=RuntimeModelAPI(id=api_id),
            capabilities=RuntimeModelCapabilities(
                temperature=True,
                reasoning=provider_family in {"anthropic", "openai"},
            ),
            limit=RuntimeModelLimit(output=output_limit, context=context_limit),
        )


class ProviderContext(BaseModel):
    source: Literal["env", "config", "custom", "api"] = "config"
    info: Dict[str, Any] = Field(default_factory=dict)
    options: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_provider_card(
            cls,
            provider: Any | None,
            *,
            source: Literal["env", "config", "custom", "api"] = "config",
    ) -> "ProviderContext":
        if provider is None:
            return cls(source=source)
        return cls(
            source=source,
            info={
                "id": getattr(provider, "id", None),
                "name": getattr(provider, "name", None),
                "family": getattr(provider, "family", None),
                "baseURL": getattr(provider, "base_url", None),
            },
            options={},
        )


class ChatMessageHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: str
    agent: Optional[str] = None
    model: Optional[RuntimeMessageModelRef] = None
    messageID: Optional[str] = None
    variant: Optional[str] = None


class ChatMessageHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    message: RuntimeUserMessage
    parts: List[Any] = Field(default_factory=list)


class ChatParamsHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: str
    agent: Optional[str] = None
    model: RuntimeModelRef
    provider: ProviderContext
    message: RuntimeUserMessage


class ChatParamsHookOutput(BaseModel):
    temperature: Optional[float] = None
    topP: Optional[float] = None
    topK: Optional[int] = None
    options: Dict[str, Any] = Field(default_factory=dict)


class ChatHeadersHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: str
    agent: Optional[str] = None
    model: RuntimeModelRef
    provider: ProviderContext
    message: RuntimeUserMessage


class ChatHeadersHookOutput(BaseModel):
    headers: Dict[str, str] = Field(default_factory=dict)


class CommandExecuteBeforeHookInput(BaseModel):
    command: str
    sessionID: str
    arguments: str


class CommandExecuteBeforeHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    parts: List[Any] = Field(default_factory=list)


class ToolExecuteBeforeHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: str
    callID: str
    tool: str
    messageID: Optional[str] = None
    agent: Optional[str] = None


class ToolExecuteBeforeHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    args: Dict[str, Any] = Field(default_factory=dict)


class ToolExecuteAfterHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: str
    callID: str
    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    messageID: Optional[str] = None
    agent: Optional[str] = None


class ToolExecuteAfterHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    title: str = ""
    output: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    attachments: Optional[List[Any]] = None


class ShellEnvHookInput(BaseModel):
    cwd: str
    sessionID: Optional[str] = None
    callID: Optional[str] = None


class ShellEnvHookOutput(BaseModel):
    env: Dict[str, str] = Field(default_factory=dict)


class ToolDefinitionHookInput(BaseModel):
    toolID: str


class ToolDefinitionHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    description: str = ""
    parameters: Any = None


class ExperimentalChatMessagesTransformHookInput(BaseModel):
    pass


class ExperimentalChatMessagesTransformHookOutput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    messages: List[Any] = Field(default_factory=list)


class ExperimentalChatSystemTransformHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessionID: Optional[str] = None
    model: RuntimeModelRef


class ExperimentalChatSystemTransformHookOutput(BaseModel):
    system: List[str] = Field(default_factory=list)


class ExperimentalSessionCompactingHookInput(BaseModel):
    sessionID: str


class ExperimentalSessionCompactingHookOutput(BaseModel):
    context: List[str] = Field(default_factory=list)
    prompt: Optional[str] = None


class ExperimentalTextCompleteHookInput(BaseModel):
    sessionID: str
    messageID: str
    partID: str


class ExperimentalTextCompleteHookOutput(BaseModel):
    text: str = ""


class EventHookInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    event: Dict[str, Any] = Field(default_factory=dict)


HookResult: TypeAlias = None | Awaitable[None]
PluginHookMap: TypeAlias = Mapping[str, Callable[..., HookResult]]


@runtime_checkable
class SupportsChatMessageHook(Protocol):
    def chat_message(self, input: ChatMessageHookInput, output: ChatMessageHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsChatParamsHook(Protocol):
    def chat_params(self, input: ChatParamsHookInput, output: ChatParamsHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsChatHeadersHook(Protocol):
    def chat_headers(self, input: ChatHeadersHookInput, output: ChatHeadersHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsCommandExecuteBeforeHook(Protocol):
    def command_execute_before(
            self,
            input: CommandExecuteBeforeHookInput,
            output: CommandExecuteBeforeHookOutput,
    ) -> HookResult: ...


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


@runtime_checkable
class SupportsShellEnvHook(Protocol):
    def shell_env(self, input: ShellEnvHookInput, output: ShellEnvHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsToolDefinitionHook(Protocol):
    def tool_definition(self, input: ToolDefinitionHookInput, output: ToolDefinitionHookOutput) -> HookResult: ...


@runtime_checkable
class SupportsExperimentalChatMessagesTransformHook(Protocol):
    def experimental_chat_messages_transform(
            self,
            input: ExperimentalChatMessagesTransformHookInput,
            output: ExperimentalChatMessagesTransformHookOutput,
    ) -> HookResult: ...


@runtime_checkable
class SupportsExperimentalChatSystemTransformHook(Protocol):
    def experimental_chat_system_transform(
            self,
            input: ExperimentalChatSystemTransformHookInput,
            output: ExperimentalChatSystemTransformHookOutput,
    ) -> HookResult: ...


@runtime_checkable
class SupportsExperimentalSessionCompactingHook(Protocol):
    def experimental_session_compacting(
            self,
            input: ExperimentalSessionCompactingHookInput,
            output: ExperimentalSessionCompactingHookOutput,
    ) -> HookResult: ...


@runtime_checkable
class SupportsExperimentalTextCompleteHook(Protocol):
    def experimental_text_complete(
            self,
            input: ExperimentalTextCompleteHookInput,
            output: ExperimentalTextCompleteHookOutput,
    ) -> HookResult: ...


@runtime_checkable
class SupportsEventHook(Protocol):
    def event(self, input: EventHookInput) -> HookResult: ...


PluginInstance: TypeAlias = (
        SupportsChatMessageHook
        | SupportsChatParamsHook
        | SupportsChatHeadersHook
        | SupportsCommandExecuteBeforeHook
        | SupportsToolExecuteBeforeHook
        | SupportsToolExecuteAfterHook
        | SupportsShellEnvHook
        | SupportsToolDefinitionHook
        | SupportsExperimentalChatMessagesTransformHook
        | SupportsExperimentalChatSystemTransformHook
        | SupportsExperimentalSessionCompactingHook
        | SupportsExperimentalTextCompleteHook
        | SupportsEventHook
        | PluginHookMap
)

Plugin = Callable[[PluginContext], PluginInstance | Awaitable[PluginInstance]]
