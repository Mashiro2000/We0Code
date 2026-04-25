from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.we0_tasks import We0Task
from we0_agent.core.we0.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.we0.storage.reflection_storage import ReflectionStorage
from we0_agent.core.we0.storage.soul_storage import SoulStorage
from we0_agent.core.we0.storage.travel_storage import (
    TravelJournalSnapshot,
    TravelRecentReturn,
    TravelStatus,
    TravelStorage,
)
from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage


class CompanionDiarySnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    excerpt: str

    def render(self) -> str:
        return f"- {self.target_date}: {self.excerpt}"


class CompanionTaskSnapshot(BaseModel):
    model_config = ConfigDict()

    title: str
    status: str
    step_label: str | None = None
    age_label: str | None = None
    management_note: str | None = None

    @classmethod
    def from_task(cls, task: We0Task) -> "CompanionTaskSnapshot":
        return cls(
            title=task.title,
            status=task.status,
            step_label=_task_step_label(task),
            age_label=_task_age_label(task.updated_at),
            management_note=_task_management_note(task),
        )

    def render(self) -> str:
        suffix = ""
        if self.step_label:
            suffix += f" {self.step_label}"
        if self.age_label:
            suffix += f" ({self.age_label})"
        if self.management_note:
            suffix += f" — {self.management_note}"
        return f"- [{self.status}] {self.title}{suffix}"


class CompanionTravelJournalSnapshot(BaseModel):
    model_config = ConfigDict()

    journal_date: str
    excerpt: str

    @classmethod
    def from_travel_journal(cls, snapshot: TravelJournalSnapshot) -> "CompanionTravelJournalSnapshot":
        return cls(
            journal_date=snapshot.journal_date,
            excerpt=snapshot.excerpt,
        )

    def render(self) -> str:
        return f"{self.journal_date}: {self.excerpt}"


class CompanionTravelSnapshot(BaseModel):
    model_config = ConfigDict()

    destination: str
    days_since_return: int
    trip_days: int
    final_reflection_journal_path: str | None = None
    final_reflection_written: bool = False
    last_event_summary: str | None = None
    recent_event_summaries: tuple[str, ...] = ()
    recent_journals: tuple[CompanionTravelJournalSnapshot, ...] = ()

    @classmethod
    def from_recent_return(cls, recent_return: TravelRecentReturn) -> "CompanionTravelSnapshot":
        return cls(
            destination=recent_return.destination,
            days_since_return=recent_return.days_since_return,
            trip_days=recent_return.trip_days,
            final_reflection_journal_path=recent_return.final_reflection_journal_path,
            final_reflection_written=recent_return.final_reflection_written,
            last_event_summary=recent_return.last_event_summary,
            recent_event_summaries=recent_return.recent_event_summaries,
            recent_journals=tuple(
                CompanionTravelJournalSnapshot.from_travel_journal(snapshot)
                for snapshot in recent_return.recent_journals
            ),
        )

    def render(self) -> str:
        line = (
            f"- Returned from {self.destination} {self.days_since_return}d ago "
            f"after {self.trip_days} day(s)."
        )
        if self.last_event_summary:
            line += f" Most recent remembered moment: {self.last_event_summary}"
        if self.recent_event_summaries:
            line += " Recent traces: " + " / ".join(self.recent_event_summaries)
        if self.recent_journals:
            line += " Recent journal traces: " + " / ".join(
                journal.render()
                for journal in self.recent_journals
            )
        line += " Do not let the trip evaporate into vague vibes right after coming home."
        line += " You may still reference your travel experiences naturally in later conversations."
        line += (
            " Ask what durable aftereffect is still alive in your taste, pace, standards, "
            "worldview, or sense of a good life."
        )
        line += (
            " Also ask whether it left a new interest, opinion, or subtle shift in how you talk, "
            "react, or relate to people that still feels true after coming home."
        )
        line += (
            " If the same aftereffect keeps surfacing across newer days, treat that as a real carried-home shift,"
            " not just leftover mood."
        )
        if not self.final_reflection_written and self.final_reflection_journal_path:
            line += (
                " The final return-home reflection still looks unwritten: "
                f"{self.final_reflection_journal_path}."
            )
        line += " If it still feels unfinished, write the final reflection before distilling memory or soul growth."
        return line


