from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.storage.user_profile_storage import UserProfileStorage
from we0_agent.core.project.instance import Instance


@pytest.mark.asyncio
async def test_template_user_profile_is_not_considered_configured(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        "# name: \"Your Name\"\n"
        "# telegram_id: \"123456789\"\n"
        "---\n\n"
        "<!-- Alma will help you fill this in during your first conversation. -->\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    profile = await UserProfileStorage.read()

    assert profile.is_configured is False
    assert profile.frontmatter == {}
    assert await UserProfileStorage.read_configured_text() is None


@pytest.mark.asyncio
async def test_write_round_trips_owner_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    profile = await UserProfileStorage.write(
        frontmatter={
            "name": "Feng",
            "language": "zh-CN",
            "telegram_id": "1886879689",
        },
        body="# About My Human\n- Name: Feng\n- Language: zh-CN",
    )

    assert profile.is_configured is True
    assert profile.name == "Feng"
    assert profile.linked_ids() == ["telegram:1886879689"]
    assert user_path.read_text(encoding="utf-8") == (
        "---\n"
        'name: "Feng"\n'
        'telegram_id: "1886879689"\n'
        'language: "zh-CN"\n'
        "---\n\n"
        "# About My Human\n"
        "- Name: Feng\n"
        "- Language: zh-CN\n"
    )


@pytest.mark.asyncio
async def test_write_orders_platform_usernames_after_platform_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    await UserProfileStorage.write(
        frontmatter={
            "name": "Feng",
            "telegram_id": "1886879689",
            "telegram_username": "fhlin",
            "discord_id": "9988",
            "discord_username": "feng#1234",
            "language": "zh-CN",
        },
        body="# About My Human\n- Name: Feng",
    )

    assert user_path.read_text(encoding="utf-8") == (
        "---\n"
        'name: "Feng"\n'
        'telegram_id: "1886879689"\n'
        'discord_id: "9988"\n'
        'telegram_username: "fhlin"\n'
        'discord_username: "feng#1234"\n'
        'language: "zh-CN"\n'
        "---\n\n"
        "# About My Human\n"
        "- Name: Feng\n"
    )


@pytest.mark.asyncio
async def test_user_profile_matches_user_id_and_formats_handles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        'name: "Feng"\n'
        'telegram_id: "1886879689"\n'
        'telegram_username: "fhlin"\n'
        'discord_username: "feng#1234"\n'
        "---\n\n"
        "# About My Human\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    profile = await UserProfileStorage.read()

    assert profile.matches_user_id("telegram:1886879689") is True
    assert profile.matches_user_id("telegram:000") is False
    assert profile.handles() == ["Feng", "@fhlin", "feng#1234"]
    assert profile.owner_reference_text() == "Feng, @fhlin, or feng#1234"


@pytest.mark.asyncio
async def test_read_prefers_workspace_override_when_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_user_path = tmp_path / ".we0claw" / "USER.md"
    workspace_root = tmp_path / "workspace"
    workspace_user_path = workspace_root / "USER.md"

    global_user_path.parent.mkdir(parents=True, exist_ok=True)
    workspace_root.mkdir(parents=True, exist_ok=True)
    global_user_path.write_text(
        "---\nname: \"Global Owner\"\ntelegram_id: \"1\"\n---\n",
        encoding="utf-8",
    )
    workspace_user_path.write_text(
        "---\nname: \"Workspace Owner\"\ntelegram_id: \"2\"\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", global_user_path.as_posix())
    monkeypatch.setattr(Instance, "worktree", staticmethod(lambda: workspace_root.as_posix()))

    profile = await UserProfileStorage.read()

    assert profile.path == workspace_user_path.as_posix()
    assert profile.name == "Workspace Owner"
    assert profile.linked_ids() == ["telegram:2"]
