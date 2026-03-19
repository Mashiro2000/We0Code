"""TUI-specific context builder."""
from __future__ import annotations

from typing import List, Optional

from we0_agent.core.team.mailbox import TeamMailbox
from .base import BaseContextBuilder


class TUIContextBuilder(BaseContextBuilder):
    """Pure coding-agent prompt assembly."""

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        mailbox_attachment = await TeamMailbox.unread_attachment(self.session_id)
        parts = [
            self._select_provider_prompt(),
            self._render_env_info(),
            TeamMailbox.system_prompt(self.session_id),
            mailbox_attachment,
        ]
        return ["\n\n".join(part for part in parts if part)]
