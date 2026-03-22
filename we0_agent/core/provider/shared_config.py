"""Read ~/.we0claw/config.json and convert provider definitions to ProviderCard / ModelCard."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from litellm import LITELLM_CHAT_PROVIDERS, get_model_info

from we0_agent.common.domain.entities.model_card import ModelCard, ProviderCard

logger = logging.getLogger(__name__)

WE0CLAW_DIR = Path.home() / ".we0claw"
CONFIG_PATH = WE0CLAW_DIR / "config.json"
CAPABILITIES_CACHE_PATH = WE0CLAW_DIR / "model-capabilities-cache.json"

_capabilities_cache: dict[str, Any] | None = None

def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text("utf-8")) if path.is_file() else None
    except Exception:
        logger.debug("failed to read %s", path, exc_info=True)
        return None


def _resolve_family(provider_key: str, api_format: str | None) -> str:
    if provider_key in LITELLM_CHAT_PROVIDERS:
        return provider_key
    if api_format == "anthropic":
        return "anthropic"
    return "openai"


def _get_capabilities_cache() -> dict[str, Any]:
    global _capabilities_cache
    if _capabilities_cache is None:
        raw = _read_json(CAPABILITIES_CACHE_PATH)
        _capabilities_cache = (raw or {}).get("data", {})
    return _capabilities_cache


def invalidate_capabilities_cache() -> None:
    global _capabilities_cache
    _capabilities_cache = None


def _lookup_capabilities(model_id: str, provider_key: str) -> dict[str, Any] | None:
    """Look up model info from model-capabilities-cache.json.

    Tries keys in order: provider:model, bare model, provider/model.
    """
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
    model_options: dict[str, Any] | None = None,
) -> ModelCard:
    # 1. user override (highest priority)
    opts = (model_options or {}).get(model_id, {})
    ctx = opts.get("contextWindow")
    max_out = opts.get("maxOutputTokens")
    raw_features = opts.get("features")
    features: list[str] | None
    if raw_features is None:
        features = None
    else:
        features = [
            str(feature).strip()
            for feature in raw_features
            if str(feature).strip()
        ]

    # 2. models.dev capabilities cache
    if ctx is None or max_out is None:
        caps = _lookup_capabilities(model_id, provider_key)
        if caps:
            if ctx is None:
                ctx = caps.get("contextWindow")
            if max_out is None:
                max_out = caps.get("maxOutputTokens")

    # 3. litellm (backup)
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


def _read_config() -> dict[str, Any] | None:
    return _read_json(CONFIG_PATH)


def load_shared_config() -> dict[str, ProviderCard] | None:
    """Parse ~/.we0claw/config.json into {provider_key: ProviderCard}.

    Returns None if the config file does not exist or has no enabled providers.
    """
    data = _read_config()
    if data is None:
        return None

    providers_raw: dict[str, Any] = data.get("providers", {})
    if not providers_raw:
        return None

    result: dict[str, ProviderCard] = {}
    for key, entry in providers_raw.items():
        if not isinstance(entry, dict):
            continue
        if not entry.get("enabled", False):
            continue

        api_format = entry.get("apiFormat")
        family = _resolve_family(key, api_format)

        model_ids: list[str] = entry.get("models") or []

        model_options = entry.get("modelOptions")
        models = [
            _build_model_card(mid, key, family, model_options)
            for mid in model_ids
        ]

        api_key = entry.get("apiKey") or ""
        base_url = entry.get("apiBase")

        result[key] = ProviderCard(
            id=key,
            name=entry.get("name") or key,
            family=family,
            base_url=base_url,
            api_key=api_key if api_key else None,
            enabled=True,
            models=models,
        )

    return result if result else None
