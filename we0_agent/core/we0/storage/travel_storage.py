"""Travel state storage — read/write the we0 travel status/history/journal files."""
import json
import re
from datetime import date, datetime, timezone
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


class TravelJournalSnapshot(BaseModel):
    journal_date: str
    destination: str
    excerpt: str
    path: str


class TravelRecentReturn(BaseModel):
    destination: str
    trip_days: int
    days_since_return: int
    event_count: int = 0
    returned_at: str
    final_reflection_journal_path: str | None = None
    final_reflection_written: bool = False
    last_event_summary: str | None = None
    recent_event_summaries: tuple[str, ...] = ()
    recent_journals: tuple[TravelJournalSnapshot, ...] = ()


class TravelStorage:
    """Async read/write for travel state files."""

    _JOURNAL_SANITIZE_RE = re.compile(r"[^A-Za-z0-9._-]+")
    _JOURNAL_FILENAME_RE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})-(?P<destination>.+)$")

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
    def read_history_sync(cls) -> TravelHistory:
        path = cls._travels_dir() / "history.json"
        if not path.exists():
            return TravelHistory()
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
            return TravelHistory(
                trips=[TravelTrip(**t) for t in data.get("trips", [])],
            )
        except Exception as e:
            logger.warning("[TravelStorage] read_history_sync failed: {}", e)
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
        return Path(Constants.PathConstants.we0_travels_path)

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

    @classmethod
    def journal_path(
            cls,
            journal_date: date,
            destination: str,
    ) -> Path:
        safe_destination = cls._sanitize_destination(destination)
        return cls._travels_dir() / f"{journal_date.isoformat()}-{safe_destination}.md"

    @classmethod
    async def write_journal(
            cls,
            journal_date: date,
            content: str,
            *,
            destination: str | None = None,
    ) -> Path:
        resolved_destination = (destination or "").strip()
        if not resolved_destination:
            status = await cls.read_status()
            resolved_destination = status.destination.strip()
        if not resolved_destination:
            raise ValueError("destination is required to write a travel journal")

        path = cls.journal_path(journal_date, resolved_destination)
        normalized = content.rstrip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(normalized)
        return path

    @classmethod
    async def read_journal(cls, journal_date: date) -> str | None:
        path = await cls.find_journal_path(journal_date)
        if path is None or not path.is_file():
            return None
        raw = await cls._read_journal_file(path)
        text = raw.strip()
        return text or None

    @classmethod
    async def find_journal_path(cls, journal_date: date) -> Path | None:
        candidates = sorted(cls._travels_dir().glob(f"{journal_date.isoformat()}-*.md"))
        if not candidates:
            return None
        return candidates[0]

    @classmethod
    async def list_journal_paths(cls) -> list[Path]:
        if not cls._travels_dir().exists():
            return []
        return sorted(path for path in cls._travels_dir().glob("*.md") if path.is_file())

    @classmethod
    async def list_recent_journal_snapshots(
            cls,
            *,
            limit: int = 3,
            destination: str | None = None,
            end_date: date | None = None,
    ) -> tuple[TravelJournalSnapshot, ...]:
        snapshots: list[TravelJournalSnapshot] = []
        for journal_date, destination_slug, path in cls._list_journal_candidates(
            destination=destination,
            end_date=end_date,
        ):
            raw = await cls._read_journal_file(path)
            excerpt = cls._journal_excerpt(raw)
            if excerpt is None:
                continue
            snapshots.append(
                TravelJournalSnapshot(
                    journal_date=journal_date.isoformat(),
                    destination=cls._journal_destination_label(
                        destination_slug=destination_slug,
                        preferred_destination=destination,
                    ),
                    excerpt=excerpt,
                    path=path.as_posix(),
                )
            )
            if len(snapshots) >= max(limit, 1):
                break
        return tuple(snapshots)

    @classmethod
    def list_recent_journal_snapshots_sync(
            cls,
            *,
            limit: int = 3,
            destination: str | None = None,
            end_date: date | None = None,
    ) -> tuple[TravelJournalSnapshot, ...]:
        snapshots: list[TravelJournalSnapshot] = []
        for journal_date, destination_slug, path in cls._list_journal_candidates(
            destination=destination,
            end_date=end_date,
        ):
            excerpt = cls._journal_excerpt(path.read_text(encoding="utf-8"))
            if excerpt is None:
                continue
            snapshots.append(
                TravelJournalSnapshot(
                    journal_date=journal_date.isoformat(),
                    destination=cls._journal_destination_label(
                        destination_slug=destination_slug,
                        preferred_destination=destination,
                    ),
                    excerpt=excerpt,
                    path=path.as_posix(),
                )
            )
            if len(snapshots) >= max(limit, 1):
                break
        return tuple(snapshots)

    @classmethod
    async def list_trip_destinations(cls) -> list[str]:
        history = await cls.read_history()
        return [trip.destination for trip in history.trips]

    @classmethod
    async def recent_return(cls, *, max_days: int = 3) -> TravelRecentReturn | None:
        history = await cls.read_history()
        return await cls._recent_return_from_history(history, max_days=max_days)

    @classmethod
    def recent_return_sync(cls, *, max_days: int = 3) -> TravelRecentReturn | None:
        history = cls.read_history_sync()
        return cls._recent_return_from_history_sync(history, max_days=max_days)

    @classmethod
    async def _recent_return_from_history(
            cls,
            history: TravelHistory,
            *,
            max_days: int,
    ) -> TravelRecentReturn | None:
        if not history.trips:
            return None

        latest_trip = history.trips[-1]
        days_since_return = cls._days_since_return(latest_trip)
        if days_since_return is None or days_since_return > max_days:
            return None

        final_reflection_path = cls.trip_return_journal_path(latest_trip)
        recent_journals = await cls.list_recent_journal_snapshots(
            destination=latest_trip.destination,
            end_date=cls._trip_return_date(latest_trip),
        )
        return TravelRecentReturn(
            destination=latest_trip.destination,
            trip_days=latest_trip.days,
            days_since_return=days_since_return,
            event_count=len(latest_trip.events),
            returned_at=latest_trip.returned_at,
            final_reflection_journal_path=final_reflection_path.as_posix() if final_reflection_path is not None else None,
            final_reflection_written=final_reflection_path.is_file() if final_reflection_path is not None else False,
            last_event_summary=latest_trip.events[-1].summary if latest_trip.events else None,
            recent_event_summaries=tuple(event.summary for event in latest_trip.events[-3:]),
            recent_journals=recent_journals,
        )

    @classmethod
    def _recent_return_from_history_sync(
            cls,
            history: TravelHistory,
            *,
            max_days: int,
    ) -> TravelRecentReturn | None:
        if not history.trips:
            return None

        latest_trip = history.trips[-1]
        days_since_return = cls._days_since_return(latest_trip)
        if days_since_return is None or days_since_return > max_days:
            return None

        final_reflection_path = cls.trip_return_journal_path(latest_trip)
        return TravelRecentReturn(
            destination=latest_trip.destination,
            trip_days=latest_trip.days,
            days_since_return=days_since_return,
            event_count=len(latest_trip.events),
            returned_at=latest_trip.returned_at,
            final_reflection_journal_path=final_reflection_path.as_posix() if final_reflection_path is not None else None,
            final_reflection_written=final_reflection_path.is_file() if final_reflection_path is not None else False,
            last_event_summary=latest_trip.events[-1].summary if latest_trip.events else None,
            recent_event_summaries=tuple(event.summary for event in latest_trip.events[-3:]),
            recent_journals=cls.list_recent_journal_snapshots_sync(
                destination=latest_trip.destination,
                end_date=cls._trip_return_date(latest_trip),
            ),
        )

    @staticmethod
    def _days_since_return(trip: TravelTrip) -> int | None:
        try:
            returned_at = datetime.fromisoformat(trip.returned_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        return max((datetime.now(timezone.utc) - returned_at).days, 0)

    @classmethod
    def _sanitize_destination(cls, destination: str) -> str:
        normalized = cls._JOURNAL_SANITIZE_RE.sub("-", destination.strip()).strip("-_.")
        return normalized or "trip"

    @classmethod
    async def _read_journal_file(cls, path: Path) -> str:
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                return await handle.read()

    @classmethod
    def _list_journal_candidates(
            cls,
            *,
            destination: str | None,
            end_date: date | None,
    ) -> list[tuple[date, str, Path]]:
        destination_slug = cls._sanitize_destination(destination) if destination and destination.strip() else None
        candidates: list[tuple[date, str, Path]] = []
        for path in sorted(cls._travels_dir().glob("*.md"), reverse=True):
            if not path.is_file():
                continue
            parsed = cls._parse_journal_path(path)
            if parsed is None:
                continue
            journal_date, journal_destination_slug = parsed
            if end_date is not None and journal_date > end_date:
                continue
            if destination_slug is not None and journal_destination_slug != destination_slug:
                continue
            candidates.append((journal_date, journal_destination_slug, path))
        candidates.sort(key=lambda item: (item[0], item[2].name), reverse=True)
        return candidates

    @classmethod
    def _parse_journal_path(cls, path: Path) -> tuple[date, str] | None:
        match = cls._JOURNAL_FILENAME_RE.match(path.stem)
        if match is None:
            return None
        try:
            journal_date = date.fromisoformat(match.group("date"))
        except ValueError:
            return None
        destination_slug = match.group("destination").strip()
        if not destination_slug:
            return None
        return journal_date, destination_slug

    @staticmethod
    def _journal_excerpt(content: str, *, max_chars: int = 220, max_lines: int = 4) -> str | None:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        if not lines:
            return None
        kept: list[str] = []
        total = 0
        for line in lines:
            if len(kept) >= max_lines or total >= max_chars:
                break
            clipped = line[: max(0, max_chars - total)].strip()
            if not clipped:
                continue
            kept.append(clipped)
            total += len(clipped) + 1
        if not kept:
            return None
        excerpt = " / ".join(kept).strip()
        if len(excerpt) <= max_chars:
            return excerpt
        return excerpt[:max_chars].rstrip() + "..."

    @classmethod
    def _journal_destination_label(
            cls,
            *,
            destination_slug: str,
            preferred_destination: str | None,
    ) -> str:
        if preferred_destination is not None and preferred_destination.strip():
            return preferred_destination.strip()
        return destination_slug.replace("-", " ").replace("_", " ").strip() or destination_slug

    @staticmethod
    def _trip_return_date(trip: TravelTrip) -> date | None:
        try:
            return datetime.fromisoformat(trip.returned_at.replace("Z", "+00:00")).date()
        except ValueError:
            return None

    @classmethod
    def trip_return_journal_path(cls, trip: TravelTrip) -> Path | None:
        return_date = cls._trip_return_date(trip)
        if return_date is None:
            return None
        return cls.journal_path(return_date, trip.destination)
