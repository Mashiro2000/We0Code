from pathlib import Path

import pytest

from we0_agent.core.storage.people_storage import PeopleStorage


@pytest.mark.asyncio
async def test_write_overwrites_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PeopleStorage, "ROOT", tmp_path)

    profile = await PeopleStorage.write("alex", "# Alex\n\n- likes Rust")

    assert profile.name == "alex"
    assert profile.content == "# Alex\n\n- likes Rust\n"
    assert (tmp_path / "alex.md").read_text(encoding="utf-8") == "# Alex\n\n- likes Rust\n"


def test_avatar_paths_for_returns_standard_candidates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PeopleStorage, "ROOT", tmp_path)

    paths = [path.name for path in PeopleStorage.avatar_paths_for("alex")]

    assert paths == [
        "alex.avatar.jpg",
        "alex.avatar.telegram.jpg",
        "alex.avatar.discord.jpg",
        "alex.avatar.feishu.jpg",
    ]
