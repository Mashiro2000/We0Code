"""TUI-specific context builder."""
from __future__ import annotations

from typing import List, Optional

from we0_agent.core.session.session import Session
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.teammate_manager import teammate_manager
from .base import BaseContextBuilder


class TUIContextBuilder(BaseContextBuilder):
    """Pure coding-agent prompt assembly."""

    async def _should_inline_mailbox_attachment(self) -> bool:
        info = teammate_manager.get_by_session(self.session_id)
        if info is None:
            return False
        if info.is_lead:
            return True

        try:
            last_user = await Session.get_last_user_message(self.session_id)
        except LookupError:
            return False
        if last_user is None:
            return False
        return last_user.variant != "team_message"

    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        mailbox_attachment = None
        if await self._should_inline_mailbox_attachment():
            mailbox_attachment = await TeamMailbox.unread_attachment(self.session_id)
        parts = [
            self._select_provider_prompt(),
            self._render_env_info(),
            TeamMailbox.system_prompt(self.session_id),
            mailbox_attachment,
        ]
        return ["\n\n".join(part for part in parts if part)]
