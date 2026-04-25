"""People profile storage for We0-style group memory."""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser


class PersonProfile(BaseModel):
    name: str
    path: str
    content: str


class PersonProfileDocument(BaseModel):
    name: str
    path: str
    raw: str = ""
    frontmatter: dict[str, str] = Field(default_factory=dict)
    body: str = ""

    def observations(self) -> list[str]:
        return [
            line[2:].strip()
            for line in self.body.splitlines()
            if line.strip().startswith("- ")
        ]

    def handles(self) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()
        for field_name in ("telegram_username", "discord_username", "feishu_username", "username"):
            value = self.frontmatter.get(field_name, "").strip()
            if not value:
                continue
            normalized = f"@{value.lstrip('@')}" if "telegram" in field_name or field_name == "username" else value
            if normalized in seen:
                continue
            seen.add(normalized)
            values.append(normalized)
        return values

    @classmethod
    def from_profile(cls, profile: PersonProfile) -> "PersonProfileDocument":
        raw = profile.content.strip()
        if not raw:
            return cls(name=profile.name, path=profile.path)
        try:
            parsed = MarkdownFrontmatterParser.parse(raw, require_frontmatter=True)
        except Exception:
            return cls(name=profile.name, path=profile.path, raw=raw, body=raw)
        return cls(
            name=profile.name,
            path=profile.path,
            raw=raw,
            frontmatter=cls._normalize_frontmatter(parsed.metadata),
            body=parsed.body.strip(),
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

    def render(self) -> str:
        lines = ["---"]
        for key, value in self.frontmatter.items():
            escaped = value.replace('"', '\\"')
            lines.append(f'{key}: "{escaped}"')
        lines.append("---")
        lines.append("")
        body = self.body.strip()
        if body:
            lines.append(body)
        return "\n".join(lines).rstrip() + "\n"


class PeopleStorage:
    """Read/write helpers for we0 people profiles."""

    ROOT: Path | None = None
    _AVATAR_SUFFIXES = ("avatar.jpg", "avatar.telegram.jpg", "avatar.discord.jpg", "avatar.feishu.jpg")

    @classmethod
    def path_for(cls, name: str) -> Path:
        safe_name = re.sub(r"[^\w.-]+", "_", name.strip(), flags=re.UNICODE).strip("._")
        safe_name = safe_name or "unknown"
        return cls._root() / f"{safe_name}.md"

    @classmethod
    def avatar_paths_for(cls, name: str) -> list[Path]:
        base = cls.path_for(name).with_suffix("")
        return [base.parent / f"{base.name}.{suffix}" for suffix in cls._AVATAR_SUFFIXES]

    @classmethod
    def avatar_path_for_platform(cls, name: str, platform: str) -> Path:
        base = cls.path_for(name).with_suffix("")
        normalized = platform.strip().lower()
        if normalized == "telegram":
            return base.parent / f"{base.name}.avatar.telegram.jpg"
        if normalized == "discord":
            return base.parent / f"{base.name}.avatar.discord.jpg"
        if normalized == "feishu":
            return base.parent / f"{base.name}.avatar.feishu.jpg"
        return base.parent / f"{base.name}.avatar.jpg"

    @classmethod
    def existing_avatar_paths_for(cls, name: str) -> list[Path]:
        return [path for path in cls.avatar_paths_for(name) if path.exists()]

    @classmethod
    async def write_avatar(
            cls,
            name: str,
            *,
            platform: str,
            content: bytes,
    ) -> Path:
        path = cls.avatar_path_for_platform(name, platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "wb") as handle:
                await handle.write(content)
        return path

    @classmethod
    async def append_fact(cls, name: str, fact: str) -> bool:
        path = cls.path_for(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        normalized_fact = " ".join((fact or "").split()).strip()
        if not normalized_fact:
            return False

        async with await Lock.write(path.as_posix()):
            existing = ""
            if path.exists():
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    existing = await f.read()

            if normalized_fact in existing:
                return False

            if existing.strip():
                content = existing.rstrip() + f"\n- {normalized_fact}\n"
            else:
                content = (
                    f"---\nname: {name}\n---\n\n"
                    f"# {name}\n\n"
                    "## Observations\n"
                    f"- {normalized_fact}\n"
                )

            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(content)

        return True

    @classmethod
    async def read(cls, name: str) -> Optional[PersonProfile]:
        path = cls.path_for(name)
        if not path.exists():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as f:
                content = await f.read()
        return PersonProfile(name=name, path=path.as_posix(), content=content)

    @classmethod
    async def write(cls, name: str, content: str) -> PersonProfile:
        path = cls.path_for(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        normalized = content.rstrip() + "\n"
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(normalized)
        return PersonProfile(name=name, path=path.as_posix(), content=normalized)

    @classmethod
    async def delete(cls, name: str) -> bool:
        path = cls.path_for(name)
        if not path.exists():
            return False
        async with await Lock.write(path.as_posix()):
            if path.exists():
                path.unlink()
                return True
        return False

    @classmethod
    async def list_profiles(cls) -> List[PersonProfile]:
        root = cls._root()
        if not root.exists():
            return []
        profiles: List[PersonProfile] = []
        for path in sorted(root.glob("*.md")):
            async with await Lock.read(path.as_posix()):
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    content = await f.read()
            profiles.append(PersonProfile(name=path.stem, path=path.as_posix(), content=content))
        return profiles

    @classmethod
    async def upsert_identity(
            cls,
            *,
            platform: str,
            sender_id: str,
            sender_name: str | None,
            sender_username: str | None = None,
    ) -> PersonProfile:
        profile_name = cls._profile_name(sender_name, sender_username, sender_id)
        existing = await cls.read(profile_name)
        document = (
            cls.as_document(existing)
            if existing is not None
            else PersonProfileDocument(
                name=profile_name,
                path=cls.path_for(profile_name).as_posix(),
                frontmatter={},
                body=f"# {profile_name}\n\n## Observations",
            )
        )

        if sender_name and not document.frontmatter.get("name"):
            document.frontmatter["name"] = sender_name.strip()
        if sender_name and not document.frontmatter.get("display_name"):
            document.frontmatter["display_name"] = sender_name.strip()
        field_prefix = platform.strip().lower()
        if not document.frontmatter.get("first_seen"):
            document.frontmatter["first_seen"] = datetime.now().astimezone().date().isoformat()
        if not document.frontmatter.get("avatar"):
            document.frontmatter["avatar"] = cls.avatar_path_for_platform(profile_name, field_prefix).as_posix()
        if sender_id:
            document.frontmatter[f"{field_prefix}_id"] = sender_id.strip()
        if sender_username:
            document.frontmatter[f"{field_prefix}_username"] = sender_username.strip().lstrip("@")
            document.frontmatter.setdefault("username", sender_username.strip().lstrip("@"))

        return await cls.write(profile_name, document.render())

    @classmethod
    async def enrich_telegram_chat_member(
            cls,
            profile_name: str,
            *,
            display_name: str | None = None,
            status: str | None = None,
            custom_title: str | None = None,
    ) -> PersonProfile | None:
        existing = await cls.read(profile_name)
        if existing is None:
            return None

        document = cls.as_document(existing)
        changed = False

        normalized_display_name = " ".join((display_name or "").split()).strip()
        if normalized_display_name and not document.frontmatter.get("display_name"):
            document.frontmatter["display_name"] = normalized_display_name
            changed = True

        normalized_status = " ".join((status or "").split()).strip()
        if normalized_status and not document.frontmatter.get("status"):
            document.frontmatter["status"] = normalized_status
            changed = True

        normalized_custom_title = " ".join((custom_title or "").split()).strip()
        if normalized_custom_title and not document.frontmatter.get("custom_title"):
            document.frontmatter["custom_title"] = normalized_custom_title
            changed = True

        if not changed:
            return existing
        return await cls.write(profile_name, document.render())

    @staticmethod
    def as_document(profile: PersonProfile) -> PersonProfileDocument:
        return PersonProfileDocument.from_profile(profile)

    @staticmethod
    def summarize_relationship(
            profile: PersonProfile,
            *,
            max_observations: int = 3,
    ) -> str:
        document = PersonProfileDocument.from_profile(profile)
        observation_lines = document.observations()[:max_observations]
        handle_lines = document.handles()
        summary_bits: list[str] = []
        if handle_lines:
            summary_bits.append("Known handles: " + ", ".join(handle_lines))
        if observation_lines:
            summary_bits.append("Key remembered observations:\n" + "\n".join(f"- {line}" for line in observation_lines))
        return "\n".join(summary_bits).strip()

    @staticmethod
    def _profile_name(sender_name: str | None, sender_username: str | None, sender_id: str) -> str:
        for candidate in (sender_name, sender_username, sender_id):
            normalized = " ".join((candidate or "").split()).strip().lstrip("@")
            if normalized:
                return normalized
        return "unknown"

    @classmethod
    def _root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.we0_people_path)
