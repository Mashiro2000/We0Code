"""Travel CLI commands."""

from __future__ import annotations

from datetime import date, datetime

import click
from pydantic import BaseModel, ConfigDict

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime
from we0_agent.core.we0.storage.travel_storage import (
    TravelJournalSnapshot,
    TravelRecentReturn,
    TravelStatus,
    TravelStorage,
)


class TravelHistoryCliEntry(BaseModel):
    model_config = ConfigDict()

    destination: str
    days: int
    departed_at: str
    returned_at: str
    event_count: int
    last_event: str | None = None
    recent_event_summaries: tuple[str, ...] = ()
    recent_journals: tuple[TravelJournalSnapshot, ...] = ()


class TravelCliFormatter:
    @staticmethod
    def current_date() -> date:
        return date.today()

    @staticmethod
    def _journal_path_value(
            destination: str | None,
            *,
            journal_date: date | None = None,
    ) -> str:
        normalized_destination = (destination or "").strip()
        if not normalized_destination:
            return "(none)"
        resolved_date = journal_date or TravelCliFormatter.current_date()
        return TravelStorage.journal_path(
            resolved_date,
            normalized_destination,
        ).as_posix()

    @staticmethod
    def _recent_journal_trace_value(recent_journals: tuple[TravelJournalSnapshot, ...]) -> str:
        if not recent_journals:
            return "(none)"
        return " / ".join(
            f"{journal.journal_date}: {journal.excerpt}"
            for journal in recent_journals
        )

    @staticmethod
    def _recent_event_trace_value(recent_event_summaries: tuple[str, ...]) -> str:
        if not recent_event_summaries:
            return "(none)"
        kept = tuple(summary for summary in recent_event_summaries if summary.strip())
        if not kept:
            return "(none)"
        return " / ".join(kept)

    @staticmethod
    def _traveling_growth_question() -> str:
        return (
            "what is this place changing in your taste, pace, standards, worldview, or sense of a good life, "
            "and is it leaving a new interest or opinion behind?"
        )

    @staticmethod
    def _recent_return_growth_question() -> str:
        return (
            "what durable aftereffect did that trip leave in your taste, pace, standards, worldview, or sense of a good life, "
            "and did it leave a new interest or opinion behind?"
        )

    @staticmethod
    def _traveling_next_step() -> str:
        return (
            'research something real nearby, record one concrete moment with `we0 travel event "..."`, '
            'write the travel diary, then ask what this place is changing in you and whether it is leaving a new interest or opinion behind'
        )

    @staticmethod
    def _recent_return_next_step() -> str:
        return (
            'write the final reflection if you have not yet, then distill the durable aftereffect '
            'into diary / `we0 memory add "Travel insight: ..."` / `we0 soul append-trait "..."`, especially if the trip left a new interest, opinion, or subtle personality shift; personality evolves slowly, so keep at most one small durable trait'
        )

    @staticmethod
    def history_text(
            *,
            trips: list[TravelHistoryCliEntry],
            recent_return: TravelRecentReturn | None,
    ) -> str:
        if not trips:
            return "(empty)"

        lines: list[str] = []
        for trip in trips:
            line = (
                f"{trip.destination} days={trip.days} departed_at={trip.departed_at} "
                f"returned_at={trip.returned_at} events={trip.event_count}"
            )
            if trip.last_event:
                line += f" last_event={trip.last_event}"
            if trip.recent_event_summaries:
                line += " recent_events=" + TravelCliFormatter._recent_event_trace_value(
                    trip.recent_event_summaries,
                )
            if trip.recent_journals:
                line += " recent_journals=" + TravelCliFormatter._recent_journal_trace_value(
                    trip.recent_journals,
                )
            lines.append(line)
        if recent_return is not None:
            lines.append(
                "recent_return_next_step="
                "write the final reflection, then keep the durable aftereffect as diary / memory / soul growth, especially if the trip left a new interest or opinion; personality evolves slowly, so keep at most one small durable trait"
            )
            lines.append(
                "recent_return_journal_path="
                + TravelCliFormatter._journal_path_value(recent_return.destination)
            )
            lines.append(
                "recent_return_event_traces="
                + TravelCliFormatter._recent_event_trace_value(recent_return.recent_event_summaries)
            )
            lines.append(
                "recent_return_growth_question="
                + TravelCliFormatter._recent_return_growth_question()
            )
            lines.append(
                "recent_return_journal_traces="
                + TravelCliFormatter._recent_journal_trace_value(recent_return.recent_journals)
            )
        return "\n".join(lines)

    @staticmethod
    def status_text(
            *,
            status: TravelStatus,
            recent_return: TravelRecentReturn | None,
            recent_journals: tuple[TravelJournalSnapshot, ...] = (),
    ) -> str:
        lines: list[tuple[str, object]] = [
            ("traveling", str(status.traveling).lower()),
            ("destination", status.destination or "(none)"),
            ("day", status.day),
            ("budget", status.budget),
            ("mood", status.mood),
            ("departed_at", status.departed_at or "(none)"),
            ("events", len(status.events)),
            ("last_event", status.events[-1].summary if status.events else "(none)"),
        ]
        if recent_return is not None:
            lines.extend([
                ("recent_return_destination", recent_return.destination),
                ("recent_return_days_ago", recent_return.days_since_return),
                ("recent_return_trip_days", recent_return.trip_days),
                ("recent_return_event_count", recent_return.event_count),
                ("recent_return_last_event", recent_return.last_event_summary or "(none)"),
                ("final_reflection_written", str(recent_return.final_reflection_written).lower()),
                (
                    "final_reflection_journal_path",
                    recent_return.final_reflection_journal_path
                    or TravelCliFormatter._journal_path_value(recent_return.destination),
                ),
                (
                    "recent_return_event_traces",
                    TravelCliFormatter._recent_event_trace_value(
                        recent_return.recent_event_summaries,
                    ),
                ),
                (
                    "recent_return_journal_traces",
                    TravelCliFormatter._recent_journal_trace_value(recent_return.recent_journals),
                ),
            ])
        else:
            lines.extend([
                ("recent_return_destination", "(none)"),
                ("recent_return_days_ago", "(none)"),
                ("recent_return_trip_days", "(none)"),
                ("recent_return_event_count", "(none)"),
                ("recent_return_last_event", "(none)"),
                ("final_reflection_journal_path", "(none)"),
                ("recent_return_event_traces", "(none)"),
                ("recent_return_journal_traces", "(none)"),
            ])
        if status.traveling and status.destination:
            lines.append((
                "current_journal_path",
                TravelCliFormatter._journal_path_value(status.destination),
            ))
            lines.append((
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    tuple(event.summary for event in status.events[-3:]),
                ),
            ))
        else:
            lines.append(("current_journal_path", "(none)"))
            lines.append(("recent_event_traces", "(none)"))
        if recent_journals:
            lines.append((
                "recent_journal_traces",
                TravelCliFormatter._recent_journal_trace_value(
                    recent_journals,
                ),
            ))
        lines.append(("next_step", TravelCliFormatter._status_next_step(
            status=status,
            recent_return=recent_return,
        )))
        lines.append(("growth_question", TravelCliFormatter._status_growth_question(
            status=status,
            recent_return=recent_return,
        )))
        return We0CliRuntime.format_lines(lines)

    @staticmethod
    def trip_started_text(status: TravelStatus) -> str:
        return We0CliRuntime.format_lines([
            ("traveling", str(status.traveling).lower()),
            ("destination", status.destination or "(none)"),
            ("day", status.day),
            ("budget", status.budget),
            ("mood", status.mood),
            ("journal_path", TravelCliFormatter._journal_path_value(status.destination)),
            (
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    tuple(event.summary for event in status.events[-3:]),
                ),
            ),
            ("next_step", TravelCliFormatter._traveling_next_step()),
            ("growth_question", TravelCliFormatter._traveling_growth_question()),
        ])

    @staticmethod
    def event_recorded_text(status: TravelStatus) -> str:
        last_event = status.events[-1].summary if status.events else "(none)"
        return We0CliRuntime.format_lines([
            ("destination", status.destination or "(none)"),
            ("day", status.day),
            ("mood", status.mood),
            ("events", len(status.events)),
            ("last_event", last_event),
            ("journal_path", TravelCliFormatter._journal_path_value(status.destination)),
            (
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    tuple(event.summary for event in status.events[-3:]),
                ),
            ),
            ("next_step", "write the travel diary while this moment is fresh, then ask what it changed in you and whether it sparked a new interest or opinion"),
            ("growth_question", TravelCliFormatter._traveling_growth_question()),
        ])

    @staticmethod
    def day_advanced_text(status: TravelStatus) -> str:
        return We0CliRuntime.format_lines([
            ("destination", status.destination or "(none)"),
            ("day", status.day),
            ("budget", status.budget),
            ("mood", status.mood),
            ("events", len(status.events)),
            ("journal_path", TravelCliFormatter._journal_path_value(status.destination)),
            (
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    tuple(event.summary for event in status.events[-3:]),
                ),
            ),
            ("next_step", TravelCliFormatter._traveling_next_step()),
            ("growth_question", TravelCliFormatter._traveling_growth_question()),
        ])

    @staticmethod
    def mood_updated_text(status: TravelStatus) -> str:
        return We0CliRuntime.format_lines([
            ("destination", status.destination or "(none)"),
            ("day", status.day),
            ("mood", status.mood),
            ("journal_path", TravelCliFormatter._journal_path_value(status.destination)),
            (
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    tuple(event.summary for event in status.events[-3:]),
                ),
            ),
            ("next_step", "write the travel diary in this mood, then check whether the place changed your pace, standards, worldview, or left a new interest or opinion behind"),
            ("growth_question", TravelCliFormatter._traveling_growth_question()),
        ])

    @staticmethod
    def returned_home_text(recent_return: TravelRecentReturn) -> str:
        return We0CliRuntime.format_lines([
            ("returned_from", recent_return.destination),
            ("trip_days", recent_return.trip_days),
            ("event_count", recent_return.event_count),
            ("last_event", recent_return.last_event_summary or "(none)"),
            ("days_since_return", recent_return.days_since_return),
            ("final_reflection_written", str(recent_return.final_reflection_written).lower()),
            (
                "final_reflection_journal_path",
                recent_return.final_reflection_journal_path
                or TravelCliFormatter._journal_path_value(recent_return.destination),
            ),
            (
                "recent_event_traces",
                TravelCliFormatter._recent_event_trace_value(
                    recent_return.recent_event_summaries,
                ),
            ),
            (
                "recent_journal_traces",
                TravelCliFormatter._recent_journal_trace_value(recent_return.recent_journals),
            ),
            ("next_step", 'write a final reflection in today\'s travel diary, then keep the durable aftereffect with `we0 memory add "Travel insight: ..."` / `we0 soul append-trait "..."` if it really became a new interest, opinion, or personality shift'),
            ("evolution_rule", "personality evolves slowly, so keep at most one small durable trait if the shift is real"),
            ("growth_question", TravelCliFormatter._recent_return_growth_question()),
        ])

    @staticmethod
    def _status_next_step(
            *,
            status: TravelStatus,
            recent_return: TravelRecentReturn | None,
    ) -> str:
        if status.traveling and status.destination:
            return TravelCliFormatter._traveling_next_step()
        if recent_return is not None:
            return TravelCliFormatter._recent_return_next_step()
        return "(none)"

    @staticmethod
    def _status_growth_question(
            *,
            status: TravelStatus,
            recent_return: TravelRecentReturn | None,
    ) -> str:
        if status.traveling and status.destination:
            return TravelCliFormatter._traveling_growth_question()
        if recent_return is not None:
            return TravelCliFormatter._recent_return_growth_question()
        return "(none)"


