"""Canonical SOUL.md storage for Alma-style self-identity."""
from __future__ import annotations

import re
from pathlib import Path

import aiofiles

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock

_EVOLVED_TRAITS_HEADING = "## Evolved Traits"
_SECTION_RE = re.compile(
    r"(?ms)^## Evolved Traits\s*\n(?P<section>.*?)(?=^##\s|\Z)"
)
_TRAIT_RE = re.compile(r"^\s*-\s+(?P<trait>.+?)\s*$", re.MULTILINE)


class SoulStorage:
    """Read/write helpers for ``~/.we0claw/alma/SOUL.md``."""

    MAX_EVOLVED_TRAITS = 15

    @classmethod
    def path(cls) -> Path:
        return Path(Constants.PathConstants.AlmaSoulPath)

    @classmethod
    async def read(cls) -> str:
        path = cls.path()
        if not path.is_file():
            return ""
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                return await handle.read()

    @classmethod
    async def write(cls, content: str) -> str:
        path = cls.path()
        normalized = content.rstrip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(normalized)
        return normalized

    @classmethod
    async def append_trait(cls, description: str) -> bool:
        normalized_trait = cls._normalize_trait(description)
        if not normalized_trait:
            return False

        raw = await cls.read()
        updated, changed = cls._append_trait_to_text(raw, normalized_trait)
        if not changed:
            return False

        await cls.write(updated)
        return True

    @classmethod
    def _append_trait_to_text(cls, raw: str, trait: str) -> tuple[str, bool]:
        text = raw.rstrip()
        if not text:
            text = _EVOLVED_TRAITS_HEADING

        match = _SECTION_RE.search(text)
        if not match:
            appended = (
                    text.rstrip()
                    + ("\n\n" if text.strip() else "")
                    + _EVOLVED_TRAITS_HEADING
                    + "\n\n"
                    + f"- {trait}\n"
            )
            return appended, True

        section = match.group("section")
        existing_traits = [item.strip() for item in _TRAIT_RE.findall(section)]
        if trait in existing_traits:
            return text + "\n", False

        kept_traits = [*existing_traits, trait][-cls.MAX_EVOLVED_TRAITS:]
        comment_lines = [
            line.rstrip()
            for line in section.splitlines()
            if line.strip().startswith("<!--") or line.strip().endswith("-->")
        ]

        rebuilt_lines: list[str] = [_EVOLVED_TRAITS_HEADING, ""]
        rebuilt_lines.extend(comment_lines)
        if comment_lines:
            rebuilt_lines.append("")
        rebuilt_lines.extend(f"- {item}" for item in kept_traits)
        replacement = "\n".join(rebuilt_lines).rstrip()
        updated = _SECTION_RE.sub(replacement, text, count=1)
        return updated + "\n", True

    @staticmethod
    def _normalize_trait(description: str) -> str:
        text = " ".join((description or "").split()).strip()
        return text.removeprefix("-").strip()
