from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Optional, cast

from litellm import LITELLM_CHAT_PROVIDERS, get_model_info
from litellm.types.llms.anthropic import AnthropicThinkingParam
from openai.types.shared import Reasoning as OpenAIReasoning
from litellm.types.utils import ModelInfoBase
from pydantic import BaseModel, ConfigDict, Field

@dataclass(frozen=True, slots=True)
class ModelCapabilityDescriptor:
    info_key: str
    label: str

ModelKind = Literal[
    "completion",
    "embedding",
    "image_generation",
    "chat",
    "audio_transcription",
    "audio_speech",
    "audio_generation",
    "responses",
]
ModelFeature = Literal["defer_loading"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"]
ReasoningEffortSetting = ReasoningEffort | OpenAIReasoning
Verbosity = Literal["low", "medium", "high"]

_MODEL_CAPABILITY_DESCRIPTORS: tuple[ModelCapabilityDescriptor, ...] = (
    ModelCapabilityDescriptor("supports_reasoning", "reasoning"),
    ModelCapabilityDescriptor("supports_xhigh_reasoning_effort", "xhigh reasoning"),
    ModelCapabilityDescriptor("supports_system_messages", "system messages"),
    ModelCapabilityDescriptor("supports_function_calling", "function calling"),
    ModelCapabilityDescriptor("supports_tool_choice", "tool choice"),
    ModelCapabilityDescriptor("supports_parallel_function_calling", "parallel tools"),
    ModelCapabilityDescriptor("supports_response_schema", "json schema"),
    ModelCapabilityDescriptor("supports_vision", "vision"),
    ModelCapabilityDescriptor("supports_audio_input", "audio input"),
    ModelCapabilityDescriptor("supports_audio_output", "audio output"),
    ModelCapabilityDescriptor("supports_pdf_input", "pdf input"),
    ModelCapabilityDescriptor("supports_web_search", "web search"),
    ModelCapabilityDescriptor("supports_url_context", "url context"),
    ModelCapabilityDescriptor("supports_prompt_caching", "prompt caching"),
    ModelCapabilityDescriptor("supports_native_streaming", "native streaming"),
    ModelCapabilityDescriptor("supports_assistant_prefill", "assistant prefill"),
    ModelCapabilityDescriptor("supports_computer_use", "computer use"),
)


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


@lru_cache(maxsize=4096)
def _cached_model_info(
    litellm_model: str,
    provider_family: str,
    api_base: str | None,
) -> dict[str, Any] | None:
    try:
        return cast(
            dict[str, Any],
            get_model_info(
                litellm_model,
                custom_llm_provider=provider_family,
                api_base=api_base,
            ),
        )
    except Exception:
        return None


def clear_model_info_cache() -> None:
    _cached_model_info.cache_clear()


class ModelRequestOptions(BaseModel):
    model_config = ConfigDict()

    extra_headers: dict[str, str] = Field(default_factory=dict)
    thinking: AnthropicThinkingParam | None = None
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None


class ModelCard(BaseModel):
    model_config = ConfigDict()

    id: str = Field(..., description="model id used in API calls (e.g. gpt-4o)")
    name: str | None = Field(default=None, description="human-readable model name")
    description: str = Field(default="", description="human readable model description")
    enabled: bool = Field(default=True, description="whether this model is enabled")
    provider_id: str | None = Field(
        default=None, description="id of the provider this model belongs to"
    )
    provider_family: str | None = Field(
        default=None, description="litellm provider family (e.g. openai, anthropic)"
    )
    provider_base_url: str | None = Field(
        default=None, description="provider api base url"
    )
    provider_api_key: str | None = Field(
        default=None,
        description="provider api key",
        exclude=True,
    )
    features: list[ModelFeature] | None = Field(
        default=None,
        description=(
            "Supported features for this model. "
            "Only explicit per-model configuration is respected. "
            "null/omitted = no special features."
        ),
    )
    model_options: ModelRequestOptions = Field(
        default_factory=ModelRequestOptions,
    )
    mode: ModelKind | None = Field(
        default=None,
        description="Optional override when litellm metadata is unavailable.",
    )
    max_tokens: int | None = Field(
        default=None,
        description="Optional override for maximum output tokens.",
    )
    context_window: int | None = Field(
        default=None,
        description="Optional override for maximum context window size.",
    )

    def supports(self, feature: str) -> bool:
        if self.features is None:
            return False
        return feature in self.features

    def get_info(self) -> ModelInfoBase | None:
        if not self.provider_family:
            return None
        raw = _cached_model_info(
            f"{self.provider_family}/{self.id}",
            self.provider_family,
            self.provider_base_url,
        )
        if raw is None:
            return None
        return cast(ModelInfoBase, raw)

    def get_mode(self) -> ModelKind | None:
        if self.mode is not None:
            return self.mode
        info = self.get_info()
        if info is None:
            return None
        value = info.get("mode")
        return value if isinstance(value, str) else None

    def get_litellm_key(self) -> str | None:
        info = self.get_info()
        if info is None:
            return None
        value = info.get("key")
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    def get_context_window(self) -> int | None:
        if self.context_window is not None:
            return self.context_window
        info = self.get_info()
        if info is None:
            return None
        return _coerce_int(info.get("max_input_tokens") or info.get("max_tokens"))

    def get_max_tokens(self) -> int | None:
        if self.max_tokens is not None:
            return self.max_tokens
        info = self.get_info()
        if info is None:
            return None
        return _coerce_int(info.get("max_output_tokens") or info.get("max_tokens"))

    def get_capability_labels(self) -> tuple[str, ...]:
        info = self.get_info()
        if info is None:
            return ()

        labels: list[str] = []
        for descriptor in _MODEL_CAPABILITY_DESCRIPTORS:
            if info.get(descriptor.info_key) is True:
                labels.append(descriptor.label)
        return tuple(labels)

    def supports_prompt_caching(self) -> bool:
        info = self.get_info()
        if info is None:
            return False
        return info.get("supports_prompt_caching") is True

    def resolve_max_tokens(self, requested: int | None = None) -> int | None:
        if requested is not None:
            return requested
        return self.get_max_tokens()

    def resolve_reasoning_effort(
        self,
        requested: ReasoningEffortSetting | None = None,
    ) -> ReasoningEffortSetting | None:
        return requested or self.model_options.reasoning_effort

    def resolve_verbosity(
        self,
        requested: Verbosity | None = None,
    ) -> Verbosity | None:
        return requested or self.model_options.verbosity

    def resolve_thinking(
        self,
        requested: AnthropicThinkingParam | None = None,
    ) -> AnthropicThinkingParam | None:
        return requested or self.model_options.thinking

    def resolve_extra_headers(
        self,
        requested: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = dict(self.model_options.extra_headers)
        headers.update(dict(requested or {}))
        return headers


class ProviderCard(BaseModel):
    id: str = Field(..., description="provider id used in API calls (e.g. openai)")
    name: str = Field(..., description="human-readable provider name")
    family: str = Field(..., description="family (e.g. openai, anthropic)")
    base_url: str | None = Field(default=None, description="provider api base url")
    api_key: str | None = Field(default=None, description="provider api key")
    auth_style: Literal["x_api_key", "bearer"] | None = Field(
        default=None, description="override auth style for API calls (x_api_key or bearer)"
    )
    enabled: bool = False
    priority: int = Field(
        default=100,
        description="provider priority for fallback (lower number = higher priority)",
    )
    models: list[ModelCard] = Field(default_factory=list)

    def model_post_init(self, __context: Any) -> None:
        if self.family not in LITELLM_CHAT_PROVIDERS:
            raise ValueError(
                f"id must be one of {LITELLM_CHAT_PROVIDERS!r}, got {self.family!r}"
            )

        for model in self.models:
            if model.provider_id and model.provider_id != self.id:
                raise ValueError(
                    f"model '{model.id}' provider_id='{model.provider_id}' "
                    f"does not match its parent provider '{self.id}'"
                )
            model.provider_id = self.id
            model.provider_family = self.family
            model.provider_base_url = self.base_url
            model.provider_api_key = self.api_key
            if model.name is None:
                model.name = model.id
