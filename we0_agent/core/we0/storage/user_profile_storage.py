"""Canonical USER.md storage for We0-style owner profiles."""
from __future__ import annotations

import json
import re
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
    _PREFERRED_NAME_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^- (?:Preferred name|Name):[ \t]*([^\n]*)$",
        re.IGNORECASE | re.MULTILINE,
    )
    _LANGUAGE_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^- Language:[ \t]*([^\n]*)$",
        re.IGNORECASE | re.MULTILINE,
    )
    _TRUTHY_VALUES: ClassVar[frozenset[str]] = frozenset({
        "1",
        "true",
        "yes",
        "y",
        "done",
        "completed",
    })

    @property
    def is_configured(self) -> bool:
        return bool(self.frontmatter)

    @property
    def companion_onboarding_completed(self) -> bool:
        raw = self.frontmatter.get("companion_onboarding_completed", "").strip().lower()
        return raw in self._TRUTHY_VALUES

    @property
    def needs_companion_onboarding(self) -> bool:
        return not self.companion_onboarding_completed and bool(self.missing_companion_fields)

    @property
    def name(self) -> str:
        return self.preferred_name

    @property
    def preferred_name(self) -> str:
        _, body_name = self._body_field_state(self._PREFERRED_NAME_RE)
        if body_name:
            return body_name
        return self.frontmatter.get("name", "").strip()

    @property
    def language(self) -> str:
        _, body_language = self._body_field_state(self._LANGUAGE_RE)
        if body_language:
            return body_language
        return self.frontmatter.get("language", "").strip()

    @property
    def missing_companion_fields(self) -> tuple[str, ...]:
        missing: list[str] = []
        preferred_present, preferred_value = self._body_field_state(self._PREFERRED_NAME_RE)
        language_present, language_value = self._body_field_state(self._LANGUAGE_RE)

        if (preferred_present and not preferred_value) or (
                not preferred_present and not self.frontmatter.get("name", "").strip()
        ):
            missing.append("preferred name")
        if (language_present and not language_value) or (
                not language_present and not self.frontmatter.get("language", "").strip()
        ):
            missing.append("language")
        return tuple(missing)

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

    def _body_field_state(self, pattern: re.Pattern[str]) -> tuple[bool, str]:
        if not self.body:
            return False, ""
        match = pattern.search(self.body)
        if match is None:
            return False, ""
        return True, match.group(1).strip()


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
        "companion_onboarding_completed",
    )

    @classmethod
    def global_path(cls) -> Path:
        return Path(Constants.PathConstants.we0_user_path)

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
    async def update_fields(
            cls,
            *,
            name: str | None = None,
            language: str | None = None,
            onboarding_complete: bool | None = None,
    ) -> UserProfileDocument:
        profile = await cls.read()
        frontmatter = dict(profile.frontmatter)

        final_name = profile.preferred_name
        if name is not None:
            normalized_name = str(name).strip()
            final_name = normalized_name
            if normalized_name:
                frontmatter["name"] = normalized_name
            else:
                frontmatter.pop("name", None)

        final_language = profile.language
        if language is not None:
            normalized_language = str(language).strip()
            final_language = normalized_language
            if normalized_language:
                frontmatter["language"] = normalized_language
            else:
                frontmatter.pop("language", None)

        if onboarding_complete is not None:
            frontmatter["companion_onboarding_completed"] = (
                "true" if onboarding_complete else "false"
            )

        body = UserProfileBodyUpdater.merge(
            profile.body,
            name=final_name,
            language=final_language,
        )
        return await cls.write(frontmatter=frontmatter, body=body)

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


class UserProfileBodyUpdater:
    @staticmethod
    def default_body(*, name: str, language: str) -> str:
        lines = ["# About My Human", ""]
        lines.append(f"- Preferred name: {name}" if name else "- Preferred name:")
        lines.append(f"- Language: {language}" if language else "- Language:")
        lines.append("- Notes:")
        return "\n".join(lines)

    @classmethod
    def merge(
            cls,
            existing_body: str,
            *,
            name: str,
            language: str,
    ) -> str:
        lines = existing_body.splitlines() if existing_body.strip() else cls.default_body(
            name=name,
            language=language,
        ).splitlines()
        normalized: list[str] = []
        saw_preferred = False
        saw_language = False
        saw_notes = False

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("- Preferred name:"):
                normalized.append(f"- Preferred name: {name}" if name else "- Preferred name:")
                saw_preferred = True
                continue
            if stripped.startswith("- Name:"):
                normalized.append(f"- Preferred name: {name}" if name else "- Preferred name:")
                saw_preferred = True
                continue
            if stripped.startswith("- Language:"):
                normalized.append(f"- Language: {language}" if language else "- Language:")
                saw_language = True
                continue
            if stripped.startswith("- Notes:"):
                normalized.append("- Notes:")
                saw_notes = True
                continue
            normalized.append(line)

        if not normalized:
            return cls.default_body(name=name, language=language)

        if not saw_preferred:
            normalized.extend([
                "",
                f"- Preferred name: {name}" if name else "- Preferred name:",
            ])
        if not saw_language:
            normalized.append(f"- Language: {language}" if language else "- Language:")
        if not saw_notes:
            normalized.append("- Notes:")

        return "\n".join(normalized).strip()
