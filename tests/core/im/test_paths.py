from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.config import TelegramIMConfig
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.im.telegram_native import TelegramStickerStore


def test_im_binding_store_path_uses_im_namespace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / ".we0claw"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", root.as_posix())

    assert IMBindingStore._base_dir() == root / "im"
    assert IMBindingStore._path() == root / "im" / "bindings.json"


def test_telegram_im_config_media_dir_uses_im_namespace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / ".we0claw"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", root.as_posix())

    config = TelegramIMConfig(bot_token=SecretStr("token"))

    assert Path(config.media_dir) == root / "im" / "telegram" / "media"


def test_telegram_sticker_store_root_uses_im_namespace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / ".we0claw"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", root.as_posix())
    monkeypatch.setattr(TelegramStickerStore, "_ROOT", None)
    monkeypatch.setattr(TelegramStickerStore, "_PATH", None)

    assert TelegramStickerStore._root() == root / "im" / "telegram"
    assert TelegramStickerStore._path() == root / "im" / "telegram" / "stickers.json"
