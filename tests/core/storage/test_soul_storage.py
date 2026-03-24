from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.storage.soul_storage import SoulStorage


@pytest.mark.asyncio
async def test_append_trait_creates_evolved_traits_section_when_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text(
        "---\nname: Alma\n---\n\n# Identity\n\nI am Alma.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaSoulPath", soul_path.as_posix())

    changed = await SoulStorage.append_trait("I have become a little more patient.")

    assert changed is True
    assert soul_path.read_text(encoding="utf-8").rstrip().endswith(
        "## Evolved Traits\n\n- I have become a little more patient."
    )


@pytest.mark.asyncio
async def test_append_trait_deduplicates_existing_trait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul_path = tmp_path / "SOUL.md"
    soul_path.write_text(
        "# Identity\n\nHi.\n\n## Evolved Traits\n\n- I have become more playful.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaSoulPath", soul_path.as_posix())

    changed = await SoulStorage.append_trait("I have become more playful.")

    assert changed is False
    assert soul_path.read_text(encoding="utf-8").count("I have become more playful.") == 1


@pytest.mark.asyncio
async def test_append_trait_keeps_only_latest_fifteen_traits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    soul_path = tmp_path / "SOUL.md"
    traits = "\n".join(f"- trait {index}" for index in range(1, 16))
    soul_path.write_text(
        f"# Identity\n\nHi.\n\n## Evolved Traits\n\n{traits}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaSoulPath", soul_path.as_posix())

    changed = await SoulStorage.append_trait("trait 16")

    content = soul_path.read_text(encoding="utf-8")
    lines = {line.strip() for line in content.splitlines()}
    assert changed is True
    assert "- trait 1" not in lines
    assert "- trait 2" in lines
    assert "- trait 16" in lines
    assert content.count("\n- ") == 15
