from __future__ import annotations

import asyncio
from types import SimpleNamespace

import click
from click.testing import CliRunner

from we0_agent.__main__ import AlmaCliRuntime, cli
from we0_agent.core.im.models import IMConversationBinding
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.im.telegram_actions import TelegramNativeControl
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
from we0_agent.core.storage.group_log_storage import GroupDirectoryEntry, GroupLogEntry, GroupSearchMatch
from we0_agent.core.storage.group_rules_storage import GroupRulesStorage


def _invoke(handler, *, ensure_config=True):  # noqa: ANN001, ARG001
    result = asyncio.run(handler())
    if result is not None:
        click.echo(result)


def _group_binding(*, chat_id: str = "-100123", session_id: str = "session-group") -> IMConversationBinding:
    return IMConversationBinding(
        conversation_key=f"telegram:{chat_id}",
        platform="telegram",
        chat_id=chat_id,
        project_dir="/tmp/project",
        session_id=session_id,
        created_at=0.0,
        updated_at=0.0,
    )


def _group_messages(session_id: str) -> list[MessageWithParts]:
    return [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id=session_id,
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            ),
            parts=[
                TextPart(
                    id="part-ctx",
                    session_id=session_id,
                    message_id="user-1",
                    text="[IM Context]\nSender Name: Alice",
                    synthetic=True,
                ),
                TextPart(
                    id="part-text",
                    session_id=session_id,
                    message_id="user-1",
                    text="hello group",
                ),
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id=session_id,
                parent_id="user-1",
                time=TimeCreatedCompleted(created=1),
                model_id="gpt-5.4",
                provider_id="openai",
                agent="alma",
                path=MessagePath(cwd="/tmp", root="/tmp"),
            ),
            parts=[
                TextPart(
                    id="part-reply",
                    session_id=session_id,
                    message_id="assistant-1",
                    text="got it",
                ),
            ],
        ),
    ]


def test_dm_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        text: str,
        thread_id: str | None = None,
        reply_to_message_id: str | None = None,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "text": text,
            "thread_id": thread_id or "",
            "reply_to_message_id": reply_to_message_id or "",
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "send_message_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(cli, ["dm", "1886879689", "ping", "--project-dir", "/tmp/project"])

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "1886879689",
        "text": "ping",
        "thread_id": "",
        "reply_to_message_id": "",
        "project_root": "/tmp/project",
    }


def test_group_send_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        text: str,
        thread_id: str | None = None,
        reply_to_message_id: str | None = None,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "text": text,
            "thread_id": thread_id or "",
            "reply_to_message_id": reply_to_message_id or "",
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "send_message_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "group",
            "send",
            "-100123",
            "hello everyone",
            "--thread-id",
            "9",
            "--reply-to-message-id",
            "42",
            "--project-dir",
            "/tmp/project",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-100123",
        "text": "hello everyone",
        "thread_id": "9",
        "reply_to_message_id": "42",
        "project_root": "/tmp/project",
    }


def test_group_pin_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        message_id: str,
        disable_notification: bool = False,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "message_id": message_id,
            "disable_notification": disable_notification,
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "pin_chat_message_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "group",
            "pin",
            "-100123",
            "42",
            "--disable-notification",
            "--project-dir",
            "/tmp/project",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-100123",
        "message_id": "42",
        "disable_notification": True,
        "project_root": "/tmp/project",
    }


def test_group_unpin_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        message_id: str | None = None,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "message_id": message_id or "",
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "unpin_chat_message_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "group",
            "unpin",
            "-100123",
            "42",
            "--project-dir",
            "/tmp/project",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-100123",
        "message_id": "42",
        "project_root": "/tmp/project",
    }


def test_group_leave_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "leave_chat_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "group",
            "leave",
            "-100123",
            "--project-dir",
            "/tmp/project",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-100123",
        "project_root": "/tmp/project",
    }


def test_group_list_cli_renders_known_groups(monkeypatch) -> None:
    async def _storage_list():
        return [
            GroupDirectoryEntry(
                chat_id="-100123",
                title="Dev Group",
                chat_type="supergroup",
                last_active_ts=10.0,
            )
        ]

    async def _member_count(
        cls,
        *,
        chat_id: str,
        project_root: str | None = None,
    ) -> int:
        assert chat_id == "-100123"
        assert project_root == "."
        return 12

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.GroupLogStorage.list_groups", _storage_list)
    monkeypatch.setattr(TelegramNativeControl, "get_chat_member_count_from_settings", classmethod(_member_count))

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "list"])

    assert result.exit_code == 0
    assert "title=Dev Group" in result.output
    assert "chat_id=-100123" in result.output
    assert "type=supergroup" in result.output
    assert "member_count=12" in result.output


