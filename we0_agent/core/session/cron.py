"""Cron scheduling and task management."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from we0_agent.common.domain.entities.cron import CronTask

# ── Constants ──────────────────────────────────────────────────────────

RECURRING_MAX_AGE_MS = 3 * 24 * 60 * 60 * 1000  # 3 days

JITTER_RECURRING_FRAC = 0.1  # up to 10% of interval
JITTER_RECURRING_CAP_MS = 900_000  # max 15 min
JITTER_ONESHOT_MAX_MS = 90_000  # max 90s early
JITTER_ONESHOT_FLOOR_MS = 0
JITTER_ONESHOT_MINUTE_MOD = 30  # only jitter on :00 or :30

# Cron field ranges
_FIELD_RANGES = [
    (0, 59),  # minute
    (0, 23),  # hour
    (1, 31),  # day of month
    (1, 12),  # month
    (0, 6),  # day of week
]

_DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


class CronSession:
    """Cron session layer for scheduling and task management."""

    @staticmethod
    def _parse_field(field: str, lo: int, hi: int) -> Optional[List[int]]:
        """Parse a single cron field into sorted list of ints."""
        values: set[int] = set()
        for part in field.split(","):
            # */N or *
            if part == "*" or part.startswith("*/"):
                step = int(part[2:]) if part.startswith("*/") else 1
                if step < 1:
                    return None
                for i in range(lo, hi + 1, step):
                    values.add(i)
                continue

            # N-M or N-M/S
            if "-" in part:
                range_step = part.split("/")
                range_part = range_step[0]
                step = int(range_step[1]) if len(range_step) > 1 else 1
                bounds = range_part.split("-")
                if len(bounds) != 2:
                    return None
                a, b = int(bounds[0]), int(bounds[1])
                is_dow = lo == 0 and hi == 6
                upper = 7 if is_dow else hi
                if a > b or step < 1 or a < lo or b > upper:
                    return None
                for i in range(a, b + 1, step):
                    values.add(0 if is_dow and i == 7 else i)
                continue

            # single number
            if part.isdigit():
                v = int(part)
                if lo == 0 and hi == 6 and v == 7:
                    v = 0  # Sunday alias
                if v < lo or v > hi:
                    return None
                values.add(v)
                continue

            return None

        return sorted(values) if values else None

    @staticmethod
    def parse_cron(expr: str) -> Optional[Tuple[List[int], ...]]:
        """Parse 5-field cron expression.

        Returns (minute, hour, dom, month, dow) as sorted int lists, or None.
        """
        fields = expr.strip().split()
        if len(fields) != 5:
            return None
        parsed = []
        for i, field in enumerate(fields):
            lo, hi = _FIELD_RANGES[i]
            result = CronSession._parse_field(field, lo, hi)
            if result is None:
                return None
            parsed.append(result)
        return tuple(parsed)

    @staticmethod
    def next_cron_match(parsed: Tuple[List[int], ...], from_dt: datetime) -> Optional[datetime]:
        """Find next datetime matching parsed cron, scanning up to ~1 year."""
        min_set = set(parsed[0])
        hour_set = set(parsed[1])
        dom_set = set(parsed[2])
        mon_set = set(parsed[3])
        dow_set = set(parsed[4])
        all_dom = len(parsed[2]) == 31
        all_dow = len(parsed[4]) == 7

        d = from_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)

        for _ in range(527040):  # ~366 days in minutes
            month = d.month
            if month not in mon_set:
                # Skip to next month
                if month == 12:
                    d = d.replace(year=d.year + 1, month=1, day=1, hour=0, minute=0)
                else:
                    d = d.replace(month=month + 1, day=1, hour=0, minute=0)
                continue

            dom = d.day
            dow_cron = (d.weekday() + 1) % 7  # Python Mon=0 → cron Sun=0

            if all_dom and all_dow:
                day_match = True
            elif all_dom:
                day_match = dow_cron in dow_set
            elif all_dow:
                day_match = dom in dom_set
            else:
                day_match = dom in dom_set or dow_cron in dow_set

            if not day_match:
                d = (d + timedelta(days=1)).replace(hour=0, minute=0)
                continue

            if d.hour not in hour_set:
                d = (d + timedelta(hours=1)).replace(minute=0)
                continue

            if d.minute not in min_set:
                d += timedelta(minutes=1)
                continue

            return d

        return None

    @staticmethod
    def get_next_fire_time(cron_expr: str, after_ms: float) -> Optional[float]:
        """Get next fire time in ms after the given timestamp."""
        parsed = CronSession.parse_cron(cron_expr)
        if not parsed:
            return None
        from_dt = datetime.fromtimestamp(after_ms / 1000)
        result = CronSession.next_cron_match(parsed, from_dt)
        return result.timestamp() * 1000 if result else None

    @staticmethod
    def human_schedule(cron_expr: str) -> str:
        """Convert cron expression to human-readable string."""
        fields = cron_expr.strip().split()
        if len(fields) != 5:
            return cron_expr
        minute, hour, dom, month, dow = fields

        # */N * * * * → "Every N minutes"
        if minute.startswith("*/") and hour == "*" and dom == "*" and month == "*" and dow == "*":
            n = int(minute[2:])
            return "Every minute" if n == 1 else f"Every {n} minutes"

        # M * * * * → "Every hour" / "Every hour at :MM"
        if minute.isdigit() and hour == "*" and dom == "*" and month == "*" and dow == "*":
            m = int(minute)
            return "Every hour" if m == 0 else f"Every hour at :{m:02d}"

        # M */N * * * → "Every N hours"
        if minute.isdigit() and hour.startswith("*/") and dom == "*" and month == "*" and dow == "*":
            n = int(hour[2:])
            m = int(minute)
            suffix = "" if m == 0 else f" at :{m:02d}"
            return f"Every hour{suffix}" if n == 1 else f"Every {n} hours{suffix}"

        if not minute.isdigit() or not hour.isdigit():
            return cron_expr
        m, h = int(minute), int(hour)
        time_str = datetime(2000, 1, 1, h, m).strftime("%-I:%M %p")

        # M H * * * → "Every day at TIME"
        if dom == "*" and month == "*" and dow == "*":
            return f"Every day at {time_str}"

        # M H * * D → "Every DAYNAME at TIME"
        if dom == "*" and month == "*" and dow.isdigit():
            day_idx = int(dow) % 7
            return f"Every {_DAY_NAMES[day_idx]} at {time_str}"

        # M H * * 1-5 → "Weekdays at TIME"
        if dom == "*" and month == "*" and dow == "1-5":
            return f"Weekdays at {time_str}"

        return cron_expr

    @staticmethod
    def id_to_fraction(job_id: str) -> float:
        """Deterministic [0, 1) value from hex ID."""
        try:
            n = int(job_id[:8], 16) / 0x100000000
            return n if math.isfinite(n) else 0.0
        except ValueError:
            return 0.0

    @staticmethod
    def recurring_jittered_fire_time(cron_expr: str, created_at: float, job_id: str) -> Optional[float]:
        """Next fire time with deterministic jitter for recurring tasks."""
        next_fire = CronSession.get_next_fire_time(cron_expr, created_at)
        if next_fire is None:
            return None
        next_next = CronSession.get_next_fire_time(cron_expr, next_fire)
        if next_next is None:
            return next_fire
        interval = next_next - next_fire
        jitter = min(
            CronSession.id_to_fraction(job_id) * JITTER_RECURRING_FRAC * interval,
            JITTER_RECURRING_CAP_MS,
        )
        return next_fire + jitter

    @staticmethod
    def one_shot_jittered_fire_time(cron_expr: str, created_at: float, job_id: str) -> Optional[float]:
        """Next fire time with jitter for one-shot tasks (only on :00/:30)."""
        next_fire = CronSession.get_next_fire_time(cron_expr, created_at)
        if next_fire is None:
            return None
        if datetime.fromtimestamp(next_fire / 1000).minute % JITTER_ONESHOT_MINUTE_MOD != 0:
            return next_fire
        early_shift = JITTER_ONESHOT_FLOOR_MS + CronSession.id_to_fraction(job_id) * (
                    JITTER_ONESHOT_MAX_MS - JITTER_ONESHOT_FLOOR_MS)
        return max(next_fire - early_shift, created_at)

    @staticmethod
    def is_recurring_task_aged(task: CronTask, now_ms: float) -> bool:
        """True if recurring task has exceeded 3-day max age."""
        return bool(task.recurring and not task.permanent and now_ms - task.created_at >= RECURRING_MAX_AGE_MS)

    @staticmethod
    def get_missed_tasks(tasks: List[CronTask], now_ms: float) -> List[CronTask]:
        """Filter tasks whose first fire time is in the past."""
        result = []
        for t in tasks:
            fire = CronSession.get_next_fire_time(t.cron, t.created_at)
            if fire is not None and fire < now_ms:
                result.append(t)
        return result
