# """Fetch model capabilities from models.dev and cache to ~/.we0claw/model-capabilities-cache.json.
#
# The frontend also writes this cache. Both sides share the same file and format.
# Priority: this cache (models.dev) > litellm.get_model_info > hardcoded defaults.
# """
#
# from __future__ import annotations
#
# import json
# from loguru import logger
# import time
# from pathlib import Path
# from typing import Any
#
# import httpx
#
#
# WE0CLAW_DIR = Path.home() / ".we0claw"
# CAPABILITIES_CACHE_PATH = WE0CLAW_DIR / "model-capabilities-cache.json"
# MODELS_DEV_URL = "https://models.dev/api.json"
# CACHE_TTL_MS = 6 * 60 * 60 * 1000
#
#
# def _is_cache_fresh() -> bool:
#     try:
#         if not CAPABILITIES_CACHE_PATH.is_file():
#             return False
#         raw = json.loads(CAPABILITIES_CACHE_PATH.read_text("utf-8"))
#         fetched_at = raw.get("fetchedAt", 0)
#         return (time.time() * 1000 - fetched_at) < CACHE_TTL_MS
#     except Exception:
#         return False
#
#
# def _parse_capability(model: dict[str, Any]) -> dict[str, Any]:
#     """Parse a raw models.dev model entry into our ModelCapability format."""
#     input_mods: list[str] = (model.get("modalities") or {}).get("input", [])
#     output_mods: list[str] = (model.get("modalities") or {}).get("output", [])
#     limit = model.get("limit") or {}
#     cost = model.get("cost")
#
#     cap: dict[str, Any] = {
#         "vision": "image" in input_mods or "video" in input_mods or model.get("attachment") is True,
#         "imageOutput": "image" in output_mods,
#         "functionCalling": model.get("tool_call") is True,
#         "jsonMode": model.get("structured_output") is True,
#         "streaming": True,
#         "reasoning": model.get("reasoning") is True,
#         "contextWindow": limit.get("context"),
#         "maxOutputTokens": limit.get("output"),
#     }
#
#     if cost:
#         pricing: dict[str, Any] = {}
#         if cost.get("input") is not None:
#             pricing["input"] = cost["input"]
#         if cost.get("output") is not None:
#             pricing["output"] = cost["output"]
#         if cost.get("cache_read") is not None:
#             pricing["cacheRead"] = cost["cache_read"]
#         if cost.get("cache_write") is not None:
#             pricing["cacheWrite"] = cost["cache_write"]
#         if pricing:
#             cap["pricing"] = pricing
#
#     return cap
#
#
# async def fetch_models_dev() -> dict[str, Any] | None:
#     """Download models.dev/api.json, parse into capability map, write cache.
#
#     Returns the data dict {model_key: capability} or None on failure.
#     """
#     try:
#         async with httpx.AsyncClient(timeout=15.0) as client:
#             resp = await client.get(MODELS_DEV_URL)
#             resp.raise_for_status()
#             raw_providers: dict[str, Any] = resp.json()
#     except Exception:
#         logger.warning("failed to fetch models.dev/api.json: {}: {}", type(exc).__name__, exc)
#         return None
#
#     data: dict[str, Any] = {}
#     for provider in raw_providers.values():
#         if not isinstance(provider, dict):
#             continue
#         provider_id = provider.get("id", "")
#         models = provider.get("models")
#         if not models or not isinstance(models, dict):
#             continue
#         for model in models.values():
#             if not isinstance(model, dict) or "id" not in model:
#                 continue
#             cap = _parse_capability(model)
#             model_id = model["id"]
#             data[model_id] = cap
#             if provider_id:
#                 data[f"{provider_id}:{model_id}"] = cap
#
#     cache = {"data": data, "fetchedAt": int(time.time() * 1000)}
#     try:
#         CAPABILITIES_CACHE_PATH.write_text(json.dumps(cache), "utf-8")
#         logger.info("cached {} model capabilities from models.dev", len(data))
#     except Exception:
#         logger.warning("failed to write capabilities cache: {}: {}", type(exc).__name__, exc)
#
#     return data
#
#
# async def ensure_capabilities_cache() -> None:
#     """Ensure the capabilities cache exists and is fresh. Fetch if needed."""
#     if _is_cache_fresh():
#         return
#     await fetch_models_dev()
