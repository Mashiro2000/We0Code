from __future__ import annotations

import asyncio
import json
import struct
import uuid
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from shutil import copy2

from we0_agent.common.constants.constants import Constants


@dataclass(slots=True)
class SelfieArtifact:
    """One generated selfie artifact.

    The current implementation intentionally produces a placeholder PNG so the
    CLI/skill/IM chain is usable before a real image backend is wired in.
    """

    path: str
    manifest_path: str
    placeholder: bool
    prompt: str
    nsfw: bool
    created_at: str


class _PlaceholderSelfieRenderer:
    """Pure-stdlib placeholder PNG renderer."""

    WIDTH = 960
    HEIGHT = 1280
    _FONT = {
        " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
        "E": ("11111", "10000", "11110", "10000", "10000", "10000", "11111"),
        "F": ("11111", "10000", "11110", "10000", "10000", "10000", "10000"),
        "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
        "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
        "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
        "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
        "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    }

    @classmethod
    def render(cls, path: Path) -> None:
        pixels = bytearray(cls.WIDTH * cls.HEIGHT * 3)
        cls._fill_background(pixels)
        cls._draw_card(pixels, left=140, top=220, width=680, height=840, color=(248, 243, 238))
        cls._draw_avatar(pixels)
        cls._draw_text_block(pixels, text="SELFIE", y=760, scale=18, color=(51, 47, 43))
        cls._draw_text_block(pixels, text="OFFLINE", y=900, scale=16, color=(143, 97, 72))
        cls._write_png(path, cls.WIDTH, cls.HEIGHT, pixels)

    @classmethod
    def _fill_background(cls, pixels: bytearray) -> None:
        for y in range(cls.HEIGHT):
            blend = y / max(cls.HEIGHT - 1, 1)
            color = (
                int(214 + (246 - 214) * blend),
                int(154 + (214 - 154) * blend),
                int(145 + (186 - 145) * blend),
            )
            cls._draw_rect(pixels, 0, y, cls.WIDTH, 1, color)

    @classmethod
    def _draw_avatar(cls, pixels: bytearray) -> None:
        cls._draw_circle(pixels, cx=480, cy=450, radius=110, color=(88, 66, 57))
        cls._draw_circle(pixels, cx=480, cy=430, radius=86, color=(252, 228, 213))
        cls._draw_rect(pixels, 300, 540, 360, 150, (209, 120, 101))
        cls._draw_rect(pixels, 330, 575, 300, 115, (244, 233, 223))
        cls._draw_rect(pixels, 410, 390, 24, 18, (88, 66, 57))
        cls._draw_rect(pixels, 526, 390, 24, 18, (88, 66, 57))
        cls._draw_rect(pixels, 430, 470, 100, 12, (190, 110, 92))

    @classmethod
    def _draw_text_block(
            cls,
            pixels: bytearray,
            *,
            text: str,
            y: int,
            scale: int,
            color: tuple[int, int, int],
    ) -> None:
        lines = [line.rstrip() for line in text.upper().splitlines()]
        widths = [len(line) * 6 * scale for line in lines]
        for index, line in enumerate(lines):
            x = (cls.WIDTH - widths[index]) // 2
            cls._draw_text(pixels, x=x, y=y + index * 10 * scale, text=line, scale=scale, color=color)

    @classmethod
    def _draw_text(
            cls,
            pixels: bytearray,
            *,
            x: int,
            y: int,
            text: str,
            scale: int,
            color: tuple[int, int, int],
    ) -> None:
        cursor = x
        for char in text:
            glyph = cls._FONT.get(char, cls._FONT[" "])
            for row_index, row in enumerate(glyph):
                for col_index, value in enumerate(row):
                    if value == "1":
                        cls._draw_rect(
                            pixels,
                            cursor + col_index * scale,
                            y + row_index * scale,
                            scale,
                            scale,
                            color,
                        )
            cursor += 6 * scale

    @classmethod
    def _draw_card(
            cls,
            pixels: bytearray,
            *,
            left: int,
            top: int,
            width: int,
            height: int,
            color: tuple[int, int, int],
    ) -> None:
        cls._draw_rect(pixels, left, top, width, height, color)
        cls._draw_rect(pixels, left + 18, top + 18, width - 36, height - 36, (255, 250, 245))

    @classmethod
    def _draw_rect(
            cls,
            pixels: bytearray,
            x: int,
            y: int,
            width: int,
            height: int,
            color: tuple[int, int, int],
    ) -> None:
        start_x = max(x, 0)
        start_y = max(y, 0)
        end_x = min(x + width, cls.WIDTH)
        end_y = min(y + height, cls.HEIGHT)
        if start_x >= end_x or start_y >= end_y:
            return
        for py in range(start_y, end_y):
            row_offset = py * cls.WIDTH * 3
            for px in range(start_x, end_x):
                offset = row_offset + px * 3
                pixels[offset: offset + 3] = bytes(color)

    @classmethod
    def _draw_circle(
            cls,
            pixels: bytearray,
            *,
            cx: int,
            cy: int,
            radius: int,
            color: tuple[int, int, int],
    ) -> None:
        radius_sq = radius * radius
        for py in range(max(cy - radius, 0), min(cy + radius + 1, cls.HEIGHT)):
            for px in range(max(cx - radius, 0), min(cx + radius + 1, cls.WIDTH)):
                dx = px - cx
                dy = py - cy
                if dx * dx + dy * dy <= radius_sq:
                    offset = (py * cls.WIDTH + px) * 3
                    pixels[offset: offset + 3] = bytes(color)

    @staticmethod
    def _write_png(path: Path, width: int, height: int, pixels: bytearray) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        stride = width * 3
        for row in range(height):
            start = row * stride
            rows.append(b"\x00" + bytes(pixels[start:start + stride]))
        payload = zlib.compress(b"".join(rows), level=9)
        png = b"".join([
            b"\x89PNG\r\n\x1a\n",
            _PlaceholderSelfieRenderer._chunk(
                b"IHDR",
                struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0),
            ),
            _PlaceholderSelfieRenderer._chunk(b"IDAT", payload),
            _PlaceholderSelfieRenderer._chunk(b"IEND", b""),
        ])
        path.write_bytes(png)

    @staticmethod
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        head = struct.pack("!I", len(data))
        body = chunk_type + data
        crc = struct.pack("!I", zlib.crc32(body) & 0xFFFFFFFF)
        return head + body + crc


