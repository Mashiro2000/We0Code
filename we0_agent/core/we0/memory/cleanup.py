"""Memory cleanup — remove expired temporary memories.

1:1 with We0's cleanupTemporaryMemories (beautified.js L32380-32418):
  1. Use context text to do semantic search (limit=20, threshold=0.3)
  2. Filter results to temporary memories only
  3. Send to LLM to judge which are outdated
  4. Delete selected ones

Usage::

    deleted = await MemoryCleanup.run(context="User is now working on project X")
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import List, Optional

from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.we0.memory.identity import MemoryIdentityResolver
from we0_agent.core.we0.memory.service import MemoryService
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry



class MemoryCleanupRecord(BaseModel):
    id: str
    content: str


class MemoryCleanupResult(BaseModel):
    deleted: List[MemoryCleanupRecord] = Field(default_factory=list)

    @property
    def deleted_count(self) -> int:
        return len(self.deleted)


class MemoryCleanup:
    """Analyze and delete outdated temporary memories."""

    @staticmethod
    async def run(
            context: str = "",
            *,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
            user_id: Optional[str] = None,
    ) -> int:
        """Run cleanup via semantic search + LLM judgment.

        Args:
            context: Current conversation text (used for semantic search).

        Returns number of memories deleted.
        """
        result = await MemoryCleanup.run_detailed(
            context=context,
            provider_id=provider_id,
            model_id=model_id,
            user_id=user_id,
        )
        return result.deleted_count

    @staticmethod
    async def run_detailed(
            context: str = "",
            *,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
            user_id: Optional[str] = None,
            session_id: Optional[str] = None,
    ) -> MemoryCleanupResult:
        """Run cleanup and return deleted memory records."""
        result = MemoryCleanupResult()
        if session_id:
            decision = await RuntimeGate.main_agent_only_decision(
                session_id,
                action="Memory cleanup",
            )
            if decision is not None:
                return result
        if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
            return result
        if not context.strip():
            return result

        # Step 1: Semantic search related memories, then filter temporary
        linked_user_ids = await MemoryIdentityResolver.resolve(user_id)
        related = await MemoryService.search(
            context,
            limit=20,
            threshold=0.3,
            user_id=user_id,
            user_ids=linked_user_ids,
        )
        temporaries = [m for m in related if m.metadata.durability == "temporary"]

        if not temporaries:
            logger.debug("[MemoryCleanup] no temporary memories related to context")
            return result

        pid, mid = MemoryCleanup._resolve_tool_model(provider_id, model_id)

        # Step 2: Ask LLM which to delete
        now = datetime.now(timezone.utc)
        memory_list = "\n".join(
            f'- id: "{m.id}", created: "{MemoryCleanup._format_created_at(m.created_at)}", content: "{m.content}"'
            for m in temporaries
        )

        user_prompt = (
            f"Current date and time: {now.isoformat()}\n\n"
            f"Current conversation context:\n{context}\n\n"
            f"Temporary memories related to this conversation:\n{memory_list}"
        )

        try:
            with RuntimeLaneRegistry.enter(label=RuntimeLabel.MEMORY_CLEANUP):
                raw = await completion(CompletionInput(
                    provider_id=pid, model_id=mid,
                    system=[prompts.get(Constants.PromptKeys.WE0_MEMORY_CLEANUP)],
                    messages=[{"role": "user", "content": user_prompt}],
                    temperature=0.0, max_tokens=512,
                ))
        except Exception as e:
            logger.error("[MemoryCleanup] LLM call failed: {}", e)
            return result

        ids_to_delete = MemoryCleanup._parse_ids(raw)
        if not ids_to_delete:
            return result

        candidates_by_id = {m.id: m for m in temporaries}
        for mid_del in ids_to_delete:
            candidate = candidates_by_id.get(mid_del)
            if candidate is None:
                continue
            if await MemoryService.delete(mid_del):
                result.deleted.append(
                    MemoryCleanupRecord(id=candidate.id, content=candidate.content)
                )

        logger.info(
            "[MemoryCleanup] deleted {}/{} temporary memories",
            result.deleted_count,
            len(temporaries),
        )
        return result

    @staticmethod
    def _parse_ids(raw: str) -> List[str]:
        match = re.search(r"\[[\s\S]*?\]", raw)
        if not match:
            return []
        try:
            ids = json.loads(match.group())
            return [str(i) for i in ids if i] if isinstance(ids, list) else []
        except (json.JSONDecodeError, ValueError):
            return []

    @staticmethod
    def _resolve_tool_model(
            provider_id: Optional[str],
            model_id: Optional[str],
    ) -> tuple[str, str]:
        return We0ToolModelResolver.resolve_optional(provider_id, model_id, use_profile=True)

    @staticmethod
    def _format_created_at(raw: str) -> str:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