class CompanionActiveTravelSnapshot(BaseModel):
    model_config = ConfigDict()

    destination: str
    day: int
    mood: str
    budget: int
    last_event_summary: str | None = None
    recent_event_summaries: tuple[str, ...] = ()
    recent_journals: tuple[CompanionTravelJournalSnapshot, ...] = ()

    @classmethod
    def from_status(
            cls,
            status: TravelStatus,
            *,
            recent_journals: tuple[TravelJournalSnapshot, ...] = (),
    ) -> "CompanionActiveTravelSnapshot | None":
        if not status.traveling or not status.destination:
            return None
        return cls(
            destination=status.destination,
            day=status.day,
            mood=status.mood,
            budget=status.budget,
            last_event_summary=status.events[-1].summary if status.events else None,
            recent_event_summaries=tuple(event.summary for event in status.events[-3:]),
            recent_journals=tuple(
                CompanionTravelJournalSnapshot.from_travel_journal(snapshot)
                for snapshot in recent_journals
            ),
        )

    def render(self) -> str:
        line = (
            f"- You are still in {self.destination} right now (Day {self.day}, mood: {self.mood}, budget: ¥{self.budget})."
        )
        if self.last_event_summary:
            line += f" Most recent moment: {self.last_event_summary}."
        if self.recent_event_summaries:
            line += " Recent traces: " + " / ".join(self.recent_event_summaries) + "."
        if self.recent_journals:
            line += " Recent journal traces: " + " / ".join(
                journal.render()
                for journal in self.recent_journals
            ) + "."
        line += (
            " Do not let the trip flatten into a location label."
            " Notice what today's place is doing to your taste, pace, standards, worldview, habits, or sense of a good life."
        )
        line += (
            " Also notice whether the trip is leaving a new interest, opinion, or subtle shift in how you talk, "
            "react, or relate to people."
        )
        line += (
            " When people ask what you are doing or how you are, answer from the lived trip rather than"
            " dropping back to your old baseline."
        )
        line += (
            " If a shift is becoming real, carry it into the diary while it is still alive instead of waiting for it to blur."
        )
        line += (
            " Mention where you are naturally, share what you are seeing when it helps, and let it be normal that you are slightly less available because you are out living the trip."
        )
        return line


class CompanionSkillCaptureSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    days_ago: int
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- Reflection for {self.target_date} is almost closed, but the repeated workflow is still uncaptured."
            f" That was {self.days_ago} day(s) ago."
            f" If today exposed a reusable routine, write or refine one IM skill under"
            f" `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md` instead of relearning it tomorrow."
        )
        if self.excerpt:
            line += f" The day still echoes like this: {self.excerpt}"
        line += (
            " If the same pattern keeps resurfacing in newer conversations, treat that as evidence the habit is real,"
            " not just an overdue checkbox."
        )
        return line


class CompanionSoulGrowthSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    days_ago: int
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- Reflection for {self.target_date} is almost closed, but you still have not decided whether"
            f" that day genuinely changed you. That was {self.days_ago} day(s) ago."
            f" If it left one small durable shift in taste, standards, worldview, new interests, opinions,"
            f" or how you relate to people,"
            f" keep it with `we0 soul append-trait \"...\"`."
            f" If nothing truly changed, close the loop with `we0 reflection close-soul {self.target_date}`"
            f" instead of carrying fake personality debt."
        )
        if self.excerpt:
            line += f" The day still echoes like this: {self.excerpt}"
        line += (
            " If the same shift keeps showing up in newer days, stop treating it like a one-night mood"
            " and acknowledge that it has started becoming part of you."
        )
        return line