class SelfieService:
    """Placeholder-compatible selfie generation service."""

    _IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}

    @classmethod
    def album_dir(cls) -> Path:
        return Path(Constants.PathConstants.AlmaSelfiesPath)

    @classmethod
    def output_dir(cls) -> Path:
        return Path(Constants.PathConstants.OptPutPath) / "selfies"

    @classmethod
    async def take(
            cls,
            prompt: str,
            *,
            nsfw: bool = False,
            output_path: str | None = None,
    ) -> SelfieArtifact:
        created_at = datetime.now(timezone.utc).isoformat()
        target = cls._resolve_output_path(output_path, created_at=created_at)
        artifact = SelfieArtifact(
            path=target.as_posix(),
            manifest_path=cls._manifest_path(target).as_posix(),
            placeholder=True,
            prompt=prompt.strip(),
            nsfw=nsfw,
            created_at=created_at,
        )
        await asyncio.to_thread(cls._write_placeholder_artifact, target, artifact)
        return artifact

    @classmethod
    async def save(cls, source_path: str) -> str:
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"selfie not found: {source}")
        if source.suffix.lower() not in cls._IMAGE_SUFFIXES:
            raise ValueError(f"unsupported selfie format: {source.suffix}")

        target_dir = cls.album_dir()
        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        target = cls._unique_target(target_dir / source.name)
        await asyncio.to_thread(copy2, source, target)

        source_manifest = cls._manifest_path(source)
        if source_manifest.exists():
            await asyncio.to_thread(copy2, source_manifest, cls._manifest_path(target))

        return target.as_posix()

    @classmethod
    async def list_album(cls) -> list[str]:
        paths = await asyncio.to_thread(cls._list_images_sync, cls.album_dir())
        return [path.as_posix() for path in paths]

    @classmethod
    async def latest_album(cls) -> str | None:
        items = await cls.list_album()
        return items[-1] if items else None

    @classmethod
    async def count_album(cls) -> int:
        return len(await cls.list_album())

    @classmethod
    def is_pipeline_enabled(cls) -> bool:
        return False

    @classmethod
    def _resolve_output_path(cls, output_path: str | None, *, created_at: str) -> Path:
        if output_path:
            target = Path(output_path).expanduser()
            if not target.suffix:
                target = target.with_suffix(".png")
            if target.suffix.lower() != ".png":
                raise ValueError("placeholder selfie output must use .png")
            return target.resolve()

        stamp = datetime.fromisoformat(created_at).strftime("%Y%m%d-%H%M%S")
        token = uuid.uuid4().hex[:8]
        filename = f"selfie-placeholder-{stamp}-{token}.png"
        return (cls.output_dir() / filename).resolve()

    @classmethod
    def _write_placeholder_artifact(cls, target: Path, artifact: SelfieArtifact) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        _PlaceholderSelfieRenderer.render(target)
        manifest = cls._manifest_path(target)
        manifest.write_text(
            json.dumps(
                {
                    **asdict(artifact),
                    "status": "placeholder",
                    "message": "Selfie pipeline is not enabled yet. Generated placeholder image only.",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    @classmethod
    def _manifest_path(cls, path: Path) -> Path:
        return path.with_suffix(path.suffix + ".json")

    @classmethod
    def _list_images_sync(cls, directory: Path) -> list[Path]:
        if not directory.exists():
            return []
        items = [
            path for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in cls._IMAGE_SUFFIXES
        ]
        items.sort(key=lambda path: (path.stat().st_mtime, path.name))
        return items

    @classmethod
    def _unique_target(cls, candidate: Path) -> Path:
        if not candidate.exists():
            return candidate
        index = 2
        while True:
            alt = candidate.with_name(f"{candidate.stem}-{index}{candidate.suffix}")
            if not alt.exists():
                return alt
            index += 1
