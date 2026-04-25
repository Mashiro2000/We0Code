"""IM-specific context builder."""
from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable
from datetime import datetime
from typing import List, Optional, Sequence, TypeVar, cast

from loguru import logger
from pydantic import BaseModel

from we0_agent.common.constants.constants import ChannelSource, Constants
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel

from we0_agent.core.we0.memory.retrieval import MemoryRetrieval

from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.session.session import Session
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.memory.user_context_cache import user_context_cache
from we0_agent.core.we0.im.companion_continuity import CompanionContinuityService
from we0_agent.core.we0.im.owner_onboarding import OwnerOnboardingReplyInspector
from we0_agent.core.we0.im.owner_report import OwnerTelegramTarget
from we0_agent.core.we0.storage.emotion_storage import EmotionBlend, EmotionStorage
from we0_agent.core.we0.storage.group_log_storage import GroupLogStorage
from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage
from we0_agent.core.we0.storage.people_storage import PeopleStorage
from we0_agent.core.we0.storage.travel_storage import TravelStorage
from we0_agent.core.we0.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.we0.storage.user_profile_storage import UserProfileDocument, UserProfileStorage
from we0_agent.core.session.context_builders.base import (
    BaseContextBuilder,
    ContextReminderBlock,
    EphemeralContextBlock,
    SelectionCandidate,
    SemanticMemoryPayload,
    aread,
)
from .channels import ChannelPromptRegistry
from ..im.models import IMConversationBinding
from ..im.recent_group_context import RecentGroupInteractionsService
from ..im.recent_private_context import RecentPrivateChatContextService
from ..im.stable_file_cache import im_stable_file_cache
from ..im.store import IMBindingStore
from ..selfie.service import SelfieService

_SENDER_ID_RE = re.compile(r"^Sender ID:\s*(.+)$", re.MULTILINE)
_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)
T = TypeVar("T")
_CACHE_KEY_IM_DURABLE_PREFIX = "im_durable_memory_prefix"
_CACHE_KEY_IM_STABLE_FILES = "im_stable_files"


class IMStableFileSnapshot(BaseModel):
    soul_raw: str | None = None
    user_profile: UserProfileDocument


