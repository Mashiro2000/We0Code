from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from we0_agent.core.session.cron import CronSession
from we0_agent.core.we0.cron.models import We0CronJob


class We0CronSchedule:
    _INTERVAL_RE = re.compile(r"^(?P<count>\d+)(?P<unit>[smhd])$", re.IGNORECASE)

    @staticmethod
    def validate(job: We0CronJob) -> None:
        match job.schedule_type:
            case "cron":
                if not CronSession.parse_cron(job.schedule):
                    raise ValueError(
                        f"invalid cron expression '{job.schedule}' (expected: M H DoM Mon DoW)"
                    )
            case "at":
                if We0CronSchedule._at_target_ms(job.schedule, created_at_ms=job.created_at) is None:
                    raise ValueError(
                        f"invalid at schedule '{job.schedule}' (expected ISO datetime or 10m/2h/1d)"
                    )
            case "every":
                if We0CronSchedule.parse_interval_ms(job.schedule) is None:
                    raise ValueError(
                        f"invalid every schedule '{job.schedule}' (expected 10m/2h/1d)"
                    )

    @staticmethod
    def next_fire_time_ms(
            job: We0CronJob,
            *,
            now_ms: float | None = None,
    ) -> float | None:
        effective_now_ms = now_ms if now_ms is not None else time.time() * 1000
        match job.schedule_type:
            case "cron":
                return We0CronSchedule._next_cron_fire_time_ms(job, now_ms=effective_now_ms)
            case "at":
                return We0CronSchedule._next_at_fire_time_ms(job, now_ms=effective_now_ms)
            case "every":
                return We0CronSchedule._next_every_fire_time_ms(job, now_ms=effective_now_ms)
        return None

    @staticmethod
    def has_missed_recurring_fire(
            job: We0CronJob,
            *,
            now_ms: float | None = None,
    ) -> bool:
        if not job.recurring or job.schedule_type not in {"cron", "every"}:
            return False
        effective_now_ms = now_ms if now_ms is not None else time.time() * 1000
        match job.schedule_type:
            case "every":
                interval_ms = We0CronSchedule.parse_interval_ms(job.schedule)
                if interval_ms is None:
                    return False
                reference = job.last_run_at if job.last_run_at is not None else job.created_at
                return (reference + interval_ms) <= effective_now_ms
            case "cron":
                reference = job.last_run_at if job.last_run_at is not None else job.created_at
                next_scheduled = CronSession.get_next_fire_time(job.schedule, reference)
                return next_scheduled is not None and next_scheduled <= effective_now_ms
        return False

    @staticmethod
    def human_schedule(job: We0CronJob) -> str:
        match job.schedule_type:
            case "cron":
                return CronSession.human_schedule(job.schedule)
            case "at":
                return f"At {job.schedule}"
            case "every":
                return f"Every {job.schedule}"
        return job.schedule

    @staticmethod
    def parse_interval_ms(value: str) -> int | None:
        match = We0CronSchedule._INTERVAL_RE.fullmatch(value.strip())
        if match is None:
            return None
        count = int(match.group("count"))
        if count <= 0:
            return None
        unit = match.group("unit").lower()
        multiplier = {
            "s": 1_000,
            "m": 60_000,
            "h": 3_600_000,
            "d": 86_400_000,
        }[unit]
        return count * multiplier

    @staticmethod
    def at_target_time_ms(job: We0CronJob) -> float | None:
        if job.schedule_type != "at":
            return None
        return We0CronSchedule._at_target_ms(job.schedule, created_at_ms=job.created_at)

    @staticmethod
    def is_past_due_at(
            job: We0CronJob,
            *,
            now_ms: float | None = None,
    ) -> bool:
        if job.schedule_type != "at" or job.last_run_at is not None:
            return False
        effective_now_ms = now_ms if now_ms is not None else time.time() * 1000
        target_ms = We0CronSchedule.at_target_time_ms(job)
        return target_ms is not None and target_ms <= effective_now_ms

    @staticmethod
    def _next_cron_fire_time_ms(
            job: We0CronJob,
            *,
            now_ms: float,
    ) -> float | None:
        if not job.recurring and job.last_run_at is not None:
            return None
        reference = max(
            now_ms,
            job.last_run_at if job.last_run_at is not None else job.created_at,
        )
        return CronSession.get_next_fire_time(job.schedule, reference)

    @staticmethod
    def _next_at_fire_time_ms(
            job: We0CronJob,
            *,
            now_ms: float,
    ) -> float | None:
        if job.last_run_at is not None:
            return None
        target_ms = We0CronSchedule.at_target_time_ms(job)
        if target_ms is None:
            return None
        return max(target_ms, now_ms)

    @staticmethod
    def _next_every_fire_time_ms(
            job: We0CronJob,
            *,
            now_ms: float,
    ) -> float | None:
        interval_ms = We0CronSchedule.parse_interval_ms(job.schedule)
        if interval_ms is None:
            return None
        reference = job.last_run_at if job.last_run_at is not None else job.created_at
        next_fire_ms = reference + interval_ms
        if next_fire_ms > now_ms:
            return next_fire_ms
        return now_ms + interval_ms

    @staticmethod
    def _at_target_ms(value: str, *, created_at_ms: float) -> float | None:
        interval_ms = We0CronSchedule.parse_interval_ms(value)
        if interval_ms is not None:
            return created_at_ms + interval_ms

        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.astimezone(timezone.utc).timestamp() * 1000
