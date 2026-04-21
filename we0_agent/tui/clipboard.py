from __future__ import annotations

"""
Clipboard and image helpers for TUI chat input.

TUI clipboard integration example:

```python
from textual import events

from we0_agent.tui.clipboard import (
    ClipboardDependencyError,
    read_clipboard_image,
    read_image_file,
    split_pasted_paths,
)


class ChatInput(Widget):
    def on_key(self, event: events.Key) -> None:
        if event.key != "ctrl+v":
            return
        try:
            payload = read_clipboard_image()
        except ClipboardDependencyError as exc:
            self.notify(str(exc), severity="warning")
            return
        if payload is not None:
            self.attach_image(payload)
            event.stop()

    def on_paste(self, event: events.Paste) -> None:
        payloads = [
            payload
            for path in split_pasted_paths(event.text)
            if (payload := read_image_file(path.as_posix())) is not None
        ]
        if payloads:
            for payload in payloads:
                self.attach_image(payload)
            event.stop()
```
"""

import base64
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, TypedDict
from urllib.parse import unquote, urlparse

from loguru import logger

MAX_IMAGE_EDGE = 1568

_SUPPORTED_INPUT_IMAGE_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/bmp",
    }
)
_SUPPORTED_OUTPUT_IMAGE_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    }
)
_MIME_ALIASES = {
    "image/jpg": "image/jpeg",
}
_OUTPUT_MEDIA_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}
_COMMON_IMAGE_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
    }
)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
_GIF87A_SIGNATURE = b"GIF87a"
_GIF89A_SIGNATURE = b"GIF89a"
_BMP_SIGNATURE = b"BM"
_RIFF_SIGNATURE = b"RIFF"
_WEBP_SIGNATURE = b"WEBP"


class ImageDimensions(TypedDict):
    width: int
    height: int


class ImagePayload(TypedDict, total=False):
    type: str
    media_type: str
    data: str
    dimensions: ImageDimensions
    filename: str


class ClipboardDependencyError(RuntimeError):
    """Raised when the platform needs an external clipboard tool that is missing."""


def _log_payload(event: str, payload: ImagePayload | None, **extra: object) -> ImagePayload | None:
    if payload is None:
        return None
    dimensions = payload.get("dimensions") or {}
    width = dimensions.get("width")
    height = dimensions.get("height")
    logger.debug(
        "clipboard {} media_type={} dimensions={} data_len={} extra={}",
        event,
        payload.get("media_type"),
        f"{width}x{height}" if width and height else None,
        len(str(payload.get("data") or "")),
        extra or None,
    )
    return payload


def read_clipboard_image(*, max_edge: int = MAX_IMAGE_EDGE) -> ImagePayload | None:
    if sys.platform == "darwin":
        return _read_clipboard_image_macos(max_edge=max_edge)
    if sys.platform == "win32":
        return _read_clipboard_image_windows(max_edge=max_edge)
    if sys.platform.startswith("linux"):
        return _read_clipboard_image_linux(max_edge=max_edge)
    return None


def read_clipboard_text() -> str | None:
    if sys.platform == "darwin":
        return _read_clipboard_text_macos()
    if sys.platform == "win32":
        return _read_clipboard_text_windows()
    if sys.platform.startswith("linux"):
        return _read_clipboard_text_linux()
    return None


def read_image_file(path: str, *, max_edge: int = MAX_IMAGE_EDGE) -> ImagePayload | None:
    resolved = _coerce_path(path)
    if resolved is None or not resolved.is_file():
        return None

    try:
        data = resolved.read_bytes()
    except OSError:
        return None

    payload = _build_payload_from_bytes(data, max_edge=max_edge)
    return _log_payload("read_image_file", payload, path=resolved.as_posix())


def split_pasted_paths(text: str) -> list[Path]:
    normalized = _normalize_pasted_text(text).strip()
    if not normalized:
        return []

    paths: list[Path] = []
    seen: set[Path] = set()
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        tokens = _split_path_tokens(line)
        if not tokens:
            return []
        for token in tokens:
            candidate = _coerce_path(token)
            if candidate is None:
                return []
            if candidate in seen:
                continue
            seen.add(candidate)
            paths.append(candidate)
    return paths


def _read_clipboard_image_macos(*, max_edge: int) -> ImagePayload | None:
    payload = _read_clipboard_image_macos_osascript(max_edge=max_edge)
    if payload is not None:
        return _log_payload("read_clipboard_image backend=macos-osascript", payload)
    payload = _read_clipboard_image_pillow(max_edge=max_edge)
    return _log_payload("read_clipboard_image backend=macos-pillow", payload)


