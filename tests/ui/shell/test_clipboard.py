import base64
from pathlib import Path

import pytest

from we0_agent.ui import clipboard as clipboard_module

_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z/C/HwAGgwJ/l+qouQAAAABJRU5ErkJggg=="
)


def test_read_image_file_without_pillow_still_returns_base64_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    image_path = tmp_path / "pixel.png"
    image_path.write_bytes(_PNG_BYTES)

    monkeypatch.setattr(clipboard_module, "_try_require_pillow", lambda: None)

    payload = clipboard_module.read_image_file(image_path.as_posix())

    assert payload == {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(_PNG_BYTES).decode("ascii"),
    }


def test_read_clipboard_image_prefers_osascript_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = {"type": "base64", "media_type": "image/png", "data": "Zm9v"}

    monkeypatch.setattr(clipboard_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        clipboard_module,
        "_read_clipboard_image_macos_osascript",
        lambda **kwargs: expected,
    )
    monkeypatch.setattr(
        clipboard_module,
        "_read_clipboard_image_pillow",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("pillow path should not run")),
    )

    payload = clipboard_module.read_clipboard_image()

    assert payload == expected


def test_read_image_file_without_pillow_ignores_bmp_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bmp_path = tmp_path / "pixel.bmp"
    bmp_path.write_bytes(b"BM" + b"\x00" * 32)

    monkeypatch.setattr(clipboard_module, "_try_require_pillow", lambda: None)

    payload = clipboard_module.read_image_file(bmp_path.as_posix())

    assert payload is None


def test_split_pasted_paths_returns_empty_for_markdown_text() -> None:
    assert clipboard_module.split_pasted_paths("~~删除线~~ 和 `行内代码`") == []
