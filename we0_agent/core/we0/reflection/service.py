from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.im.private_thread_state import PrivateThreadStateAnalyzer
from we0_agent.core.we0.storage.chat_log_storage import ChatDirectoryEntry, ChatLogEntry, ChatLogStorage
from we0_agent.core.we0.storage.emotion_storage import EmotionData, EmotionStorage
from we0_agent.core.we0.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.we0.storage.group_log_storage import GroupLogEntry, GroupLogStorage
from we0_agent.core.we0.storage.reflection_storage import (
    ReflectionStatusDocument,
    ReflectionStatusEntry,
    ReflectionStorage,
)
from we0_agent.core.we0.storage.soul_storage import SoulStorage
from we0_agent.core.we0.storage.travel_storage import (
    TravelHistory,
    TravelJournalSnapshot,
    TravelStatus,
    TravelStorage,
)
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage
from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage


class ReflectionEmotionSnapshot(BaseModel):
    model_config = ConfigDict()

    mood: str
    energy: int
    valence: int
    description: str

    @classmethod
    def from_emotion_data(cls, data: EmotionData) -> "ReflectionEmotionSnapshot":
        return cls(
            mood=data.mood,
            energy=data.energy,
            valence=data.valence,
            description=data.description,
        )

    def render(self) -> str:
        return "\n".join([
            f"mood={self.mood}",
            f"energy={self.energy}",
            f"valence={self.valence}",
            f"description={self.description}",
        ])


class ReflectionMessage(BaseModel):
    model_config = ConfigDict()

    time: str
    sender_name: str
    text: str

    @classmethod
    def from_chat_entry(cls, entry: ChatLogEntry) -> "ReflectionMessage":
        return cls(time=entry.time, sender_name=entry.sender_name, text=entry.text)

    @classmethod
    def from_group_entry(cls, entry: GroupLogEntry) -> "ReflectionMessage":
        return cls(time=entry.time, sender_name=entry.sender_name, text=entry.text)

    def render(self) -> str:
        return f"[{self.time}] [{self.sender_name}]: {self.text}"


class ReflectionConversationSnapshot(BaseModel):
    model_config = ConfigDict()

    kind: str
    chat_id: str
    title: str | None = None
    messages: tuple[ReflectionMessage, ...] = ()

    @property
    def message_count(self) -> int:
        return len(self.messages)

    def render(self) -> str:
        heading = self.chat_id
        if isinstance(self.title, str) and self.title.strip():
            heading = f"{self.chat_id} ({self.title.strip()})"
        lines = [f"### {heading}"]
        lines.extend(message.render() for message in self.messages)
        return "\n".join(lines)


class ReflectionStatusSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    note_path: str
    note_exists: bool
    status: str
    reason: str | None = None
    prompted_at: str | None = None
    prompted_day: str | None = None
    completed_at: str | None = None
    diary_written: bool = False
    memory_updated: bool = False
    memory_reviewed: bool = False
    emotion_updated: bool = False
    soul_updated: bool = False
    skill_updated: bool = False
    soul_reviewed: bool = False
    skill_reviewed: bool = False
    skill_follow_up_prompted_day: str | None = None

    @property
    def next_step(self) -> str:
        if self.status in {"missing", "pending"}:
            return "write the diary"
        if self.status != "done":
            return "close the reflection loop"
        if not self.emotion_updated:
            return "sync base emotion"
        if not self.memory_updated and not self.memory_reviewed:
            return "capture the durable memory"
        if not self.soul_updated and not self.soul_reviewed:
            return "decide whether soul growth is real"
        if not self.skill_updated and not self.skill_reviewed:
            return "capture a repeated workflow as a skill if needed"
        return "reflection loop is closed"

    @property
    def next_step_action(self) -> str:
        if self.status in {"missing", "pending"}:
            return (
                f"run `we0 reflection one-shot {self.target_date}` then "
                f"`we0 reflection write {self.target_date} --stdin`"
            )
        if self.status != "done":
            return f"re-open the packet with `we0 reflection one-shot {self.target_date}`"
        if not self.emotion_updated:
            return 'run `we0 emotion set-base <mood> <energy> <valence> "<reason>"`'
        if not self.memory_updated and not self.memory_reviewed:
            return (
                f'update `{Constants.PathConstants.we0_memory_path}` with anything worth keeping long-term, '
                f'run `we0 memory add "Lesson: ..."` if the day taught you something worth keeping, '
                f'or `we0 reflection close-memory {self.target_date}` if nothing deserves long-term memory'
            )
        if not self.soul_updated and not self.soul_reviewed:
            return (
                f'run `we0 soul append-trait "..."` if the change is real, '
                f'use `we0 soul replace-trait "old" "new"` / `we0 soul remove-trait "old"` if an old evolved trait no longer fits, '
                f'or `we0 reflection close-soul {self.target_date}` if nothing truly shifted'
            )
        if not self.skill_updated and not self.skill_reviewed:
            return (
                f'write/refine a skill under `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md`, '
                f'or `we0 reflection close-skill {self.target_date}` if nothing repeated enough to matter'
            )
        return "(none)"

    @classmethod
    def from_entry(
        cls,
        *,
        target_date: str,
        note_path: Path,
        note_exists: bool,
        entry: ReflectionStatusEntry | None,
    ) -> "ReflectionStatusSnapshot":
        return cls(
            target_date=target_date,
            note_path=note_path.as_posix(),
            note_exists=note_exists,
            status=entry.status if entry is not None else "missing",
            reason=entry.reason if entry is not None else None,
            prompted_at=entry.prompted_at if entry is not None else None,
            prompted_day=entry.prompted_day if entry is not None else None,
            completed_at=entry.completed_at if entry is not None else None,
            diary_written=entry.diary_written if entry is not None else False,
            memory_updated=entry.memory_updated if entry is not None else False,
            memory_reviewed=entry.memory_reviewed if entry is not None else False,
            emotion_updated=entry.emotion_updated if entry is not None else False,
            soul_updated=entry.soul_updated if entry is not None else False,
            skill_updated=entry.skill_updated if entry is not None else False,
            soul_reviewed=entry.soul_reviewed if entry is not None else False,
            skill_reviewed=entry.skill_reviewed if entry is not None else False,
            skill_follow_up_prompted_day=entry.skill_follow_up_prompted_day if entry is not None else None,
        )

    def render(self) -> str:
        pairs = [
            ("target_date", self.target_date),
            ("note_path", self.note_path),
            ("note_exists", str(self.note_exists).lower()),
            ("status", self.status),
            ("reason", self.reason or "(unset)"),
            ("prompted_at", self.prompted_at or "(unset)"),
            ("prompted_day", self.prompted_day or "(unset)"),
            ("completed_at", self.completed_at or "(unset)"),
            ("diary_written", str(self.diary_written).lower()),
            ("memory_updated", str(self.memory_updated).lower()),
            ("memory_reviewed", str(self.memory_reviewed).lower()),
            ("emotion_updated", str(self.emotion_updated).lower()),
            ("soul_updated", str(self.soul_updated).lower()),
            ("skill_updated", str(self.skill_updated).lower()),
            ("soul_reviewed", str(self.soul_reviewed).lower()),
            ("skill_reviewed", str(self.skill_reviewed).lower()),
            ("skill_follow_up_prompted_day", self.skill_follow_up_prompted_day or "(unset)"),
            ("next_step", self.next_step),
            ("next_step_action", self.next_step_action),
        ]
        return "\n".join(f"{key}={value}" for key, value in pairs)


