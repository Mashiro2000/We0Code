from __future__ import annotations

from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.we0.prompts.we0_compaction_summary import PROMPT as WE0_COMPACTION_SUMMARY_PROMPT
from we0_agent.core.we0.prompts.we0_core_behavior import PROMPT as WE0_CORE_BEHAVIOR_PROMPT
from we0_agent.core.we0.prompts.we0_core_personality import PROMPT as WE0_CORE_PERSONALITY_PROMPT
from we0_agent.core.we0.prompts.we0_date_awareness import PROMPT as WE0_DATE_AWARENESS_PROMPT
from we0_agent.core.we0.prompts.we0_emotion import PROMPT as WE0_EMOTION_PROMPT
from we0_agent.core.we0.prompts.we0_fatigue_awake import PROMPT as WE0_FATIGUE_AWAKE_PROMPT
from we0_agent.core.we0.prompts.we0_fatigue_sleeping import PROMPT as WE0_FATIGUE_SLEEPING_PROMPT
from we0_agent.core.we0.prompts.we0_fatigue_sleepy import PROMPT as WE0_FATIGUE_SLEEPY_PROMPT
from we0_agent.core.we0.prompts.we0_fatigue_tired import PROMPT as WE0_FATIGUE_TIRED_PROMPT
from we0_agent.core.we0.prompts.we0_global_config import PROMPT as WE0_GLOBAL_CONFIG_PROMPT
from we0_agent.core.we0.prompts.we0_group_chat import PROMPT as WE0_GROUP_CHAT_PROMPT
from we0_agent.core.we0.prompts.we0_group_rules import PROMPT as WE0_GROUP_RULES_PROMPT
from we0_agent.core.we0.prompts.we0_memory_cleanup import PROMPT as WE0_MEMORY_CLEANUP_PROMPT
from we0_agent.core.we0.prompts.we0_memory_extraction import PROMPT as WE0_MEMORY_EXTRACTION_PROMPT
from we0_agent.core.we0.prompts.we0_memory_file import PROMPT as WE0_MEMORY_FILE_PROMPT
from we0_agent.core.we0.prompts.we0_memory_query_rewrite import PROMPT as WE0_MEMORY_QUERY_REWRITE_PROMPT
from we0_agent.core.we0.prompts.we0_owner_identity import PROMPT as WE0_OWNER_IDENTITY_PROMPT
from we0_agent.core.we0.prompts.we0_parent_thread import PROMPT as WE0_PARENT_THREAD_PROMPT
from we0_agent.core.we0.prompts.we0_private_chat import PROMPT as WE0_PRIVATE_CHAT_PROMPT
from we0_agent.core.we0.prompts.we0_selfie_album import PROMPT as WE0_SELFIE_ALBUM_PROMPT
from we0_agent.core.we0.prompts.we0_skill_selection import PROMPT as WE0_SKILL_SELECTION_PROMPT
from we0_agent.core.we0.prompts.we0_skills_agent import PROMPT as WE0_SKILLS_AGENT_PROMPT
from we0_agent.core.we0.prompts.we0_soul_evolution import PROMPT as WE0_SOUL_EVOLUTION_PROMPT
from we0_agent.core.we0.prompts.we0_soul_wrapper import PROMPT as WE0_SOUL_WRAPPER_PROMPT
from we0_agent.core.we0.prompts.we0_telegram_channel import PROMPT as WE0_TELEGRAM_CHANNEL_PROMPT
from we0_agent.core.we0.prompts.we0_tool_selection import PROMPT as WE0_TOOL_SELECTION_PROMPT
from we0_agent.core.we0.prompts.we0_travel import PROMPT as WE0_TRAVEL_PROMPT
from we0_agent.core.we0.prompts.we0_user_onboarding import PROMPT as WE0_USER_ONBOARDING_PROMPT
from we0_agent.core.we0.prompts.we0_user_profile import PROMPT as WE0_USER_PROFILE_PROMPT


def register_we0_prompts() -> None:
    prompts.register(Constants.PromptKeys.WE0_CORE_PERSONALITY, WE0_CORE_PERSONALITY_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_CORE_BEHAVIOR, WE0_CORE_BEHAVIOR_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_DATE_AWARENESS, WE0_DATE_AWARENESS_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_SKILLS_AGENT, WE0_SKILLS_AGENT_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_EMOTION, WE0_EMOTION_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_SELFIE_ALBUM, WE0_SELFIE_ALBUM_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_FATIGUE_SLEEPING, WE0_FATIGUE_SLEEPING_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_FATIGUE_SLEEPY, WE0_FATIGUE_SLEEPY_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_FATIGUE_TIRED, WE0_FATIGUE_TIRED_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_FATIGUE_AWAKE, WE0_FATIGUE_AWAKE_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_SOUL_EVOLUTION, WE0_SOUL_EVOLUTION_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_MEMORY_FILE, WE0_MEMORY_FILE_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_MEMORY_EXTRACTION, WE0_MEMORY_EXTRACTION_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_MEMORY_QUERY_REWRITE, WE0_MEMORY_QUERY_REWRITE_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_MEMORY_CLEANUP, WE0_MEMORY_CLEANUP_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_TELEGRAM_CHANNEL, WE0_TELEGRAM_CHANNEL_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_GROUP_CHAT, WE0_GROUP_CHAT_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_GROUP_RULES, WE0_GROUP_RULES_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_TRAVEL, WE0_TRAVEL_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_GLOBAL_CONFIG, WE0_GLOBAL_CONFIG_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_PARENT_THREAD, WE0_PARENT_THREAD_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_COMPACTION_SUMMARY, WE0_COMPACTION_SUMMARY_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_PRIVATE_CHAT, WE0_PRIVATE_CHAT_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_SOUL_WRAPPER, WE0_SOUL_WRAPPER_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_USER_PROFILE, WE0_USER_PROFILE_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_OWNER_IDENTITY, WE0_OWNER_IDENTITY_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_USER_ONBOARDING, WE0_USER_ONBOARDING_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_TOOL_SELECTION, WE0_TOOL_SELECTION_PROMPT)
    prompts.register(Constants.PromptKeys.WE0_SKILL_SELECTION, WE0_SKILL_SELECTION_PROMPT)
