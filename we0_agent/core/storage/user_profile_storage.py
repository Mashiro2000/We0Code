"""Canonical USER.md storage for Alma-style owner profiles."""
from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, ClassVar

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.lock import Lock
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser


class UserProfileDocument(BaseModel):
    """Parsed ``USER.md`` document."""

    path: str
    raw: str = ""
    frontmatter: dict[str, str] = Field(default_factory=dict)
    body: str = ""

    _ID_PREFIXES: ClassVar[dict[str, str]] = {
        "telegram_id": "telegram",
        "discord_id": "discord",
        "feishu_id": "feishu",
    }
    _USERNAME_FIELDS: ClassVar[tuple[str, ...]] = (
        "telegram_username",
        "discord_username",
        "feishu_username",
        "username",
    )

    @property
    def is_configured(self) -> bool:
        return bool(self.frontmatter)

    @property
    def name(self) -> str:
        return self.frontmatter.get("name", "")

    def linked_ids(self) -> list[str]:
        linked: list[str] = []
        for field_name, prefix in self._ID_PREFIXES.items():
            value = self.frontmatter.get(field_name, "").strip()
            if value:
                linked.append(f"{prefix}:{value}")
        return linked

    def matches_user_id(self, user_id: str | None) -> bool:
        if not user_id:
            return False
        return user_id in self.linked_ids()

    def handles(self) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()

        name = self.name.strip()
        if name:
            values.append(name)
            seen.add(name)

        for field_name in self._USERNAME_FIELDS:
            value = self.frontmatter.get(field_name, "").strip()
            if not value:
                continue
            normalized = f"@{value.lstrip('@')}" if "telegram" in field_name else value
            if normalized in seen:
                continue
            values.append(normalized)
            seen.add(normalized)
        return values

    def owner_reference_text(self) -> str:
        handles = self.handles()
        if not handles:
            return "the owner/primary user from USER.md"
        if len(handles) == 1:
            return handles[0]
        if len(handles) == 2:
            return f"{handles[0]} or {handles[1]}"
        return ", ".join(handles[:-1]) + f", or {handles[-1]}"

    @classmethod
    def from_raw(cls, path: str, raw: str | None) -> "UserProfileDocument":
        text = (raw or "").strip()
        if not text:
            return cls(path=path)

        try:
            document = MarkdownFrontmatterParser.parse(text, require_frontmatter=True)
        except Exception:
            return cls(path=path, raw=text, body=text)

        frontmatter = cls._normalize_frontmatter(document.metadata)
        return cls(
            path=path,
            raw=text,
            frontmatter=frontmatter,
            body=document.body.strip(),
        )

    @staticmethod
    def _normalize_frontmatter(meta: Mapping[str, Any] | None) -> dict[str, str]:
        if not meta:
            return {}
        normalized: dict[str, str] = {}
        for key, value in meta.items():
            normalized_key = str(key).strip()
            normalized_value = str(value).strip()
            if normalized_key and normalized_value:
                normalized[normalized_key] = normalized_value
        return normalized


class UserProfileStorage:
    """Read helpers prefer workspace override; writes remain global by default."""

    _FIELD_ORDER: ClassVar[tuple[str, ...]] = (
        "name",
        "telegram_id",
        "discord_id",
        "feishu_id",
        "telegram_username",
        "discord_username",
        "feishu_username",
        "username",
        "language",
    )

    @classmethod
    def global_path(cls) -> Path:
        return Path(Constants.PathConstants.AlmaUserPath)

    @classmethod
    def workspace_override_path(cls) -> Path | None:
        with suppress(LookupError, OSError, ValueError):
            return Path(Instance.worktree()) / "USER.md"
        return None

    @classmethod
    def path(cls) -> Path:
        workspace_path = cls.workspace_override_path()
        if workspace_path is not None and workspace_path.is_file():
            return workspace_path
        return cls.global_path()

    @classmethod
    def all_candidate_paths(cls) -> list[Path]:
        paths: list[Path] = []
        for candidate in (cls.path(), cls.global_path(), cls.workspace_override_path()):
            if candidate is None:
                continue
            resolved = candidate.expanduser()
            if any(existing == resolved for existing in paths):
                continue
            paths.append(resolved)
        return paths

    @classmethod
    async def read(cls) -> UserProfileDocument:
        path = cls.path()
        raw = await cls._read_text(path)
        return UserProfileDocument.from_raw(path.as_posix(), raw)

    @classmethod
    async def read_configured_text(cls) -> str | None:
        profile = await cls.read()
        if not profile.is_configured:
            return None
        return profile.raw or None

    @classmethod
    async def read_frontmatter(cls) -> dict[str, str]:
        return dict((await cls.read()).frontmatter)

    @classmethod
    async def is_configured(cls) -> bool:
        return (await cls.read()).is_configured

    @classmethod
    async def write(
            cls,
            *,
            frontmatter: Mapping[str, Any],
            body: str,
    ) -> UserProfileDocument:
        path = cls.global_path()
        content = cls.render(frontmatter=frontmatter, body=body)
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(content)
        return UserProfileDocument.from_raw(path.as_posix(), content)

    @classmethod
    async def write_raw(cls, content: str) -> UserProfileDocument:
        path = cls.global_path()
        normalized = content.rstrip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(normalized)
        return UserProfileDocument.from_raw(path.as_posix(), normalized)

    @classmethod
    def render(
            cls,
            *,
            frontmatter: Mapping[str, Any],
            body: str,
    ) -> str:
        normalized = UserProfileDocument._normalize_frontmatter(frontmatter)
        ordered_keys = [
            *[key for key in cls._FIELD_ORDER if key in normalized],
            *sorted(key for key in normalized if key not in cls._FIELD_ORDER),
        ]

        lines = ["---"]
        for key in ordered_keys:
            lines.append(f"{key}: {json.dumps(normalized[key], ensure_ascii=False)}")
        lines.append("---")

        normalized_body = body.strip()
        if normalized_body:
            lines.extend(["", normalized_body])

        return "\n".join(lines).rstrip() + "\n"

    @staticmethod
    async def _read_text(path: Path) -> str | None:
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                return await handle.read()
