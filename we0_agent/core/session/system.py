"""System prompts for different providers.

All prompt strings live in ``prompts/<name>.py`` and are registered centrally
during bootstrap.  This module only contains the ``SystemPrompt`` façade
that the rest of the codebase calls.
"""
from __future__ import annotations

import platform
from datetime import date
from typing import List

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompt_registry import prompts



# ---------------------------------------------------------------------------
# SystemPrompt namespace — public API unchanged
# ---------------------------------------------------------------------------

class SystemPrompt:

    @staticmethod
    def instructions() -> str:
        """Get base instructions."""
        return prompts.get(Constants.PromptKeys.CORE_CODEX).strip()

    @staticmethod
    def provider(model_id: str, provider_id: str) -> List[str]:
        """Get provider-specific system prompts."""
        mid = model_id.lower()
        if "gpt-5" in mid:
            return [prompts.get(Constants.PromptKeys.CORE_CODEX)]
        if "gpt-" in mid or "o1" in mid or "o3" in mid:
            return [prompts.get(Constants.PromptKeys.CORE_BEAST)]
        if "gemini-" in mid:
            return [prompts.get(Constants.PromptKeys.CORE_GEMINI)]
        if "claude" in mid:
            return [prompts.get(Constants.PromptKeys.CORE_ANTHROPIC)]
        if "trinity" in mid:
            return [prompts.get(Constants.PromptKeys.CORE_TRINITY)]
        return [prompts.get(Constants.PromptKeys.CORE_DEFAULT)]

    @staticmethod
    async def environment(model_id: str, provider_id: str) -> List[str]:
        """Get environment information for the model."""
        project = Instance.project()
        is_git = project.vcs == "git" if hasattr(project, "vcs") else False

        return [
            prompts.get_rendered(
                Constants.PromptKeys.ENV_INFO,
                model_id=model_id,
                provider_id=provider_id,
                working_directory=Instance.directory(),
                is_git="yes" if is_git else "no",
                platform=platform.system().lower(),
                today=date.today().strftime("%a %b %d %Y"),
                directories=" ",
            )
        ]
