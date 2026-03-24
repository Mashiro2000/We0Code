"""IM-specific context builder."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional, Sequence

from loguru import logger

from we0_agent.common.constants.constants import ChannelSource, Constants
from we0_agent.core.im.models import IMConversationBinding
from we0_agent.core.im.recent_group_context import RecentGroupInteractionsService
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.memory.retrieval import MemoryRetrieval
from we0_agent.core.selfie.service import SelfieService
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.session.session import Session
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.storage.emotion_storage import EmotionBlend, EmotionStorage
from we0_agent.core.storage.group_log_storage import GroupLogStorage
from we0_agent.core.storage.group_rules_storage import GroupRulesStorage
from we0_agent.core.storage.people_storage import PeopleStorage
from we0_agent.core.storage.travel_storage import TravelStorage
from we0_agent.core.storage.user_profile_storage import UserProfileDocument, UserProfileStorage
from .base import BaseContextBuilder, SelectionCandidate, SemanticMemoryPayload, aread, fatigue_level
from .channels import ChannelPromptRegistry

PK = Constants.PromptKeys
_SENDER_ID_RE = re.compile(r"^Sender ID:\s*(.+)$", re.MULTILINE)
_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


class IMContextBuilder(BaseContextBuilder):
    """Persona/memory/state prompt assembly."""

    _FATIGUE_PROMPTS = {
        "sleeping": PK.ALMA_FATIGUE_SLEEPING,
        "sleepy": PK.ALMA_FATIGUE_SLEEPY,
        "tired": PK.ALMA_FATIGUE_TIRED,
        "awake": PK.ALMA_FATIGUE_AWAKE,
    }

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        profile = await self._read_user_profile()
        user_doc = profile.raw or None if profile.is_configured else None
        parts = [
            *(await self._render_persona_section()),
            self._render_user_section(user_doc),
            self._render_owner_identity_section(profile),
            prompts.get(PK.ALMA_GLOBAL_CONFIG),
            await self._render_parent_thread_section(),
            prompts.get(PK.ALMA_SKILLS_AGENT),
            await self._render_selected_skills(selected_skills),
            await self._render_travel_system_status(),
            self._render_channel_section(),
            await self._render_recent_group_history_section(),
            await self._render_people_profiles_section(),
            await self._render_group_rules_section(),
            await self._render_recent_group_interactions(),
        ]
        system = "\n\n".join(part for part in parts if part)
        onboarding = self._render_onboarding_section(user_doc)
        if onboarding:
            system = f"{system}\n\n{onboarding}" if system else onboarding
        return [system]

    async def build_context_reminder(self, user_text: str = "") -> str:
        parts = [
            self._render_datetime_reminder(),
            await self._render_emotion_reminder(),
            await self._render_fatigue_reminder(),
            await self._render_selfie_album_reminder(),
            await self._render_active_tasks(),
            await self._render_file_memory(),
        ]
        return "\n".join(part for part in parts if part)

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
        selected = await self._analyze_name_selection(
            user_text=user_text,
            candidates=available_tools,
            system_prompt=prompts.get(PK.ALMA_TOOL_SELECTION),
            heading="Available tools",
            result_key="tools",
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

        selected = await self._analyze_name_selection(
            user_text=user_text,
            candidates=[
                SelectionCandidate(name=skill.name, description=skill.description)
                for skill in available
            ],
            system_prompt=prompts.get(PK.ALMA_SKILL_SELECTION),
            heading="Available skills",
            result_key="skills",
        )
        if selected is not None:
            logger.info("[SkillAnalysis] selected {} skills: {}", len(selected), selected)
        return selected

    async def _render_persona_section(self) -> List[str]:
        soul = await aread(self._config_dir() / "SOUL.md")
        if soul:
            soul = await self._render_travel_adjusted_soul(soul)
            return [
                self._render_core_behavior(),
                prompts.get_rendered(
                    PK.ALMA_SOUL_WRAPPER,
                    soul_content=soul,
                    soul_path=Constants.PathConstants.AlmaSoulPath,
                ),
                prompts.get(PK.ALMA_SOUL_EVOLUTION),
            ]

        user_meta = await self._load_user_metadata()
        now = datetime.now()
        return [prompts.get_rendered(
            PK.ALMA_CORE_PERSONALITY,
            owner_name=user_meta.get("name", "the owner"),
            platform=self._platform_name,
            system_info=self._system_info,
            local_date=now.strftime("%Y-%m-%d"),
            weekday=now.strftime("%A"),
            timezone=now.astimezone().tzname() or "UTC",
        )]

    async def _read_user_profile(self) -> UserProfileDocument:
        return await UserProfileStorage.read()

    def _render_user_section(self, user_doc: Optional[str]) -> Optional[str]:
        if user_doc:
            return prompts.get_rendered(PK.ALMA_USER_PROFILE, user_content=user_doc)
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
                PK.ALMA_OWNER_IDENTITY,
                platform_label=platform_label,
                owner_id=owner_id,
                owner_name_suffix=owner_name_suffix,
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
            case ChannelSource.DISCORD:
                return "discord_id", "Discord"
            case ChannelSource.FEISHU:
                return "feishu_id", "Feishu"
            case _:
                return None

    def _render_onboarding_section(self, user_doc: Optional[str]) -> Optional[str]:
        if user_doc:
            return None
        return prompts.get(PK.ALMA_USER_ONBOARDING)

    async def _render_emotion_reminder(self) -> str:
        emotion_state = await self._load_emotion_state()
        return prompts.get_rendered(
            PK.ALMA_EMOTION,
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
        fatigue = await EmotionStorage.read_fatigue()
        prompt_key = self._FATIGUE_PROMPTS[fatigue_level(fatigue.fatigue, fatigue.manual_sleep)]
        return prompts.get_rendered(prompt_key, fatigue=str(fatigue.fatigue))

    async def _render_selfie_album_reminder(self) -> str:
        album_count = await SelfieService.count_album()
        if album_count > 0:
            album_status = (
                f"You have {album_count} saved selfie reference image(s) in ~/.we0claw/alma/selfies/."
            )
        else:
            album_status = (
                "Your selfie album at ~/.we0claw/alma/selfies/ is empty right now."
            )

        backend_status = (
            "The selfie image backend is not enabled yet, so `alma selfie take` currently "
            "returns a placeholder/offline image to keep the workflow wired. Do not promise "
            "a real rendered selfie yet."
            if not SelfieService.is_pipeline_enabled()
            else "The selfie image backend is enabled."
        )
        selfie_policy = await self._resolve_selfie_policy()
        return prompts.get_rendered(
            PK.ALMA_SELFIE_ALBUM,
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
            ChannelSource.DISCORD,
            ChannelSource.FEISHU,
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
                    "This is the one chat where you MAY send photos from ~/.we0claw/alma/selfies/ if the "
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
                    "NEVER send files from ~/.we0claw/alma/selfies/ into a group. If someone asks to see your album, "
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
                "Do NOT send files from ~/.we0claw/alma/selfies/ in this chat. If they want a selfie, take a fresh one. "
                "If they ask to see the album, refuse and keep the album private."
            ),
        }

    def _render_channel_section(self) -> Optional[str]:
        return ChannelPromptRegistry.render(self.source)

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
        try:
            messages = await Session.stream_messages(self.session_id)
        except Exception as exc:
            logger.debug("[ContextBuilder] failed to load conversation context: {}", exc)
            return []

        visible: List[dict[str, str]] = []
        current_text = current_user_text.strip()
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
            if part.synthetic or part.ignored:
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
                PK.ALMA_TRAVEL,
                destination=status.destination,
                day=str(status.day),
                departed_at=status.departed_at or "unknown",
                budget=str(status.budget),
                mood=status.mood,
                recent_experiences=f"\nRecent experiences:\n{recent}" if recent else "",
            )

        history = await TravelStorage.read_history()
        if not history.trips:
            return None

        last_trip = history.trips[-1]
        if not last_trip.returned_at:
            return None

        try:
            returned_at = datetime.fromisoformat(last_trip.returned_at.replace("Z", "+00:00"))
        except ValueError:
            return None

        days_since = (datetime.now(timezone.utc) - returned_at).days
        if days_since <= 3:
            return (
                f"\n\n🏠 RECENTLY RETURNED from {last_trip.destination} "
                f"({days_since} day(s) ago, {last_trip.days}-day trip). "
                f"You may still reference your travel experiences naturally."
            )
        return None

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
            PK.ALMA_GROUP_RULES,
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
            'NOTE: Messages marked [Alma (YOU)] are YOUR OWN previous messages. When someone says "你闭嘴" or "shut up" directed at [Alma (YOU)], they are telling YOU (Alma) to be quiet, NOT your owner. Always distinguish between commands directed at you vs at other people.',
        ]
        for entry in history:
            timestamp = entry.time[:5]
            sender = "[Alma (YOU)]" if entry.sender_name == "Alma" else f"[{entry.sender_name}]"
            lines.append(f"[{timestamp}] {sender}: {entry.text[:300]}")
        lines.append("---END HISTORY---")
        return "\n".join(lines)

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
            PK.ALMA_PARENT_THREAD,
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
            "- `alma people list` — list all known people\n"
            "- `alma people show <name>` — read someone's full profile\n"
            "- each person may also have avatar files like `~/.we0claw/alma/people/<name>.avatar.jpg`\n"
            "- `ls ~/.we0claw/alma/people/` — browse profile files\n"
            "When someone talks to you, check their profile if you need context about them."
            f"{sender_profile}"
        )

    async def _render_sender_profile(self, profiles) -> str:
        sender_id, sender_name, sender_username = await self._resolve_current_sender_identity()
        if not sender_id and not sender_name and not sender_username:
            return ""

        username_key = self._normalize_username(sender_username)
        normalized_name = (sender_name or "").strip().lower()

        for profile in profiles:
            content = profile.content.strip()
            if not content or len(content) >= 500:
                continue

            if sender_id and (
                    f'telegram_id: "{sender_id}"' in content
                    or f"telegram_id: {sender_id}" in content
            ):
                return self._render_sender_profile_block(profile.name, content)

            stem = profile.name.strip().lower()
            if normalized_name and stem == normalized_name:
                return self._render_sender_profile_block(profile.name, content)

            if username_key and username_key.lstrip("@").lower() == stem:
                return self._render_sender_profile_block(profile.name, content)

        return ""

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
