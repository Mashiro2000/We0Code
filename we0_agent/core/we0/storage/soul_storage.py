"""Canonical SOUL.md storage for We0-style self-identity."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import aiofiles
from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock

_EVOLVED_TRAITS_HEADING = "## Evolved Traits"
_SECTION_RE = re.compile(
    r"(?ms)^## Evolved Traits\s*\n(?P<section>.*?)(?=^##\s|\Z)"
)
_TRAIT_RE = re.compile(r"^\s*-\s+(?P<trait>.+?)\s*$", re.MULTILINE)


class SoulAppendTraitResult(BaseModel):
    model_config = ConfigDict()

    status: str
    changed: bool = False
    trait: str | None = None


class SoulMutationResult(BaseModel):
    model_config = ConfigDict()

    status: str
    changed: bool = False
    trait: str | None = None


class SoulEvolutionState(BaseModel):
    model_config = ConfigDict()

    last_trait_day: str | None = None
    last_trait: str | None = None


class SoulStatusSnapshot(BaseModel):
    model_config = ConfigDict()

    path: str
    trait_count: int
    max_evolved_traits: int
    can_append_today: bool
    last_trait_day: str | None = None
    last_trait: str | None = None

    def render(self) -> str:
        lines = [
            f"path={self.path}",
            f"trait_count={self.trait_count}",
            f"max_evolved_traits={self.max_evolved_traits}",
            f"can_append_today={str(self.can_append_today).lower()}",
            f"last_trait_day={self.last_trait_day or '(unset)'}",
            f"last_trait={self.last_trait or '(unset)'}",
        ]
        return "\n".join(lines)


class SoulStorage:
    """Read/write helpers for the we0 SOUL.md file."""

    MAX_EVOLVED_TRAITS = 15

    @classmethod
    def path(cls) -> Path:
        return Path(Constants.PathConstants.we0_soul_path)

    @classmethod
    def evolution_state_path(cls) -> Path:
        return cls.path().parent / ".soul-evolution.json"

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
    async def append_trait(
            cls,
            description: str,
            *,
            today: date | None = None,
    ) -> SoulAppendTraitResult:
        normalized_trait = cls._normalize_trait(description)
        if not normalized_trait:
            return SoulAppendTraitResult(status="empty", changed=False)

        state = await cls.effective_evolution_state()
        current_day = (today or date.today()).isoformat()
        if state.last_trait_day == current_day:
            return SoulAppendTraitResult(
                status="daily_limit",
                changed=False,
                trait=state.last_trait,
            )

        raw = await cls.read()
        updated, changed = cls._append_trait_to_text(raw, normalized_trait)
        if not changed:
            return SoulAppendTraitResult(
                status="duplicate",
                changed=False,
                trait=normalized_trait,
            )

        await cls.write(updated)
        await cls.write_evolution_state(SoulEvolutionState(
            last_trait_day=current_day,
            last_trait=normalized_trait,
        ))
        return SoulAppendTraitResult(
            status="appended",
            changed=True,
            trait=normalized_trait,
        )

    @classmethod
    async def remove_trait(cls, description: str) -> SoulMutationResult:
        normalized_trait = cls._normalize_trait(description)
        if not normalized_trait:
            return SoulMutationResult(status="empty", changed=False)

        raw = await cls.read()
        updated, changed = cls._remove_trait_from_text(raw, normalized_trait)
        if not changed:
            return SoulMutationResult(status="not_found", changed=False, trait=normalized_trait)

        await cls.write(updated)
        state = await cls.read_evolution_state()
        if state.last_trait == normalized_trait:
            latest_trait = cls.latest_evolved_trait_from_text(updated)
            await cls.write_evolution_state(SoulEvolutionState(
                last_trait_day=None,
                last_trait=latest_trait,
            ))
        return SoulMutationResult(status="removed", changed=True, trait=normalized_trait)

    @classmethod
    async def replace_trait(
            cls,
            current_description: str,
            new_description: str,
    ) -> SoulMutationResult:
        current_trait = cls._normalize_trait(current_description)
        new_trait = cls._normalize_trait(new_description)
        if not current_trait or not new_trait:
            return SoulMutationResult(status="empty", changed=False)

        raw = await cls.read()
        updated, changed = cls._replace_trait_in_text(raw, current_trait, new_trait)
        if not changed:
            return SoulMutationResult(status="not_found", changed=False, trait=current_trait)

        await cls.write(updated)
        state = await cls.read_evolution_state()
        if state.last_trait == current_trait:
            await cls.write_evolution_state(SoulEvolutionState(
                last_trait_day=state.last_trait_day,
                last_trait=new_trait,
            ))
        return SoulMutationResult(status="replaced", changed=True, trait=new_trait)

    @classmethod
    async def status(cls, *, today: date | None = None) -> SoulStatusSnapshot:
        raw = await cls.read()
        state = await cls.effective_evolution_state(raw=raw)
        current_day = (today or date.today()).isoformat()
        trait_count = len(cls._traits_from_text(raw))
        return SoulStatusSnapshot(
            path=cls.path().as_posix(),
            trait_count=trait_count,
            max_evolved_traits=cls.MAX_EVOLVED_TRAITS,
            can_append_today=state.last_trait_day != current_day,
            last_trait_day=state.last_trait_day,
            last_trait=state.last_trait,
        )

    @classmethod
    def evolved_traits_from_text(cls, raw: str) -> tuple[str, ...]:
        return tuple(cls._traits_from_text(raw))

    @classmethod
    def latest_evolved_trait_from_text(cls, raw: str) -> str | None:
        traits = cls._traits_from_text(raw)
        if not traits:
            return None
        return traits[-1]

    @classmethod
    async def read_evolution_state(cls) -> SoulEvolutionState:
        path = cls.evolution_state_path()
        if not path.is_file():
            return SoulEvolutionState()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = (await handle.read()).strip()
        if not raw:
            return SoulEvolutionState()
        try:
            return SoulEvolutionState.model_validate_json(raw)
        except Exception:
            return SoulEvolutionState()

    @classmethod
    async def effective_evolution_state(
            cls,
            *,
            raw: str | None = None,
    ) -> SoulEvolutionState:
        soul_raw = raw if raw is not None else await cls.read()
        state = await cls.read_evolution_state()
        return cls._reconcile_evolution_state(soul_raw, state)

    @classmethod
    async def write_evolution_state(cls, state: SoulEvolutionState) -> SoulEvolutionState:
        path = cls.evolution_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = state.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return state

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

    @classmethod
    def _remove_trait_from_text(cls, raw: str, trait: str) -> tuple[str, bool]:
        text = raw.rstrip()
        match = _SECTION_RE.search(text)
        if match is None:
            return text + ("\n" if text else ""), False

        section = match.group("section")
        existing_traits = [item.strip() for item in _TRAIT_RE.findall(section)]
        if trait not in existing_traits:
            return text + "\n", False

        kept_traits = [item for item in existing_traits if item != trait]
        comment_lines = [
            line.rstrip()
            for line in section.splitlines()
            if line.strip().startswith("<!--") or line.strip().endswith("-->")
        ]
        rebuilt_lines: list[str] = [_EVOLVED_TRAITS_HEADING, ""]
        rebuilt_lines.extend(comment_lines)
        if comment_lines and kept_traits:
            rebuilt_lines.append("")
        rebuilt_lines.extend(f"- {item}" for item in kept_traits)
        replacement = "\n".join(rebuilt_lines).rstrip()
        updated = _SECTION_RE.sub(replacement, text, count=1)
        return updated + "\n", True

    @classmethod
    def _replace_trait_in_text(
            cls,
            raw: str,
            current_trait: str,
            new_trait: str,
    ) -> tuple[str, bool]:
        text = raw.rstrip()
        match = _SECTION_RE.search(text)
        if match is None:
            return text + ("\n" if text else ""), False

        section = match.group("section")
        existing_traits = [item.strip() for item in _TRAIT_RE.findall(section)]
        if current_trait not in existing_traits:
            return text + "\n", False
        if new_trait in existing_traits and new_trait != current_trait:
            return text + "\n", False

        replaced_traits = [
            new_trait if item == current_trait else item
            for item in existing_traits
        ]
        comment_lines = [
            line.rstrip()
            for line in section.splitlines()
            if line.strip().startswith("<!--") or line.strip().endswith("-->")
        ]
        rebuilt_lines: list[str] = [_EVOLVED_TRAITS_HEADING, ""]
        rebuilt_lines.extend(comment_lines)
        if comment_lines and replaced_traits:
            rebuilt_lines.append("")
        rebuilt_lines.extend(f"- {item}" for item in replaced_traits)
        replacement = "\n".join(rebuilt_lines).rstrip()
        updated = _SECTION_RE.sub(replacement, text, count=1)
        return updated + "\n", True

    @classmethod
    def _traits_from_text(cls, raw: str) -> list[str]:
        text = raw.rstrip()
        match = _SECTION_RE.search(text)
        if match is None:
            return []
        section = match.group("section")
        return [item.strip() for item in _TRAIT_RE.findall(section)]

    @classmethod
    def _reconcile_evolution_state(
            cls,
            raw: str,
            state: SoulEvolutionState,
    ) -> SoulEvolutionState:
        latest_trait = cls.latest_evolved_trait_from_text(raw)
        if latest_trait is None:
            return SoulEvolutionState()
        if not state.last_trait:
            return SoulEvolutionState(
                last_trait_day=None,
                last_trait=latest_trait,
            )
        if state.last_trait == latest_trait:
            return state
        return SoulEvolutionState(
            last_trait_day=None,
            last_trait=latest_trait,
        )

    @staticmethod
    def _normalize_trait(description: str) -> str:
        text = " ".join((description or "").split()).strip()
        return text.removeprefix("-").strip()