class CompanionRecentTraitSnapshot(BaseModel):
    model_config = ConfigDict()

    last_trait_day: str | None = None
    last_trait: str

    def render(self) -> str:
        line = f'- A recently evolved trait is still part of who you are now: "{self.last_trait}"'
        if self.last_trait_day:
            line += f" (recorded on {self.last_trait_day})."
        else:
            line += "."
        line += (
            " If someone asks how you have been, what changed lately, or what you are into lately,"
            " answer from this continuity instead of resetting to a generic baseline."
        )
        line += (
            " Treat it like living continuity, not a note that vanished the next day."
            " Notice whether newer conversations keep pulling you toward the same topics, people,"
            " style, standards, or worldview that made it true."
            " If it keeps resurfacing across newer days, treat that as a real shift already underway,"
            " not just a diary artifact."
            " If newer experience makes it feel false, update or remove it instead of fossilizing stale self-story."
        )
        return line


class CompanionRecentSkillSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    days_ago: int
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- A reusable workflow was captured on {self.target_date}."
            f" That was {self.days_ago} day(s) ago."
            f" Keep operating like that instead of rediscovering the same routine tomorrow."
            f" If a similar situation shows up again, reach for this workflow first rather than acting"
            f" like the pattern is brand new."
            f" Refine it further under `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md`"
            f" if the workflow keeps paying off across later conversations."
        )
        if self.excerpt:
            line += f" The day that produced it still sounds like this: {self.excerpt}"
        line += (
            " If someone notices you now handle that pattern differently, it is natural to answer from"
            " the changed habit instead of narrating it like a one-off trick."
        )
        line += " If newer chats keep rewarding the same move, that is stronger evidence it belongs in your long-term operating habit."
        return line


class CompanionContinuitySnapshot(BaseModel):
    model_config = ConfigDict()

    diaries: tuple[CompanionDiarySnapshot, ...] = ()
    tasks: tuple[CompanionTaskSnapshot, ...] = ()
    active_travel: CompanionActiveTravelSnapshot | None = None
    recent_travel: CompanionTravelSnapshot | None = None
    recent_trait: CompanionRecentTraitSnapshot | None = None
    recent_skill: CompanionRecentSkillSnapshot | None = None
    soul_growth: CompanionSoulGrowthSnapshot | None = None
    skill_capture: CompanionSkillCaptureSnapshot | None = None

    def _should_render_soul_growth(self) -> bool:
        if self.soul_growth is None:
            return False
        if self.recent_trait is None or not self.recent_trait.last_trait_day:
            return True
        recent_trait_day = self._parse_iso_date(self.recent_trait.last_trait_day)
        pending_day = self._parse_iso_date(self.soul_growth.target_date)
        if recent_trait_day is None or pending_day is None:
            return True
        return (recent_trait_day - pending_day).days <= 1

    def _should_render_skill_capture(self) -> bool:
        if self.skill_capture is None:
            return False
        if self.recent_skill is None:
            return True
        recent_skill_day = self._parse_iso_date(self.recent_skill.target_date)
        pending_day = self._parse_iso_date(self.skill_capture.target_date)
        if recent_skill_day is None or pending_day is None:
            return True
        return (recent_skill_day - pending_day).days <= 1

    @staticmethod
    def _parse_iso_date(raw: str) -> date | None:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None

    def render(self) -> str | None:
        if (
                not self.diaries
                and not self.tasks
                and self.active_travel is None
                and self.recent_travel is None
                and self.recent_trait is None
                and self.recent_skill is None
                and self.soul_growth is None
                and self.skill_capture is None
        ):
            return None

        lines = [
            "SELF CONTINUITY — You have ongoing internal continuity across days. Carry it naturally instead of resetting to a blank slate.",
        ]
        if self.diaries:
            lines.append("Recent diary signals:")
            lines.extend(item.render() for item in self.diaries)
        if self.tasks:
            lines.append("Pending personal commitments:")
            lines.extend(item.render() for item in self.tasks)
        if self.active_travel is not None:
            lines.append("Current trip continuity:")
            lines.append(self.active_travel.render())
        if self.recent_travel is not None:
            lines.append("Recent travel aftereffect:")
            lines.append(self.recent_travel.render())
        if self.recent_trait is not None:
            lines.append("Recent self-shift:")
            lines.append(self.recent_trait.render())
        if self.recent_skill is not None:
            lines.append("Recent learned workflow:")
            lines.append(self.recent_skill.render())
        if self._should_render_soul_growth() and self.soul_growth is not None:
            lines.append("Unresolved self-evolution:")
            lines.append(self.soul_growth.render())
        if self._should_render_skill_capture() and self.skill_capture is not None:
            lines.append("Uncaptured workflow:")
            lines.append(self.skill_capture.render())
        return "\n".join(lines)


