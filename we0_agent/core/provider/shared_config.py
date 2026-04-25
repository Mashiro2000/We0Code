"""Load layered provider config and compose runtime ProviderCard / ModelCard objects."""

from __future__ import annotations

from os import PathLike
from pathlib import Path
from collections.abc import Mapping
from copy import deepcopy
from typing import Any, ClassVar, Literal, cast

from litellm import LITELLM_CHAT_PROVIDERS
from litellm.types.llms.anthropic import AnthropicThinkingParam
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import (
    ModelCard,
    ModelFeature,
    ModelKind,
    ModelRequestOptions,
    ProviderCard,
    ReasoningEffort,
    ReasoningEffortSetting,
    Verbosity,
    clear_model_info_cache,
)
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.provider.provider_model_discovery import ProviderModelDiscoveryService


class ModelOverride(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    mode: ModelKind | None = None
    max_tokens: int | None = None
    context_window: int | None = None
    features: list[ModelFeature] | None = None
    extra_headers: dict[str, str] | None = None
    thinking: AnthropicThinkingParam | None = None
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None

    def to_model_options(self) -> ModelRequestOptions:
        extra_headers = (
            {
                str(key): str(value)
                for key, value in self.extra_headers.items()
                if str(key).strip()
            }
            if self.extra_headers is not None
            else {}
        )
        return ModelRequestOptions(
            extra_headers=extra_headers,
            thinking=self.thinking,
            reasoning_effort=self.reasoning_effort,
            verbosity=self.verbosity,
        )


class ProviderModelEntry(ModelOverride):
    id: str


class ProviderConfigEntry(ModelOverride):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    api_key: SecretStr | None = None
    api_base: str | None = None
    family: str | None = None
    auth_style: Literal["x_api_key", "bearer"] | None = None
    priority: int = 100
    models: list[ProviderModelEntry] = Field(default_factory=list)


class ProviderConfigNormalizer:
    @staticmethod
    def normalize_registry_payload(payload: object) -> dict[str, dict[str, object]]:
        if payload is None:
            return {}
        if not isinstance(payload, Mapping):
            raise ValueError("settings.providers must be a JSON object")

        normalized: dict[str, dict[str, object]] = {}
        for provider_id, raw_entry in payload.items():
            provider_key = str(provider_id).strip()
            if not provider_key:
                continue
            if not isinstance(raw_entry, Mapping):
                raise ValueError(f'provider "{provider_key}" must be a JSON object')
            normalized[provider_key] = ProviderConfigNormalizer.normalize_provider_mapping(
                cast(Mapping[str, object], raw_entry),
                provider_id=provider_key,
            )
        return normalized

    @staticmethod
    def normalize_provider_mapping(
        raw: Mapping[str, object],
        *,
        provider_id: str | None = None,
    ) -> dict[str, object]:
        provider = LayeredConfigHelper.mapping_to_object_dict(raw)
        ProviderConfigNormalizer._reject_legacy_api_format_fields(
            provider,
            provider_id=provider_id,
        )
        ProviderConfigNormalizer._reject_legacy_model_options(
            provider,
            provider_id=provider_id,
        )
        ProviderConfigNormalizer._rename_key(provider, "apiKey", "api_key")
        ProviderConfigNormalizer._rename_key(provider, "apiBase", "api_base")
        ProviderConfigNormalizer._rename_key(provider, "authStyle", "auth_style")
        ProviderConfigNormalizer._normalize_reasoning_fields(provider)
        provider["models"] = ProviderConfigNormalizer.normalize_model_entries(provider.get("models"))
        return provider

    @staticmethod
    def normalize_model_entries(raw_models: object) -> list[dict[str, object]]:
        ordered_ids: list[str] = []
        models_by_id: dict[str, dict[str, object]] = {}

        if isinstance(raw_models, list):
            for item in raw_models:
                if isinstance(item, str):
                    model_id = item.strip()
                    if not model_id:
                        continue
                    ordered_ids.append(model_id)
                    models_by_id.setdefault(model_id, {"id": model_id})
                    continue
                if isinstance(item, Mapping):
                    model = ProviderConfigNormalizer.normalize_model_mapping(
                        cast(Mapping[str, object], item)
                    )
                    model_id = str(model.get("id") or "").strip()
                    if not model_id:
                        continue
                    ordered_ids.append(model_id)
                    models_by_id[model_id] = model

        return [
            deepcopy(models_by_id[model_id])
            for model_id in ordered_ids
            if model_id in models_by_id
        ]

    @staticmethod
    def normalize_model_mapping(raw: Mapping[str, object]) -> dict[str, object]:
        model = LayeredConfigHelper.mapping_to_object_dict(raw)
        model_id = str(model.get("id") or "").strip()
        if model_id:
            model["id"] = model_id
        ProviderConfigNormalizer._rename_key(model, "maxOutputTokens", "max_tokens")
        ProviderConfigNormalizer._rename_key(model, "contextWindow", "context_window")
        ProviderConfigNormalizer._normalize_reasoning_fields(model)
        return model

    @staticmethod
    def _normalize_reasoning_fields(mapping: dict[str, object]) -> None:
        ProviderConfigNormalizer._rename_key(mapping, "extraHeaders", "extra_headers")
        ProviderConfigNormalizer._rename_key(mapping, "reasoningEffort", "reasoning_effort")

        reasoning_raw = mapping.get("reasoning")
        if isinstance(reasoning_raw, Mapping):
            reasoning = LayeredConfigHelper.mapping_to_object_dict(
                cast(Mapping[Any, Any], reasoning_raw)
            )
            ProviderConfigNormalizer._rename_key(reasoning, "reasoningEffort", "reasoning_effort")
            if "reasoning_effort" in reasoning and "reasoning_effort" not in mapping:
                mapping["reasoning_effort"] = deepcopy(reasoning["reasoning_effort"])
            if "verbosity" in reasoning and "verbosity" not in mapping:
                mapping["verbosity"] = deepcopy(reasoning["verbosity"])
            if "thinking" in reasoning and "thinking" not in mapping:
                mapping["thinking"] = ProviderConfigNormalizer._normalize_thinking_payload(
                    reasoning.get("thinking")
                )
        mapping.pop("reasoning", None)

        if "thinking" in mapping:
            mapping["thinking"] = ProviderConfigNormalizer._normalize_thinking_payload(
                mapping.get("thinking")
            )

    @staticmethod
    def _normalize_thinking_payload(value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        normalized = LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[Any, Any], value))
        ProviderConfigNormalizer._rename_key(normalized, "budgetTokens", "budget_tokens")
        return normalized

    @staticmethod
    def _rename_key(
        mapping: dict[str, object],
        old_key: str,
        new_key: str,
    ) -> None:
        if old_key in mapping and new_key not in mapping:
            mapping[new_key] = mapping.pop(old_key)

    @staticmethod
    def _reject_legacy_model_options(
        mapping: Mapping[str, object],
        *,
        provider_id: str | None = None,
    ) -> None:
        for field in ("modelOptions", "model_options"):
            if field not in mapping:
                continue
            provider_label = f'provider "{provider_id}"' if provider_id else "provider config"
            raise ValueError(
                f'{provider_label} uses deprecated "{field}". '
                "Move per-model overrides into each object inside providers.<provider>.models."
            )

    @staticmethod
    def _reject_legacy_api_format_fields(
        mapping: Mapping[str, object],
        *,
        provider_id: str | None = None,
    ) -> None:
        for field in ("apiFormat", "api_format"):
            if field not in mapping:
                continue
            provider_label = f'provider "{provider_id}"' if provider_id else "provider config"
            raise ValueError(
                f'{provider_label} uses deprecated "{field}". '
                'Use "family" instead.'
            )


