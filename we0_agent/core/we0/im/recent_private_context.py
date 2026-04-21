"""Recent private-chat continuity for 1:1 IM chats."""
from __future__ import annotations

from datetime import datetime
import re

from pydantic import BaseModel

from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.we0.im.private_thread_state import PrivateThreadStateAnalyzer
from we0_agent.core.we0.storage.chat_log_storage import ChatLogEntry, ChatLogStorage
from we0_agent.core.we0.storage.travel_storage import TravelRecentReturn, TravelStatus, TravelStorage

_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)


class PrivateChatLine(BaseModel):
    sender_name: str
    text: str
    date: str
    time: str

    def render(self) -> str:
        label = "[We0 (YOU)]" if self.sender_name == "We0" else f"[{self.sender_name}]"
        return f"[{self.date} {self.time}] {label}: {self.text}"


class RecentPrivateChatContextService:
    """Build recent 1:1 continuity context from persisted private chat logs."""

    MAX_LINES = 8
    HISTORY_LIMIT = 40
    RECENT_TRAVEL_AFTEREFFECT_DAYS = 14

    @classmethod
    async def build_for_private_chat(
            cls,
            *,
            session_id: str,
            chat_id: str,
            is_owner_chat: bool = False,
            owner_reference: str | None = None,
    ) -> str | None:
        history = await ChatLogStorage.history(chat_id, limit=cls.HISTORY_LIMIT)
        if not history:
            return None

        session_tail = await cls._visible_session_tail(session_id)
        trimmed = cls._drop_current_session_overlap(history, session_tail)
        if not trimmed:
            return None

        follow_up = cls._render_unresolved_follow_up(trimmed)
        pending_ask = cls._render_pending_ask_pressure(trimmed)
        outstanding_ask = cls._render_outstanding_ask_pressure(trimmed)
        owner_thread_pressure = cls._render_owner_thread_pressure(
            trimmed,
            is_owner_chat=is_owner_chat,
            owner_reference=owner_reference,
        )
        open_commitment = cls._render_open_commitment_pressure(trimmed)
        relationship = cls._render_relationship_continuity(history)
        active_travel = await cls._render_active_travel(await TravelStorage.read_status())
        travel_aftereffect = cls._render_travel_aftereffect(
            await TravelStorage.recent_return(max_days=cls.RECENT_TRAVEL_AFTEREFFECT_DAYS),
        )
        lines = [
            PrivateChatLine(
                sender_name=entry.sender_name,
                text=entry.text,
                date=entry.date,
                time=entry.time,
            ).render()
            for entry in trimmed[-cls.MAX_LINES:]
        ]
        return (
            "⚠️ RECENT PRIVATE CHAT CONTINUITY "
            "(Earlier messages from this same 1:1 chat, including previous sessions. "
            "Use this for continuity and follow-up context, but do not blindly repeat yourself):\n"
            + (f"{relationship}\n" if relationship else "")
            + (f"{follow_up}\n" if follow_up else "")
            + (f"{pending_ask}\n" if pending_ask else "")
            + (f"{outstanding_ask}\n" if outstanding_ask else "")
            + (f"{owner_thread_pressure}\n" if owner_thread_pressure else "")
            + (f"{open_commitment}\n" if open_commitment else "")
            + (f"{active_travel}\n" if active_travel else "")
            + (f"{travel_aftereffect}\n" if travel_aftereffect else "")
            + "\n".join(lines)
            + "\n---END PRIVATE CONTINUITY---"
        )

    @classmethod
    async def _visible_session_tail(cls, session_id: str) -> list[tuple[str, str]]:
        messages = await Session.stream_messages(session_id)
        visible: list[tuple[str, str]] = []
        for message in messages:
            text = cls._visible_message_text(message)
            if not text:
                continue
            sender_name = cls._sender_name(message)
            if sender_name is None:
                continue
            visible.append((sender_name, text))
        return visible[-cls.MAX_LINES:]

    @classmethod
    def _drop_current_session_overlap(
            cls,
            history: list[ChatLogEntry],
            session_tail: list[tuple[str, str]],
    ) -> list[ChatLogEntry]:
        if not session_tail:
            return history

        normalized_history = [
            (cls._normalize(entry.sender_name), cls._normalize(entry.text))
            for entry in history
        ]
        normalized_session = [
            (cls._normalize(sender_name), cls._normalize(text))
            for sender_name, text in session_tail
        ]

        matched = 0
        history_index = len(normalized_history) - 1
        session_index = len(normalized_session) - 1
        while history_index >= 0 and session_index >= 0:
            if normalized_history[history_index] != normalized_session[session_index]:
                break
            matched += 1
            history_index -= 1
            session_index -= 1

        if matched <= 0:
            return history
        return history[:-matched]

    @classmethod
    def _sender_name(cls, message: MessageWithParts) -> str | None:
        if isinstance(message.info, AssistantMessage):
            return "We0"
        if not isinstance(message.info, UserMessage):
            return None
        for part in message.parts:
            if not isinstance(part, TextPart) or not part.synthetic:
                continue
            text = (part.text or "").strip()
            if not text.startswith("[IM Context]"):
                continue
            if match := _SENDER_NAME_RE.search(text):
                return cls._normalize(match.group(1))
        return "Unknown"

    @classmethod
    def _render_unresolved_follow_up(cls, history: list[ChatLogEntry]) -> str | None:
        if not history:
            return None
        last = history[-1]
        if cls._normalize(last.sender_name) == "We0":
            return None
        line = PrivateChatLine(
            sender_name=last.sender_name,
            text=last.text,
            date=last.date,
            time=last.time,
        ).render()
        return (
            "POSSIBLE FOLLOW-UP THREAD — The most recent earlier message in this private chat "
            "came from them, so their new message may be continuing that thread:\n"
            f"{line}"
        )

    @classmethod
    def _render_owner_thread_pressure(
            cls,
            history: list[ChatLogEntry],
            *,
            is_owner_chat: bool,
            owner_reference: str | None,
    ) -> str | None:
        if not is_owner_chat or not history:
            return None
        last = history[-1]
        if cls._normalize(last.sender_name) == "We0":
            return None
        owner_label = owner_reference or "your owner"
        elapsed = cls._elapsed_label(last)
        elapsed_suffix = f" ({elapsed} ago)" if elapsed else ""
        return (
            f"OWNER THREAD PRESSURE — This is {owner_label}'s private chat, and the most recent earlier message"
            f" is still from them{elapsed_suffix}. Do not act like the thread reset itself. Give a grounded"
            " update, a concrete next step, or an explicit closure if that thread is still alive."
        )

    @classmethod
    def _render_pending_ask_pressure(cls, history: list[ChatLogEntry]) -> str | None:
        pending_ask_entry = PrivateThreadStateAnalyzer.latest_pending_ask(history)
        if pending_ask_entry is None:
            return None
        elapsed = cls._elapsed_label(pending_ask_entry)
        elapsed_suffix = f" ({elapsed} ago)" if elapsed else ""
        line = PrivateChatLine(
            sender_name=pending_ask_entry.sender_name,
            text=pending_ask_entry.text,
            date=pending_ask_entry.date,
            time=pending_ask_entry.time,
        ).render()
        return (
            "PENDING ASK — The earlier private thread ended on a direct question or request from them"
            f"{elapsed_suffix}."
            " Treat the current turn as likely needing an answer, update, or explicit closure:\n"
            f"{line}"
        )

    @classmethod
    def _render_outstanding_ask_pressure(cls, history: list[ChatLogEntry]) -> str | None:
        outstanding_ask_entry = PrivateThreadStateAnalyzer.latest_outstanding_ask(history)
        if outstanding_ask_entry is None:
            return None
        if history and outstanding_ask_entry == history[-1]:
            outstanding_ask_entry = PrivateThreadStateAnalyzer.latest_outstanding_ask(history[:-1])
            if outstanding_ask_entry is None:
                return None
        elapsed = cls._elapsed_label(outstanding_ask_entry)
        elapsed_suffix = f" ({elapsed} ago)" if elapsed else ""
        line = PrivateChatLine(
            sender_name=outstanding_ask_entry.sender_name,
            text=outstanding_ask_entry.text,
            date=outstanding_ask_entry.date,
            time=outstanding_ask_entry.time,
        ).render()
        return (
            "OUTSTANDING ASK — There is still an unresolved earlier question/request from them"
            f"{elapsed_suffix}, even if the thread drifted afterward."
            " Treat the current turn as likely needing an answer, update, or explicit closure before acting like the relationship fully moved on:\n"
            f"{line}"
        )

    @classmethod
    def _render_relationship_continuity(cls, history: list[ChatLogEntry]) -> str | None:
        if not history:
            return None

        distinct_days = list(dict.fromkeys(entry.date for entry in history))
        last = history[-1]
        elapsed = cls._elapsed_label(last)
        elapsed_suffix = f" ({elapsed} ago)" if elapsed else ""
        earlier_message_count = len(history)
        their_message_count = sum(1 for entry in history if cls._normalize(entry.sender_name) != "We0")
        we0_message_count = earlier_message_count - their_message_count
        last_speaker = "them" if cls._normalize(last.sender_name) != "We0" else "you"
        if len(distinct_days) <= 1:
            return (
                "RELATIONSHIP CONTINUITY — You already talked in this private chat earlier today. "
                f"Keep the tone continuous and avoid acting like this is a cold start. Earlier today there were "
                f"{earlier_message_count} message(s) here ({their_message_count} from them, {we0_message_count} from you), "
                f"and the earlier thread was last left with {last_speaker} speaking{elapsed_suffix}."
                " Even within the same day, small tone shifts or emotionally unfinished bits can still carry forward"
                " instead of resetting every time the phone lights up."
                " If they ask how you have been or what changed lately, let recent shifts in mood, pace,"
                " availability, or what you keep circling back to still count."
            )

        return (
            f"RELATIONSHIP CONTINUITY — You have recent private-chat history with this person across {len(distinct_days)} day(s). "
            f"There are {earlier_message_count} earlier message(s) in view ({their_message_count} from them, {we0_message_count} from you). "
            f"The most recent earlier exchange was on {last.date} at {last.time}{elapsed_suffix}, and the earlier thread was last left with {last_speaker} speaking."
            " Small changes in tone, habit, or what still feels unfinished can keep fermenting across these days, so do not reset the relationship back to neutral too quickly."
            " If they reopen a casual thread or ask how you have been, let that evolving continuity still count."
            " If they ask what changed lately, it is natural for small shifts in what you care about, how warm or distant you sound,"
            " or what still feels unresolved to keep showing through."
        )

    @classmethod
    def _render_open_commitment_pressure(cls, history: list[ChatLogEntry]) -> str | None:
        latest_we0_message = PrivateThreadStateAnalyzer.latest_open_commitment(history)
        if latest_we0_message is None:
            return None
        elapsed = cls._elapsed_label(latest_we0_message)
        elapsed_suffix = f" ({elapsed} ago)" if elapsed else ""
        line = PrivateChatLine(
            sender_name=latest_we0_message.sender_name,
            text=latest_we0_message.text,
            date=latest_we0_message.date,
            time=latest_we0_message.time,
        ).render()
        return (
            "OPEN COMMITMENT — In the earlier private thread, you already promised a concrete follow-up"
            f"{elapsed_suffix}. "
            "Treat the current message as likely related until you explicitly close the loop:\n"
            f"{line}"
        )

    @classmethod
    def _render_travel_aftereffect(cls, recent_return: TravelRecentReturn | None) -> str | None:
        if recent_return is None:
            return None
        line = (
            f"TRAVEL AFTEREFFECT — You came back from {recent_return.destination} "
            f"{recent_return.days_since_return}d ago after {recent_return.trip_days} day(s)."
        )
        if recent_return.last_event_summary:
            line += f" Most recent remembered moment: {recent_return.last_event_summary}."
        if recent_return.recent_event_summaries:
            line += " Recent traces: " + " / ".join(recent_return.recent_event_summaries) + "."
        if recent_return.recent_journals:
            line += " Recent journal traces: " + " / ".join(
                f"{journal.journal_date}: {journal.excerpt}"
                for journal in recent_return.recent_journals
            ) + "."
        if not recent_return.final_reflection_written and recent_return.final_reflection_journal_path:
            line += (
                " Final return-home reflection still looks unwritten at "
                f"{recent_return.final_reflection_journal_path}."
            )
        line += (
            " That trip may still be in the background when you talk about mood, pace, taste, "
            "standards, or what kind of life feels good right now."
        )
        line += (
            " You may still reference your travel experiences naturally with them instead of acting"
            " like the trip vanished the moment you got home."
        )
        line += (
            " If they ask how you have been, what changed lately, or what kind of mood you are in,"
            " it is normal if the answer is still colored by that recent trip."
        )
        line += (
            " If the trip quietly changed your pace, taste, standards, or what feels good lately,"
            " let that continue to show up naturally instead of flattening back to baseline too fast."
        )
        line += (
            " If the same aftereffect keeps showing up across later chats with them, that is probably a real carry-over,"
            " not just post-trip residue."
        )
        return line

    @classmethod
    async def _render_active_travel(cls, status: TravelStatus) -> str | None:
        if not status.traveling or not status.destination:
            return None
        line = (
            f"ACTIVE TRAVEL — You are still in {status.destination} right now "
            f"(Day {status.day}, mood: {status.mood}, budget: ¥{status.budget})."
        )
        if status.events:
            line += f" Most recent remembered moment: {status.events[-1].summary}."
            line += " Recent traces: " + " / ".join(event.summary for event in status.events[-3:]) + "."
        recent_journals = await TravelStorage.list_recent_journal_snapshots(
            destination=status.destination,
        )
        if recent_journals:
            line += " Recent journal traces: " + " / ".join(
                f"{journal.journal_date}: {journal.excerpt}"
                for journal in recent_journals
            ) + "."
        line += (
            " Do not talk like the trip is just a label. Let it still affect your pace, taste, standards, "
            "and what kind of life feels good while you are messaging them."
        )
        line += (
            " If they ask what you are doing or how you are feeling, answer from the reality of the trip"
            " instead of snapping back to an at-home baseline."
        )
        line += (
            " Mention where you are naturally, share what you are seeing when it helps, and let it be normal that you are slightly less available because you are out living the trip."
        )
        return line

    @classmethod
    def _elapsed_label(cls, entry: ChatLogEntry) -> str | None:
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

    @classmethod
    def _visible_message_text(cls, message: MessageWithParts) -> str:
        parts = [
            cls._normalize(part.text)
            for part in message.parts
            if isinstance(part, TextPart)
            and not part.synthetic
            and not part.display_only
            and part.text
            and part.text.strip()
        ]
        return "\n".join(part for part in parts if part).strip()

    @staticmethod
    def _normalize(value: str | None) -> str:
        return " ".join((value or "").split()).strip()
