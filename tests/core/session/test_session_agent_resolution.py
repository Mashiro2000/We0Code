from __future__ import annotations

import pytest

from we0_agent.core.session.message import MessageModel, TimeCreated, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session


def _user_message_with_agent(agent_name: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session_1",
            time=TimeCreated(created=1),
            agent=agent_name,
            model=MessageModel(provider_id="zenmux", model_id="claude-sonnet-4-6"),
        ),
        parts=[],
    )


@pytest.mark.asyncio
async def test_get_last_user_agent_falls_back_from_deleted_team_lead(
    monkeypatch,
) -> None:
    async def _fake_stream_messages(_session_id: str) -> list[MessageWithParts]:
        return [_user_message_with_agent("team-lead")]

    async def _fake_default_agent() -> str:
        return "build"

    monkeypatch.setattr(Session, "stream_messages", _fake_stream_messages)
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_manager.teammate_manager.get_by_session",
        lambda _session_id: None,
    )
    monkeypatch.setattr("we0_agent.core.agent.agent.Agent.default_agent", _fake_default_agent)

    resolved = await Session.get_last_user_agent("session_1")

    assert resolved == "build"


@pytest.mark.asyncio
async def test_get_last_user_agent_keeps_team_lead_for_active_team_session(
    monkeypatch,
) -> None:
    async def _fake_stream_messages(_session_id: str) -> list[MessageWithParts]:
        return [_user_message_with_agent("team-lead")]

    monkeypatch.setattr(Session, "stream_messages", _fake_stream_messages)
    monkeypatch.setattr(
        "we0_agent.core.team.teammate_manager.teammate_manager.get_by_session",
        lambda _session_id: object(),
    )

    resolved = await Session.get_last_user_agent("session_1")

    assert resolved == "team-lead"
