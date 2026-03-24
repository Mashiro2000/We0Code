"""Embedding API — wraps litellm.aembedding for async vector generation.

Provider credentials come from the layered ``settings.json`` ``providers`` section
via ``model_card_manager``.
Memory settings only choose provider/model/dimensions.
"""
from __future__ import annotations

from typing import List

from loguru import logger
from pydantic import BaseModel

DEFAULT_MODEL = "text-embedding-3-small"
DEFAULT_DIMENSIONS = 1536


class EmbeddingConfig(BaseModel):
    """Embedding provider configuration."""

    model: str = DEFAULT_MODEL
    dimensions: int = DEFAULT_DIMENSIONS
    api_key: str | None = None
    base_url: str | None = None


async def generate_embedding(text: str, config: EmbeddingConfig) -> List[float]:
    """Generate an embedding vector for the given text."""
    import litellm

    kwargs: dict = {"model": config.model, "input": [text]}
    if config.api_key:
        kwargs["api_key"] = config.api_key
    if config.base_url:
        kwargs["api_base"] = config.base_url
    if config.dimensions:
        kwargs["dimensions"] = config.dimensions

    try:
        response = await litellm.aembedding(**kwargs)
        item = response.data[0]
        # litellm may return dict or object depending on version
        return item["embedding"] if isinstance(item, dict) else item.embedding
    except Exception as e:
        logger.error("[Embedding] failed model={} error={}", config.model, e)
        raise
