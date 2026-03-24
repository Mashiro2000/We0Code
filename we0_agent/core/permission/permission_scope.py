from __future__ import annotations

from contextlib import suppress
from typing import Any

from pydantic import BaseModel, Field


class PermissionScope(BaseModel):
    origin_session_id: str = Field(default="")
    owner_session_id: str = Field(default="")
    scope_session_id: str = Field(default="")


class PermissionScopeResolver:
    OWNER_SESSION_ID_KEY = "permission_owner_session_id"
    SCOPE_SESSION_ID_KEY = "permission_scope_session_id"
    ORIGIN_SESSION_ID_KEY = "permission_origin_session_id"

    @staticmethod
    async def resolve(session_id: str | None) -> PermissionScope:
        normalized = (session_id or "").strip()
        if not normalized:
            return PermissionScope()

        current = normalized
        visited: set[str] = set()

        from we0_agent.core.session.session import Session
        from we0_agent.core.team.teammate_manager import teammate_manager

        while current and current not in visited:
            visited.add(current)

            teammate = teammate_manager.get_teammate(current)
            lead_session_id = str(teammate.lead_session_id or "").strip() if teammate is not None else ""
            if lead_session_id and lead_session_id != current:
                current = lead_session_id
                continue

            parent_session_id = ""
            with suppress(Exception):
                row = await Session.get(current)
                parent_session_id = str(row.parent_id or "").strip() if row is not None else ""
            if parent_session_id and parent_session_id not in visited:
                current = parent_session_id
                continue

            break

        resolved = current or normalized
        return PermissionScope(
            origin_session_id=normalized,
            owner_session_id=resolved,
            scope_session_id=resolved,
        )

    @classmethod
    async def resolve_scope_session_id(cls, session_id: str | None) -> str | None:
        scope = await cls.resolve(session_id)
        return scope.scope_session_id or None

    @classmethod
    def inject_metadata(
            cls,
            metadata: dict[str, Any] | None,
            scope: PermissionScope,
    ) -> dict[str, Any]:
        payload = dict(metadata or {})
        if scope.origin_session_id:
            payload[cls.ORIGIN_SESSION_ID_KEY] = scope.origin_session_id
        if scope.owner_session_id:
            payload[cls.OWNER_SESSION_ID_KEY] = scope.owner_session_id
        if scope.scope_session_id:
            payload[cls.SCOPE_SESSION_ID_KEY] = scope.scope_session_id
        return payload

    @classmethod
    def scope_session_id_from_metadata(
            cls,
            metadata: dict[str, Any] | None,
            fallback_session_id: str | None = None,
    ) -> str | None:
        payload = metadata or {}
        for key in (cls.SCOPE_SESSION_ID_KEY, cls.OWNER_SESSION_ID_KEY):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return cls.sync_scope_session_id(fallback_session_id)

    @staticmethod
    def sync_scope_session_id(session_id: str | None) -> str | None:
        normalized = (session_id or "").strip()
        if not normalized:
            return None

        try:
            from we0_agent.core.team.teammate_manager import teammate_manager

            teammate = teammate_manager.get_teammate(normalized)
            lead_session_id = str(teammate.lead_session_id or "").strip() if teammate is not None else ""
            if lead_session_id and lead_session_id != normalized:
                return lead_session_id
        except Exception:
            pass
        return normalized
