from __future__ import annotations


class ForegroundSessionStore:
    """Track the single TUI session currently attached to the terminal."""

    def __init__(self) -> None:
        self._session_id: str | None = None

    def set(self, session_id: str | None) -> None:
        normalized = (session_id or "").strip()
        self._session_id = normalized or None

    def clear(self, session_id: str | None = None) -> None:
        normalized = (session_id or "").strip()
        if not normalized or self._session_id == normalized:
            self._session_id = None

    def current(self) -> str | None:
        return self._session_id

    def is_foreground(self, session_id: str | None) -> bool:
        normalized = (session_id or "").strip()
        return bool(normalized) and normalized == self._session_id

    def allows_interaction(self, session_id: str | None) -> bool:
        """
        Return whether one interactive UI surface may present modal interaction.

        When no foreground session is registered yet, allow the surface. This
        keeps standalone views and unit tests usable. Once a foreground session
        is known, only that session may present permission/question UI.
        """
        normalized = (session_id or "").strip()
        if not normalized:
            return False
        if self._session_id is None:
            return True
        return normalized == self._session_id


foreground_session_store = ForegroundSessionStore()