def test_group_list_cli_fallback_binding_enriches_remote_metadata(monkeypatch) -> None:
    async def _storage_list():
        return []

    async def _bindings():
        return [_group_binding(chat_id="-100999", session_id="session-remote")]

    async def _get_chat(
        cls,
        *,
        chat_id: str,
        project_root: str | None = None,
    ) -> dict[str, object]:
        assert chat_id == "-100999"
        assert project_root == "."
        return {"title": "Remote Group", "type": "supergroup"}

    async def _member_count(
        cls,
        *,
        chat_id: str,
        project_root: str | None = None,
    ) -> int:
        assert chat_id == "-100999"
        assert project_root == "."
        return 23

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.GroupLogStorage.list_groups", _storage_list)
    monkeypatch.setattr(IMBindingStore, "list", _bindings)
    monkeypatch.setattr(TelegramNativeControl, "get_chat_from_settings", classmethod(_get_chat))
    monkeypatch.setattr(TelegramNativeControl, "get_chat_member_count_from_settings", classmethod(_member_count))

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "list"])

    assert result.exit_code == 0
    assert "chat_id=-100999" in result.output
    assert "member_count=23" in result.output
    assert "type=supergroup" in result.output


def test_group_history_cli_renders_sender_labels(monkeypatch) -> None:
    async def _history(chat_id: str, *, limit: int = 20):  # noqa: ARG001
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
        ]

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.GroupLogStorage.history", _history)

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "history", "-100123", "10"])

    assert result.exit_code == 0
    assert "[1] [Alice] hello group" in result.output
    assert "[2] [Alma] got it" in result.output


def test_group_search_cli_matches_visible_text(monkeypatch) -> None:
    async def _search(keyword: str, *, limit: int = 20, chat_id: str | None = None):  # noqa: ARG001
        return [
            GroupSearchMatch(
                chat_id=chat_id or "-100123",
                date="2026-03-18",
                time="10:00:00",
                sender_name="Alice",
                text="hello group",
            )
        ]

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.GroupLogStorage.search", _search)

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "search", "hello", "--limit", "5"])

    assert result.exit_code == 0
    assert "chat_id=-100123" in result.output
    assert "[Alice] hello group" in result.output


def test_group_search_cli_supports_chat_scoped_official_shape(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def _search(keyword: str, *, limit: int = 20, chat_id: str | None = None):
        captured["keyword"] = keyword
        captured["limit"] = limit
        captured["chat_id"] = chat_id
        return []

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.GroupLogStorage.search", _search)

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "search", "-100123", "deploy", "--limit", "7"])

    assert result.exit_code == 0
    assert "No group matches found for: -100123 deploy" in result.output
    assert captured == {
        "keyword": "deploy",
        "limit": 7,
        "chat_id": "-100123",
    }


def test_group_context_cli_delegates_to_group_context_service(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def _build_text(
        chat_id: str,
        *,
        history_limit: int = 100,
        project_root: str | None = None,
    ) -> str:
        captured["chat_id"] = chat_id
        captured["history_limit"] = history_limit
        captured["project_root"] = project_root
        return "[Group]\nchat_id=-100123\ntitle=Dev Group"

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__.TelegramGroupContextService.build_text", _build_text)

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["group", "context", "-100123", "--limit", "50", "--project-dir", "/tmp/project"],
    )

    assert result.exit_code == 0
    assert "title=Dev Group" in result.output
    assert captured == {
        "chat_id": "-100123",
        "history_limit": 50,
        "project_root": "/tmp/project",
    }


def test_group_rules_add_cli_dispatches_to_storage(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _add(chat_id: str, content: str) -> bool:
        captured["chat_id"] = chat_id
        captured["content"] = content
        return True

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(GroupRulesStorage, "add", _add)

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["group", "rules", "add", "-100123", "summaries must rhyme"],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-100123",
        "content": "summaries must rhyme",
    }


def test_group_rules_show_cli_renders_stored_rules(monkeypatch) -> None:
    async def _show(chat_id: str) -> str:
        assert chat_id == "-100123"
        return "- summaries must rhyme\n- keep it lowercase\n"

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(GroupRulesStorage, "show", _show)

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "rules", "show", "-100123"])

    assert result.exit_code == 0
    assert "- summaries must rhyme" in result.output
    assert "- keep it lowercase" in result.output


def test_group_rules_clear_cli_reports_missing(monkeypatch) -> None:
    async def _clear(chat_id: str) -> bool:
        assert chat_id == "-100123"
        return False

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(GroupRulesStorage, "clear", _clear)

    runner = CliRunner()
    result = runner.invoke(cli, ["group", "rules", "clear", "-100123"])

    assert result.exit_code == 0
    assert result.output.strip() == "missing"