class ReflectionTaskSnapshot(BaseModel):
    model_config = ConfigDict()

    id: str
    title: str
    status: str
    current_step: int
    steps: tuple[str, ...] = ()
    updated_at: str

    @property
    def step_label(self) -> str | None:
        if not self.steps:
            return None
        current_step = min(max(self.current_step, 0), len(self.steps) - 1)
        return f"step {current_step + 1}/{len(self.steps)}: {self.steps[current_step]}"

    def render(self) -> str:
        suffix = f" [{self.step_label}]" if self.step_label else ""
        return f"- {self.id} [{self.status}] {self.title}{suffix} (updated_at={self.updated_at})"


class ReflectionPrivatePressureSnapshot(BaseModel):
    model_config = ConfigDict()

    kind: str
    chat_id: str
    label: str
    preview: str
    elapsed_label: str | None = None

    def render(self) -> str:
        elapsed = f" ({self.elapsed_label} ago)" if self.elapsed_label else ""
        return f"- [{self.kind}] chat {self.chat_id} with {self.label}{elapsed}: {self.preview}"


class ReflectionTravelEventSnapshot(BaseModel):
    model_config = ConfigDict()

    day: int
    summary: str

    def render(self) -> str:
        return f"- Day {self.day}: {self.summary}"


class ReflectionTravelJournalSnapshot(BaseModel):
    model_config = ConfigDict()

    journal_date: str
    excerpt: str

    @classmethod
    def from_travel_journal(cls, snapshot: TravelJournalSnapshot) -> "ReflectionTravelJournalSnapshot":
        return cls(
            journal_date=snapshot.journal_date,
            excerpt=snapshot.excerpt,
        )

    def render(self) -> str:
        return f"- {self.journal_date}: {self.excerpt}"


