"""People profile storage for Alma-style group memory."""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

import aiofiles
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class PersonProfile(BaseModel):
    name: str
    path: str
    content: str


class PeopleStorage:
    """Read/write helpers for ``~/.we0claw/alma/people/*.md`` profiles."""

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
    def existing_avatar_paths_for(cls, name: str) -> list[Path]:
        return [path for path in cls.avatar_paths_for(name) if path.exists()]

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
    def _root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.AlmaPeoplePath)