def _read_clipboard_image_windows(*, max_edge: int) -> ImagePayload | None:
    payload = _read_clipboard_image_pillow(max_edge=max_edge)
    if payload is not None:
        return _log_payload("read_clipboard_image backend=windows-pillow", payload)
    payload = _read_clipboard_image_windows_powershell(max_edge=max_edge)
    return _log_payload("read_clipboard_image backend=windows-powershell", payload)


def _read_clipboard_image_linux(*, max_edge: int) -> ImagePayload | None:
    candidates: list[tuple[str, str, Callable[..., ImagePayload | None]]] = []
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append(
            (
                "wl-paste",
                "Install `wl-clipboard` to enable image paste on Wayland.",
                _read_clipboard_image_wayland,
            )
        )
    if os.environ.get("DISPLAY"):
        candidates.append(
            (
                "xclip",
                "Install `xclip` to enable image paste on X11.",
                _read_clipboard_image_x11,
            )
        )
    if not candidates:
        candidates = [
            (
                "wl-paste",
                "Install `wl-clipboard` to enable image paste on Wayland.",
                _read_clipboard_image_wayland,
            ),
            (
                "xclip",
                "Install `xclip` to enable image paste on X11.",
                _read_clipboard_image_x11,
            ),
        ]

    missing_hints: list[str] = []
    tool_found = False
    for binary, missing_hint, reader in candidates:
        if shutil.which(binary) is None:
            missing_hints.append(missing_hint)
            continue
        tool_found = True
        payload = reader(max_edge=max_edge)
        if payload is not None:
            return _log_payload(f"read_clipboard_image backend=linux-{binary}", payload)

    if not tool_found:
        combined = " / ".join(dict.fromkeys(missing_hints)) or (
            "Install `wl-clipboard` or `xclip` to enable Linux image paste."
        )
        raise ClipboardDependencyError(combined)
    return None


def _read_clipboard_text_macos() -> str | None:
    return _read_clipboard_text_command(["pbpaste"], backend="macos-pbpaste")


def _read_clipboard_text_windows() -> str | None:
    return _read_clipboard_text_command(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-Clipboard -Raw",
        ],
        backend="windows-powershell",
    )


def _read_clipboard_text_linux() -> str | None:
    candidates: list[tuple[list[str], str]] = []
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-paste", "--no-newline"], "linux-wl-paste"))
    if os.environ.get("DISPLAY"):
        candidates.append((["xclip", "-selection", "clipboard", "-o"], "linux-xclip"))
    if not candidates:
        candidates = [
            (["wl-paste", "--no-newline"], "linux-wl-paste"),
            (["xclip", "-selection", "clipboard", "-o"], "linux-xclip"),
        ]
    for command, backend in candidates:
        if shutil.which(command[0]) is None:
            continue
        text = _read_clipboard_text_command(command, backend=backend)
        if text is not None:
            return text
    return None


def _read_clipboard_text_command(command: list[str], *, backend: str) -> str | None:
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            text=True,
        )
    except OSError as exc:
        logger.debug("clipboard text backend={} failed to start: {}", backend, exc)
        return None

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        logger.debug(
            "clipboard text backend={} returned rc={} stderr={}",
            backend,
            result.returncode,
            stderr or None,
        )
        return None

    text = result.stdout or ""
    logger.debug("clipboard text backend={} len={}", backend, len(text))
    return text


def _read_clipboard_image_pillow(*, max_edge: int) -> ImagePayload | None:
    pillow = _try_require_pillow()
    if pillow is None:
        return None
    _, image_grab, _, _ = pillow

    try:
        grabbed = image_grab.grabclipboard()
    except Exception as exc:
        logger.debug("Pillow clipboard read failed: {}", exc)
        return None

    if grabbed is None:
        return None

    if isinstance(grabbed, list):
        for item in grabbed:
            payload = read_image_file(str(item), max_edge=max_edge)
            if payload is not None:
                return payload
        return None

    if hasattr(grabbed, "size"):
        return _build_payload_from_image(
            grabbed,
            max_edge=max_edge,
            source_format="PNG",
            pillow=pillow,
        )
    return None


