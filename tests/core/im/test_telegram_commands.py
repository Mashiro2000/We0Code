from __future__ import annotations

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.telegram_commands import TelegramCommandProcessor


def test_menu_specs_only_include_public_commands() -> None:
    processor = TelegramCommandProcessor()

    specs = processor.menu_specs()
    names = [spec.name for spec in specs]

    assert names == ["start", "help", "stop", "new"]


def test_help_text_hides_admin_commands_for_regular_users() -> None:
    processor = TelegramCommandProcessor()

    help_text = processor.help_text(is_admin=False)

    assert "/start" in help_text
    assert "/help" in help_text
    assert "/stop" in help_text
    assert "/new" in help_text
    assert "/model" not in help_text
    assert "/tasks" not in help_text


@pytest.mark.asyncio
async def test_owner_telegram_ids_ignores_unconfigured_template(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        "# telegram_id: \"123456789\"\n"
        "---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    owner_ids = await TelegramCommandProcessor._owner_telegram_ids()

    assert owner_ids == set()


@pytest.mark.asyncio
async def test_owner_telegram_ids_reads_configured_profile(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        'name: "Feng"\n'
        'telegram_id: "1886879689"\n'
        "---\n\n"
        "# About My Human\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    owner_ids = await TelegramCommandProcessor._owner_telegram_ids()

    assert owner_ids == {"1886879689"}
