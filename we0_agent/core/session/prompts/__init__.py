"""Prompt directory — one file per prompt, centralized registration.

Each ``<name>.py`` exposes a single ``PROMPT`` string constant.
``register_all_prompts()`` is called once at bootstrap to load them
into the ``PromptRegistry`` singleton.
"""
from __future__ import annotations

from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.prompt_registry import prompts
from . import (
    # core
    compaction_summary,
    core_anthropic,
    core_trinity,
    env_info,
    loop_build_switch,
    loop_max_steps,
    suggestion_system,
    # alma
    alma_compaction_summary,
    alma_core_behavior,
    alma_core_personality,
    alma_emotion,
    alma_selfie_album,
    alma_fatigue_awake,
    alma_fatigue_sleeping,
    alma_fatigue_sleepy,
    alma_fatigue_tired,
    alma_global_config,
    alma_group_chat,
    alma_group_rules,
    alma_memory_cleanup,
    alma_memory_extraction,
    alma_memory_file,
    alma_memory_query_rewrite,
    alma_owner_identity,
    alma_parent_thread,
    alma_skills_agent,
    alma_soul_evolution,
    alma_private_chat,
    alma_skill_selection,
    alma_soul_wrapper,
    alma_telegram_channel,
    alma_tool_selection,
    alma_travel,
    alma_user_onboarding,
    alma_user_profile,
    # agent / slash
    agent_compaction,
    agent_explore,
    agent_summary,
    agent_title,
    agent_url_analyzer,
    slash_init_project,
)

PK = Constants.PromptKeys


def register_all_prompts() -> None:
    """Register every prompt file into the PromptRegistry singleton."""

    # core.*
    prompts.register(PK.CORE_ANTHROPIC, core_anthropic.PROMPT)
    prompts.register(PK.CORE_TRINITY, core_trinity.PROMPT)
    prompts.register(PK.CORE_BEAST, core_anthropic.PROMPT)
    prompts.register(PK.CORE_GEMINI, core_anthropic.PROMPT)
    prompts.register(PK.CORE_CODEX, core_anthropic.PROMPT)
    prompts.register(PK.CORE_DEFAULT, core_anthropic.PROMPT)

    # env.*
    prompts.register(PK.ENV_INFO, env_info.PROMPT)

    # loop.*
    prompts.register(PK.LOOP_MAX_STEPS, loop_max_steps.PROMPT)
    prompts.register(PK.LOOP_BUILD_SWITCH, loop_build_switch.PROMPT)

    # compaction.*
    prompts.register(PK.COMPACTION_SUMMARY, compaction_summary.PROMPT)

    # suggestion.*
    prompts.register(PK.SUGGESTION_SYSTEM, suggestion_system.PROMPT)

    # alma.*
    prompts.register(PK.ALMA_CORE_PERSONALITY, alma_core_personality.PROMPT)
    prompts.register(PK.ALMA_CORE_BEHAVIOR, alma_core_behavior.PROMPT)
    prompts.register(PK.ALMA_SKILLS_AGENT, alma_skills_agent.PROMPT)
    prompts.register(PK.ALMA_EMOTION, alma_emotion.PROMPT)
    prompts.register(PK.ALMA_SELFIE_ALBUM, alma_selfie_album.PROMPT)
    prompts.register(PK.ALMA_FATIGUE_SLEEPING, alma_fatigue_sleeping.PROMPT)
    prompts.register(PK.ALMA_FATIGUE_SLEEPY, alma_fatigue_sleepy.PROMPT)
    prompts.register(PK.ALMA_FATIGUE_TIRED, alma_fatigue_tired.PROMPT)
    prompts.register(PK.ALMA_FATIGUE_AWAKE, alma_fatigue_awake.PROMPT)
    prompts.register(PK.ALMA_SOUL_EVOLUTION, alma_soul_evolution.PROMPT)
    prompts.register(PK.ALMA_MEMORY_FILE, alma_memory_file.PROMPT)
    prompts.register(PK.ALMA_MEMORY_EXTRACTION, alma_memory_extraction.PROMPT)
    prompts.register(PK.ALMA_MEMORY_QUERY_REWRITE, alma_memory_query_rewrite.PROMPT)
    prompts.register(PK.ALMA_MEMORY_CLEANUP, alma_memory_cleanup.PROMPT)
    prompts.register(PK.ALMA_TELEGRAM_CHANNEL, alma_telegram_channel.PROMPT)
    prompts.register(PK.ALMA_GROUP_CHAT, alma_group_chat.PROMPT)
    prompts.register(PK.ALMA_GROUP_RULES, alma_group_rules.PROMPT)
    prompts.register(PK.ALMA_TRAVEL, alma_travel.PROMPT)
    prompts.register(PK.ALMA_GLOBAL_CONFIG, alma_global_config.PROMPT)
    prompts.register(PK.ALMA_PARENT_THREAD, alma_parent_thread.PROMPT)
    prompts.register(PK.ALMA_COMPACTION_SUMMARY, alma_compaction_summary.PROMPT)
    prompts.register(PK.ALMA_PRIVATE_CHAT, alma_private_chat.PROMPT)
    prompts.register(PK.ALMA_SOUL_WRAPPER, alma_soul_wrapper.PROMPT)
    prompts.register(PK.ALMA_USER_PROFILE, alma_user_profile.PROMPT)
    prompts.register(PK.ALMA_OWNER_IDENTITY, alma_owner_identity.PROMPT)
    prompts.register(PK.ALMA_USER_ONBOARDING, alma_user_onboarding.PROMPT)
    prompts.register(PK.ALMA_TOOL_SELECTION, alma_tool_selection.PROMPT)
    prompts.register(PK.ALMA_SKILL_SELECTION, alma_skill_selection.PROMPT)

    # agent.*
    prompts.register(PK.AGENT_TITLE, agent_title.PROMPT)
    prompts.register(PK.AGENT_SUMMARY, agent_summary.PROMPT)
    prompts.register(PK.AGENT_EXPLORE, agent_explore.PROMPT)
    prompts.register(PK.AGENT_URL_ANALYZER, agent_url_analyzer.PROMPT)
    prompts.register(PK.AGENT_COMPACTION, agent_compaction.PROMPT)

    # slash.*
    prompts.register(PK.SLASH_INIT_PROJECT, slash_init_project.PROMPT)
