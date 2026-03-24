"""Travel state storage — read/write travels/status.json and history.json.

Directory layout:
  ~/.we0claw/alma/travels/status.json    — current travel state
  ~/.we0claw/alma/travels/history.json   — past trips
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import aiofiles
from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock

_TRAVELS_DIR: Path | None = None


class TravelEvent(BaseModel):
    day: int
    summary: str
    timestamp: str = ""


class TravelStatus(BaseModel):
    traveling: bool = False
    destination: str = ""
    day: int = 1
    budget: int = 5000
    mood: str = "excited"
    departed_at: str = ""
    events: List[TravelEvent] = Field(default_factory=list)


class TravelTrip(BaseModel):
    destination: str
    days: int
    departed_at: str
    returned_at: str
    events: List[TravelEvent] = Field(default_factory=list)


class TravelHistory(BaseModel):
    trips: List[TravelTrip] = Field(default_factory=list)


class TravelStorage:
    """Async read/write for travel state files."""

    @classmethod
    async def read_status(cls) -> TravelStatus:
        path = cls._travels_dir() / "status.json"
        if not path.exists():
            return TravelStatus()
        try:
            async with await Lock.read(path.as_posix()):
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    raw = await f.read()
            data = json.loads(raw)
            return TravelStatus(
                traveling=bool(data.get("traveling", False)),
                destination=str(data.get("destination", "")),
                day=int(data.get("day", 1)),
                budget=int(data.get("budget", 5000)),
                mood=str(data.get("mood", "excited")),
                departed_at=str(data.get("departedAt", "")),
                events=[TravelEvent(**e) for e in data.get("events", [])],
            )
        except Exception as e:
            logger.warning("[TravelStorage] read_status failed: {}", e)
            return TravelStatus()

    @classmethod
    async def write_status(cls, status: TravelStatus) -> None:
        path = cls._travels_dir() / "status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "traveling": status.traveling,
            "destination": status.destination,
            "day": status.day,
            "budget": status.budget,
            "mood": status.mood,
            "departedAt": status.departed_at,
            "events": [e.model_dump() for e in status.events],
        }
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(data, indent=2, ensure_ascii=False))

    @classmethod
    async def read_history(cls) -> TravelHistory:
        path = cls._travels_dir() / "history.json"
        if not path.exists():
            return TravelHistory()
        try:
            async with await Lock.read(path.as_posix()):
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    raw = await f.read()
            data = json.loads(raw)
            return TravelHistory(
                trips=[TravelTrip(**t) for t in data.get("trips", [])],
            )
        except Exception as e:
            logger.warning("[TravelStorage] read_history failed: {}", e)
            return TravelHistory()

    @classmethod
    async def append_trip(cls, trip: TravelTrip) -> None:
        history = await cls.read_history()
        history.trips.append(trip)
        path = cls._travels_dir() / "history.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(
                    {"trips": [t.model_dump() for t in history.trips]},
                    indent=2, ensure_ascii=False,
                ))

    @staticmethod
    def _travels_dir() -> Path:
        if _TRAVELS_DIR is not None:
            return _TRAVELS_DIR
        return Path(Constants.PathConstants.AlmaTravelsPath)

    @classmethod
    async def go(cls, destination: str, budget: int = 5000) -> TravelStatus:
        """Start a new trip."""
        now = datetime.now(timezone.utc).isoformat()
        status = TravelStatus(
            traveling=True,
            destination=destination,
            day=1,
            budget=budget,
            mood="excited",
            departed_at=now,
        )
        await cls.write_status(status)
        logger.info("[Travel] departed to {} with budget ¥{}", destination, budget)
        return status

    @classmethod
    async def add_event(cls, summary: str) -> TravelStatus:
        """Record a travel event."""
        status = await cls.read_status()
        if not status.traveling:
            raise ValueError("Not currently traveling")
        status.events.append(TravelEvent(
            day=status.day,
            summary=summary,
            timestamp=datetime.now(timezone.utc).isoformat(),
        ))
        await cls.write_status(status)
        return status

    @classmethod
    async def advance_day(cls) -> TravelStatus:
        """Advance to next day."""
        status = await cls.read_status()
        if not status.traveling:
            raise ValueError("Not currently traveling")
        status.day += 1
        await cls.write_status(status)
        return status

    @classmethod
    async def set_mood(cls, mood: str) -> TravelStatus:
        """Update travel mood."""
        status = await cls.read_status()
        status.mood = mood
        await cls.write_status(status)
        return status

    @classmethod
    async def go_home(cls) -> TravelTrip:
        """End the trip and return home."""
        status = await cls.read_status()
        if not status.traveling:
            raise ValueError("Not currently traveling")
        now = datetime.now(timezone.utc).isoformat()
        trip = TravelTrip(
            destination=status.destination,
            days=status.day,
            departed_at=status.departed_at,
            returned_at=now,
            events=status.events,
        )
        await cls.append_trip(trip)
        await cls.write_status(TravelStatus())  # reset
        logger.info("[Travel] returned from {} after {} days", trip.destination, trip.days)
        return trip
