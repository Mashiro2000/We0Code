"""Read layered settings.json providers and convert them to ProviderCard / ModelCard."""

from __future__ import annotations

import logging
from os import PathLike
from pathlib import Path
from typing import Any, ClassVar

from litellm import LITELLM_CHAT_PROVIDERS, get_model_info
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import ModelCard, ProviderCard
from we0_agent.core.config.layered_config import LayeredConfigHelper

logger = logging.getLogger(__name__)

_capabilities_cache: dict[str, Any] | None = None


class ProviderModelOptions(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    context_window: int | None = Field(default=None, alias="contextWindow")
    max_output_tokens: int | None = Field(default=None, alias="maxOutputTokens")
    features: list[str] | None = None


class ProviderConfigEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = False
    name: str | None = None
    api_key: SecretStr | None = Field(default=None, alias="apiKey")
    api_base: str | None = Field(default=None, alias="apiBase")
    api_format: str | None = Field(default=None, alias="apiFormat")
    priority: int = 100
    models: list[str] = Field(default_factory=list)
    model_options: dict[str, ProviderModelOptions] = Field(default_factory=dict, alias="modelOptions")


class ProviderConfigRegistry(BaseModel):
    providers: dict[str, ProviderConfigEntry] = Field(default_factory=dict)

    @staticmethod
    def from_payload(payload: object) -> "ProviderConfigRegistry":
        if payload is None:
            return ProviderConfigRegistry()
        if not isinstance(payload, dict):
            raise ValueError("settings.providers must be a JSON object")
        return ProviderConfigRegistry.model_validate({"providers": payload})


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
            merged = LayeredConfigHelper.deep_merge_mapping(
                merged,
                LayeredConfigHelper.load_named_mapping(path, Constants.PathConstants.ProvidersSectionName),
            )

        registry = ProviderConfigRegistry.from_payload(merged)
        ProviderConfigStore._CACHE[key] = registry
        return registry

    @staticmethod
    def clear_cache() -> None:
        ProviderConfigStore._CACHE.clear()


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = LayeredConfigHelper.load_json_value(path)
    except Exception:
        logger.debug("failed to read %s", path, exc_info=True)
        return None
    if not isinstance(payload, dict):
        return None
    return {str(key): value for key, value in payload.items()}


def _capabilities_cache_path() -> Path:
    return Path(Constants.PathConstants.We0clawDir) / "model-capabilities-cache.json"


def _resolve_family(provider_key: str, api_format: str | None) -> str:
    if provider_key in LITELLM_CHAT_PROVIDERS:
        return provider_key
    if api_format == "anthropic":
        return "anthropic"
    return "openai"


def _get_capabilities_cache() -> dict[str, Any]:
    global _capabilities_cache
    if _capabilities_cache is None:
        raw = _read_json(_capabilities_cache_path())
        _capabilities_cache = (raw or {}).get("data", {})
    return _capabilities_cache


def invalidate_capabilities_cache() -> None:
    global _capabilities_cache
    _capabilities_cache = None
    ProviderConfigStore.clear_cache()


def _lookup_capabilities(model_id: str, provider_key: str) -> dict[str, Any] | None:
    cache = _get_capabilities_cache()
    return (
            cache.get(f"{provider_key}:{model_id}")
            or cache.get(model_id)
            or cache.get(f"{provider_key}/{model_id}")
    )


def _build_model_card(
        model_id: str,
        provider_key: str,
        family: str,
        model_options: dict[str, ProviderModelOptions],
) -> ModelCard:
    opts = model_options.get(model_id)
    ctx = opts.context_window if opts is not None else None
    max_out = opts.max_output_tokens if opts is not None else None
    raw_features = opts.features if opts is not None else None
    features: list[str] | None
    if raw_features is None:
        features = None
    else:
        features = [feature.strip() for feature in raw_features if feature.strip()]

    if ctx is None or max_out is None:
        caps = _lookup_capabilities(model_id, provider_key)
        if caps:
            if ctx is None:
                ctx = caps.get("contextWindow")
            if max_out is None:
                max_out = caps.get("maxOutputTokens")

    if ctx is None or max_out is None:
        try:
            info = get_model_info(f"{family}/{model_id}", custom_llm_provider=family)
            if ctx is None:
                ctx = info.get("max_input_tokens") or info.get("max_tokens")
            if max_out is None:
                max_out = info.get("max_output_tokens")
        except Exception:
            pass

    return ModelCard(
        id=model_id,
        name=model_id,
        kind="chat",
        max_tokens=max_out or 4096,
        context_window=ctx or 16384,
        enabled=True,
        provider_id=provider_key,
        features=features,
    )


def load_shared_config(
        project_root: str | PathLike[str] | None = None,
) -> dict[str, ProviderCard] | None:
    registry = ProviderConfigStore.load(project_root)
    if not registry.providers:
        return None

    result: dict[str, ProviderCard] = {}
    for key, entry in registry.providers.items():
        if not entry.enabled:
            continue

        family = _resolve_family(key, entry.api_format)
        models = [
            _build_model_card(model_id, key, family, entry.model_options)
            for model_id in entry.models
        ]
        api_key = entry.api_key.get_secret_value() if entry.api_key is not None else None
        result[key] = ProviderCard(
            id=key,
            name=entry.name or key,
            family=family,
            base_url=entry.api_base,
            api_key=api_key or None,
            enabled=True,
            priority=entry.priority,
            models=models,
        )

    return result or None