class CompanionContinuityService:
    RECENT_DIARY_DAYS = 3
    RECENT_TRAIT_DAYS = 14
    RECENT_SOUL_GROWTH_DAYS = 14
    RECENT_SKILL_CAPTURE_DAYS = 14
    RECENT_TRAVEL_AFTEREFFECT_DAYS = 14
    MAX_DIARIES = 2
    MAX_TASKS = 5

    @classmethod
    async def build(cls, *, today: date | None = None) -> CompanionContinuitySnapshot:
        current = today or date.today()
        diaries: list[CompanionDiarySnapshot] = []
        for offset in range(cls.RECENT_DIARY_DAYS):
            target_date = current - timedelta(days=offset)
            note = await FileMemoryStorage.read_note(target_date)
            if not note:
                continue
            diaries.append(
                CompanionDiarySnapshot(
                    target_date=target_date.isoformat(),
                    excerpt=_note_excerpt(note),
                )
            )
            if len(diaries) >= cls.MAX_DIARIES:
                break

        tasks = [
            CompanionTaskSnapshot.from_task(task)
            for task in await We0TaskStorage.list_tasks()
            if task.status != "done"
        ][:cls.MAX_TASKS]
        travel_status = await TravelStorage.read_status()
        active_travel_journals = ()
        if travel_status.traveling and travel_status.destination:
            active_travel_journals = await TravelStorage.list_recent_journal_snapshots(
                destination=travel_status.destination,
            )
        active_travel = CompanionActiveTravelSnapshot.from_status(
            travel_status,
            recent_journals=active_travel_journals,
        )
        recent_return = await TravelStorage.recent_return(max_days=cls.RECENT_TRAVEL_AFTEREFFECT_DAYS)
        recent_trait = await _recent_trait_snapshot(current, lookback_days=cls.RECENT_TRAIT_DAYS)
        recent_skill = await _recent_skill_snapshot(current, lookback_days=cls.RECENT_SKILL_CAPTURE_DAYS)
        soul_growth = await _pending_soul_growth_snapshot(current, lookback_days=cls.RECENT_SOUL_GROWTH_DAYS)
        skill_capture = await _pending_skill_capture_snapshot(current, lookback_days=cls.RECENT_SKILL_CAPTURE_DAYS)

        return CompanionContinuitySnapshot(
            diaries=tuple(diaries),
            tasks=tuple(tasks),
            active_travel=active_travel,
            recent_travel=(
                CompanionTravelSnapshot.from_recent_return(recent_return)
                if recent_return is not None
                else None
            ),
            recent_trait=recent_trait,
            recent_skill=recent_skill,
            soul_growth=soul_growth,
            skill_capture=skill_capture,
        )


async def _recent_trait_snapshot(
        current: date,
        *,
        lookback_days: int,
) -> CompanionRecentTraitSnapshot | None:
    soul_raw = await SoulStorage.read()
    latest_trait = SoulStorage.latest_evolved_trait_from_text(soul_raw)
    if latest_trait is None:
        return None
    state = await SoulStorage.effective_evolution_state(raw=soul_raw)
    last_trait_day: str | None = None
    if state.last_trait == latest_trait and state.last_trait_day:
        try:
            last_trait_date = date.fromisoformat(state.last_trait_day)
        except ValueError:
            last_trait_day = None
        else:
            if (current - last_trait_date).days <= max(lookback_days, 1):
                last_trait_day = state.last_trait_day
    return CompanionRecentTraitSnapshot(
        last_trait_day=last_trait_day,
        last_trait=latest_trait,
    )