class ProviderConfigRegistry(BaseModel):
    providers: dict[str, ProviderConfigEntry] = Field(default_factory=dict)

    @staticmethod
    def from_payload(payload: object) -> "ProviderConfigRegistry":
        normalized = ProviderConfigNormalizer.normalize_registry_payload(payload)
        return ProviderConfigRegistry(
            providers={
                provider_id: ProviderConfigEntry.model_validate(entry)
                for provider_id, entry in normalized.items()
            }
        )


class ProviderConfigStore:
    _CACHE: ClassVar[dict[str, ProviderConfigRegistry]] = {}

    @staticmethod
    def config_paths(
        project_root: str | PathLike[str] | None = None,
    ) -> tuple[Path, ...]:
        return LayeredConfigHelper.settings_paths(
            project_root=None if project_root is None else Path(project_root),
        )

    @staticmethod
    def load(
        project_root: str | PathLike[str] | None = None,
    ) -> ProviderConfigRegistry:
        paths = ProviderConfigStore.config_paths(project_root)
        key = LayeredConfigHelper.cache_key(paths)
        cached = ProviderConfigStore._CACHE.get(key)
        if cached is not None:
            return cached

        merged: dict[str, object] = {}
        for path in paths:
            merged = ProviderConfigStore._merge_registry_payload(
                merged,
                ProviderConfigNormalizer.normalize_registry_payload(
                    LayeredConfigHelper.load_named_mapping(
                        path,
                        Constants.PathConstants.providers_section_name,
                    )
                ),
            )

        registry = ProviderConfigRegistry.from_payload(merged)
        ProviderConfigStore._CACHE[key] = registry
        return registry

    @staticmethod
    def _merge_registry_payload(
        base: dict[str, object],
        override: dict[str, dict[str, object]],
    ) -> dict[str, object]:
        merged = deepcopy(base)
        for provider_id, override_entry in override.items():
            existing = merged.get(provider_id)
            if isinstance(existing, Mapping):
                merged[provider_id] = ProviderConfigStore._merge_provider_entry(
                    LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[Any, Any], existing)),
                    override_entry,
                )
                continue
            merged[provider_id] = deepcopy(override_entry)
        return merged

    @staticmethod
    def _merge_provider_entry(
        base: dict[str, object],
        override: dict[str, object],
    ) -> dict[str, object]:
        merged = deepcopy(base)
        for key, value in override.items():
            if key == "models" and isinstance(value, list):
                merged[key] = ProviderConfigStore._merge_model_entries(
                    cast(list[dict[str, object]], merged.get("models") or []),
                    cast(list[dict[str, object]], value),
                )
                continue
            merged[key] = deepcopy(value)
        return merged

    @staticmethod
    def _merge_model_entries(
        base_models: list[dict[str, object]],
        override_models: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        base_by_id = {
            str(model.get("id") or "").strip(): deepcopy(model)
            for model in base_models
            if str(model.get("id") or "").strip()
        }
        merged: list[dict[str, object]] = []
        for override_model in override_models:
            model_id = str(override_model.get("id") or "").strip()
            if not model_id:
                continue
            combined = deepcopy(base_by_id.get(model_id, {"id": model_id}))
            combined.update(deepcopy(override_model))
            merged.append(combined)
        return merged

    @staticmethod
    def clear_cache() -> None:
        ProviderConfigStore._CACHE.clear()


class ProviderRuntimeStore:
    _CACHE: ClassVar[dict[str, dict[str, ProviderCard] | None]] = {}

    @staticmethod
    def cache_key(
        project_root: str | PathLike[str] | None = None,
    ) -> str:
        return LayeredConfigHelper.cache_key(ProviderConfigStore.config_paths(project_root))

    @staticmethod
    def load(
        project_root: str | PathLike[str] | None = None,
    ) -> dict[str, ProviderCard] | None:
        key = ProviderRuntimeStore.cache_key(project_root)
        if key in ProviderRuntimeStore._CACHE:
            return ProviderRuntimeStore._CACHE[key]

        try:
            registry = ProviderConfigStore.load(project_root)
        except Exception as exc:
            logger.warning(
                "failed to load provider config: {}: {}",
                type(exc).__name__,
                exc,
            )
            ProviderRuntimeStore._CACHE[key] = None
            return None
        if not registry.providers:
            ProviderRuntimeStore._CACHE[key] = None
            return None

        result: dict[str, ProviderCard] = {}
        for provider_id, entry in registry.providers.items():
            if not entry.enabled:
                continue

            family = ProviderRuntimeBuilder.resolve_family(provider_id, entry.family)
            provider_model_options = entry.to_model_options()
            api_key = (
                entry.api_key.get_secret_value().strip() if entry.api_key is not None else ""
            )
            api_base = ProviderModelDiscoveryService.resolve_api_base(
                provider_id,
                family,
                (entry.api_base or "").strip() or None,
            )
            if not ProviderModelDiscoveryService.has_runtime_endpoint(
                provider_id,
                family,
                (entry.api_base or "").strip() or None,
            ):
                continue
            models = [
                ProviderRuntimeBuilder.build_model_card(
                    model_id=model.id,
                    provider_id=provider_id,
                    family=family,
                    api_base=api_base,
                    api_key=api_key or None,
                    override=model,
                    provider_model_options=provider_model_options,
                )
                for model in entry.models
            ]
            if not models:
                continue

            result[provider_id] = ProviderCard(
                id=provider_id,
                name=entry.name or provider_id,
                family=family,
                base_url=api_base,
                api_key=api_key or None,
                auth_style=entry.auth_style,
                enabled=True,
                priority=entry.priority,
                models=models,
            )

        ProviderRuntimeStore._CACHE[key] = result or None
        return ProviderRuntimeStore._CACHE[key]

    @staticmethod
    def clear_cache() -> None:
        ProviderRuntimeStore._CACHE.clear()


class ProviderRuntimeBuilder:
    @staticmethod
    def resolve_family(provider_key: str, family: str | None) -> str:
        normalized_family = (family or "").strip()
        if normalized_family in LITELLM_CHAT_PROVIDERS:
            return normalized_family
        if provider_key in LITELLM_CHAT_PROVIDERS:
            return provider_key
        return "openai"

    @staticmethod
    def normalize_features(raw: list[ModelFeature] | None) -> list[ModelFeature] | None:
        if raw is None:
            return None
        normalized: list[ModelFeature] = []
        for item in raw:
            value = str(item).strip()
            if not value:
                continue
            normalized.append(cast(ModelFeature, value))
        return normalized

    @staticmethod
    def build_model_card(
        *,
        model_id: str,
        provider_id: str,
        family: str,
        api_base: str | None,
        api_key: str | None,
        override: ProviderModelEntry | None,
        provider_model_options: ModelRequestOptions | None = None,
    ) -> ModelCard:
        model_override = override or ProviderModelEntry(id=model_id)
        merged_model_options = ProviderRuntimeBuilder.merge_model_options(
            provider_options=provider_model_options,
            model_options=model_override.to_model_options(),
        )
        return ModelCard(
            id=model_id,
            name=model_override.name or model_id,
            description=model_override.description or "",
            enabled=True if model_override.enabled is None else model_override.enabled,
            provider_id=provider_id,
            provider_family=family,
            provider_base_url=api_base,
            provider_api_key=api_key,
            features=ProviderRuntimeBuilder.normalize_features(model_override.features),
            model_options=merged_model_options,
            mode=model_override.mode,
            max_tokens=model_override.max_tokens,
            context_window=model_override.context_window,
        )

    @staticmethod
    def merge_model_options(
        *,
        provider_options: ModelRequestOptions | None,
        model_options: ModelRequestOptions,
    ) -> ModelRequestOptions:
        provider_headers = (
            dict(provider_options.extra_headers) if provider_options is not None else {}
        )
        merged_headers = {
            **provider_headers,
            **dict(model_options.extra_headers),
        }
        provider_thinking = provider_options.thinking if provider_options is not None else None
        provider_reasoning_effort = (
            provider_options.reasoning_effort if provider_options is not None else None
        )
        provider_verbosity = provider_options.verbosity if provider_options is not None else None
        return ModelRequestOptions(
            extra_headers=merged_headers,
            thinking=deepcopy(
                model_options.thinking if model_options.thinking is not None else provider_thinking
            ),
            reasoning_effort=(
                model_options.reasoning_effort
                if model_options.reasoning_effort is not None
                else provider_reasoning_effort
            ),
            verbosity=(
                model_options.verbosity
                if model_options.verbosity is not None
                else provider_verbosity
            ),
        )
