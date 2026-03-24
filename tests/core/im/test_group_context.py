from __future__ import annotations

import pytest

from we0_agent.core.im.group_context import TelegramGroupContextService
from we0_agent.core.storage.group_log_storage import GroupDirectoryEntry, GroupLogEntry, GroupMember


@pytest.mark.asyncio
async def test_group_context_service_combines_remote_info_with_local_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _describe(chat_id: str):  # noqa: ARG001
        return GroupDirectoryEntry(
            chat_id="-100123",
            title="Dev Group",
            chat_type="supergroup",
            members=[
                GroupMember(display_name="Alice", username="alice", user_id="42"),
                GroupMember(display_name="Bob", username="bob", user_id="77"),
            ],
            last_active_ts=10.0,
        )

    async def _history(chat_id: str, *, limit: int = 100):  # noqa: ARG001
        return [
            GroupLogEntry(
                chat_id="-100123",
                date="2026-03-18",
                time="10:00:00",
                sender_name="Alice",
                text="hello group",
                path="/tmp/-100123_2026-03-18.log",
            ),
            GroupLogEntry(
                chat_id="-100123",
                date="2026-03-18",
                time="10:00:01",
                sender_name="Alma",
                text="got it",
                path="/tmp/-100123_2026-03-18.log",
            ),
        ][:limit]

    async def _get_chat(*, chat_id: str, project_root: str | None = None):  # noqa: ARG001
        return {
            "id": -100123,
            "title": "Dev Group",
            "type": "supergroup",
            "username": "devgroup",
            "description": "ship room",
            "pinned_message": {
                "text": "release checklist",
                "from": {"first_name": "Alice", "username": "alice"},
            },
        }

    async def _get_admins(*, chat_id: str, project_root: str | None = None):  # noqa: ARG001
        return [
            {
                "status": "creator",
                "user": {
                    "id": 42,
                    "first_name": "Alice",
                    "username": "alice",
                    "is_bot": False,
                },
            }
        ]

    async def _get_count(*, chat_id: str, project_root: str | None = None):  # noqa: ARG001
        return 12

    monkeypatch.setattr("we0_agent.core.im.group_context.GroupLogStorage.describe", _describe)
    monkeypatch.setattr("we0_agent.core.im.group_context.GroupLogStorage.history", _history)
    monkeypatch.setattr("we0_agent.core.im.group_context.TelegramNativeControl.get_chat_from_settings", _get_chat)
    monkeypatch.setattr(
        "we0_agent.core.im.group_context.TelegramNativeControl.get_chat_administrators_from_settings",
        _get_admins,
    )
    monkeypatch.setattr(
        "we0_agent.core.im.group_context.TelegramNativeControl.get_chat_member_count_from_settings",
        _get_count,
    )

    text = await TelegramGroupContextService.build_text("-100123", history_limit=50, project_root="/tmp/project")

    assert "[Group]" in text
    assert "chat_id=-100123" in text
    assert "title=Dev Group" in text
    assert "username=@devgroup" in text
    assert "description=ship room" in text
    assert "member_count=12" in text
    assert "pinned_message=[Alice] release checklist" in text
    assert "[Known Members]" in text
    assert "- Alice (@alice [id:42])" in text
    assert "[Admins]" in text
    assert "- Alice (@alice id:42 status:creator)" in text
    assert "[Recent History]" in text
    assert "[2026-03-18 10:00:00] [Alice] hello group" in text


@pytest.mark.asyncio
async def test_group_context_service_falls_back_to_local_metadata_when_telegram_lookup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _describe(chat_id: str):  # noqa: ARG001
        return GroupDirectoryEntry(
            chat_id="-100123",
            title="Fallback Group",
            chat_type="supergroup",
            members=[GroupMember(display_name="Alice")],
        )

    async def _history(chat_id: str, *, limit: int = 100):  # noqa: ARG001
        return []

    async def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("telegram unavailable")

    monkeypatch.setattr("we0_agent.core.im.group_context.GroupLogStorage.describe", _describe)
    monkeypatch.setattr("we0_agent.core.im.group_context.GroupLogStorage.history", _history)
    monkeypatch.setattr("we0_agent.core.im.group_context.TelegramNativeControl.get_chat_from_settings", _boom)
    monkeypatch.setattr(
        "we0_agent.core.im.group_context.TelegramNativeControl.get_chat_administrators_from_settings",
        _boom,
    )
    monkeypatch.setattr(
        "we0_agent.core.im.group_context.TelegramNativeControl.get_chat_member_count_from_settings",
        _boom,
    )

    text = await TelegramGroupContextService.build_text("-100123")

    assert "title=Fallback Group" in text
    assert "type=supergroup" in text
    assert "member_count=(unknown)" in text
    assert "- Alice" in text
    assert "[Recent History]\n(empty)" in text