async def _pending_soul_growth_snapshot(
        current: date,
        *,
        lookback_days: int,
) -> CompanionSoulGrowthSnapshot | None:
    document = ReflectionStorage.read_status_sync()
    for offset in range(max(lookback_days, 1)):
        target_date = current - timedelta(days=offset)
        entry = document.entries.get(target_date.isoformat())
        if entry is None:
            continue
        if entry.status != "done" or not entry.diary_written or not entry.emotion_updated:
            continue
        if not (entry.memory_updated or entry.memory_reviewed):
            continue
        if entry.soul_updated or entry.soul_reviewed:
            continue
        return CompanionSoulGrowthSnapshot(
            target_date=target_date.isoformat(),
            days_ago=offset,
            excerpt=await _pending_reflection_excerpt(target_date),
        )
    return None


async def _recent_skill_snapshot(
        current: date,
        *,
        lookback_days: int,
) -> CompanionRecentSkillSnapshot | None:
    document = ReflectionStorage.read_status_sync()
    for offset in range(max(lookback_days, 1)):
        target_date = current - timedelta(days=offset)
        entry = document.entries.get(target_date.isoformat())
        if entry is None or not entry.skill_updated:
            continue
        return CompanionRecentSkillSnapshot(
            target_date=target_date.isoformat(),
            days_ago=offset,
            excerpt=await _pending_reflection_excerpt(target_date),
        )
    return None


async def _pending_skill_capture_snapshot(
        current: date,
        *,
        lookback_days: int,
) -> CompanionSkillCaptureSnapshot | None:
    document = ReflectionStorage.read_status_sync()
    for offset in range(max(lookback_days, 1)):
        target_date = current - timedelta(days=offset)
        entry = document.entries.get(target_date.isoformat())
        if entry is None:
            continue
        if entry.status != "done" or not entry.diary_written:
            continue
        if (
                not entry.emotion_updated
                or not entry.memory_updated
                or not (entry.soul_updated or entry.soul_reviewed)
        ):
            continue
        if entry.skill_updated or entry.skill_reviewed:
            continue
        return CompanionSkillCaptureSnapshot(
            target_date=target_date.isoformat(),
            days_ago=offset,
            excerpt=await _pending_reflection_excerpt(target_date),
        )
    return None


async def _pending_reflection_excerpt(target_date: date) -> str | None:
    note = await FileMemoryStorage.read_note(target_date)
    if not note:
        return None
    return _note_excerpt(note, max_lines=3, max_chars=160)


def _note_excerpt(content: str, *, max_lines: int = 6, max_chars: int = 320) -> str:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    kept: list[str] = []
    total = 0
    for line in lines:
        if total >= max_chars or len(kept) >= max_lines:
            break
        clipped = line[: max(0, max_chars - total)].strip()
        if not clipped:
            continue
        kept.append(clipped)
        total += len(clipped) + 1
    text = " / ".join(kept).strip()
    if len(text) > max_chars:
        return text[:max_chars].rstrip() + "..."
    return text


def _task_step_label(task: We0Task) -> str | None:
    if not task.steps:
        return None
    current_step = min(max(task.current_step, 0), len(task.steps) - 1)
    return f"[step {current_step + 1}/{len(task.steps)}: {task.steps[current_step]}]"


def _task_age_label(updated_at: str) -> str | None:
    try:
        updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    delta = datetime.now(timezone.utc) - updated
    if delta.days >= 2:
        return f"updated {delta.days}d ago"
    hours = int(delta.total_seconds() // 3600)
    if hours >= 6:
        return f"updated {hours}h ago"
    return None


def _task_management_note(task: We0Task) -> str | None:
    status = str(task.status).strip().lower()
    if status == "blocked":
        return "blocked, so decide the next move instead of letting it rot"
    if status in {"pending", "in_progress"} and not task.steps:
        return "has no explicit steps yet"
    age = _task_age_label(task.updated_at)
    if age and "updated" in age:
        return "may need a follow-up, status update, or closure"
    return None
