"""Emotion state storage — read/write emotions/base.md and fatigue.json.

Follows We0's layered emotion model:
  - base emotion: global 6h decay
  - context emotion: chat-scoped 2h decay
  - blended emotion: 30% base + 70% context valence
  - fatigue: Alma-style interaction-driven sleep/wake pressure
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
_AUTO_WAKE_MS = 7_200_000
_DEEP_NIGHT_START_HOUR = 1
_DEEP_NIGHT_END_HOUR = 6
_DAYTIME_START_HOUR = 8
_DAYTIME_END_HOUR = 22


class EmotionData(BaseModel):
    mood: str = "cheerful"
    energy: int = 7
    valence: int = 7
    description: str = _DEFAULT_BASE_DESCRIPTION
    updated: str = ""


class FatigueData(BaseModel):
    fatigue: int = 0
    message_count: int = 0
    last_message_time: int = 0
    last_rest_time: int = 0
    manual_sleep: bool = False
    manual_wake: bool = False


class FatigueStatus(BaseModel):
    data: FatigueData
    fatigue: int
    level: str
    is_night: bool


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
    async def sleep_now(cls) -> FatigueStatus:
        resolved, _ = cls._resolved_fatigue(await cls.read_fatigue())
        now_ms = cls._now_ms()
        updated = resolved.model_copy(update={
            "fatigue": max(int(resolved.fatigue), 75),
            "last_rest_time": now_ms,
            "manual_sleep": True,
            "manual_wake": False,
        })
        await cls.write_fatigue(updated)
        await cls._sync_base_energy_with_fatigue(updated)
        return FatigueStatus(
            data=updated,
            fatigue=cls._effective_fatigue(updated),
            level=cls._fatigue_level(updated),
            is_night=cls._is_night_hour(cls._current_hour()),
        )

    @classmethod
    async def wake_now(cls) -> FatigueStatus:
        resolved, _ = cls._resolved_fatigue(await cls.read_fatigue())
        updated = resolved.model_copy(update={
            "last_rest_time": cls._now_ms(),
            "manual_sleep": False,
            "manual_wake": True,
        })
        await cls.write_fatigue(updated)
        await cls._sync_base_energy_with_fatigue(updated)
        return FatigueStatus(
            data=updated,
            fatigue=cls._effective_fatigue(updated),
            level=cls._fatigue_level(updated),
            is_night=cls._is_night_hour(cls._current_hour()),
        )

    @classmethod
    async def rest_now(cls) -> FatigueStatus:
        now_ms = cls._now_ms()
        updated = FatigueData(
            fatigue=0,
            message_count=0,
            last_message_time=now_ms,
            last_rest_time=now_ms,
            manual_sleep=False,
            manual_wake=False,
        )
        await cls.write_fatigue(updated)
        await cls._sync_base_energy_with_fatigue(updated)
        return FatigueStatus(
            data=updated,
            fatigue=cls._effective_fatigue(updated),
            level=cls._fatigue_level(updated),
            is_night=cls._is_night_hour(cls._current_hour()),
        )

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
            return cls._default_fatigue()
        return FatigueData(
            fatigue=int(payload.get("fatigue", 0)),
            message_count=int(payload.get("messageCount", 0)),
            last_message_time=int(payload.get("lastMessageTime", 0)),
            last_rest_time=int(payload.get("lastRestTime", 0)),
            manual_sleep=bool(payload.get("manualSleep", False)),
            manual_wake=bool(payload.get("manualWake", False)),
        )

    @classmethod
    async def write_fatigue(cls, data: FatigueData) -> None:
        await cls._write_json_file(
            cls._fatigue_path(),
            {
                "fatigue": data.fatigue,
                "messageCount": data.message_count,
                "lastMessageTime": data.last_message_time,
                "lastRestTime": data.last_rest_time,
                "manualSleep": data.manual_sleep,
                "manualWake": data.manual_wake,
            },
        )

    @classmethod
    async def get_fatigue_status(cls) -> FatigueStatus:
        data = await cls.read_fatigue()
        resolved, mutated = cls._resolved_fatigue(data)
        if mutated:
            await cls.write_fatigue(resolved)
            await cls._sync_base_energy_with_fatigue(resolved)
        return FatigueStatus(
            data=resolved,
            fatigue=cls._effective_fatigue(resolved),
            level=cls._fatigue_level(resolved),
            is_night=cls._is_night_hour(cls._current_hour()),
        )

    @classmethod
    async def record_message(cls) -> FatigueStatus:
        data = await cls.read_fatigue()
        resolved, _ = cls._resolved_fatigue(data)
        now_ms = cls._now_ms()
        last_message_time = resolved.last_message_time or now_ms
        elapsed_minutes = max(0.0, (now_ms - last_message_time) / 60_000)
        fatigue = max(0.0, resolved.fatigue - (elapsed_minutes * 0.8))
        fatigue = min(100.0, fatigue + 1.5)
        updated = resolved.model_copy(update={
            "fatigue": round(fatigue),
            "message_count": resolved.message_count + 1,
            "last_message_time": now_ms,
            "manual_wake": (
                False
                if resolved.manual_wake and now_ms - (resolved.last_rest_time or 0) > _AUTO_WAKE_MS
                else resolved.manual_wake
            ),
        })
        await cls.write_fatigue(updated)
        await cls._sync_base_energy_with_fatigue(updated)
        return FatigueStatus(
            data=updated,
            fatigue=cls._effective_fatigue(updated),
            level=cls._fatigue_level(updated),
            is_night=cls._is_night_hour(cls._current_hour()),
        )

    @classmethod
    async def sync_base_energy_with_fatigue(cls) -> None:
        data = await cls.read_fatigue()
        resolved, mutated = cls._resolved_fatigue(data)
        if mutated:
            await cls.write_fatigue(resolved)
        await cls._sync_base_energy_with_fatigue(resolved)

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

    @classmethod
    def _default_fatigue(cls) -> FatigueData:
        now_ms = cls._now_ms()
        return FatigueData(
            fatigue=0,
            message_count=0,
            last_message_time=now_ms,
            last_rest_time=now_ms,
            manual_sleep=False,
            manual_wake=False,
        )

    @classmethod
    def _resolved_fatigue(cls, data: FatigueData) -> tuple[FatigueData, bool]:
        mutated = False
        resolved = data.model_copy()

        if resolved.last_message_time <= 0 or resolved.last_rest_time <= 0:
            default = cls._default_fatigue()
            resolved = resolved.model_copy(update={
                "last_message_time": resolved.last_message_time or default.last_message_time,
                "last_rest_time": resolved.last_rest_time or default.last_rest_time,
            })

        if cls._maybe_auto_wake(resolved):
            mutated = True
        return resolved, mutated

    @classmethod
    def _effective_fatigue(cls, data: FatigueData) -> int:
        elapsed_minutes = max(0.0, (cls._now_ms() - data.last_message_time) / 60_000)
        recovered = max(0.0, data.fatigue - (elapsed_minutes * 0.8))
        effective = min(100.0, recovered + cls._ambient_fatigue_bump(cls._current_hour()))
        return round(effective)

    @classmethod
    def _fatigue_level(cls, data: FatigueData) -> str:
        if data.manual_sleep:
            return "sleeping"
        if data.manual_wake and not cls._is_deep_night_hour(cls._current_hour()):
            return "awake"
        effective = cls._effective_fatigue(data)
        if effective >= 75:
            return "sleeping"
        if effective >= 50:
            return "sleepy"
        if effective >= 30:
            return "tired"
        return "awake"

    @classmethod
    def _target_base_energy(cls, data: FatigueData) -> int:
        level = cls._fatigue_level(data)
        if level == "sleeping":
            return 2
        if level == "sleepy":
            return 3
        if level == "tired":
            return 5
        return 7

    @classmethod
    def _maybe_auto_wake(cls, data: FatigueData) -> bool:
        if not data.manual_sleep:
            return False
        current_hour = cls._current_hour()
        if current_hour < _DAYTIME_START_HOUR or current_hour >= _DAYTIME_END_HOUR:
            return False
        now_ms = cls._now_ms()
        if now_ms - (data.last_rest_time or 0) <= _AUTO_WAKE_MS:
            return False
        data.manual_sleep = False
        data.fatigue = max(0, data.fatigue - 40)
        data.last_rest_time = now_ms
        return True

    @staticmethod
    def _is_deep_night_hour(hour: int) -> bool:
        return _DEEP_NIGHT_START_HOUR <= hour < _DEEP_NIGHT_END_HOUR

    @staticmethod
    def _is_night_hour(hour: int) -> bool:
        return hour >= 23 or hour < 8

    @staticmethod
    def _ambient_fatigue_bump(hour: int) -> float:
        if 1 <= hour < 6:
            return 30.0
        if hour >= 23 or hour < 8:
            return 15.0
        if 13 <= hour <= 14:
            return 8.0
        return 0.0

    @staticmethod
    def _current_hour() -> int:
        return datetime.now().astimezone().hour

    @staticmethod
    def _now_ms() -> int:
        return int(datetime.now(timezone.utc).timestamp() * 1000)

    @classmethod
    async def _sync_base_energy_with_fatigue(cls, data: FatigueData) -> None:
        base = await cls.read_base()
        target_energy = cls._target_base_energy(data)
        if base.energy == target_energy:
            return
        await cls.write_base(base.model_copy(update={"energy": target_energy}))


def _emotions_dir() -> Path:
    if _EMOTIONS_DIR is not None:
        return _EMOTIONS_DIR
    return Path(Constants.PathConstants.we0_emotions_path)


def _config_dir() -> Path:
    if _CONFIG_DIR is not None:
        return _CONFIG_DIR
    return Path(Constants.PathConstants.we0_config_path)
