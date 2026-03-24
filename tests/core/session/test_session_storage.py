from __future__ import annotations

import json
from typing import Any

import pytest

from we0_agent.core.session import session as session_module
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import Session
from we0_agent.core.storage.schema import MessageRow, PartRow


class _ScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)


class _ExecuteResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _ScalarResult:
        return _ScalarResult(self._items)


class _FakeSession:
    def __init__(self, responses: list[list[Any]]) -> None:
        self._responses = list(responses)
        self.execute_calls = 0

    async def execute(self, _stmt: object) -> _ExecuteResult:
        response = self._responses[self.execute_calls]
        self.execute_calls += 1
        return _ExecuteResult(response)


def _message_row(message: UserMessage | AssistantMessage) -> MessageRow:
    data = message.model_dump(mode="json")
    data.pop("id", None)
    data.pop("session_id", None)
    return MessageRow(
        id=message.id,
        session_id=message.session_id,
        data=json.dumps(data, ensure_ascii=False),
        time_created=int(message.time.created),
        time_updated=int(message.time.created),
    )


def _part_row(part: TextPart) -> PartRow:
    data = part.model_dump(mode="json")
    data.pop("id", None)
    data.pop("message_id", None)
    data.pop("session_id", None)
    return PartRow(
        id=part.id,
        message_id=part.message_id,
        session_id=part.session_id,
        data=json.dumps(data, ensure_ascii=False),
        time_created=1,
        time_updated=1,
    )


@pytest.mark.asyncio
async def test_stream_messages_batches_parts_without_n_plus_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = UserMessage(
        id="z-user",
        session_id="session-1",
        time=TimeCreated(created=10),
        agent="main",
        model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
    )
    assistant = AssistantMessage(
        id="a-assistant",
        session_id="session-1",
        time=TimeCreatedCompleted(created=20, completed=21),
        parent_id=user.id,
        model_id="gpt-5.4",
        provider_id="openai",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
    )
    user_text = TextPart(
        id="user-text",
        message_id=user.id,
        session_id=user.session_id,
        text="hello",
    )
    assistant_text = TextPart(
        id="assistant-text",
        message_id=assistant.id,
        session_id=assistant.session_id,
        text="world",
    )
    assistant_summary = TextPart(
        id="assistant-text-2",
        message_id=assistant.id,
        session_id=assistant.session_id,
        text="again",
    )
    fake_db = _FakeSession([
        [_message_row(user), _message_row(assistant)],
        [
            _part_row(assistant_text),
            _part_row(assistant_summary),
            _part_row(user_text),
        ],
    ])

    async def _fake_get_session():
        yield fake_db

    monkeypatch.setattr(session_module, "get_session", _fake_get_session)

    messages = await Session.stream_messages("session-1")

    assert fake_db.execute_calls == 2
    assert [message.info.id for message in messages] == ["z-user", "a-assistant"]
    assert [part.id for part in messages[0].parts] == ["user-text"]
    assert [part.id for part in messages[1].parts] == ["assistant-text", "assistant-text-2"]


@pytest.mark.asyncio
async def test_stream_recent_team_notice_parts_reads_only_recent_tail_team_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_user = UserMessage(
        id="u-real",
        session_id="session-1",
        time=TimeCreated(created=10),
        agent="main",
        model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
    )
    team_user_old = UserMessage(
        id="u-team-old",
        session_id="session-1",
        time=TimeCreated(created=11),
        agent="main",
        model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        variant="team_message",
    )
    assistant = AssistantMessage(
        id="a-old",
        session_id="session-1",
        time=TimeCreatedCompleted(created=12, completed=13),
        parent_id=team_user_old.id,
        model_id="gpt-5.4",
        provider_id="openai",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
    )
    team_user_recent = UserMessage(
        id="u-team-recent",
        session_id="session-1",
        time=TimeCreated(created=14),
        agent="main",
        model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        variant="team_message",
    )

    old_notice = TextPart(
        id="team-old-text",
        message_id=team_user_old.id,
        session_id="session-1",
        text='<teammate-message teammate_id="alpha">old</teammate-message>',
        synthetic=True,
        metadata={"source": "team_message"},
    )
    recent_notice = TextPart(
        id="team-recent-text",
        message_id=team_user_recent.id,
        session_id="session-1",
        text='<teammate-message teammate_id="beta">recent</teammate-message>',
        synthetic=True,
        metadata={"source": "team_message"},
    )
    unrelated_text = TextPart(
        id="assistant-text",
        message_id=assistant.id,
        session_id="session-1",
        text="summary",
    )

    fake_db = _FakeSession([
        [
            _message_row(team_user_recent),
            _message_row(assistant),
            _message_row(team_user_old),
            _message_row(real_user),
        ],
        [
            _part_row(recent_notice),
            _part_row(old_notice),
            _part_row(unrelated_text),
        ],
    ])

    async def _fake_get_session():
        yield fake_db

    monkeypatch.setattr(session_module, "get_session", _fake_get_session)

    parts = await Session.stream_recent_team_notice_parts("session-1", limit=8)

    assert fake_db.execute_calls == 2
    assert [part.id for part in parts] == ["team-old-text", "team-recent-text"]