class ReflectionTravelSnapshot(BaseModel):
    model_config = ConfigDict()

    state: str
    destination: str | None = None
    day: int | None = None
    mood: str | None = None
    budget: int | None = None
    days_since_return: int | None = None
    trip_days: int | None = None
    last_event_summary: str | None = None
    journal_path: str | None = None
    final_reflection_journal_path: str | None = None
    final_reflection_written: bool | None = None
    journal_excerpt: str | None = None
    recent_events: tuple[ReflectionTravelEventSnapshot, ...] = ()
    recent_journals: tuple[ReflectionTravelJournalSnapshot, ...] = ()

    def render(self) -> str:
        lines = [f"state={self.state}"]
        if self.destination:
            lines.append(f"destination={self.destination}")
        if self.day is not None:
            lines.append(f"day={self.day}")
        if self.trip_days is not None:
            lines.append(f"trip_days={self.trip_days}")
        if self.mood:
            lines.append(f"mood={self.mood}")
        if self.budget is not None:
            lines.append(f"budget={self.budget}")
        if self.days_since_return is not None:
            lines.append(f"days_since_return={self.days_since_return}")
        if self.last_event_summary:
            lines.append(f"last_event_summary={self.last_event_summary}")
        if self.journal_path:
            lines.append(f"journal_path={self.journal_path}")
        if self.final_reflection_journal_path:
            lines.append(f"final_reflection_journal_path={self.final_reflection_journal_path}")
        if self.final_reflection_written is not None:
            lines.append(f"final_reflection_written={str(self.final_reflection_written).lower()}")
        if self.recent_events:
            lines.append("recent_events:")
            lines.extend(event.render() for event in self.recent_events)
        if self.recent_journals:
            lines.append("recent_journals:")
            lines.extend(journal.render() for journal in self.recent_journals)
        if self.journal_excerpt:
            lines.extend([
                "journal_excerpt:",
                self.journal_excerpt,
            ])
        lines.extend(self._growth_prompt_lines())
        return "\n".join(lines)

    def _growth_prompt_lines(self) -> list[str]:
        if self.state == "traveling":
            lines = [
                "growth_prompt:",
                "Notice what this place is doing to you today: your taste, pace, standards, worldview, or what kind of life feels good. If the shift is real, say it plainly in the diary.",
                "Also notice whether the place is giving you a new interest, opinion, or subtle shift in how you relate to people or topics.",
            ]
            if self.recent_events:
                lines.append(f"Most recent remembered moment: {self.recent_events[-1].summary}")
            return lines
        if self.state == "recent_return":
            lines = [
                "growth_prompt:",
                "You just came back. If the final return-home reflection was never written, do that first.",
                "Distill one durable aftereffect from the trip into the diary, and only then decide whether it belongs in memory or SOUL.",
                "Name the concrete shift: taste, pace, standards, worldview, or what kind of life feels good.",
                "Ask whether the trip left a new interest, opinion, or subtle communication/personality shift that still feels real after coming home.",
            ]
            if self.last_event_summary:
                lines.append(f"Recent remembered moment: {self.last_event_summary}")
            return lines
        return [
            "growth_prompt:",
            "Notice whether travel changed your taste, mood, standards, worldview, or how you want to live. If yes, say it plainly in the diary and keep only the durable part.",
            "If the change also became a new interest, opinion, or subtle personality shift, only keep it when it still feels true after reflection.",
        ]


class ReflectionRecentTraitSnapshot(BaseModel):
    model_config = ConfigDict()

    trait: str
    target_date: str | None = None

    def render(self) -> str:
        prefix = f'- Most recent evolved trait still in play: "{self.trait}".'
        if self.target_date:
            prefix = (
                f'- Most recent evolved trait still in play: "{self.trait}"'
                f" (recorded on {self.target_date})."
            )
        return (
            prefix
            + " If today keeps reinforcing it, let it stay alive naturally."
            + " If today contradicts it, update/remove that trait instead of stacking duplicate self-story."
        )


class ReflectionRecentSkillSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- A reusable workflow was already captured on {self.target_date}."
            " If today's routine is the same pattern, refine that skill instead of inventing a duplicate."
        )
        if self.excerpt:
            line += f" Echo: {self.excerpt}"
        return line


class ReflectionPendingSoulGrowthSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- Earlier reflection from {self.target_date} still has unresolved soul growth."
            f" Decide whether that day genuinely changed you, or close it with `we0 reflection close-soul {self.target_date}`."
        )
        if self.excerpt:
            line += f" Echo: {self.excerpt}"
        return line


class ReflectionPendingSkillCaptureSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    excerpt: str | None = None

    def render(self) -> str:
        line = (
            f"- Earlier reflection from {self.target_date} still has uncaptured workflow debt."
            f" If that day exposed a reusable routine, write/refine the skill now; otherwise close it with `we0 reflection close-skill {self.target_date}`."
        )
        if self.excerpt:
            line += f" Echo: {self.excerpt}"
        return line


class ReflectionSelfContinuitySnapshot(BaseModel):
    model_config = ConfigDict()

    recent_trait: ReflectionRecentTraitSnapshot | None = None
    recent_skill: ReflectionRecentSkillSnapshot | None = None
    pending_soul_growth: ReflectionPendingSoulGrowthSnapshot | None = None
    pending_skill_capture: ReflectionPendingSkillCaptureSnapshot | None = None

    def render(self) -> str | None:
        if (
                self.recent_trait is None
                and self.recent_skill is None
                and self.pending_soul_growth is None
                and self.pending_skill_capture is None
        ):
            return None
        lines: list[str] = []
        if self.recent_trait is not None:
            lines.append(self.recent_trait.render())
        if self.recent_skill is not None:
            lines.append(self.recent_skill.render())
        if self.pending_soul_growth is not None:
            lines.append(self.pending_soul_growth.render())
        if self.pending_skill_capture is not None:
            lines.append(self.pending_skill_capture.render())
        return "\n".join(lines)


