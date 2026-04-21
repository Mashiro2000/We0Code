from __future__ import annotations

from typing import Optional

from we0_agent.core.storage.schema import SessionRow
from we0_agent.core.team.teammate_manager import teammate_manager


class AutoMemorySessionGate:
    """Gate auto-memory to root, non-incognito, non-teammate sessions."""

    @staticmethod
    def has_parent(parent_id: str | None) -> bool:
        return bool(str(parent_id or "").strip())

    @staticmethod
    def is_enabled(session_id: str, session_row: Optional[SessionRow]) -> bool:
        if session_row is not None:
            if session_row.is_incognito:
                return False
            if AutoMemorySessionGate.has_parent(session_row.parent_id):
                return False
        return teammate_manager.get_teammate(session_id) is None
