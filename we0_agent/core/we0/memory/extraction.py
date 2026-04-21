"""Memory extraction — auto-extract memories after conversations.

1:1 with We0's summarizeAndStoreMemories (beautified.js L32138-32350):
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
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.we0.memory.embedding import generate_embedding
from we0_agent.core.we0.memory.identity import MemoryIdentityResolver
from we0_agent.core.we0.memory.reasoning import MemoryReasoningService
from we0_agent.core.we0.memory.service import MemoryService
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.we0.storage.people_storage import PeopleStorage
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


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
            skip_owner_profile_facts: bool = False,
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
            skip_owner_profile_facts=skip_owner_profile_facts,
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
            skip_owner_profile_facts: bool = False,
            provider_id: Optional[str] = None,
            model_id: Optional[str] = None,
    ) -> MemoryExtractionResult:
        """Extract memories and return created/deleted records."""
        result = MemoryExtractionResult()
        if session_id:
            decision = await RuntimeGate.main_agent_only_decision(
                session_id,
                action="Memory extraction",
            )
            if decision is not None:
                return result
        if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
            return result
        if not SettingsStore.current_profile().we0.memory.auto_summarize:
            return result
        if len(messages) < 2:
            return result

        pid, mid = MemoryReasoningService.resolve_tool_model(provider_id, model_id)
        conversation = MemoryExtraction._format_conversation(messages)

        # Build system prompt (append group chat hint if needed)
        system = prompts.get(Constants.PromptKeys.WE0_MEMORY_EXTRACTION)
        if is_group:
            system += await MemoryExtraction._render_group_chat_hint()

        try:
            with RuntimeLaneRegistry.enter(label=RuntimeLabel.MEMORY_EXTRACTION):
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
        # treat it as a single add operation (We0 L32234)
        if not operations and "NO_MEMORY" not in raw and "[" not in raw:
            raw_text = raw.strip()
            if raw_text:
                operations = [{"content": raw_text, "operation": "add", "durability": "permanent"}]

        if not operations:
            return result

        owner_profile_filter = await OwnerProfileMemoryFilter.build(
            enabled=skip_owner_profile_facts and not is_group,
        )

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
            if action == "add" and owner_profile_filter.should_skip(content):
                logger.debug("[MemoryExtract] skipped owner-profile fact: {}", content[:80])
                continue

            if action == "add":
                # Pre-generate embedding once, reuse for dedup + add (We0 L32311-32342)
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
    # PERSON routing (We0 L32288-32307)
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


class OwnerProfileMemoryFilter:
    """Suppress memories that were already written into USER.md in the same turn."""

    def __init__(
            self,
            *,
            name: str | None = None,
            language: str | None = None,
    ) -> None:
        self._name = str(name or "").strip()
        self._language = str(language or "").strip()

    @classmethod
    async def build(cls, *, enabled: bool) -> "OwnerProfileMemoryFilter":
        if not enabled:
            return cls()
        profile = await UserProfileStorage.read()
        return cls(
            name=profile.frontmatter.get("name"),
            language=profile.frontmatter.get("language"),
        )

    def should_skip(self, content: str) -> bool:
        normalized = self._normalize(content)
        if not normalized:
            return False
        if self._name and self._matches_name_fact(normalized):
            return True
        if self._language and self._matches_language_fact(normalized):
            return True
        return False

    def _matches_name_fact(self, normalized: str) -> bool:
        normalized_name = self._normalize(self._name)
        if not normalized_name or normalized_name not in normalized:
            return False
        return any(
            keyword in normalized
            for keyword in (
                "call me",
                "prefer to be called",
                "wants to be called",
                "name is",
                "named",
                "称呼",
                "名字",
                "叫我",
                "被称呼",
            )
        )

    def _matches_language_fact(self, normalized: str) -> bool:
        variants = self._language_variants()
        if not any(variant in normalized for variant in variants):
            return False
        return any(
            keyword in normalized
            for keyword in (
                "language",
                "speak",
                "reply",
                "prefers",
                "交流",
                "语言",
                "回复",
                "习惯",
                "平时",
            )
        )

    def _language_variants(self) -> set[str]:
        raw = self._normalize(self._language)
        variants = {raw} if raw else set()
        if any(token in raw for token in ("中文", "chinese", "mandarin")):
            variants.update({"中文", "chinese", "mandarin"})
        if any(token in raw for token in ("english", "英语", "英文")):
            variants.update({"english", "英语", "英文"})
        if any(token in raw for token in ("japanese", "日语", "日文")):
            variants.update({"japanese", "日语", "日文"})
        return {variant for variant in variants if variant}

    @staticmethod
    def _normalize(text: str) -> str:
        return " ".join(str(text or "").strip().lower().split())
