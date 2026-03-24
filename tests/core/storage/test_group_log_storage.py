from pathlib import Path

import pytest

from we0_agent.core.im.models import IMConversationRef, IMInboundMessage
from we0_agent.core.storage.group_log_storage import GroupLogStorage


def _group_message(
    *,
    chat_id: str = "-100123",
    title: str = "Dev Group",
    sender_id: str = "42",
    sender_name: str = "Alice",
    username: str = "alice",
    text: str = "hello group",
) -> IMInboundMessage:
    return IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id=chat_id),
        sender_id=sender_id,
        sender_name=sender_name,
        text=text,
        metadata={
            "raw_update": {
                "message": {
                    "chat": {
                        "id": int(chat_id),
                        "title": title,
                        "type": "supergroup",
                    },
                    "from": {
                        "id": int(sender_id),
                        "first_name": sender_name,
                        "username": username,
                        "is_bot": False,
                    },
                }
            }
        },
    )


@pytest.mark.asyncio
async def test_group_log_storage_records_history_and_readme(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GroupLogStorage, "ROOT", tmp_path)

    inbound = _group_message()
    await GroupLogStorage.record_inbound(inbound)
    await GroupLogStorage.record_outbound(inbound.conversation, "got it")

    history = await GroupLogStorage.history("-100123", limit=10)
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    log_files = list(tmp_path.glob("-100123_*.log"))

    assert [entry.sender_name for entry in history] == ["Alice", "Alma"]
    assert [entry.text for entry in history] == ["hello group", "got it"]
    assert len(log_files) == 1
    assert "### Dev Group" in readme
    assert "- **Chat ID:** `-100123`" in readme
    assert "- **Type:** supergroup" in readme
    assert "Alice (@alice [id:42])" in readme
    assert "- **Log files:** 1 day(s)" in readme
    assert "- **View history:** `alma group history -100123`" in readme


@pytest.mark.asyncio
async def test_group_log_storage_search_and_notes_survive_rewrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GroupLogStorage, "ROOT", tmp_path)

    first = _group_message(chat_id="-100123", title="Dev Group", text="deploy is red")
    second = _group_message(
        chat_id="-100999",
        title="Ops Group",
        sender_id="77",
        sender_name="Bob",
        username="bob",
        text="deploy recovered",
    )

    await GroupLogStorage.record_inbound(first)
    await GroupLogStorage.record_inbound(second)
    (tmp_path / "README.md").write_text(
        (tmp_path / "README.md").read_text(encoding="utf-8") + "\n## Notes\nKeep this block\n",
        encoding="utf-8",
    )
    await GroupLogStorage.rebuild_readme()

    matches = await GroupLogStorage.search("deploy", limit=10)
    filtered = await GroupLogStorage.search("recovered", limit=10, chat_id="-100999")
    entries = await GroupLogStorage.list_groups()
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")

    assert [match.chat_id for match in matches] == ["-100999", "-100123"]
    assert len(filtered) == 1
    assert filtered[0].chat_id == "-100999"
    assert [entry.chat_id for entry in entries] == ["-100999", "-100123"]
    assert "## Notes\nKeep this block" in readme