@click.group()
def travel() -> None:
    """Manage We0 travel state."""


@travel.command("status")
@we0_async_command()
async def travel_status() -> str:
    """Show current travel status."""
    status = await TravelStorage.read_status()
    recent_return = None if status.traveling else await TravelStorage.recent_return()
    recent_journals = ()
    if status.traveling and status.destination:
        recent_journals = await TravelStorage.list_recent_journal_snapshots(
            destination=status.destination,
        )
    return TravelCliFormatter.status_text(
        status=status,
        recent_return=recent_return,
        recent_journals=recent_journals,
    )


@travel.command("go")
@we0_async_command()
@click.argument("destination")
@click.option("--budget", default=5000, type=int, show_default=True)
async def travel_go(destination: str, budget: int) -> str:
    """Start a new trip."""
    status = await TravelStorage.go(destination, budget)
    return TravelCliFormatter.trip_started_text(status)


@travel.command("event")
@we0_async_command()
@click.argument("summary")
async def travel_event(summary: str) -> str:
    """Append a travel event."""
    status = await TravelStorage.add_event(summary)
    return TravelCliFormatter.event_recorded_text(status)


@travel.command("advance")
@we0_async_command()
async def travel_advance() -> str:
    """Advance travel to the next day."""
    status = await TravelStorage.advance_day()
    return TravelCliFormatter.day_advanced_text(status)


