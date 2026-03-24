import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.memory.identity import MemoryIdentityResolver
from we0_agent.core.storage.people_storage import PeopleStorage


@pytest.mark.asyncio
async def test_resolve_owner_linked_ids(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        'telegram_id: "123"\n'
        'discord_id: "456"\n'
        "---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(PeopleStorage, "ROOT", tmp_path / "people")

    linked = await MemoryIdentityResolver.resolve("telegram:123")

    assert linked == ["telegram:123", "discord:456"]


@pytest.mark.asyncio
async def test_resolve_people_profile_linked_ids(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text("", encoding="utf-8")

    people_root = tmp_path / "people"
    people_root.mkdir(parents=True)
    (people_root / "alex.md").write_text(
        "---\n"
        'telegram_id: "123"\n'
        'discord_id: "456"\n'
        "---\n\n"
        "# Alex\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(PeopleStorage, "ROOT", people_root)

    linked = await MemoryIdentityResolver.resolve("discord:456")

    assert linked == ["telegram:123", "discord:456"]


@pytest.mark.asyncio
async def test_resolve_returns_original_id_when_unlinked(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text("", encoding="utf-8")

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(PeopleStorage, "ROOT", tmp_path / "people")

    linked = await MemoryIdentityResolver.resolve("telegram:999")

    assert linked == ["telegram:999"]
