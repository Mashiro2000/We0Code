"""Per-group rules storage for Alma-style group memory."""
from __future__ import annotations

import re
from pathlib import Path

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class GroupRulesDocument(BaseModel):
    chat_id: str
    path: str
    raw: str = ""
    rules: list[str] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.rules


class GroupRulesStorage:
    """Read/write helpers for ``~/.we0claw/alma/groups/<chatId>.rules.md``."""

    ROOT: Path | None = None
    _BULLET_RE = re.compile(r"^\s*[-*]\s+")

    @classmethod
    def path_for(cls, chat_id: str) -> Path:
        normalized = re.sub(r"[^\w.-]+", "_", (chat_id or "").strip()).strip("._")
        normalized = normalized or "unknown"
        return cls._root() / f"{normalized}.rules.md"

    @classmethod
    async def read(cls, chat_id: str) -> GroupRulesDocument:
        path = cls.path_for(chat_id)
        raw = await cls._read_text(path) or ""
        rules = cls._parse_rules(raw)
        return GroupRulesDocument(
            chat_id=str(chat_id).strip(),
            path=path.as_posix(),
            raw=cls._render_rules(rules) if rules else "",
            rules=rules,
        )

    @classmethod
    async def show(cls, chat_id: str) -> str:
        document = await cls.read(chat_id)
        return document.raw or "(empty)"

    @classmethod
    async def set(cls, chat_id: str, content: str) -> GroupRulesDocument:
        path = cls.path_for(chat_id)
        rules = cls._parse_rules(content)
        if not rules:
            await cls.clear(chat_id)
            return GroupRulesDocument(chat_id=str(chat_id).strip(), path=path.as_posix())

        rendered = cls._render_rules(rules)
        await cls._write_text(path, rendered)
        return GroupRulesDocument(
            chat_id=str(chat_id).strip(),
            path=path.as_posix(),
            raw=rendered,
            rules=rules,
        )

    @classmethod
    async def add(cls, chat_id: str, rule: str) -> bool:
        normalized = cls._normalize_rule(rule)
        if not normalized:
            return False

        document = await cls.read(chat_id)
        if normalized in document.rules:
            return False

        updated_rules = [*document.rules, normalized]
        await cls._write_text(cls.path_for(chat_id), cls._render_rules(updated_rules))
        return True

    @classmethod
    async def clear(cls, chat_id: str) -> bool:
        path = cls.path_for(chat_id)
        if not path.exists():
            return False
        async with await Lock.write(path.as_posix()):
            if path.exists():
                path.unlink()
                return True
        return False

    @classmethod
    async def list_chat_ids(cls) -> list[str]:
        root = cls._root()
        if not root.exists():
            return []
        chat_ids: list[str] = []
        for path in sorted(root.glob("*.rules.md")):
            name = path.name.removesuffix(".rules.md")
            if name:
                chat_ids.append(name)
        return chat_ids

    @classmethod
    def _root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.AlmaGroupsPath)

    @classmethod
    def _parse_rules(cls, raw: str | None) -> list[str]:
        if not raw:
            return []
        rules: list[str] = []
        seen: set[str] = set()
        for line in raw.splitlines():
            normalized = cls._normalize_rule(line)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            rules.append(normalized)
        return rules

    @classmethod
    def _render_rules(cls, rules: list[str]) -> str:
        if not rules:
            return ""
        return "\n".join(f"- {rule}" for rule in rules) + "\n"

    @classmethod
    def _normalize_rule(cls, raw: str | None) -> str:
        text = cls._BULLET_RE.sub("", (raw or "").strip())
        text = " ".join(text.split())
        return text.strip()

    @staticmethod
    async def _read_text(path: Path) -> str | None:
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                text = (await handle.read()).strip()
        return text or None

    @staticmethod
    async def _write_text(path: Path, content: str) -> str:
        normalized = content.rstrip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(normalized)
        return normalized
