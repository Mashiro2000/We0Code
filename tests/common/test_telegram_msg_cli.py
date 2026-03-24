from __future__ import annotations

import asyncio

import click
from click.testing import CliRunner

from we0_agent.__main__ import AlmaCliRuntime, cli
from we0_agent.core.im.telegram_actions import TelegramNativeControl


def _invoke(handler, *, ensure_config=True):  # noqa: ANN001, ARG001
    result = asyncio.run(handler())
    if result is not None:
        click.echo(result)


def test_msg_react_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        message_id: str,
        emoji: str,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "message_id": message_id,
            "emoji": emoji,
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "react_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(cli, ["msg", "react", "-1001886218691", "396599", "👌"])

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-1001886218691",
        "message_id": "396599",
        "emoji": "👌",
        "project_root": ".",
    }


def test_msg_sticker_find_cli_renders_cached_stickers(monkeypatch) -> None:
    async def _fake(query: str, *, limit: int = 10):  # noqa: ARG001
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                file_id="sticker-1",
                emoji="😂",
                set_name="funny-pack",
                seen_count=3,
            )
        ]

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "find_stickers", staticmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(cli, ["msg", "sticker-find", "😂"])

    assert result.exit_code == 0
    assert "file_id=sticker-1" in result.output
    assert "emoji=😂" in result.output
    assert "set_name=funny-pack" in result.output


def test_msg_sticker_cli_dispatches_to_telegram_control(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def _fake(
        cls,
        *,
        chat_id: str,
        sticker_file_id: str,
        thread_id: str | None = None,
        reply_to_message_id: str | None = None,
        project_root: str | None = None,
    ) -> None:
        captured.update({
            "chat_id": chat_id,
            "sticker_file_id": sticker_file_id,
            "thread_id": thread_id or "",
            "reply_to_message_id": reply_to_message_id or "",
            "project_root": project_root or "",
        })

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(TelegramNativeControl, "send_sticker_from_settings", classmethod(_fake))

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "msg",
            "sticker",
            "-1001886218691",
            "sticker-1",
            "--thread-id",
            "9",
            "--reply-to-message-id",
            "396599",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "chat_id": "-1001886218691",
        "sticker_file_id": "sticker-1",
        "thread_id": "9",
        "reply_to_message_id": "396599",
        "project_root": ".",
    }