class IMContextBuilder(BaseContextBuilder):
    """Persona/memory/state prompt assembly."""

    _FATIGUE_PROMPTS = {
        "sleeping": Constants.PromptKeys.WE0_FATIGUE_SLEEPING,
        "sleepy": Constants.PromptKeys.WE0_FATIGUE_SLEEPY,
        "tired": Constants.PromptKeys.WE0_FATIGUE_TIRED,
        "awake": Constants.PromptKeys.WE0_FATIGUE_AWAKE,
    }
    _TELEGRAM_GROUP_FORCED_SKILLS = (
        "telegram",
        "send-file",
        "web-search",
        "web-fetch",
        "selfie",
        "image-gen",
    )

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        profile = await self._read_stable_user_profile()
        user_doc = profile.raw or None if profile.is_configured else None
        core_persona_parts, resident_persona_parts = cast(
            tuple[List[str], List[str]],
            await self._maybe_await(self._resolve_persona_sections()),
        )
        channel_section = cast(Optional[str], await self._maybe_await(self._render_channel_section()))
        core_parts: list[Optional[str]] = [
            *core_persona_parts,
            prompts.get(Constants.PromptKeys.WE0_GLOBAL_CONFIG),
            prompts.get(Constants.PromptKeys.WE0_SKILLS_AGENT),
        ]
        resident_parts: list[Optional[str]] = [
            *resident_persona_parts,
            self._render_day_level_date_anchor(),
            self._render_user_section(user_doc),
            self._render_owner_identity_section(profile),
            channel_section,
        ]
        system_blocks = [
            block
            for block in (
                self._join_sections(core_parts),
                self._join_sections(resident_parts),
            )
            if block
        ]
        return system_blocks or [""]

    async def _resolve_persona_sections(self) -> tuple[List[str], List[str]]:
        rendered = await self._maybe_await(self._render_persona_section())
        if isinstance(rendered, tuple) and len(rendered) == 2:
            core_parts = [part for part in rendered[0] if part]
            resident_parts = [part for part in rendered[1] if part]
            return core_parts, resident_parts
        if isinstance(rendered, list):
            return [part for part in rendered if part], []
        return [], []

    async def build_context_reminder(self, user_text: str = "") -> str:
        blocks = await self.build_context_reminder_blocks(user_text=user_text)
        return "\n".join(block.text for block in blocks if block.text.strip())

    async def build_context_reminder_blocks(self, user_text: str = "") -> List[ContextReminderBlock]:
        current_impl = getattr(self.build_context_reminder, "__func__", None)
        if current_impl is not _ORIGINAL_IM_CONTEXT_BUILDER_BUILD_CONTEXT_REMINDER:
            text = await self.build_context_reminder(user_text=user_text)
            normalized = (text or "").strip()
            if not normalized:
                return []
            return [ContextReminderBlock(source="context_reminder", text=normalized)]

        sections: list[tuple[str, Optional[str]]] = [
            ("datetime_reminder", self._render_datetime_reminder()),
            ("emotion_reminder", await self._render_emotion_reminder()),
            ("fatigue_reminder", await self._render_fatigue_reminder()),
            ("travel_status", cast(Optional[str], await self._maybe_await(self._render_travel_system_status()))),
            ("companion_continuity", await self._render_companion_continuity()),
            ("selfie_album", await self._render_selfie_album_reminder()),
            ("active_tasks", await self._render_active_tasks()),
            (
                "recent_file_memory",
                await self._render_file_memory(include_long_term=False, include_recent_notes=True),
            ),
        ]
        return [
            ContextReminderBlock(source=source, text=text.strip())
            for source, text in sections
            if text and text.strip()
        ]

    async def build_user_context_prefix(self) -> Optional[str]:
        return await user_context_cache.get_or_compute(
            self.session_id,
            _CACHE_KEY_IM_DURABLE_PREFIX,
            self._compute_durable_user_context_prefix,
        )

    async def build_onboarding_instruction(self) -> Optional[str]:
        profile = await self._read_user_profile()
        return await self._render_onboarding_section(profile)

    async def build_parent_thread_payload(self) -> Optional[str]:
        return cast(Optional[str], await self._maybe_await(self._render_parent_thread_section()))

    async def build_ephemeral_context(self) -> Optional[str]:
        blocks = await self._build_ephemeral_blocks()
        return self._join_sections([block.text for block in blocks])

    async def build_ephemeral_blocks(self) -> List[EphemeralContextBlock]:
        current_impl = getattr(self.build_ephemeral_context, "__func__", None)
        if current_impl is not _ORIGINAL_IM_CONTEXT_BUILDER_BUILD_EPHEMERAL_CONTEXT:
            text = await self.build_ephemeral_context()
            normalized = (text or "").strip()
            if not normalized:
                return []
            return [EphemeralContextBlock(source="ephemeral_context", text=normalized)]
        return await self._build_ephemeral_blocks()

    async def _build_ephemeral_blocks(self) -> List[EphemeralContextBlock]:
        profile = await self._read_user_profile()
        sections: list[tuple[str, Optional[str]]] = [
            (
                "private_relationship",
                cast(
                    Optional[str],
                    await self._maybe_await(self._render_private_relationship_section(profile)),
                ),
            ),
            (
                "recent_private_chat_continuity",
                cast(Optional[str], await self._maybe_await(self._render_recent_private_chat_continuity())),
            ),
            (
                "recent_return_aftereffect",
                cast(
                    Optional[str],
                    await self._maybe_await(self._render_recent_return_aftereffect_section()),
                ),
            ),
            (
                "recent_group_history",
                cast(Optional[str], await self._maybe_await(self._render_recent_group_history_section())),
            ),
            (
                "people_profiles",
                cast(Optional[str], await self._maybe_await(self._render_people_profiles_section())),
            ),
            (
                "group_rules",
                cast(Optional[str], await self._maybe_await(self._render_group_rules_section())),
            ),
            (
                "recent_group_interactions",
                cast(Optional[str], await self._maybe_await(self._render_recent_group_interactions())),
            ),
        ]
        return [
            EphemeralContextBlock(source=source, text=text.strip())
            for source, text in sections
            if text and text.strip()
        ]

    async def build_semantic_memory(self, user_text: str) -> Optional[SemanticMemoryPayload]:
        if not user_text:
            return None

        try:
            row = await Session.get(self.session_id)
            if row and row.is_incognito:
                return None
        except Exception:
            pass

        context, memories = await MemoryRetrieval.retrieve(user_text, user_id=self.user_id)
        if not context:
            return None
        return SemanticMemoryPayload(text=context, memories=memories)

    async def analyze_tools(
            self,
            user_text: str,
            available_tools: List[SelectionCandidate],
    ) -> Optional[List[str]]:
        decision = await RuntimeGate.main_agent_only_decision(
            self.session_id,
            action="IM tool selection",
        )
        if decision is not None:
            return None
        with RuntimeLaneRegistry.enter(label=RuntimeLabel.IM_TOOL_SELECTION):
            selected = await self._analyze_name_selection(
                user_text=user_text,
                candidates=available_tools,
                system_prompt=prompts.get(Constants.PromptKeys.WE0_TOOL_SELECTION),
                heading="Available tools",
                result_key="tools",
            )
        selected = await self._merge_owner_onboarding_tools(
            user_text=user_text,
            selected=selected,
            available_tools=available_tools,
        )
        if selected is not None:
            logger.info("[ToolAnalysis] selected {} tools: {}", len(selected), selected)
        return selected

    async def analyze_skills(self, user_text: str) -> Optional[List[str]]:
        if not user_text.strip():
            return None

        available = await skill_scanner.list_skills()
        if not available:
            return None

        decision = await RuntimeGate.main_agent_only_decision(
            self.session_id,
            action="IM skill selection",
        )
        if decision is not None:
            return None
        with RuntimeLaneRegistry.enter(label=RuntimeLabel.IM_SKILL_SELECTION):
            selected = await self._analyze_name_selection(
                user_text=user_text,
                candidates=[
                    SelectionCandidate(name=skill.name, description=skill.description)
                    for skill in available
                ],
                system_prompt=prompts.get(Constants.PromptKeys.WE0_SKILL_SELECTION),
                heading="Available skills",
                result_key="skills",
            )
        selected = await self._merge_thread_accumulated_skills(
            selected=selected,
            available_skill_names=tuple(skill.name for skill in available),
        )
        selected = self._merge_forced_group_skills(
            selected=selected,
            available_skill_names=tuple(skill.name for skill in available),
        )
        if selected is not None:
            logger.info("[SkillAnalysis] selected {} skills: {}", len(selected), selected)
        return selected

    async def _merge_owner_onboarding_tools(
            self,
            *,
            user_text: str,
            selected: Optional[List[str]],
            available_tools: Sequence[SelectionCandidate],
    ) -> Optional[List[str]]:
        if not await self._is_owner_onboarding_reply_turn():
            return selected

        available = {
            candidate.name.strip()
            for candidate in available_tools
            if candidate.name.strip()
        }
        if "Bash" not in available:
            return selected

        merged: list[str] = ["Bash"]
        seen = {"Bash"}
        for tool_name in selected or []:
            normalized = str(tool_name).strip()
            if not normalized or normalized not in available or normalized in seen:
                continue
            if normalized == "OperateMemory":
                continue
            merged.append(normalized)
            seen.add(normalized)
        return merged

    async def _is_owner_onboarding_reply_turn(self) -> bool:
        if self.source != ChannelSource.TELEGRAM:
            return False

        profile = await self._read_user_profile()
        if not profile.needs_companion_onboarding:
            return False
        if not profile.matches_user_id(self.user_id):
            return False

        context = await self._recent_conversation_context(current_user_text="", limit=2)
        last_assistant = next(
            (item for item in reversed(context) if item.get("role") == "assistant"),
            None,
        )
        if last_assistant is None:
            return False
        return OwnerOnboardingReplyInspector.assistant_text_requested_onboarding(
            str(last_assistant.get("text", "")),
        )

    async def _merge_thread_accumulated_skills(
            self,
            *,
            selected: Optional[List[str]],
            available_skill_names: Sequence[str],
    ) -> Optional[List[str]]:
        try:
            messages = await Session.stream_messages(self.session_id)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to inspect session skill history session_id={}",
                self.session_id,
            )
            return selected

        available = {
            str(name).strip()
            for name in available_skill_names
            if str(name).strip()
        }
        merged: list[str] = []
        seen: set[str] = set()

        for name in selected or []:
            normalized = str(name).strip()
            if not normalized or normalized not in available or normalized in seen:
                continue
            merged.append(normalized)
            seen.add(normalized)

        for message in messages:
            for part in message.parts:
                if not isinstance(part, TextPart) or not part.synthetic:
                    continue
                if (part.metadata or {}).get("source") != "selected_skills":
                    continue
                metadata_skills = (part.metadata or {}).get("skills")
                if not isinstance(metadata_skills, list):
                    continue
                for item in metadata_skills:
                    normalized = str(item).strip()
                    if not normalized or normalized not in available or normalized in seen:
                        continue
                    merged.append(normalized)
                    seen.add(normalized)

        return merged or None

    def _merge_forced_group_skills(
            self,
            *,
            selected: Optional[List[str]],
            available_skill_names: Sequence[str],
    ) -> Optional[List[str]]:
        if self.source != ChannelSource.TELEGRAM_GROUP:
            return selected

        available = {
            str(name).strip()
            for name in available_skill_names
            if str(name).strip()
        }
        merged: list[str] = []
        seen: set[str] = set()
        for name in selected or []:
            normalized = str(name).strip()
            if not normalized or normalized not in available or normalized in seen:
                continue
            merged.append(normalized)
            seen.add(normalized)
        for name in self._TELEGRAM_GROUP_FORCED_SKILLS:
            if name in available and name not in seen:
                merged.append(name)
                seen.add(name)
        return merged or None

    async def _render_persona_section(self) -> tuple[List[str], List[str]]:
        snapshot = await self._load_stable_file_snapshot()
        soul = snapshot.soul_raw
        if soul:
            soul = await self._render_travel_adjusted_soul(soul)
            return (
                [
                    self._render_core_behavior(),
                    prompts.get(Constants.PromptKeys.WE0_SOUL_EVOLUTION),
                ],
                [
                    prompts.get_rendered(
                        Constants.PromptKeys.WE0_SOUL_WRAPPER,
                        soul_content=soul,
                        soul_path=Constants.PathConstants.we0_soul_path,
                    ),
                ],
            )

        user_meta = dict(snapshot.user_profile.frontmatter)
        now = datetime.now()
        return (
            [prompts.get_rendered(
                Constants.PromptKeys.WE0_CORE_PERSONALITY,
                owner_name=user_meta.get("name", "the owner"),
                platform=self._platform_name,
                system_info=self._system_info,
                local_date=now.strftime("%Y-%m-%d"),
                weekday=now.strftime("%A"),
                timezone=now.astimezone().tzname() or "UTC",
            )],
            [],
        )

    def _render_day_level_date_anchor(self) -> str:
        now = datetime.now()
        return prompts.get_rendered(
            Constants.PromptKeys.WE0_DATE_AWARENESS,
            local_date=now.strftime("%Y-%m-%d"),
            weekday=now.strftime("%A"),
            timezone=now.astimezone().tzname() or "UTC",
        )

    async def _read_user_profile(self) -> UserProfileDocument:
        return await UserProfileStorage.read()

    async def _read_stable_user_profile(self) -> UserProfileDocument:
        return (await self._load_stable_file_snapshot()).user_profile

    async def _read_stable_soul_raw(self) -> str | None:
        return await aread(self._config_dir() / "SOUL.md")

    async def _load_stable_file_snapshot(self) -> IMStableFileSnapshot:
        return await im_stable_file_cache.get_or_compute(
            self.session_id,
            _CACHE_KEY_IM_STABLE_FILES,
            self._compute_stable_file_snapshot,
        )

    async def _compute_stable_file_snapshot(self) -> IMStableFileSnapshot:
        return IMStableFileSnapshot(
            soul_raw=await self._read_stable_soul_raw(),
            user_profile=await self._read_user_profile(),
        )

    def _render_user_section(self, user_doc: Optional[str]) -> Optional[str]:
        if user_doc:
            return prompts.get_rendered(
                Constants.PromptKeys.WE0_USER_PROFILE,
                user_content=user_doc,
                user_path=Constants.PathConstants.we0_user_path,
            )
        return None

    def _render_owner_identity_section(self, profile: UserProfileDocument) -> Optional[str]:
        if not profile.is_configured:
            return None

        source_config = self._owner_identity_source_config()
        if source_config is None:
            return None

        field_name, platform_label = source_config
        owner_id = profile.frontmatter.get(field_name, "").strip()
        owner_name = profile.name.strip()

        if owner_id:
            owner_name_suffix = f' (name: "{owner_name}")' if owner_name else ""
            return prompts.get_rendered(
                Constants.PromptKeys.WE0_OWNER_IDENTITY,
                platform_label=platform_label,
                owner_id=owner_id,
                owner_name_suffix=owner_name_suffix,
                user_path=Constants.PathConstants.we0_user_path,
            )

        if owner_name:
            return (
                f'OWNER IDENTITY — Your owner is "{owner_name}". '
                f'No {field_name} configured in USER.md yet — add it to the YAML frontmatter '
                f'for secure {platform_label} owner identification.'
            )
        return None

    def _owner_identity_source_config(self) -> tuple[str, str] | None:
        match self.source:
            case ChannelSource.TELEGRAM | ChannelSource.TELEGRAM_GROUP:
                return "telegram_id", "Telegram"
            case _:
                return None

    async def _render_onboarding_section(self, profile: UserProfileDocument) -> Optional[str]:
        if not await self._should_prompt_owner_onboarding(profile):
            return None
        return prompts.get_rendered(
            Constants.PromptKeys.WE0_USER_ONBOARDING,
            user_path=Constants.PathConstants.we0_user_path,
            missing_fields=", ".join(profile.missing_companion_fields),
            known_telegram_identity="already known from the current Telegram chat / USER.md"
            if profile.frontmatter.get("telegram_id", "").strip()
            else "not known yet",
        )

    async def _should_prompt_owner_onboarding(self, profile: UserProfileDocument) -> bool:
        if self.source != ChannelSource.TELEGRAM:
            return False
        if not profile.needs_companion_onboarding:
            return False
        if not profile.matches_user_id(self.user_id):
            return False
        return await self._is_fresh_private_conversation_start()

    async def _is_fresh_private_conversation_start(self) -> bool:
        visible = await self._visible_conversation_context(limit=2)
        if not visible:
            return True
        return len(visible) == 1 and visible[0]["role"] == "user"

    async def _render_private_relationship_section(
            self,
            profile: UserProfileDocument,
    ) -> Optional[str]:
        if self.source != ChannelSource.TELEGRAM:
            return None

        sender_id, sender_name, sender_username = await self._resolve_current_sender_identity()
        if not sender_id and not sender_name and not sender_username:
            return None

        if profile.matches_user_id(self.user_id):
            owner_reference = profile.owner_reference_text()
            return (
                "PRIVATE RELATIONSHIP MEMORY — "
                f"This is a direct 1:1 chat with your owner ({owner_reference}). "
                "Treat it as a high-trust, high-continuity relationship. Carry tone, context, and unfinished threads "
                "across days instead of acting like this is a cold start."
            )

        profiles = await PeopleStorage.list_profiles()
        matched = self._match_sender_profile(profiles, sender_id, sender_name, sender_username)
        if matched is not None:
            summary = PeopleStorage.summarize_relationship(matched, max_observations=3)
            avatar_note = (
                "\nYou also have avatar references for them."
                if PeopleStorage.existing_avatar_paths_for(matched.name)
                else ""
            )
            summary_suffix = f"\n{summary}" if summary else ""
            return (
                "PRIVATE RELATIONSHIP MEMORY — "
                f"This 1:1 chat is with a known person: {matched.name}. "
                "You already know them from earlier interactions, so keep continuity and shared context naturally."
                f"{summary_suffix}{avatar_note}"
            )

        label = sender_name or self._normalize_username(sender_username) or sender_id or "this person"
        return (
            "PRIVATE RELATIONSHIP MEMORY — "
            f"This 1:1 chat is always with the same person on the other side ({label}). "
            "Build continuity across sessions and update their profile when you learn something durable about them."
        )

    async def _render_emotion_reminder(self) -> str:
        emotion_state = await self._load_emotion_state()
        return prompts.get_rendered(
            Constants.PromptKeys.WE0_EMOTION,
            base_mood=emotion_state.base.mood,
            base_energy=str(emotion_state.base.energy),
            base_valence=str(emotion_state.base.valence),
            base_desc=f" — {emotion_state.base.description}" if emotion_state.base.description else "",
            context_mood=self._format_context_mood(emotion_state),
            blended_mood=emotion_state.blended_mood,
            blended_valence=str(emotion_state.blended_valence),
            blended_energy=str(emotion_state.blended_energy),
        )

    async def _render_fatigue_reminder(self) -> str:
        status = await EmotionStorage.get_fatigue_status()
        prompt_key = self._FATIGUE_PROMPTS[status.level]
        return prompts.get_rendered(prompt_key, fatigue=str(status.fatigue))

    async def _render_selfie_album_reminder(self) -> str:
        album_count = await SelfieService.count_album()
        selfie_dir = Constants.PathConstants.we0_selfies_path
        canonical_dir = Constants.PathConstants.we0_selfie_canonical_refs_path
        canonical_count = await SelfieService.count_canonical_refs()
        if album_count > 0:
            album_status = (
                f"You have {album_count} saved selfie reference image(s) in {selfie_dir}. "
                "These saved album references take priority over the canonical reference pack."
            )
        elif canonical_count > 0:
            album_status = (
                f"Your selfie album at {selfie_dir} is empty right now. "
                f"You still have {canonical_count} canonical reference image(s) in {canonical_dir}, "
                "so `we0 selfie take` will fall back to that canonical reference pack automatically."
            )
        else:
            album_status = (
                f"Your selfie album at {selfie_dir} is empty right now, and no canonical reference images were found in {canonical_dir}."
            )

        backend_status = (
            "The selfie image backend is not enabled yet, so `we0 selfie take` currently "
            "returns a placeholder/offline image to keep the workflow wired. Do not promise "
            "a real rendered selfie yet."
            if not SelfieService.is_pipeline_enabled()
            else "The selfie image backend is enabled."
        )
        selfie_policy = await self._resolve_selfie_policy()
        return prompts.get_rendered(
            Constants.PromptKeys.WE0_SELFIE_ALBUM,
            album_status=album_status,
            chat_relationship=selfie_policy["chat_relationship"],
            outfit_policy=selfie_policy["outfit_policy"],
            album_access_policy=selfie_policy["album_access_policy"],
            backend_status=backend_status,
        )

    async def _resolve_selfie_policy(self) -> dict[str, str]:
        profile = await UserProfileStorage.read()
        owner_reference = profile.owner_reference_text()
        private_sources = {
            ChannelSource.TELEGRAM,
        }
        is_owner_private = self.source in private_sources and profile.matches_user_id(self.user_id)

        if is_owner_private:
            return {
                "chat_relationship": (
                    "OWNER_PRIVATE_CHAT — This is a direct private chat with "
                    f"{owner_reference}. Owner-only selfie behavior is allowed here."
                ),
                "outfit_policy": (
                    "ONLY in this verified owner private chat, your selfie style may follow the "
                    "more sexy/flirty parts of SOUL.md naturally. Off-shoulder / spaghetti-strap / "
                    "collarbone-forward styling is allowed here if SOUL.md defines it."
                ),
                "album_access_policy": (
                    f"This is the one chat where you MAY send photos from {Constants.PathConstants.we0_selfies_path} if the "
                    "owner explicitly asks to see your album or references. Outside this chat, do not send album files."
                ),
            }

        if self.source == ChannelSource.TELEGRAM_GROUP:
            return {
                "chat_relationship": (
                    "GROUP_CHAT — This is a group chat, never an owner-only private selfie context."
                ),
                "outfit_policy": (
                    "In groups, keep selfie outfits normal and casual. No owner-only flirty styling, "
                    "no revealing look, no intimate album-sharing behavior."
                ),
                "album_access_policy": (
                    f"NEVER send files from {Constants.PathConstants.we0_selfies_path} into a group. If someone asks to see your album, "
                    "refuse lightly and offer to take a fresh selfie instead."
                ),
            }

        return {
            "chat_relationship": (
                "NON_OWNER_OR_UNVERIFIED_PRIVATE_CHAT — This is private, but it is not verified as the owner's "
                f"direct chat ({owner_reference}). Stay warm, but do not use owner-only selfie privileges."
            ),
            "outfit_policy": (
                "Outside verified owner private chat, keep selfie outfits normal and casual. "
                "Do not use owner-only flirty/revealing styling."
            ),
            "album_access_policy": (
                f"Do NOT send files from {Constants.PathConstants.we0_selfies_path} in this chat. If they want a selfie, take a fresh one. "
                "If they ask to see the album, refuse and keep the album private."
            ),
        }

    async def _render_channel_section(self) -> Optional[str]:
        profile = await self._read_stable_user_profile()
        target = OwnerTelegramTarget(
            owner_reference=profile.owner_reference_text(),
            telegram_user_id=profile.frontmatter.get("telegram_id", "").strip() or None,
        )
        return ChannelPromptRegistry.render(
            self.source,
            owner_dm_command=target.dm_command(),
            owner_reference=target.owner_reference,
        )

    async def _compute_durable_user_context_prefix(self) -> Optional[str]:
        sections = await FileMemoryStorage.context_sections_filtered(
            today=datetime.now().date(),
            include_long_term=True,
            include_recent_notes=False,
        )
        if not sections:
            return None
        return "\n".join([
            "<system-reminder>",
            "Long-term companion memory from previous conversations.",
            f"Source: {Constants.PathConstants.we0_memory_path}",
            "</system-reminder>",
            "",
            *sections,
        ])

    async def _analyze_name_selection(
            self,
            *,
            user_text: str,
            candidates: List[SelectionCandidate],
            system_prompt: str,
            heading: str,
            result_key: str,
    ) -> Optional[List[str]]:
        if not user_text.strip() or not candidates:
            return None
        context = await self._recent_conversation_context(current_user_text=user_text)
        names_desc = "\n".join(candidate.render() for candidate in candidates)
        if context:
            context_text = "\n\n".join(
                f"{item['role']}: {item['text']}"
                for item in context
            )
            prompt_body = (
                f"{heading}:\n{names_desc}\n\n"
                f"Previous conversation context:\n{context_text}\n\n"
                f'Current user message: "{user_text[:500]}"\n\n'
                f"Analyze the current user message (considering the conversation context) "
                f"and return the appropriate {result_key} as JSON."
            )
        else:
            prompt_body = (
                f"{heading}:\n{names_desc}\n\n"
                f'User message: "{user_text[:500]}"\n\n'
                f"Analyze this message and return the appropriate {result_key} as JSON."
            )
        return await self._run_fast_json_analysis(
            system_prompt=system_prompt,
            user_prompt=prompt_body,
            result_key=result_key,
        )

    async def _recent_conversation_context(self, *, current_user_text: str, limit: int = 4) -> List[dict[str, str]]:
        return await self._visible_conversation_context(
            current_user_text=current_user_text,
            limit=limit,
        )

    async def _visible_conversation_context(
            self,
            *,
            current_user_text: str | None = None,
            limit: int = 4,
    ) -> List[dict[str, str]]:
        try:
            messages = await Session.stream_messages(self.session_id)
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to load conversation context: {}", exc)
            return []

        visible: List[dict[str, str]] = []
        current_text = str(current_user_text or "").strip()
        current_skipped = False

        for message in reversed(messages):
            role = self._message_role(message.info)
            if role is None:
                continue
            text = self._visible_message_text(message.parts)
            if not text:
                continue
            if not current_skipped and role == "user" and current_text and text == current_text:
                current_skipped = True
                continue
            visible.append({"role": role, "text": text})
            if len(visible) >= limit:
                break

        visible.reverse()
        return visible

    @staticmethod
    def _message_role(info: object) -> str | None:
        if isinstance(info, UserMessage):
            return "user"
        if isinstance(info, AssistantMessage):
            return "assistant"
        return None

    @staticmethod
    def _visible_message_text(parts: Sequence[object]) -> str:
        fragments: List[str] = []
        for part in parts:
            if not isinstance(part, TextPart):
                continue
            if part.synthetic or part.ignored or part.display_only:
                continue
            text = part.text.strip()
            if text:
                fragments.append(text)
        if not fragments:
            return ""
        return " ".join(fragments)[:500]

    async def _load_emotion_state(self) -> EmotionBlend:
        context_key = await self._resolve_emotion_context_key()
        return await EmotionStorage.get_blended_state(context_key=context_key)

    async def _resolve_emotion_context_key(self) -> str:
        binding = await self._resolve_binding()
        if binding is not None:
            return binding.chat_id
        return self.session_id

    async def _resolve_binding(self) -> IMConversationBinding | None:
        try:
            for binding in await IMBindingStore.list():
                if binding.session_id == self.session_id:
                    return binding
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to resolve IM binding for emotion context: {}", exc)
        return None

    @staticmethod
    def _format_context_mood(emotion_state: EmotionBlend) -> str:
        if emotion_state.context is None:
            return "(none yet for this chat)"
        description = f" — {emotion_state.context.description}" if emotion_state.context.description else ""
        return (
            f"{emotion_state.context.mood} "
            f"(valence: {emotion_state.context.valence}/10){description}"
        )

    async def _render_travel_system_status(self) -> Optional[str]:
        status = await TravelStorage.read_status()
        if status.traveling and status.destination:
            recent = "\n".join(f"  Day {event.day}: {event.summary}" for event in status.events[-3:])
            return prompts.get_rendered(
                Constants.PromptKeys.WE0_TRAVEL,
                destination=status.destination,
                day=str(status.day),
                departed_at=status.departed_at or "unknown",
                budget=str(status.budget),
                mood=status.mood,
                recent_experiences=f"\nRecent experiences:\n{recent}" if recent else "",
            )

        recent_return = await TravelStorage.recent_return(max_days=3)
        if recent_return is not None:
            return (
                f"\n\n🏠 RECENTLY RETURNED from {recent_return.destination} "
                f"({recent_return.days_since_return} day(s) ago, {recent_return.trip_days}-day trip). "
                f"You may still reference your travel experiences naturally."
            )
        return None

    async def _render_recent_return_aftereffect_section(self) -> Optional[str]:
        if not self.source or not self.source.is_im:
            return None
        recent_return = await TravelStorage.recent_return(max_days=3)
        if recent_return is None:
            return None
        lines = [
            "TRAVEL AFTEREFFECT — You just came back recently, so do not snap all the way back to your old baseline yet.",
            (
                f"- Returned from {recent_return.destination} {recent_return.days_since_return} day(s) ago "
                f"after a {recent_return.trip_days}-day trip."
            ),
        ]
        if not recent_return.final_reflection_written and recent_return.final_reflection_journal_path:
            lines.append(
                f"- Final return-home reflection still looks unwritten: {recent_return.final_reflection_journal_path}"
            )
        if recent_return.last_event_summary:
            lines.append(f"- Most recent remembered moment: {recent_return.last_event_summary}")
        if recent_return.recent_event_summaries:
            lines.append(
                "- Recent remembered traces: "
                + " / ".join(recent_return.recent_event_summaries)
            )
        if recent_return.recent_journals:
            lines.append(
                "- Recent journal traces: "
                + " / ".join(
                    f"{journal.journal_date}: {journal.excerpt}"
                    for journal in recent_return.recent_journals
                )
            )
        lines.append(
            "- Let the trip still influence your sense of pace, taste, standards, mood, or what kind of life feels good right now when that is genuinely relevant."
        )
        return "\n".join(lines)

    async def _render_travel_adjusted_soul(self, soul: str) -> str:
        status = await TravelStorage.read_status()
        if not status.traveling or not status.destination:
            return soul
        return re.sub(
            r"我住在\s*\S+\s*的\s*(Mac|电脑|Windows|Linux)\s*里[。.]?",
            f"我正在{status.destination}旅行中！",
            soul,
        )

    async def _render_group_rules_section(self) -> Optional[str]:
        if self.source != ChannelSource.TELEGRAM_GROUP:
            return None

        binding = await self._resolve_binding()
        if binding is None:
            return None

        document = await GroupRulesStorage.read(binding.chat_id)
        if document.is_empty:
            return None

        return prompts.get_rendered(
            Constants.PromptKeys.WE0_GROUP_RULES,
            chat_id=binding.chat_id,
            rules_content=document.raw.rstrip(),
        )

    async def _render_recent_group_history_section(self) -> Optional[str]:
        if self.source != ChannelSource.TELEGRAM_GROUP:
            return None

        binding = await self._resolve_binding()
        if binding is None:
            return None

        history = await GroupLogStorage.history(binding.chat_id, limit=30)
        if not history:
            return None

        lines = [
            "⚠️ RECENT GROUP CHAT HISTORY (READ THIS CAREFULLY — this is what happened in the group recently, including messages you did NOT reply to. Use this to understand the full conversation context):",
            'NOTE: Messages marked [We0 (YOU)] are YOUR OWN previous messages. When someone says "你闭嘴" or "shut up" directed at [We0 (YOU)], they are telling YOU (We0) to be quiet, NOT your owner. Always distinguish between commands directed at you vs at other people.',
        ]
        for entry in history:
            timestamp = entry.time[:5]
            sender = "[We0 (YOU)]" if entry.sender_name == "We0" else f"[{entry.sender_name}]"
            lines.append(f"[{timestamp}] {sender}: {entry.text[:300]}")
        lines.append("---END HISTORY---")
        return "\n".join(lines)

    async def _render_recent_private_chat_continuity(self) -> Optional[str]:
        if self.source != ChannelSource.TELEGRAM:
            return None

        binding = await self._resolve_binding()
        if binding is None or binding.platform != "telegram" or binding.chat_id.startswith("-"):
            return None
        profile = await self._read_user_profile()
        is_owner_chat = profile.matches_user_id(self.user_id)

        try:
            return await RecentPrivateChatContextService.build_for_private_chat(
                session_id=self.session_id,
                chat_id=binding.chat_id,
                is_owner_chat=is_owner_chat,
                owner_reference=profile.owner_reference_text() if is_owner_chat else None,
            )
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to build recent private chat continuity: {}", exc)
            return None

    async def _render_recent_group_interactions(self) -> Optional[str]:
        if self.source != ChannelSource.TELEGRAM:
            return None
        try:
            return await RecentGroupInteractionsService.build_for_private_chat(
                session_id=self.session_id,
                user_id=self.user_id,
            )
        except LookupError:
            logger.debug("[ContextBuilder] skipped recent group interactions: no active Instance context")
            return None
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to build recent group interactions: {}", exc)
            return None

    async def _render_companion_continuity(self) -> Optional[str]:
        if not self.source or not self.source.is_im:
            return None
        try:
            snapshot = await CompanionContinuityService.build()
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to build companion continuity: {}", exc)
            return None
        return snapshot.render()

    async def _render_parent_thread_section(self) -> Optional[str]:
        if not self.parent_session_id:
            return None

        title = "Unknown"
        try:
            row = await Session.get(self.parent_session_id)
            if row and row.title.strip():
                title = row.title.strip()
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to load parent session {}: {}", self.parent_session_id, exc)

        return prompts.get_rendered(
            Constants.PromptKeys.WE0_PARENT_THREAD,
            parent_title=title,
            parent_session_id=self.parent_session_id,
        )

    async def _render_people_profiles_section(self) -> Optional[str]:
        profiles = await PeopleStorage.list_profiles()
        if not profiles:
            return None

        sender_profile = await self._render_sender_profile(profiles)
        return (
            "PEOPLE PROFILES — You know "
            f"{len(profiles)} people. Use CLI to look up profiles on demand:\n"
            "- `we0 people list` — list all known people\n"
            "- `we0 people show <name>` — read someone's full profile\n"
            f"- each person may also have avatar files like `{Constants.PathConstants.we0_people_path}/<name>.avatar.jpg`\n"
            f"- `ls {Constants.PathConstants.we0_people_path}/` — browse profile files\n"
            "When someone talks to you, check their profile if you need context about them."
            f"{sender_profile}"
        )

    async def _render_sender_profile(self, profiles) -> str:
        sender_id, sender_name, sender_username = await self._resolve_current_sender_identity()
        if not sender_id and not sender_name and not sender_username:
            return ""

        matched = self._match_sender_profile(profiles, sender_id, sender_name, sender_username)
        if matched is not None:
            content = matched.content.strip()
            if content and len(content) < 500:
                return self._render_sender_profile_block(matched.name, content)
        return ""

    def _match_sender_profile(self, profiles, sender_id: str | None, sender_name: str | None, sender_username: str | None):
        username_key = self._normalize_username(sender_username)
        normalized_name = (sender_name or "").strip().lower()

        for profile in profiles:
            content = profile.content.strip()
            if not content:
                continue

            if sender_id and (
                    f'telegram_id: "{sender_id}"' in content
                    or f"telegram_id: {sender_id}" in content
            ):
                return profile

            stem = profile.name.strip().lower()
            if normalized_name and stem == normalized_name:
                return profile

            if username_key and username_key.lstrip("@").lower() == stem:
                return profile

        return None

    def _render_sender_profile_block(self, profile_name: str, content: str) -> str:
        avatar_lines = [
            f"Avatar file: {path.as_posix()}"
            for path in PeopleStorage.existing_avatar_paths_for(profile_name)
        ]
        avatar_suffix = f"\n" + "\n".join(avatar_lines) if avatar_lines else ""
        return f"\n\n[SENDER PROFILE — {profile_name}]:\n{content}{avatar_suffix}\n[/SENDER PROFILE]"

    async def _resolve_current_sender_identity(self) -> tuple[str | None, str | None, str | None]:
        sender_id = self.user_id.partition(":")[2].strip() if self.user_id and ":" in self.user_id else None
        sender_name = None
        sender_username = None

        try:
            messages = await Session.stream_messages(self.session_id)
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to load session messages for sender profile: {}", exc)
            return sender_id, sender_name, sender_username

        for message in reversed(messages):
            if not isinstance(message.info, UserMessage):
                continue
            for part in message.parts:
                if not isinstance(part, TextPart) or not part.synthetic:
                    continue
                text = (part.text or "").strip()
                if not text.startswith("[IM Context]"):
                    continue
                if match := _SENDER_ID_RE.search(text):
                    sender_id = match.group(1).strip() or sender_id
                if match := _SENDER_NAME_RE.search(text):
                    sender_name = match.group(1).strip() or None
                if match := _SENDER_USERNAME_RE.search(text):
                    sender_username = match.group(1).strip() or None
                if sender_id or sender_name or sender_username:
                    return sender_id, sender_name, sender_username
        return sender_id, sender_name, sender_username

    @staticmethod
    def _normalize_username(raw: str | None) -> str | None:
        text = (raw or "").strip()
        if not text:
            return None
        return f"@{text.lstrip('@')}"

    @staticmethod
    def _profile_observation_lines(content: str) -> list[str]:
        return [
            line[2:].strip()
            for line in content.splitlines()
            if line.strip().startswith("- ")
        ]

    @staticmethod
    async def _maybe_await(value: T | Awaitable[T]) -> T:
        if inspect.isawaitable(value):
            return await cast(Awaitable[T], value)
        return value

    @staticmethod
    def _join_sections(parts: Sequence[Optional[str]]) -> Optional[str]:
        joined = "\n\n".join(part for part in parts if part)
        return joined or None


_ORIGINAL_IM_CONTEXT_BUILDER_BUILD_EPHEMERAL_CONTEXT = IMContextBuilder.build_ephemeral_context
_ORIGINAL_IM_CONTEXT_BUILDER_BUILD_CONTEXT_REMINDER = IMContextBuilder.build_context_reminder
