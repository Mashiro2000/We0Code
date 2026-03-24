from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from we0_agent.core.im.models import IMConversationBinding
from we0_agent.core.im.recent_group_context import RecentGroupInteractionsService
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts, Session


def _private_messages() -> list[MessageWithParts]:
    return [
        MessageWithParts(
            info=UserMessage(
                id="private-user-1",
                session_id="private-session",
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            ),
            parts=[
                TextPart(
                    id="private-ctx",
                    session_id="private-session",
                    message_id="private-user-1",
                    text="[IM Context]\nPlatform: telegram\nSender ID: 1886879689\nSender Name: Feng\nSender Username: @fhlin",
                    synthetic=True,
                ),
                TextPart(
                    id="private-text",
                    session_id="private-session",
                    message_id="private-user-1",
                    text="what happened in the group?",
                ),
            ],
        )
    ]


def _group_messages() -> list[MessageWithParts]:
    return [
        MessageWithParts(
            info=UserMessage(
                id="group-user-1",
                session_id="group-session",
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            ),
            parts=[
                TextPart(
                    id="group-ctx-1",
                    session_id="group-session",
                    message_id="group-user-1",
                    text="[IM Context]\nPlatform: telegram\nSender ID: 200\nSender Name: Alice",
                    synthetic=True,
                ),
                TextPart(
                    id="group-text-1",
                    session_id="group-session",
                    message_id="group-user-1",
                    text="hello everyone",
                ),
            ],
        ),
        MessageWithParts(
            info=UserMessage(
                id="group-user-2",
                session_id="group-session",
                time=TimeCreated(created=1),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            ),
            parts=[
                TextPart(
                    id="group-ctx-2",
                    session_id="group-session",
                    message_id="group-user-2",
                    text="[IM Context]\nPlatform: telegram\nSender ID: 1886879689\nSender Name: Feng\nSender Username: @fhlin",
                    synthetic=True,
                ),
                TextPart(
                    id="group-text-2",
                    session_id="group-session",
                    message_id="group-user-2",
                    text="can you summarize this thread?",
                ),
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="group-assistant-1",
                session_id="group-session",
                parent_id="group-user-2",
                time=TimeCreatedCompleted(created=2),
                model_id="gpt-5.4",
                provider_id="openai",
                agent="alma",
                path=MessagePath(cwd="/tmp", root="/tmp"),
            ),
            parts=[
                TextPart(
                    id="group-reply",
                    session_id="group-session",
                    message_id="group-assistant-1",
                    text="working on it",
                ),
            ],
        ),
    ]


@pytest.mark.asyncio
async def test_recent_group_interactions_service_builds_private_cross_group_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[IMConversationBinding]:
        return [
            IMConversationBinding(
                conversation_key="telegram:-100123",
                platform="telegram",
                chat_id="-100123",
                thread_id=None,
                project_dir="/tmp/project",
                session_id="group-session",
                created_at=0.0,
                updated_at=10.0,
            )
        ]

    async def _stream_messages(session_id: str):
        if session_id == "private-session":
            return _private_messages()
        return _group_messages()

    async def _get(session_id: str):
        return SimpleNamespace(title="Dev Group" if session_id == "group-session" else "DM")

    async def _provide(directory: str, fn, init=None):  # noqa: ANN001, ARG001
        return await fn()

    monkeypatch.setattr(IMBindingStore, "list", _list)
    monkeypatch.setattr(Session, "stream_messages", _stream_messages)
    monkeypatch.setattr(Session, "get", _get)
    monkeypatch.setattr(Instance, "provide", staticmethod(_provide))

    text = await RecentGroupInteractionsService.build_for_private_chat(
        session_id="private-session",
        user_id="telegram:1886879689",
    )

    assert text is not None
    assert "RECENT GROUP INTERACTIONS WITH THIS USER" in text
    assert "--- Dev Group (chatId: -100123) ---" in text
    assert re.search(r"\[\d{2}:\d{2}\] \[Feng\]: can you summarize this thread\?", text)
    assert re.search(r"\[\d{2}:\d{2}\] \[Alma\]: working on it", text)


@pytest.mark.asyncio
async def test_recent_group_interactions_service_returns_none_without_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list() -> list[IMConversationBinding]:
        return [
            IMConversationBinding(
                conversation_key="telegram:-100123",
                platform="telegram",
                chat_id="-100123",
                thread_id=None,
                project_dir="/tmp/project",
                session_id="group-session",
                created_at=0.0,
                updated_at=10.0,
            )
        ]

    async def _stream_messages(session_id: str):
        return _private_messages() if session_id == "private-session" else [
            message for message in _group_messages()
            if message.info.id != "group-user-2"
        ]

    async def _get(session_id: str):
        return SimpleNamespace(title="Dev Group" if session_id == "group-session" else "DM")

    async def _provide(directory: str, fn, init=None):  # noqa: ANN001, ARG001
        return await fn()

    monkeypatch.setattr(IMBindingStore, "list", _list)
    monkeypatch.setattr(Session, "stream_messages", _stream_messages)
    monkeypatch.setattr(Session, "get", _get)
    monkeypatch.setattr(Instance, "provide", staticmethod(_provide))

    text = await RecentGroupInteractionsService.build_for_private_chat(
        session_id="private-session",
        user_id="telegram:1886879689",
    )

    assert text is None
