"""Read ~/.we0claw/config.json and convert to ProviderCard / ModelCard / chat settings."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from litellm import LITELLM_CHAT_PROVIDERS, get_model_info

from we0_agent.common.domain.entities.model_card import ModelCard, ProviderCard

logger = logging.getLogger(__name__)

WE0CLAW_DIR = Path.home() / ".we0claw"
CONFIG_PATH = WE0CLAW_DIR / "config.json"
MODELS_CACHE_PATH = WE0CLAW_DIR / "provider-models-cache.json"
CAPABILITIES_CACHE_PATH = WE0CLAW_DIR / "model-capabilities-cache.json"

_capabilities_cache: dict[str, Any] | None = None


@dataclass
class SharedChatSettings:
    default: dict[str, str] | None = None
    tiers: dict[str, dict[str, str] | None] = field(default_factory=lambda: {
        "fast": None, "pro": None, "max": None,
    })
    reasoning_enabled: bool = False
    reasoning_budget_tokens: int = 2048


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


def _lookup_capabilities(model_id: str, provider_key: str) -> dict[str, Any] | None:
    """Look up model info from model-capabilities-cache.json.

    Tries keys: provider/model, then bare model.
    """
    cache = _get_capabilities_cache()
    return cache.get(f"{provider_key}/{model_id}") or cache.get(model_id)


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
    )


def _load_cached_model_ids(provider_key: str) -> list[str]:
    cache = _read_json(MODELS_CACHE_PATH)
    if not cache or provider_key not in cache:
        return []
    entries = cache[provider_key]
    if isinstance(entries, list):
        return [e["id"] if isinstance(e, dict) else str(e) for e in entries]
    return []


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
        if not model_ids:
            model_ids = _load_cached_model_ids(key)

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


def load_shared_chat_settings() -> SharedChatSettings | None:
    """Load chat settings (default model, tiers, reasoning) from config.json.

    Returns None if config does not exist.
    """
    data = _read_config()
    if data is None:
        return None

    model_section: dict[str, Any] = data.get("model") or {}

    default_raw = model_section.get("default")
    default_ref = default_raw if isinstance(default_raw, dict) and "provider" in default_raw and "model" in default_raw else None

    tiers_raw: dict[str, Any] = model_section.get("tiers") or {}
    tiers: dict[str, dict[str, str] | None] = {}
    for name in ("fast", "pro", "max"):
        t = tiers_raw.get(name)
        tiers[name] = t if isinstance(t, dict) and "provider" in t and "model" in t else None

    reasoning_raw: dict[str, Any] = model_section.get("reasoning") or {}

    return SharedChatSettings(
        default=default_ref,
        tiers=tiers,
        reasoning_enabled=reasoning_raw.get("enabled", False),
        reasoning_budget_tokens=reasoning_raw.get("budgetTokens", 2048),
    )


def load_shared_default_model() -> tuple[str, str] | None:
    """Return (provider_key, model_id) from config's model.default field."""
    settings = load_shared_chat_settings()
    if settings is None or settings.default is None:
        return None
    return settings.default["provider"], settings.default["model"]
