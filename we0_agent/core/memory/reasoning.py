"""Shared LLM reasoning helpers for memory operations.

Aligns explicit memory tools with Alma's automatic extraction flow:
  - delete: semantic candidate search -> LLM judges exact rows to delete
  - dedup: semantic candidate search -> LLM judges redundancy
"""
from __future__ import annotations

import json
import re
from typing import Optional

from pydantic import BaseModel, Field

from we0_agent.core.memory.identity import MemoryIdentityResolver
from we0_agent.core.memory.service import MemoryEntry, MemoryService
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import CompletionInput, completion

_ARRAY_RE = re.compile(r"\[[\d,\s]*\]")
_OBJECT_RE = re.compile(r"\{[\s\S]*\}")


class MemoryDeleteResult(BaseModel):
    candidates: list[MemoryEntry] = Field(default_factory=list)
    deleted: list[MemoryEntry] = Field(default_factory=list)

    @property
    def deleted_count(self) -> int:
        return len(self.deleted)


class MemoryReasoningService:
    """LLM-assisted delete and dedup checks shared by memory entry points."""

    @staticmethod
    def resolve_tool_model(
            provider_id: Optional[str],
            model_id: Optional[str],
    ) -> tuple[str, str]:
        if provider_id and model_id:
            return provider_id, model_id
        return model_card_manager.get_tier_model_ids("fast")

    @staticmethod
    async def delete_by_description(
            description: str,
            *,
            user_id: Optional[str] = None,
            user_ids: Optional[list[str]] = None,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> MemoryDeleteResult:
        scoped_user_ids = user_ids
        if scoped_user_ids is None and user_id:
            scoped_user_ids = await MemoryIdentityResolver.resolve(user_id)

        candidates = await MemoryService.search(
            description,
            limit=10,
            threshold=0.0,
            user_id=user_id,
            user_ids=scoped_user_ids,
        )
        if not candidates:
            return MemoryDeleteResult()

        pid, mid = MemoryReasoningService.resolve_tool_model(provider_id, model_id)
        indices = await MemoryReasoningService._select_delete_indices(
            description,
            candidates,
            provider_id=pid,
            model_id=mid,
        )

        deleted: list[MemoryEntry] = []
        seen: set[int] = set()
        for idx in indices:
            if not isinstance(idx, int) or idx in seen:
                continue
            seen.add(idx)
            if idx < 1 or idx > len(candidates):
                continue
            entry = candidates[idx - 1]
            if await MemoryService.delete(entry.id):
                deleted.append(entry)

        return MemoryDeleteResult(candidates=candidates, deleted=deleted)

    @staticmethod
    async def is_duplicate(
            content: str,
            *,
            user_id: Optional[str] = None,
            user_ids: Optional[list[str]] = None,
            embedding: Optional[list[float]] = None,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> bool:
        scoped_user_ids = user_ids
        if scoped_user_ids is None and user_id:
            scoped_user_ids = await MemoryIdentityResolver.resolve(user_id)

        similar = await MemoryService.search(
            content,
            limit=5,
            threshold=0.3,
            user_id=user_id,
            user_ids=scoped_user_ids,
            embedding=embedding,
        )
        if not similar:
            return False

        pid, mid = MemoryReasoningService.resolve_tool_model(provider_id, model_id)
        prompt_text = MemoryReasoningService._build_duplicate_prompt(content, similar)

        try:
            raw = await completion(CompletionInput(
                provider_id=pid,
                model_id=mid,
                messages=[{"role": "user", "content": prompt_text}],
                temperature=0.0,
                max_tokens=256,
            ))
        except Exception:
            return False

        match = _OBJECT_RE.search(raw)
        if not match:
            return False
        try:
            result = json.loads(match.group())
        except (json.JSONDecodeError, ValueError):
            return False
        return result.get("isDuplicate", False) is True

    @staticmethod
    async def _select_delete_indices(
            description: str,
            candidates: list[MemoryEntry],
            *,
            provider_id: str,
            model_id: str,
    ) -> list[int]:
        prompt_text = MemoryReasoningService._build_delete_prompt(description, candidates)

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                messages=[{"role": "user", "content": prompt_text}],
                temperature=0.0,
                max_tokens=256,
            ))
        except Exception:
            return []

        match = _ARRAY_RE.search(raw)
        if not match:
            return []
        try:
            parsed = json.loads(match.group())
        except (json.JSONDecodeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []

    @staticmethod
    def _build_delete_prompt(
            description: str,
            candidates: list[MemoryEntry],
    ) -> str:
        numbered = "\n".join(
            f"{i + 1}. [{'temporary' if entry.metadata.durability == 'temporary' else 'permanent'}] {entry.content}"
            for i, entry in enumerate(candidates)
        )
        return (
            f'The user wants to delete memories about: "{description}"\n\n'
            f"Here are the candidate memories from the database:\n{numbered}\n\n"
            "Which memories should be deleted? Respond with ONLY a JSON array of the numbers "
            "(1-indexed) of memories that should be deleted.\n"
            "If none should be deleted, respond with [].\nExample response: [1, 3, 5] or []\n\n"
            "Be precise - only select memories that truly match what the user wants to delete."
        )

    @staticmethod
    def _build_duplicate_prompt(
            content: str,
            candidates: list[MemoryEntry],
    ) -> str:
        numbered = "\n".join(
            f"{i + 1}. [{'temporary' if entry.metadata.durability == 'temporary' else 'permanent'}] {entry.content}"
            for i, entry in enumerate(candidates)
        )
        return (
            f'New memory to add: "{content}"\n\n'
            f"Existing memories in the database:\n{numbered}\n\n"
            "Is the new memory essentially a duplicate of any existing memory? "
            "Consider it a duplicate if:\n"
            "- It contains the same core information (even if worded differently)\n"
            "- It would be redundant to store both\n\n"
            'Respond with ONLY a JSON object:\n'
            '- If duplicate: {"isDuplicate": true, "reason": "brief explanation", "duplicateOf": <number>}\n'
            '- If not duplicate: {"isDuplicate": false}\n\n'
            "Be strict - only mark as duplicate if the information is truly redundant."
        )