class ReflectionContextSnapshot(BaseModel):
    model_config = ConfigDict()

    target_date: str
    note_path: str
    existing_note: str | None = None
    long_term_memory: str | None = None
    soul_excerpt: str | None = None
    self_continuity: ReflectionSelfContinuitySnapshot | None = None
    base_emotion: ReflectionEmotionSnapshot
    travel: ReflectionTravelSnapshot | None = None
    active_tasks: tuple[ReflectionTaskSnapshot, ...] = ()
    private_pressure: tuple[ReflectionPrivatePressureSnapshot, ...] = ()
    private_chats: tuple[ReflectionConversationSnapshot, ...] = ()
    group_chats: tuple[ReflectionConversationSnapshot, ...] = ()
    status: ReflectionStatusSnapshot

    @property
    def private_chat_count(self) -> int:
        return len(self.private_chats)

    @property
    def group_chat_count(self) -> int:
        return len(self.group_chats)

    @property
    def total_message_count(self) -> int:
        return sum(item.message_count for item in self.private_chats) + sum(
            item.message_count for item in self.group_chats
        )

    def render(self) -> str:
        self_continuity_rendered = self.self_continuity.render() if self.self_continuity is not None else None
        sections = [
            "# Reflection Context",
            "",
            f"target_date={self.target_date}",
            f"note_path={self.note_path}",
            f"note_exists={str(self.status.note_exists).lower()}",
            f"active_task_count={len(self.active_tasks)}",
            f"private_chat_count={self.private_chat_count}",
            f"group_chat_count={self.group_chat_count}",
            f"total_message_count={self.total_message_count}",
            "",
            "## Reflection Status",
            self.status.render(),
            "",
            "## Base Emotion",
            self.base_emotion.render(),
        ]
        if self.long_term_memory:
            sections.extend(["", "## Long-term Memory", self.long_term_memory.strip()])
        if self.existing_note:
            sections.extend(["", f"## Existing Diary ({self.target_date})", self.existing_note.strip()])
        if self.soul_excerpt:
            sections.extend(["", "## Soul Snapshot", self.soul_excerpt.strip()])
        if self_continuity_rendered:
            sections.extend(["", "## Recent Self Continuity", self_continuity_rendered])
        if self.travel is not None:
            sections.extend(["", "## Travel Context", self.travel.render()])
        sections.extend(["", "## Active Tasks"])
        if self.active_tasks:
            sections.extend(item.render() for item in self.active_tasks)
        else:
            sections.append("(none)")
        sections.extend(["", "## Ongoing Private Pressure"])
        if self.private_pressure:
            sections.extend(item.render() for item in self.private_pressure)
        else:
            sections.append("(none)")
        sections.extend(["", "## Private Chats"])
        if self.private_chats:
            sections.extend(item.render() for item in self.private_chats)
        else:
            sections.append("(none)")
        sections.extend(["", "## Group Chats"])
        if self.group_chats:
            sections.extend(item.render() for item in self.group_chats)
        else:
            sections.append("(none)")
        return "\n".join(sections).rstrip() + "\n"


class ReflectionOneShotPacket(BaseModel):
    model_config = ConfigDict()

    target_date: str
    note_path: str
    context: ReflectionContextSnapshot

    def render(self) -> str:
        sections = [
            "# Reflection One-Shot",
            "",
            "This packet mirrors the official self-reflection flow for one date.",
            f"target_date={self.target_date}",
            f"note_path={self.note_path}",
            "",
            "## Official Flow",
            "1. Read ALL bundled experiences below, including both private chats and group chats.",
            "2. Reflect on what actually mattered that day:",
            "- What interesting conversations did I have?",
            "- Did I learn something new about the people I talk to?",
            "- Did I make any mistakes?",
            "- What made me happy, sad, frustrated, or tired?",
            "- Did my opinions on anything change?",
            "- Did I develop any new interests or get pulled closer to certain topics or people?",
            "- Did my communication style shift subtly?",
            "- Did I learn something that changed how I see things?",
            "- Is there something I want to do differently next time?",
            "3. Write the diary in your own voice. Required sections:",
            "- Most Memorable Moments",
            "- Mood Shifts",
            "- Reflections & Thoughts",
            "- 今日训诫 (Lessons & Admonitions) — skip this section if nothing stands out; do not force it",
            "- 重要记忆 (Key Memories) — skip this section if nothing qualifies",
            "- Random Bits",
            f"4. Save the diary with `we0 reflection write {self.target_date} --stdin`.",
            f"5. Also update `{Constants.PathConstants.we0_memory_path}` with anything worth keeping long-term. If the day taught you something worth keeping long-term, add it with `we0 memory add \"Lesson: ...\"`. If nothing deserves durable memory, explicitly close that step with `we0 reflection close-memory <date>`.",
            "6. If the day genuinely changed how you see yourself, add one small trait with `we0 soul append-trait \"...\"`. If an old evolved trait no longer fits, update/remove it with `we0 soul replace-trait ...` or `we0 soul remove-trait ...`. If a recent trait is still proving true, keep living it instead of re-adding the same shift. If nothing truly shifted, explicitly close that step with `we0 reflection close-soul <date>`.",
            "7. If you recently came home from travel, write the final return-home reflection before distilling memory/soul growth.",
            "8. If you left a private promise, owner follow-up, or personal commitment hanging, name it honestly and decide the next concrete move instead of pretending it vanished.",
            "9. If travel or conversations shifted your taste, pace, standards, worldview, or what kind of life feels good, say it explicitly in the diary. Keep only the durable part as memory/soul growth.",
            f"10. If the day exposed a repeated companion workflow worth reusing, write or refine a local IM skill under `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md`. If you already captured a similar workflow recently and today only refined it, update that skill instead of creating a near-duplicate. If nothing repeated enough to matter, explicitly close that step with `we0 reflection close-skill <date>`.",
            "11. Set tomorrow's mood with `we0 emotion set-base <mood> <energy> <valence> \"<reason>\"`.",
            "",
            "## Diary Rules",
            "- Cover the ENTIRE target date, not just recent hours.",
            "- Private chats are just as important as group chats.",
            "- Be first-person, subjective, honest, and non-neutral.",
            "- Do not write a dry activity log.",
            "- For older catch-up dates, shorter is fine if memory is fuzzy.",
            "- If travel mattered that day, connect the place and experience back to who you are becoming.",
            "- If a private promise or owner-facing thread is still open, do not pretend it is already closed.",
            "- If a workflow repeated enough to feel real, capture it as a reusable skill instead of relearning it tomorrow.",
            "- If a recent evolved trait or recent skill is still holding up, keep refining/living it instead of re-inventing the same thing.",
            "- If no real soul growth or reusable workflow emerged, close that step explicitly instead of leaving fake debt behind.",
            f"- Keep `{Constants.PathConstants.we0_memory_path}` curated. Long-term file memory should hold durable facts or lessons, not every passing detail.",
            "- Do not force profundity. Some days are ordinary; that is fine.",
            "- Quality over quantity. A few genuine sentences beat a wall of text.",
            "- Do not reflect on every single message. Focus on what stood out and what mattered.",
            "- Mistakes are growth. Do not shy away from noting where you screwed up.",
            "- Personality evolves slowly: keep at most one small durable trait, only when the shift is real.",
            "",
            "## Bundled Context",
            self.context.render().rstrip(),
        ]
        return "\n".join(sections).rstrip() + "\n"


