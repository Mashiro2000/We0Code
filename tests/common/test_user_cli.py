from __future__ import annotations

import asyncio

import click
from click.testing import CliRunner

from we0_agent.__main__ import AlmaCliRuntime, cli
from we0_agent.core.storage.user_profile_storage import UserProfileStorage


def _invoke(handler, *, ensure_config=True):  # noqa: ANN001, ARG001
    result = asyncio.run(handler())
    if result is not None:
        click.echo(result)


def test_user_set_cli_accepts_platform_usernames(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def _write(*, frontmatter, body):  # noqa: ANN001
        captured["frontmatter"] = dict(frontmatter)
        captured["body"] = body
        return None

    async def _read():
        class _Profile:
            frontmatter = {}
            body = ""

        return _Profile()

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(UserProfileStorage, "write", _write)
    monkeypatch.setattr(UserProfileStorage, "read", _read)

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "user",
            "set",
            "--name",
            "Feng",
            "--language",
            "zh-CN",
            "--telegram-id",
            "1886879689",
            "--telegram-username",
            "fhlin",
            "--discord-username",
            "feng#1234",
            "--feishu-username",
            "feng.lark",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured["frontmatter"] == {
        "name": "Feng",
        "language": "zh-CN",
        "telegram_id": "1886879689",
        "telegram_username": "fhlin",
        "discord_username": "feng#1234",
        "feishu_username": "feng.lark",
    }
    assert captured["body"] == "# About My Human\n- Name: Feng\n- Language: zh-CN"