def _read_clipboard_image_macos_osascript(*, max_edge: int) -> ImagePayload | None:
    fd, raw_path = tempfile.mkstemp(prefix="we0-clipboard-", suffix=".png")
    os.close(fd)
    tmp_path = Path(raw_path)
    try:
        result = subprocess.run(
            [
                "osascript",
                "-e",
                "set png_data to (the clipboard as «class PNGf»)",
                "-e",
                f'set fp to open for access POSIX file "{tmp_path.as_posix()}" with write permission',
                "-e",
                "write png_data to fp",
                "-e",
                "close access fp",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
            return None
        return read_image_file(tmp_path.as_posix(), max_edge=max_edge)
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


def _read_clipboard_image_windows_powershell(*, max_edge: int) -> ImagePayload | None:
    fd, raw_path = tempfile.mkstemp(prefix="we0-clipboard-", suffix=".png")
    os.close(fd)
    tmp_path = Path(raw_path)
    try:
        env = os.environ.copy()
        env["WE0_CLIPBOARD_IMAGE_PATH"] = str(tmp_path)
        script = "\n".join(
            [
                "Add-Type -AssemblyName System.Windows.Forms",
                "Add-Type -AssemblyName System.Drawing",
                "$img = Get-Clipboard -Format Image",
                "if ($null -eq $img) { exit 2 }",
                "$img.Save($env:WE0_CLIPBOARD_IMAGE_PATH, [System.Drawing.Imaging.ImageFormat]::Png)",
            ]
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        if result.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
            return None
        return read_image_file(tmp_path.as_posix(), max_edge=max_edge)
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


def _read_clipboard_image_wayland(*, max_edge: int) -> ImagePayload | None:
    mime = _pick_supported_linux_mime(["wl-paste", "-l"])
    if mime is None:
        return None
    result = subprocess.run(
        ["wl-paste", "--type", mime],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        return None
    return _build_payload_from_bytes(result.stdout, max_edge=max_edge, source_mime=mime)


def _read_clipboard_image_x11(*, max_edge: int) -> ImagePayload | None:
    mime = _pick_supported_linux_mime(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    if mime is None:
        return None
    result = subprocess.run(
        ["xclip", "-selection", "clipboard", "-t", mime, "-o"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        return None
    return _build_payload_from_bytes(result.stdout, max_edge=max_edge, source_mime=mime)


def _pick_supported_linux_mime(command: list[str]) -> str | None:
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        text=True,
    )
    if result.returncode != 0 or not result.stdout:
        return None

    available = {
        _normalize_mime(line.strip())
        for line in result.stdout.splitlines()
        if line.strip()
    }
    for mime in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"):
        if mime in available:
            return mime
    return None


def _try_require_pillow():
    try:
        import importlib

        image_module = importlib.import_module("PIL.Image")
        image_grab_module = importlib.import_module("PIL.ImageGrab")
        image_ops_module = importlib.import_module("PIL.ImageOps")
        pil_module = importlib.import_module("PIL")
    except ImportError:
        return None
    return (
        image_module,
        image_grab_module,
        image_ops_module,
        getattr(pil_module, "UnidentifiedImageError"),
    )


def _build_payload_from_bytes(
        data: bytes,
        *,
        max_edge: int,
        source_mime: str | None = None,
) -> ImagePayload | None:
    media_type = _resolve_image_mime(data, source_mime=source_mime)
    if media_type is None:
        return None

    pillow = _try_require_pillow()
    if pillow is None:
        if not _is_supported_output_image_mime(media_type):
            return None
        return _payload_from_raw_bytes(data, media_type=media_type)

    image, source_format = _open_image(data, pillow=pillow)
    if image is None or source_format is None:
        sniffed = _sniff_image_mime(data)
        if sniffed == media_type:
            return _payload_from_raw_bytes(data, media_type=media_type)
        return None

    return _build_payload_from_image(
        image,
        max_edge=max_edge,
        source_format=_format_from_mime(media_type) or source_format,
        pillow=pillow,
    )


def _payload_from_raw_bytes(data: bytes, *, media_type: str) -> ImagePayload:
    return {
        "type": "base64",
        "media_type": media_type,
        "data": base64.b64encode(data).decode("ascii"),
    }


def _build_payload_from_image(
        image,
        *,
        max_edge: int,
        source_format: str,
        pillow=None,
) -> ImagePayload | None:
    normalized = _copy_image(image)
    resized = _resize_image(normalized, max_edge=max_edge, pillow=pillow)
    output_format = _pick_output_format(source_format, resized)
    encoded, media_type = _encode_image(resized, output_format)
    if not media_type.startswith("image/"):
        return None
    return {
        "type": "base64",
        "media_type": media_type,
        "data": base64.b64encode(encoded).decode("ascii"),
        "dimensions": {
            "width": int(resized.width),
            "height": int(resized.height),
        },
    }


def _open_image(data: bytes, *, pillow=None):
    resolved_pillow = pillow or _try_require_pillow()
    if resolved_pillow is None:
        return None, None
    image_mod, _, image_ops, unidentified_image_error = resolved_pillow
    try:
        with image_mod.open(io.BytesIO(data)) as opened:
            source_format = (opened.format or "").upper()
            if not _is_supported_image_mime(f"image/{source_format.lower()}"):
                return None, None
            normalized = image_ops.exif_transpose(opened)
            normalized.load()
            return normalized.copy(), source_format
    except (unidentified_image_error, OSError):
        return None, None


def _copy_image(image):
    clone = image.copy()
    clone.load()
    return clone


def _resize_image(image, *, max_edge: int, pillow=None):
    longest_edge = max(int(image.width), int(image.height))
    if longest_edge <= max_edge:
        return image

    resolved_pillow = pillow or _try_require_pillow()
    if resolved_pillow is None:
        return image
    image_mod, _, _, _ = resolved_pillow
    resampling = getattr(getattr(image_mod, "Resampling", image_mod), "LANCZOS", image_mod.LANCZOS)
    resized = image.copy()
    resized.thumbnail((max_edge, max_edge), resampling)
    return resized


def _pick_output_format(source_format: str, image) -> str:
    normalized = (source_format or "").upper()
    if normalized in {"JPEG", "JPG"}:
        return "JPEG"
    if normalized == "WEBP":
        return "WEBP"
    return "PNG"


def _encode_image(image, output_format: str) -> tuple[bytes, str]:
    buffer = io.BytesIO()
    save_kwargs: dict[str, object] = {}
    working = image

    if output_format == "JPEG":
        working = image.convert("RGB")
        save_kwargs = {"quality": 90, "optimize": True}
    elif output_format == "WEBP":
        save_kwargs = {"quality": 90, "method": 6}

    try:
        working.save(buffer, format=output_format, **save_kwargs)
        media_type = _OUTPUT_MEDIA_TYPES.get(output_format, "image/png")
        return buffer.getvalue(), media_type
    except OSError:
        if output_format == "PNG":
            raise
        fallback = io.BytesIO()
        image.save(fallback, format="PNG")
        return fallback.getvalue(), "image/png"


def _split_path_tokens(text: str) -> list[str]:
    candidates: list[list[str]] = []
    try:
        candidates.append(shlex.split(text, posix=(os.name != "nt")))
    except ValueError:
        pass
    stripped = text.strip()
    if stripped:
        candidates.append([stripped])

    for tokens in candidates:
        if tokens:
            return tokens
    return []


def _coerce_path(raw: str) -> Path | None:
    token = (raw or "").strip()
    if not token:
        return None

    if token.startswith(("'", '"')) and token.endswith(("'", '"')) and len(token) >= 2:
        token = token[1:-1]

    parsed = urlparse(token)
    if parsed.scheme and parsed.scheme != "file":
        return None
    if parsed.scheme == "file":
        token = unquote(parsed.path)
    elif not _looks_like_path_token(token):
        return None

    try:
        return Path(token).expanduser()
    except (TypeError, ValueError, RuntimeError):
        return None


def _looks_like_path_token(token: str) -> bool:
    if not token:
        return False
    if token.startswith(("/", "./", "../", "~/")):
        return True
    if re.match(r"^~[\w.-]+/", token):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", token):
        return True
    if "/" in token or "\\" in token:
        return True
    if " " not in token and Path(token).suffix.lower() in _COMMON_IMAGE_EXTENSIONS:
        return True
    return False


def _normalize_pasted_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _normalize_mime(mime: str) -> str:
    lowered = (mime or "").strip().lower()
    return _MIME_ALIASES.get(lowered, lowered)


def _is_supported_image_mime(mime: str | None) -> bool:
    normalized = _normalize_mime(mime or "")
    return normalized in _SUPPORTED_INPUT_IMAGE_MIME_TYPES


def _is_supported_output_image_mime(mime: str | None) -> bool:
    normalized = _normalize_mime(mime or "")
    return normalized in _SUPPORTED_OUTPUT_IMAGE_MIME_TYPES


def _resolve_image_mime(data: bytes, *, source_mime: str | None = None) -> str | None:
    normalized_source = _normalize_mime(source_mime or "")
    if normalized_source and _is_supported_image_mime(normalized_source):
        return normalized_source
    return _sniff_image_mime(data)


def _sniff_image_mime(data: bytes) -> str | None:
    if data.startswith(_PNG_SIGNATURE):
        return "image/png"
    if data.startswith(_JPEG_SIGNATURE):
        return "image/jpeg"
    if data.startswith(_GIF87A_SIGNATURE) or data.startswith(_GIF89A_SIGNATURE):
        return "image/gif"
    if data.startswith(_BMP_SIGNATURE):
        return "image/bmp"
    if len(data) >= 12 and data.startswith(_RIFF_SIGNATURE) and data[8:12] == _WEBP_SIGNATURE:
        return "image/webp"
    return None


def _format_from_mime(mime: str | None) -> str | None:
    normalized = _normalize_mime(mime or "")
    if normalized == "image/jpeg":
        return "JPEG"
    if normalized == "image/png":
        return "PNG"
    if normalized == "image/gif":
        return "GIF"
    if normalized == "image/webp":
        return "WEBP"
    if normalized == "image/bmp":
        return "BMP"
    return None