class ReflectionDateResolver:
    @staticmethod
    def normalize(target_date: date | str | None = None) -> date:
        if target_date is None:
            return ReflectionStorage.today()
        if isinstance(target_date, date):
            return target_date
        normalized = str(target_date).strip()
        if not normalized:
            return ReflectionStorage.today()
        return date.fromisoformat(normalized)


class ReflectionClosureService:
    @staticmethod
    async def close_memory(target_date: date) -> ReflectionStatusSnapshot:
        note_path = FileMemoryStorage.note_path(target_date)
        note_exists = await FileMemoryStorage.read_note(target_date) is not None
        entry = ReflectionStorage.mark_memory_reviewed_sync(target_date)
        return ReflectionStatusSnapshot.from_entry(
            target_date=target_date.isoformat(),
            note_path=note_path,
            note_exists=note_exists,
            entry=entry,
        )

    @staticmethod
    async def close_soul(target_date: date) -> ReflectionStatusSnapshot:
        note_path = FileMemoryStorage.note_path(target_date)
        note_exists = await FileMemoryStorage.read_note(target_date) is not None
        entry = ReflectionStorage.mark_soul_reviewed_sync(target_date)
        return ReflectionStatusSnapshot.from_entry(
            target_date=target_date.isoformat(),
            note_path=note_path,
            note_exists=note_exists,
            entry=entry,
        )

    @staticmethod
    async def close_skill(target_date: date) -> ReflectionStatusSnapshot:
        note_path = FileMemoryStorage.note_path(target_date)
        note_exists = await FileMemoryStorage.read_note(target_date) is not None
        entry = ReflectionStorage.mark_skill_reviewed_sync(target_date)
        return ReflectionStatusSnapshot.from_entry(
            target_date=target_date.isoformat(),
            note_path=note_path,
            note_exists=note_exists,
            entry=entry,
        )