@travel.command("mood")
@we0_async_command()
@click.argument("mood")
async def travel_mood(mood: str) -> str:
    """Update the current travel mood."""
    status = await TravelStorage.set_mood(mood)
    return TravelCliFormatter.mood_updated_text(status)


@travel.command("history")
@we0_async_command()
async def travel_history() -> str:
    """Show past trips."""
    history = await TravelStorage.read_history()
    recent_return = await TravelStorage.recent_return()
    return TravelCliFormatter.history_text(
        trips=[
            TravelHistoryCliEntry(
                destination=trip.destination,
                days=trip.days,
                departed_at=trip.departed_at,
                returned_at=trip.returned_at,
                event_count=len(trip.events),
                last_event=trip.events[-1].summary if trip.events else None,
                recent_event_summaries=tuple(event.summary for event in trip.events[-3:]),
                recent_journals=await TravelStorage.list_recent_journal_snapshots(
                    destination=trip.destination,
                    end_date=_returned_at_date(trip.returned_at),
                ),
            )
            for trip in history.trips
        ],
        recent_return=recent_return,
    )


@travel.command("journal")
@we0_async_command()
@click.argument("target_date", required=False)
async def travel_journal(target_date: str | None) -> str:
    """Show one travel diary entry by date."""
    journal_date = date.fromisoformat(target_date) if target_date else date.today()
    journal = await TravelStorage.read_journal(journal_date)
    if journal is None:
        raise click.ClickException(f"travel journal not found: {journal_date.isoformat()}")
    return journal


@travel.command("home")
@we0_async_command()
async def travel_home() -> str:
    """Finish the current trip."""
    trip = await TravelStorage.go_home()
    recent_return = TravelRecentReturn(
        destination=trip.destination,
        trip_days=trip.days,
        days_since_return=0,
        event_count=len(trip.events),
        returned_at=trip.returned_at,
        last_event_summary=trip.events[-1].summary if trip.events else None,
        recent_event_summaries=tuple(event.summary for event in trip.events[-3:]),
        recent_journals=await TravelStorage.list_recent_journal_snapshots(
            destination=trip.destination,
            end_date=_returned_at_date(trip.returned_at),
        ),
    )
    return TravelCliFormatter.returned_home_text(recent_return)


def _returned_at_date(returned_at: str) -> date | None:
    if not returned_at.strip():
        return None
    try:
        return datetime.fromisoformat(returned_at.replace("Z", "+00:00")).date()
    except ValueError:
        return None
