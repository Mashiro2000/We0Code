from __future__ import annotations

from acp.schema import SessionMode, SessionModeState

from we0_agent.core.agent.agent import Agent
from we0_agent.core.session.session import Session


def _mode_name(agent_name: str) -> str:
    return agent_name.replace("_", " ").strip().title() or agent_name


async def list_session_modes() -> list[SessionMode]:
    modes: list[SessionMode] = []
    seen_ids: set[str] = set()

    for agent in await Agent.list():
        if agent.mode == "subagent" or agent.hidden is True:
            continue
        if agent.name in seen_ids:
            continue
        seen_ids.add(agent.name)
        modes.append(
            SessionMode(
                id=agent.name,
                name=_mode_name(agent.name),
                description=agent.description or None,
            )
        )

    return modes


async def default_session_mode_id() -> str:
    default_id = await Agent.default_agent()
    available = await list_session_modes()
    if any(mode.id == default_id for mode in available):
        return default_id
    if available:
        return available[0].id
    return default_id


async def resolve_runtime_session_mode_id(session_id: str) -> str:
    available = await list_session_modes()
    available_ids = {mode.id for mode in available}
    last_agent = await Session.get_last_user_agent(session_id)
    if last_agent in available_ids:
        return last_agent
    return await default_session_mode_id()


async def is_session_mode_id(mode_id: str) -> bool:
    if not mode_id:
        return False
    return any(mode.id == mode_id for mode in await list_session_modes())


def session_mode_state(
        *,
        available_modes: list[SessionMode],
        current_mode_id: str,
) -> SessionModeState:
    if not available_modes:
        return SessionModeState(available_modes=[], current_mode_id=current_mode_id)

    valid_ids = {mode.id for mode in available_modes}
    effective_mode_id = current_mode_id if current_mode_id in valid_ids else available_modes[0].id
    return SessionModeState(
        available_modes=available_modes,
        current_mode_id=effective_mode_id,
    )
