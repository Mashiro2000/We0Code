"""Memory retrieval — auto-retrieve relevant memories before LLM calls.

Usage::

    context, memories = await MemoryRetrieval.retrieve("用户消息", user_id="...")
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.we0.memory.identity import MemoryIdentityResolver
from we0_agent.core.we0.memory.query_normalizer import MemoryQueryNormalizer
from we0_agent.core.we0.memory.service import MemoryEntry, MemoryService
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.session.prompt_registry import prompts



class MemoryRetrieval:
    """Retrieve relevant memories via semantic search + query rewriting."""

    @staticmethod
    async def search(
            user_text: str,
            *,
            user_id: Optional[str] = None,
            limit: Optional[int] = None,
            threshold: Optional[float] = None,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
            rewrite_query: Optional[bool] = None,
    ) -> List[MemoryEntry]:
        """Search semantic memory using retrieval settings and optional rewrite."""
        if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
            return []
        if not user_text.strip():
            return []

        mem_settings = SettingsStore.current_profile().we0.memory
        effective_limit = limit if limit is not None else mem_settings.max_retrieved_memories
        effective_threshold = (
            threshold if threshold is not None else mem_settings.similarity_threshold
        )
        should_rewrite = (
            mem_settings.query_rewriting if rewrite_query is None else rewrite_query
        )

        pid, mid = MemoryRetrieval._resolve_tool_model(provider_id, model_id)

        rewritten = user_text
        if should_rewrite:
            rewritten = await MemoryRetrieval._rewrite_query(user_text, pid, mid)
        normalized_query = MemoryQueryNormalizer.normalize_cjk_query(rewritten)
        if normalized_query != rewritten:
            logger.debug(
                "[MemoryRetrieval] CJK normalize: {} → {}",
                rewritten[:60],
                normalized_query[:60],
            )

        linked_user_ids = await MemoryIdentityResolver.resolve(user_id)
        return await MemoryService.search(
            normalized_query,
            limit=effective_limit,
            threshold=effective_threshold,
            user_id=user_id,
            user_ids=linked_user_ids,
        )

    @staticmethod
    async def retrieve(
            user_text: str,
            *,
            user_id: Optional[str] = None,
            limit: Optional[int] = None,
            threshold: Optional[float] = None,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> tuple[str, List[MemoryEntry]]:
        """Retrieve relevant memories for the current user message.

        Returns:
            (context_string, used_memories) — context_string is ready
            to inject into Ye; empty string if no memories found.
        """
        if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
            return "", []
        mem_settings = SettingsStore.current_profile().we0.memory
        if not mem_settings.auto_retrieve or not user_text.strip():
            return "", []

        results = await MemoryRetrieval.search(
            user_text,
            user_id=user_id,
            limit=limit,
            threshold=threshold,
            provider_id=provider_id,
            model_id=model_id,
        )
        if not results:
            return "", []

        context = MemoryRetrieval._format(results)
        logger.info("[MemoryRetrieval] retrieved {} memories for query={}", len(results), user_text[:50])
        return context, results

    @staticmethod
    async def _rewrite_query(user_text: str, provider_id: str, model_id: str) -> str:
        """Rewrite user query into English search terms for better recall."""
        try:
            rewritten = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[prompts.get(Constants.PromptKeys.WE0_MEMORY_QUERY_REWRITE)],
                messages=[{"role": "user", "content": user_text}],
                temperature=0.0,
                max_tokens=256,
            ))
            rewritten = rewritten.strip()
            if rewritten:
                logger.debug("[MemoryRetrieval] rewrite: {} → {}", user_text[:60], rewritten[:60])
                return rewritten
        except Exception as e:
            logger.warning("[MemoryRetrieval] query rewrite failed: {}", e)
        return user_text

    @staticmethod
    def _format(memories: List[MemoryEntry]) -> str:
        """Format memories into a context string for Ye injection."""
        lines = [
            "## Relevant Memories",
            "The following are relevant memories from previous conversations:\n",
        ]
        for i, m in enumerate(memories, 1):
            tags = f" [{', '.join(m.metadata.tags)}]" if m.metadata.tags else ""
            temp = (
                f" (temporary, created: {MemoryRetrieval._format_created_at(m.created_at)})"
                if m.metadata.durability == "temporary"
                else ""
            )
            lines.append(f"{i}. {m.content}{tags}{temp}")
        lines.append(
            "\nUse these memories to provide more personalized and contextual responses. "
            "Note: memories marked as \"(temporary)\" may be outdated - use them with appropriate caution "
            "and consider their creation time."
        )
        return "\n".join(lines)

    @staticmethod
    def _format_created_at(raw: str) -> str:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _resolve_tool_model(
            provider_id: Optional[str],
            model_id: Optional[str],
    ) -> tuple[str, str]:
        return We0ToolModelResolver.resolve_optional(provider_id, model_id, use_profile=True)
