"""Memory extraction — auto-extract memories after conversations.

1:1 with Alma's summarizeAndStoreMemories (beautified.js L32138-32350):
  - LLM-based extraction → JSON operations (add/delete)
  - Delete: search candidates → LLM judges which to remove
  - Add: deduplication check via LLM before storing
  - PERSON:<name> routing to people profiles (group chat)
  - Group chat context hint appended to extraction prompt

Usage::

    added = await MemoryExtraction.extract(messages, session_id="...")
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.memory.embedding import generate_embedding
from we0_agent.core.memory.identity import MemoryIdentityResolver
from we0_agent.core.memory.reasoning import MemoryReasoningService
from we0_agent.core.memory.service import MemoryService
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.storage.people_storage import PeopleStorage
from we0_agent.core.storage.user_profile_storage import UserProfileStorage

PK = Constants.PromptKeys

_GROUP_CHAT_HINT = (
    '\n\nIMPORTANT — GROUP CHAT CONTEXT: This conversation is from a GROUP CHAT '
    'with multiple participants. Messages from different people are prefixed with '
    '[From: name]. For the "User" memory field, ONLY extract memories about the '
    'bot OWNER. However, you SHOULD extract noteworthy facts about OTHER group '
    'members as separate entries with the format "PERSON:<name>: <fact>" '
    '(e.g. "PERSON:Boey: works as a designer, prefers minimalist aesthetics"). '
    'These will be routed to the people profile system. If you cannot determine who '
    'the owner is, use "NO_MEMORY" for the User field but still extract PERSON entries for others.'
)

_PERSON_RE = re.compile(r"^PERSON:([^:]+):\s*(.+)$", re.DOTALL)


class MemoryExtractionRecord(BaseModel):
    id: str
    content: str


class MemoryExtractionResult(BaseModel):
    created: List[MemoryExtractionRecord] = Field(default_factory=list)
    deleted: List[MemoryExtractionRecord] = Field(default_factory=list)

    @property
    def added_count(self) -> int:
        return len(self.created)


class MemoryExtraction:
    """Extract and persist memories from conversation messages."""

    @staticmethod
    async def extract(
            messages: List[Dict[str, Any]],
            *,
            session_id: Optional[str] = None,
            user_id: Optional[str] = None,
            is_group: bool = False,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> int:
        """Extract memories from recent messages and store them.

        Returns number of memories added.
        """
        result = await MemoryExtraction.extract_detailed(
            messages,
            session_id=session_id,
            user_id=user_id,
            is_group=is_group,
            provider_id=provider_id,
            model_id=model_id,
        )
        return result.added_count

    @staticmethod
    async def extract_detailed(
            messages: List[Dict[str, Any]],
            *,
            session_id: Optional[str] = None,
            user_id: Optional[str] = None,
            is_group: bool = False,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> MemoryExtractionResult:
        """Extract memories and return created/deleted records."""
        result = MemoryExtractionResult()
        if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
            return result
        if not SettingsStore.current().memory.auto_summarize:
            return result
        if len(messages) < 2:
            return result

        pid, mid = MemoryReasoningService.resolve_tool_model(provider_id, model_id)
        conversation = MemoryExtraction._format_conversation(messages)

        # Build system prompt (append group chat hint if needed)
        system = prompts.get(PK.ALMA_MEMORY_EXTRACTION)
        if is_group:
            system += await MemoryExtraction._render_group_chat_hint()

        try:
            raw = await completion(CompletionInput(
                provider_id=pid, model_id=mid,
                system=[system],
                messages=[{"role": "user", "content": f"Extract memories from this conversation:\n\n{conversation}"}],
                temperature=0.0, max_tokens=1024,
            ))
        except Exception as e:
            logger.error("[MemoryExtract] LLM call failed: {}", e)
            return result

        operations = MemoryExtraction._parse_operations(raw)

        # Fallback: if LLM returned plain text (not JSON, not NO_MEMORY),
        # treat it as a single add operation (Alma L32234)
        if not operations and "NO_MEMORY" not in raw and "[" not in raw:
            raw_text = raw.strip()
            if raw_text:
                operations = [{"content": raw_text, "operation": "add", "durability": "permanent"}]

        if not operations:
            return result

        # Separate PERSON entries from regular memories
        person_ops = [op for op in operations if
                      op.get("operation") == "add" and op.get("content", "").strip().startswith("PERSON:")]
        regular_ops = [op for op in operations if op not in person_ops]

        linked_user_ids = await MemoryIdentityResolver.resolve(user_id)

        # Route PERSON entries to people profiles
        for op in person_ops:
            await MemoryExtraction._route_person_entry(op.get("content", ""))

        # Process regular operations
        for op in regular_ops:
            action = op.get("operation")
            content = op.get("content", "").strip()
            if not content:
                continue

            if action == "add":
                # Pre-generate embedding once, reuse for dedup + add (Alma L32311-32342)
                config = MemoryService._load_embedding_config()
                emb = await generate_embedding(content, config)

                if await MemoryReasoningService.is_duplicate(
                        content,
                        user_id=user_id,
                        user_ids=linked_user_ids,
                        embedding=emb,
                        provider_id=pid,
                        model_id=mid,
                ):
                    logger.info("[MemoryExtract] skipped duplicate: {}", content[:60])
                    continue
                entry = await MemoryService.add(
                    content,
                    session_id=session_id,
                    user_id=user_id,
                    metadata={
                        "source": "auto",
                        "durability": op.get("durability", "permanent"),
                        "tags": ["conversation-summary"],
                    },
                    embedding=emb,
                )
                result.created.append(MemoryExtractionRecord(id=entry.id, content=entry.content))
                logger.info("[MemoryExtract] added: {}", content[:80])

            elif action == "delete":
                deleted = await MemoryReasoningService.delete_by_description(
                    content,
                    user_id=user_id,
                    user_ids=linked_user_ids,
                    provider_id=pid,
                    model_id=mid,
                )
                logger.info(
                    "[MemoryExtract] deleted {} memories for: {}",
                    deleted.deleted_count,
                    content[:60],
                )
                result.deleted.extend(
                    MemoryExtractionRecord(id=entry.id, content=entry.content)
                    for entry in deleted.deleted
                )

        return result

    # ------------------------------------------------------------------
    # PERSON routing (Alma L32288-32307)
    # ------------------------------------------------------------------

    @staticmethod
    async def _route_person_entry(content: str) -> int:
        match = _PERSON_RE.match(content.strip())
        if not match:
            return 0
        name, fact = match.group(1).strip(), match.group(2).strip()
        if not name or not fact:
            return 0
        added = await PeopleStorage.append_fact(name, fact)
        if added:
            logger.info("[MemoryExtract] routed to people profile: {} → {}", name, fact[:60])
            return 1
        logger.debug("[MemoryExtract] duplicate people profile fact skipped: {} → {}", name, fact[:60])
        return 0

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _render_group_chat_hint() -> str:
        profile = await UserProfileStorage.read()
        if not profile.is_configured:
            return _GROUP_CHAT_HINT

        return (
                _GROUP_CHAT_HINT
                + "\n\nOWNER IDENTIFICATION: The owner / primary user described in USER.md may appear in this chat as "
                + profile.owner_reference_text()
                + '. ONLY store regular "user" memories about that person. Facts about everyone else should use the PERSON:<name>: <fact> format.'
        )

    @staticmethod
    def _format_conversation(messages: List[Dict[str, Any]]) -> str:
        return "\n\n".join(
            f"{m.get('role', 'unknown')}: {MemoryExtraction._extract_text(m)}"
            for m in messages[-4:]
        )

    @staticmethod
    def _extract_text(message: Dict[str, Any]) -> str:
        content = message.get("content", "")
        if isinstance(content, str):
            return content[:500]
        if isinstance(content, list):
            parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            return " ".join(parts)[:500]
        return str(content)[:500]

    @staticmethod
    def _parse_operations(raw: str) -> List[Dict[str, str]]:
        raw = raw.strip()
        if "NO_MEMORY" in raw:
            return []
        start, end = raw.find("["), raw.rfind("]")
        if start == -1 or end == -1:
            return []
        try:
            ops = json.loads(raw[start:end + 1])
            if not isinstance(ops, list):
                return []
            result = []
            for o in ops:
                if o == "NO_MEMORY" or (isinstance(o, str) and o == "NO_MEMORY"):
                    continue
                if isinstance(o, str):
                    result.append({"content": o, "operation": "add", "durability": "permanent"})
                elif isinstance(o, dict) and o.get("content"):
                    # Normalize: operation defaults to "add", durability defaults to "permanent"
                    result.append({
                        "content": o["content"],
                        "operation": "delete" if o.get("operation") == "delete" else "add",
                        "durability": "temporary" if o.get("durability") == "temporary" else "permanent",
                    })
            return result
        except (json.JSONDecodeError, ValueError):
            pass
        return []