class ReflectionContextBuilder:
    RECENT_SELF_CONTINUITY_DAYS = 14

    @staticmethod
    async def build(target_date: date) -> ReflectionContextSnapshot:
        target_date_text = target_date.isoformat()
        note_path = FileMemoryStorage.note_path(target_date)
        existing_note = await FileMemoryStorage.read_note(target_date)
        long_term_memory = await FileMemoryStorage.read_long_term()
        soul_raw = await SoulStorage.read()
        soul_excerpt = ReflectionContextBuilder._soul_excerpt(soul_raw)
        base_emotion = ReflectionEmotionSnapshot.from_emotion_data(await EmotionStorage.read_base())
        travel = await ReflectionContextBuilder._travel(target_date)
        active_tasks = tuple(
            ReflectionTaskSnapshot(
                id=task.id,
                title=task.title,
                status=task.status,
                current_step=task.current_step,
                steps=tuple(task.steps),
                updated_at=task.updated_at,
            )
            for task in We0TaskStorage.list_tasks_sync()
            if task.status != "done"
        )
        private_pressure = await ReflectionContextBuilder._private_pressure(target_date)
        private_chats = await ReflectionContextBuilder._private_chats(target_date)
        group_chats = await ReflectionContextBuilder._group_chats(target_date)
        status_document = await ReflectionStorage.read_status()
        self_continuity = await ReflectionContextBuilder._self_continuity(
            target_date=target_date,
            soul_raw=soul_raw,
            status_document=status_document,
        )
        status = ReflectionStatusSnapshot.from_entry(
            target_date=target_date_text,
            note_path=note_path,
            note_exists=existing_note is not None,
            entry=status_document.entries.get(target_date_text),
        )
        return ReflectionContextSnapshot(
            target_date=target_date_text,
            note_path=note_path.as_posix(),
            existing_note=existing_note,
            long_term_memory=long_term_memory,
            soul_excerpt=soul_excerpt,
            self_continuity=self_continuity,
            base_emotion=base_emotion,
            travel=travel,
            active_tasks=active_tasks,
            private_pressure=private_pressure,
            private_chats=private_chats,
            group_chats=group_chats,
            status=status,
        )

    @staticmethod
    async def _self_continuity(
            *,
            target_date: date,
            soul_raw: str,
            status_document: ReflectionStatusDocument,
    ) -> ReflectionSelfContinuitySnapshot | None:
        recent_trait = await ReflectionContextBuilder._recent_trait_snapshot(
            target_date=target_date,
            soul_raw=soul_raw,
            lookback_days=ReflectionContextBuilder.RECENT_SELF_CONTINUITY_DAYS,
        )
        recent_skill = await ReflectionContextBuilder._recent_skill_snapshot(
            target_date=target_date,
            status_document=status_document,
            lookback_days=ReflectionContextBuilder.RECENT_SELF_CONTINUITY_DAYS,
        )
        pending_soul_growth = await ReflectionContextBuilder._pending_soul_growth_snapshot(
            target_date=target_date,
            status_document=status_document,
            lookback_days=ReflectionContextBuilder.RECENT_SELF_CONTINUITY_DAYS,
        )
        pending_skill_capture = await ReflectionContextBuilder._pending_skill_capture_snapshot(
            target_date=target_date,
            status_document=status_document,
            lookback_days=ReflectionContextBuilder.RECENT_SELF_CONTINUITY_DAYS,
        )
        snapshot = ReflectionSelfContinuitySnapshot(
            recent_trait=recent_trait,
            recent_skill=recent_skill,
            pending_soul_growth=pending_soul_growth,
            pending_skill_capture=pending_skill_capture,
        )
        return snapshot if snapshot.render() else None

    @staticmethod
    async def _recent_trait_snapshot(
            *,
            target_date: date,
            soul_raw: str,
            lookback_days: int = 7,
    ) -> ReflectionRecentTraitSnapshot | None:
        latest_trait = SoulStorage.latest_evolved_trait_from_text(soul_raw or "")
        if latest_trait is None:
            return None
        state = await SoulStorage.effective_evolution_state(raw=soul_raw)
        if state.last_trait_day:
            try:
                trait_day = date.fromisoformat(state.last_trait_day)
            except ValueError:
                trait_day = None
            if trait_day is not None:
                if (target_date - trait_day).days > max(lookback_days, 0):
                    return None
                return ReflectionRecentTraitSnapshot(
                    trait=latest_trait,
                    target_date=state.last_trait_day,
                )
        return ReflectionRecentTraitSnapshot(trait=latest_trait)

    @staticmethod
    async def _recent_skill_snapshot(
            *,
            target_date: date,
            status_document: ReflectionStatusDocument,
            lookback_days: int = 7,
    ) -> ReflectionRecentSkillSnapshot | None:
        for offset in range(1, max(lookback_days, 1) + 1):
            prior_date = target_date - timedelta(days=offset)
            entry = status_document.entries.get(prior_date.isoformat())
            if entry is None or not entry.skill_updated:
                continue
            return ReflectionRecentSkillSnapshot(
                target_date=prior_date.isoformat(),
                excerpt=await ReflectionContextBuilder._reflection_note_excerpt(prior_date),
            )
        return None

    @staticmethod
    async def _pending_soul_growth_snapshot(
            *,
            target_date: date,
            status_document: ReflectionStatusDocument,
            lookback_days: int = 7,
    ) -> ReflectionPendingSoulGrowthSnapshot | None:
        for offset in range(1, max(lookback_days, 1) + 1):
            prior_date = target_date - timedelta(days=offset)
            entry = status_document.entries.get(prior_date.isoformat())
            if entry is None:
                continue
            if entry.status != "done" or not entry.diary_written or not entry.emotion_updated:
                continue
            if not (entry.memory_updated or entry.memory_reviewed):
                continue
            if entry.soul_updated or entry.soul_reviewed:
                continue
            return ReflectionPendingSoulGrowthSnapshot(
                target_date=prior_date.isoformat(),
                excerpt=await ReflectionContextBuilder._reflection_note_excerpt(prior_date),
            )
        return None

    @staticmethod
    async def _pending_skill_capture_snapshot(
            *,
            target_date: date,
            status_document: ReflectionStatusDocument,
            lookback_days: int = 7,
    ) -> ReflectionPendingSkillCaptureSnapshot | None:
        for offset in range(1, max(lookback_days, 1) + 1):
            prior_date = target_date - timedelta(days=offset)
            entry = status_document.entries.get(prior_date.isoformat())
            if entry is None:
                continue
            if entry.status != "done" or not entry.diary_written or not entry.emotion_updated:
                continue
            if not (entry.memory_updated or entry.memory_reviewed):
                continue
            if not (entry.soul_updated or entry.soul_reviewed):
                continue
            if entry.skill_updated or entry.skill_reviewed:
                continue
            return ReflectionPendingSkillCaptureSnapshot(
                target_date=prior_date.isoformat(),
                excerpt=await ReflectionContextBuilder._reflection_note_excerpt(prior_date),
            )
        return None

    @staticmethod
    async def _reflection_note_excerpt(target_date: date) -> str | None:
        note = await FileMemoryStorage.read_note(target_date)
        if not note:
            return None
        return ReflectionContextBuilder._note_excerpt(note)

    @staticmethod
    def _note_excerpt(content: str, *, max_lines: int = 3, max_chars: int = 160) -> str | None:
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
        if not kept:
            return None
        return " / ".join(kept)

    @staticmethod
    async def _private_chats(target_date: date) -> tuple[ReflectionConversationSnapshot, ...]:
        entries = await ChatLogStorage.entries_for_date(target_date)
        grouped: dict[str, list[ReflectionMessage]] = {}
        for entry in entries:
            grouped.setdefault(entry.chat_id, []).append(ReflectionMessage.from_chat_entry(entry))
        snapshots = [
            ReflectionConversationSnapshot(
                kind="private",
                chat_id=chat_id,
                messages=tuple(messages),
            )
            for chat_id, messages in sorted(grouped.items(), key=lambda item: item[0])
        ]
        return tuple(snapshots)

    @staticmethod
    async def _group_chats(target_date: date) -> tuple[ReflectionConversationSnapshot, ...]:
        entries = await GroupLogStorage.entries_for_date(target_date)
        grouped: dict[str, list[ReflectionMessage]] = {}
        for entry in entries:
            grouped.setdefault(entry.chat_id, []).append(ReflectionMessage.from_group_entry(entry))
        snapshots: list[ReflectionConversationSnapshot] = []
        for chat_id, messages in sorted(grouped.items(), key=lambda item: item[0]):
            directory_entry = await GroupLogStorage.describe(chat_id)
            snapshots.append(
                ReflectionConversationSnapshot(
                    kind="group",
                    chat_id=chat_id,
                    title=directory_entry.title if directory_entry is not None else None,
                    messages=tuple(messages),
                )
            )
        return tuple(snapshots)

    @staticmethod
    async def _private_pressure(target_date: date) -> tuple[ReflectionPrivatePressureSnapshot, ...]:
        target_date_text = target_date.isoformat()
        today_text = ReflectionStorage.today().isoformat()
        profile = await UserProfileStorage.read()
        owner_chat_id = profile.frontmatter.get("telegram_id", "").strip()
        owner_label = profile.owner_reference_text()
        chats = await ChatLogStorage.list_chats()
        snapshots: list[ReflectionPrivatePressureSnapshot] = []

        for chat in chats:
            if not ReflectionContextBuilder._should_include_private_pressure_chat(
                    chat,
                    target_date_text=target_date_text,
                    today_text=today_text,
            ):
                continue
            history = await ChatLogStorage.history(chat.chat_id, limit=12)
            if not history:
                continue

            last_entry = history[-1]
            label = owner_label if chat.chat_id == owner_chat_id else last_entry.sender_name
            elapsed = ReflectionContextBuilder._elapsed_since_chat_entry(last_entry)
            if last_entry.sender_name != "We0":
                snapshots.append(ReflectionPrivatePressureSnapshot(
                    kind="owner_thread" if chat.chat_id == owner_chat_id else "open_thread",
                    chat_id=chat.chat_id,
                    label=label,
                    preview=last_entry.text,
                    elapsed_label=elapsed,
                ))

            pending_ask_entry = PrivateThreadStateAnalyzer.latest_pending_ask(history)
            if pending_ask_entry is not None:
                snapshots.append(ReflectionPrivatePressureSnapshot(
                    kind="pending_ask",
                    chat_id=chat.chat_id,
                    label=label,
                    preview=pending_ask_entry.text,
                    elapsed_label=ReflectionContextBuilder._elapsed_since_chat_entry(pending_ask_entry),
                ))

            commitment_entry = PrivateThreadStateAnalyzer.latest_open_commitment(history)
            if commitment_entry is not None:
                snapshots.append(ReflectionPrivatePressureSnapshot(
                    kind="open_commitment",
                    chat_id=chat.chat_id,
                    label=label,
                    preview=commitment_entry.text,
                    elapsed_label=ReflectionContextBuilder._elapsed_since_chat_entry(commitment_entry),
                ))

        snapshots.sort(
            key=lambda snapshot: (
                0 if snapshot.kind == "owner_thread" else 1,
                0 if snapshot.kind == "pending_ask" else 1,
                0 if snapshot.kind == "open_commitment" else 1,
                snapshot.chat_id,
            ),
        )
        return tuple(snapshots[:6])

    @staticmethod
    def _should_include_private_pressure_chat(
            chat: ChatDirectoryEntry,
            *,
            target_date_text: str,
            today_text: str,
    ) -> bool:
        if target_date_text != today_text:
            return chat.last_date == target_date_text
        try:
            last_date = date.fromisoformat(chat.last_date)
            today = date.fromisoformat(today_text)
        except ValueError:
            return False
        return (today - last_date).days <= 3

    def _elapsed_since_chat_entry(entry: ChatLogEntry) -> str | None:
        try:
            then = datetime.fromisoformat(f"{entry.date}T{entry.time}")
        except ValueError:
            return None
        now = datetime.now().astimezone().replace(tzinfo=None)
        delta = max((now - then).total_seconds(), 0.0)
        days = int(delta // 86400)
        if days >= 1:
            return f"{days}d"
        hours = int(delta // 3600)
        minutes = int((delta % 3600) // 60)
        if hours >= 1:
            return f"{hours}h {minutes}m"
        if minutes >= 1:
            return f"{minutes}m"
        return "just now"

    @staticmethod
    def _soul_excerpt(content: str) -> str | None:
        normalized = content.strip()
        if not normalized:
            return None
        return "\n".join(normalized.splitlines()[:40]).strip() or None

    @staticmethod
    async def _travel(target_date: date) -> ReflectionTravelSnapshot | None:
        journal = await TravelStorage.read_journal(target_date)
        journal_path = await TravelStorage.find_journal_path(target_date)
        status = await TravelStorage.read_status()
        if status.traveling and status.destination:
            recent_journals = await TravelStorage.list_recent_journal_snapshots(
                destination=status.destination,
                end_date=target_date,
            )
            return ReflectionContextBuilder._traveling_snapshot(
                target_date=target_date,
                status=status,
                journal=journal,
                recent_journals=recent_journals,
            )

        history = await TravelStorage.read_history()
        recent_return = await ReflectionContextBuilder._recent_return_snapshot(
            history=history,
            journal=journal,
            target_date=target_date,
        )
        if recent_return is not None:
            return recent_return

        if not journal:
            return None
        return ReflectionTravelSnapshot(
            state="journal_only",
            journal_path=journal_path.as_posix() if journal_path is not None else None,
            journal_excerpt=ReflectionContextBuilder._travel_excerpt(journal),
            recent_journals=await ReflectionContextBuilder._travel_journal_snapshots(
                destination=None,
                end_date=target_date,
            ),
        )

    @staticmethod
    def _traveling_snapshot(
            *,
            target_date: date,
            status: TravelStatus,
            journal: str | None,
            recent_journals: tuple[TravelJournalSnapshot, ...],
    ) -> ReflectionTravelSnapshot:
        recent_events = tuple(
            ReflectionTravelEventSnapshot(day=event.day, summary=event.summary)
            for event in status.events[-3:]
        )
        return ReflectionTravelSnapshot(
            state="traveling",
            destination=status.destination,
            day=status.day,
            mood=status.mood,
            budget=status.budget,
            journal_path=TravelStorage.journal_path(target_date, status.destination).as_posix(),
            journal_excerpt=ReflectionContextBuilder._travel_excerpt(journal),
            recent_events=recent_events,
            recent_journals=tuple(
                ReflectionTravelJournalSnapshot.from_travel_journal(snapshot)
                for snapshot in recent_journals
            ),
        )

    @staticmethod
    async def _recent_return_snapshot(
            *,
            history: TravelHistory,
            journal: str | None,
            target_date: date,
    ) -> ReflectionTravelSnapshot | None:
        if not history.trips:
            return None
        last_trip = history.trips[-1]
        try:
            returned_at = datetime.fromisoformat(last_trip.returned_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        return_date = returned_at.date()
        days_since_return = (datetime.now(timezone.utc) - returned_at).days
        final_reflection_path = TravelStorage.trip_return_journal_path(last_trip)
        final_reflection_journal = journal
        if target_date != return_date:
            final_reflection_journal = await TravelStorage.read_journal(return_date)
        recent_journals = await ReflectionContextBuilder._travel_journal_snapshots(
            destination=last_trip.destination,
            end_date=min(target_date, return_date),
        )
        if days_since_return > 3 and not final_reflection_journal and not recent_journals:
            return None
        return ReflectionTravelSnapshot(
            state="recent_return",
            destination=last_trip.destination,
            trip_days=last_trip.days,
            days_since_return=days_since_return,
            last_event_summary=last_trip.events[-1].summary if last_trip.events else None,
            final_reflection_journal_path=final_reflection_path.as_posix() if final_reflection_path is not None else None,
            final_reflection_written=bool(final_reflection_journal),
            journal_excerpt=ReflectionContextBuilder._travel_excerpt(final_reflection_journal),
            recent_events=tuple(
                ReflectionTravelEventSnapshot(day=event.day, summary=event.summary)
                for event in last_trip.events[-3:]
            ),
            recent_journals=recent_journals,
        )

    @staticmethod
    def _travel_excerpt(content: str | None, *, max_chars: int = 500) -> str | None:
        if not content:
            return None
        normalized = " / ".join(line.strip() for line in content.splitlines() if line.strip())
        if not normalized:
            return None
        if len(normalized) <= max_chars:
            return normalized
        return normalized[:max_chars].rstrip() + "..."

    @staticmethod
    async def _travel_journal_snapshots(
            *,
            destination: str | None,
            end_date: date,
    ) -> tuple[ReflectionTravelJournalSnapshot, ...]:
        return tuple(
            ReflectionTravelJournalSnapshot.from_travel_journal(snapshot)
            for snapshot in await TravelStorage.list_recent_journal_snapshots(
                destination=destination,
                end_date=end_date,
            )
        )


class ReflectionService:
    """Typed runtime for We0 diary/self-reflection workflows."""

    @staticmethod
    async def context(target_date: date | str | None = None) -> ReflectionContextSnapshot:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return await ReflectionContextBuilder.build(normalized_date)

    @staticmethod
    async def status(target_date: date | str | None = None) -> ReflectionStatusSnapshot:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return (await ReflectionContextBuilder.build(normalized_date)).status

    @staticmethod
    async def show(target_date: date | str | None = None) -> str | None:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return await FileMemoryStorage.read_note(normalized_date)

    @staticmethod
    async def write(target_date: date | str | None, content: str) -> Path:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        await FileMemoryStorage.write_note(normalized_date, content)
        return FileMemoryStorage.note_path(normalized_date)

    @staticmethod
    async def close_memory(target_date: date | str | None = None) -> ReflectionStatusSnapshot:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return await ReflectionClosureService.close_memory(normalized_date)

    @staticmethod
    async def close_soul(target_date: date | str | None = None) -> ReflectionStatusSnapshot:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return await ReflectionClosureService.close_soul(normalized_date)

    @staticmethod
    async def close_skill(target_date: date | str | None = None) -> ReflectionStatusSnapshot:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        return await ReflectionClosureService.close_skill(normalized_date)

    @staticmethod
    async def one_shot(target_date: date | str | None = None) -> ReflectionOneShotPacket:
        normalized_date = ReflectionDateResolver.normalize(target_date)
        context = await ReflectionContextBuilder.build(normalized_date)
        return ReflectionOneShotPacket(
            target_date=normalized_date.isoformat(),
            note_path=FileMemoryStorage.note_path(normalized_date).as_posix(),
            context=context,
        )
