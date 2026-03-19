from __future__ import annotations

from typing import List, Literal, Optional

from litellm import LITELLM_CHAT_PROVIDERS
from pydantic import BaseModel, Field

# family → 该系列默认支持的 features
# model 级别可以覆盖（显式写 features=[] 表示不支持任何）
_FAMILY_DEFAULT_FEATURES: dict[str, set[str]] = {
    "anthropic": {"defer_loading"},
}

ModelKind = Literal["chat", "embedding"]


class ModelCard(BaseModel):
    id: str = Field(..., description="model id used in API calls (e.g. gpt-4o)")
    name: str = Field(..., description="human-readable model name")
    kind: ModelKind = Field(
        default="chat",
        description="model kind used for routing and selectors",
    )
    max_tokens: Optional[int] = Field(
        default=4096, description="maximum number of output tokens"
    )
    context_window: Optional[int] = Field(
        default=16384, description="maximum context window size"
    )
    description: str = Field(default="", description="human readable model description")
    enabled: bool = Field(
        default=True, description="whether this model is enabled"
    )
    provider_id: Optional[str] = Field(
        default=None, description="id of the provider this model belongs to"
    )
    features: Optional[List[str]] = Field(
        default=None,
        description=(
            "Supported features for this model. "
            "null/omitted = inherit from family default. "
            "Explicit list (including []) overrides family default. "
            "Known values: 'defer_loading'"
        ),
    )

    def supports(self, feature: str) -> bool:
        if self.features is None:
            return False
        return feature in self.features


class ProviderCard(BaseModel):
    id: str = Field(..., description="provider id used in API calls (e.g. openai)")
    name: str = Field(..., description="human-readable provider name")
    family: str = Field(..., description="family (e.g. openai, anthropic)")
    base_url: Optional[str] = Field(default=None, description="provider url")
    api_key: Optional[str] = Field(default=None, description="provider url")
    enabled: bool = False
    priority: int = Field(
        default=100,
        description="provider priority for fallback (lower number = higher priority)"
    )
    models: List[ModelCard] = Field(default_factory=list)

    def model_post_init(self, __context):
        if self.family not in LITELLM_CHAT_PROVIDERS:
            raise ValueError(
                f"id must be one of {LITELLM_CHAT_PROVIDERS!r}, got {self.family!r}"
            )

        family_features = list(_FAMILY_DEFAULT_FEATURES.get(self.family, set()))

        for m in self.models:
            if m.provider_id and m.provider_id != self.id:
                raise ValueError(
                    f"model '{m.id}' provider_id='{m.provider_id}' "
                    f"does not match its parent provider '{self.id}'"
                )
            m.provider_id = self.id
            # model 没显式写 features（None）→ 注入 family 默认；显式写了则以 model 为准
            if m.features is None:
                m.features = list(family_features)  # 每个 model 独立副本，防 mutable 共享
