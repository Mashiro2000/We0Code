from __future__ import annotations

from hashlib import md5

from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import resolve_teammate_color


def resolve_teammate_display_color(
        *,
        session_id: str = "",
        team_name: str = "",
        agent_name: str = "",
) -> str:
    normalized_session_id = session_id.strip()
    normalized_team_name = team_name.strip()
    normalized_agent_name = agent_name.strip().lstrip("@")
    if normalized_session_id:
        info = teammate_manager.get_by_session(normalized_session_id)
        if info is not None:
            if (info.color or "").strip():
                return resolve_teammate_color((info.color or "").strip())
            if not normalized_team_name:
                normalized_team_name = info.team_name.strip()
            if not normalized_agent_name:
                normalized_agent_name = info.agent_name.strip().lstrip("@")

    if normalized_team_name and normalized_agent_name:
        info = teammate_manager.get_by_name(normalized_team_name, normalized_agent_name)
        if info is not None:
            if (info.color or "").strip():
                return resolve_teammate_color((info.color or "").strip())
            if not normalized_agent_name:
                normalized_agent_name = info.agent_name.strip().lstrip("@")

    if normalized_agent_name:
        for current_team_name in teammate_manager.list_team_names():
            info = teammate_manager.get_by_name(current_team_name, normalized_agent_name)
            if info is not None:
                if (info.color or "").strip():
                    return resolve_teammate_color((info.color or "").strip())
                if not normalized_agent_name:
                    normalized_agent_name = info.agent_name.strip().lstrip("@")

    if normalized_agent_name in {"main", "team-lead"}:
        return resolve_teammate_color("main")
    if normalized_agent_name:
        palette = TuiThemeCatalog.palette()
        digest = md5(normalized_agent_name.encode("utf-8")).digest()
        return palette.teammate_palette[digest[0] % len(palette.teammate_palette)]

    return ""
