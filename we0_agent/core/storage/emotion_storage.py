"""Emotion state storage — read/write emotions/base.md and fatigue.json.

Follows Alma's layered emotion model:
  - base emotion: global 6h decay
  - context emotion: chat-scoped 2h decay
  - blended emotion: 30% base + 70% context valence
"""
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiofiles
from loguru import logger
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser

_EMOTIONS_DIR: Path | None = None
_CONFIG_DIR: Path | None = None
_DEFAULT_BASE_DESCRIPTION = "default personality — curious, slightly sassy, warm"
_BASE_DECAY_MS = 21_600_000
_CONTEXT_DECAY_MS = 7_200_000


class EmotionData(BaseModel):
    mood: str = "cheerful"
    energy: int = 7
    valence: int = 7
    description: str = _DEFAULT_BASE_DESCRIPTION
    updated: str = ""


class FatigueData(BaseModel):
    fatigue: int = 0
    manual_sleep: bool = False


class EmotionBlend(BaseModel):
    base: EmotionData
    context: Optional[EmotionData] = None
    blended_mood: str
    blended_valence: int
    blended_energy: int

    @classmethod
    def from_states(cls, *, base: EmotionData, context: Optional[EmotionData]) -> "EmotionBlend":
        context_valence = context.valence if context is not None else base.valence
        return cls(
            base=base,
            context=context,
            blended_mood=context.mood if context is not None else base.mood,
            blended_valence=round(0.3 * base.valence + 0.7 * context_valence),
            blended_energy=base.energy,
        )


class EmotionStorage:
    """Async read/write for emotion and fatigue state files."""

    @classmethod
    async def read_base(cls) -> EmotionData:
        state = await cls._read_emotion_markdown(
            cls._base_path(),
            defaults=EmotionData(),
            log_label="read_base",
        )
        return state or EmotionData()

    @classmethod
    async def write_base(cls, data: EmotionData) -> None:
        await cls._write_emotion_markdown(cls._base_path(), data)

    @classmethod
    async def read_fatigue(cls) -> FatigueData:
        payload = await cls._read_json_file(cls._fatigue_path(), log_label="read_fatigue")
        if payload is None:
            return FatigueData()
        return FatigueData(
            fatigue=int(payload.get("fatigue", 0)),
            manual_sleep=bool(payload.get("manualSleep", False)),
        )

    @classmethod
    async def write_fatigue(cls, data: FatigueData) -> None:
        await cls._write_json_file(
            cls._fatigue_path(),
            {"fatigue": data.fatigue, "manualSleep": data.manual_sleep},
        )

    @classmethod
    async def read_context(cls, context_key: str) -> Optional[EmotionData]:
        return await cls._read_emotion_markdown(
            cls._context_path(context_key),
            defaults=EmotionData(mood="neutral", energy=5, valence=5, description=""),
            log_label="read_context",
        )

    @classmethod
    async def write_context(cls, context_key: str, data: EmotionData) -> None:
        await cls._write_emotion_markdown(cls._context_path(context_key), data)

    @classmethod
    async def delete_context(cls, context_key: str) -> bool:
        path = cls._context_path(context_key)
        if not path.exists():
            return False
        async with await Lock.write(path.as_posix()):
            if path.exists():
                path.unlink()
                return True
        return False

    @classmethod
    async def get_blended_state(cls, *, context_key: Optional[str]) -> EmotionBlend:
        base = cls._apply_decay(await cls.read_base(), _BASE_DECAY_MS)
        context = None
        if context_key:
            raw_context = await cls.read_context(context_key)
            if raw_context is not None:
                context = cls._apply_decay(raw_context, _CONTEXT_DECAY_MS)
        return EmotionBlend.from_states(base=base, context=context)

    @staticmethod
    def _base_path() -> Path:
        return _emotions_dir() / "base.md"

    @staticmethod
    def _context_path(context_key: str) -> Path:
        return _emotions_dir() / "context" / f"{context_key}.md"

    @staticmethod
    def _fatigue_path() -> Path:
        return _config_dir() / "fatigue.json"

    @classmethod
    async def _read_emotion_markdown(
            cls,
            path: Path,
            *,
            defaults: EmotionData,
            log_label: str,
    ) -> Optional[EmotionData]:
        raw = await cls._read_text_file(path)
        if raw is None:
            return None
        try:
            document = MarkdownFrontmatterParser.parse(raw, require_frontmatter=True)
            meta = document.metadata
            return EmotionData(
                mood=str(meta.get("mood", defaults.mood)),
                energy=int(meta.get("energy", defaults.energy)),
                valence=int(meta.get("valence", defaults.valence)),
                description=document.body.strip() or defaults.description,
                updated=str(meta.get("updated", "")),
            )
        except Exception as exc:
            logger.warning("[EmotionStorage] {} failed: {}", log_label, exc)
            return None

    @classmethod
    async def _write_emotion_markdown(cls, path: Path, data: EmotionData) -> None:
        updated = data.updated or datetime.now(timezone.utc).isoformat()
        content = (
            f"---\nmood: {data.mood}\nenergy: {data.energy}\n"
            f"valence: {data.valence}\nupdated: {updated}\n---\n\n{data.description}\n"
        )
        await cls._write_text_file(path, content)

    @classmethod
    async def _read_json_file(cls, path: Path, *, log_label: str) -> Optional[Mapping[str, Any]]:
        raw = await cls._read_text_file(path)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except Exception as exc:
            logger.warning("[EmotionStorage] {} failed: {}", log_label, exc)
            return None
        return data if isinstance(data, dict) else None

    @classmethod
    async def _write_json_file(cls, path: Path, payload: Mapping[str, Any]) -> None:
        await cls._write_text_file(path, json.dumps(dict(payload), indent=2))

    @staticmethod
    async def _read_text_file(path: Path) -> Optional[str]:
        if not path.exists():
            return None
        try:
            async with await Lock.read(path.as_posix()):
                async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                    return await handle.read()
        except Exception as exc:
            logger.warning("[EmotionStorage] read failed {}: {}", path, exc)
            return None

    @staticmethod
    async def _write_text_file(path: Path, content: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            async with await Lock.write(path.as_posix()):
                async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                    await handle.write(content)
        except Exception as exc:
            logger.warning("[EmotionStorage] write failed {}: {}", path, exc)
            raise

    @staticmethod
    def _apply_decay(data: EmotionData, ttl_ms: int) -> EmotionData:
        if not data.updated:
            return data
        try:
            updated_at = datetime.fromisoformat(data.updated.replace("Z", "+00:00"))
        except ValueError:
            return data

        elapsed_ms = (datetime.now(timezone.utc) - updated_at).total_seconds() * 1000
        if elapsed_ms <= 0 or elapsed_ms > ttl_ms:
            return data.model_copy(update={"mood": "cheerful", "valence": 6})

        progress = elapsed_ms / ttl_ms
        decayed_valence = round(data.valence + (6 - data.valence) * progress)
        return data.model_copy(update={"valence": decayed_valence})


def _emotions_dir() -> Path:
    if _EMOTIONS_DIR is not None:
        return _EMOTIONS_DIR
    return Path(Constants.PathConstants.AlmaEmotionsPath)


def _config_dir() -> Path:
    if _CONFIG_DIR is not None:
        return _CONFIG_DIR
    return Path(Constants.PathConstants.AlmaConfigPath)
