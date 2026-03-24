from __future__ import annotations

import json
from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.selfie.service import SelfieService


@pytest.mark.asyncio
async def test_take_creates_placeholder_png_and_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "OptPutPath", (tmp_path / "output").as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaSelfiesPath", (tmp_path / "selfies").as_posix())

    artifact = await SelfieService.take("mirror selfie in warm light")

    image_path = Path(artifact.path)
    manifest_path = Path(artifact.manifest_path)
    assert image_path.name.startswith("selfie-placeholder-")
    assert image_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert manifest_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "placeholder"
    assert manifest["prompt"] == "mirror selfie in warm light"
    assert manifest["placeholder"] is True


@pytest.mark.asyncio
async def test_save_list_latest_and_count_manage_album(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "OptPutPath", (tmp_path / "output").as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaSelfiesPath", (tmp_path / "selfies").as_posix())

    first = await SelfieService.take("first")
    second = await SelfieService.take("second")

    saved_first = await SelfieService.save(first.path)
    saved_second = await SelfieService.save(second.path)

    items = await SelfieService.list_album()
    assert items == [saved_first, saved_second]
    assert await SelfieService.latest_album() == saved_second
    assert await SelfieService.count_album() == 2
    assert Path(saved_first + ".json").exists()
    assert Path(saved_second + ".json").exists()


@pytest.mark.asyncio
async def test_save_rejects_missing_or_non_image_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "OptPutPath", (tmp_path / "output").as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaSelfiesPath", (tmp_path / "selfies").as_posix())

    with pytest.raises(FileNotFoundError):
        await SelfieService.save((tmp_path / "missing.png").as_posix())

    bad = tmp_path / "note.txt"
    bad.write_text("not an image", encoding="utf-8")
    with pytest.raises(ValueError):
        await SelfieService.save(bad.as_posix())
