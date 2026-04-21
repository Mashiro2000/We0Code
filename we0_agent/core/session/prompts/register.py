from __future__ import annotations

from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.session.prompts import agent_compaction
from we0_agent.core.session.prompts import agent_explore
from we0_agent.core.session.prompts import agent_summary
from we0_agent.core.session.prompts import agent_title
from we0_agent.core.session.prompts import agent_url_analyzer
from we0_agent.core.session.prompts import compaction_summary
from we0_agent.core.session.prompts import core_anthropic
from we0_agent.core.session.prompts import core_trinity
from we0_agent.core.session.prompts import env_info
from we0_agent.core.session.prompts import loop_build_switch
from we0_agent.core.session.prompts import loop_max_steps
from we0_agent.core.session.prompts import slash_init_project
from we0_agent.core.session.prompts import suggestion_system
from we0_agent.core.we0.prompts.register import register_we0_prompts


def register_all_prompts() -> None:
    prompts.register(Constants.PromptKeys.CORE_ANTHROPIC, core_anthropic.PROMPT)
    prompts.register(Constants.PromptKeys.CORE_TRINITY, core_trinity.PROMPT)
    prompts.register(Constants.PromptKeys.CORE_BEAST, core_anthropic.PROMPT)
    prompts.register(Constants.PromptKeys.CORE_GEMINI, core_anthropic.PROMPT)
    prompts.register(Constants.PromptKeys.CORE_CODEX, core_anthropic.PROMPT)
    prompts.register(Constants.PromptKeys.CORE_DEFAULT, core_anthropic.PROMPT)

    prompts.register(Constants.PromptKeys.ENV_INFO, env_info.PROMPT)

    prompts.register(Constants.PromptKeys.LOOP_MAX_STEPS, loop_max_steps.PROMPT)
    prompts.register(Constants.PromptKeys.LOOP_BUILD_SWITCH, loop_build_switch.PROMPT)

    prompts.register(Constants.PromptKeys.COMPACTION_SUMMARY, compaction_summary.PROMPT)

    prompts.register(Constants.PromptKeys.SUGGESTION_SYSTEM, suggestion_system.PROMPT)

    register_we0_prompts()

    prompts.register(Constants.PromptKeys.AGENT_TITLE, agent_title.PROMPT)
    prompts.register(Constants.PromptKeys.AGENT_SUMMARY, agent_summary.PROMPT)
    prompts.register(Constants.PromptKeys.AGENT_EXPLORE, agent_explore.PROMPT)
    prompts.register(Constants.PromptKeys.AGENT_URL_ANALYZER, agent_url_analyzer.PROMPT)
    prompts.register(Constants.PromptKeys.AGENT_COMPACTION, agent_compaction.PROMPT)

    prompts.register(Constants.PromptKeys.SLASH_INIT_PROJECT, slash_init_project.PROMPT)
