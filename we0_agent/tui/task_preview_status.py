from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence


TaskPreviewVariant = Literal["pending", "blocked", "running", "completed"]


@dataclass(frozen=True, slots=True)
class TaskPreviewPresentation:
    symbol: str
    variant: TaskPreviewVariant


class TaskPreviewStatusFormatter:
    _COMPLETED = TaskPreviewPresentation("✔", "completed")
    _RUNNING = TaskPreviewPresentation("■", "running")
    _PENDING = TaskPreviewPresentation("□", "pending")
    _BLOCKED = TaskPreviewPresentation("□", "blocked")

    @staticmethod
    def presentation(
            *,
            status: str,
            blocked_by: Sequence[str] = (),
    ) -> TaskPreviewPresentation:
        if status == "completed":
            return TaskPreviewStatusFormatter._COMPLETED
        if status == "in_progress":
            return TaskPreviewStatusFormatter._RUNNING
        if TaskPreviewStatusFormatter.is_blocked(status=status, blocked_by=blocked_by):
            return TaskPreviewStatusFormatter._BLOCKED
        return TaskPreviewStatusFormatter._PENDING

    @staticmethod
    def is_blocked(
            *,
            status: str,
            blocked_by: Sequence[str] = (),
    ) -> bool:
        return status != "completed" and bool(TaskPreviewStatusFormatter._normalized_ids(blocked_by))

    @staticmethod
    def detail_text(
            *,
            blocked_by: Sequence[str] = (),
            blocks: Sequence[str] = (),
    ) -> str:
        details: list[str] = []
        blockers = TaskPreviewStatusFormatter._normalized_ids(blocked_by)
        if blockers:
            details.append(
                "blocked by " + ", ".join(f"#{task_id}" for task_id in blockers)
            )
        blocked_tasks = TaskPreviewStatusFormatter._normalized_ids(blocks)
        if blocked_tasks:
            details.append(
                "blocks " + ", ".join(f"#{task_id}" for task_id in blocked_tasks)
            )
        return " · ".join(details)

    @staticmethod
    def sort_key(
            *,
            task_id: str,
            status: str,
            blocked_by: Sequence[str] = (),
    ) -> tuple[int, int, str]:
        if status == "in_progress":
            priority = 0
        elif status == "pending" and not TaskPreviewStatusFormatter.is_blocked(
                status=status,
                blocked_by=blocked_by,
        ):
            priority = 1
        elif TaskPreviewStatusFormatter.is_blocked(status=status, blocked_by=blocked_by):
            priority = 2
        elif status == "completed":
            priority = 3
        else:
            priority = 4
        numeric_id, stable_id = TaskPreviewStatusFormatter.task_id_key(task_id)
        return priority, numeric_id, stable_id

    @staticmethod
    def task_id_key(task_id: str) -> tuple[int, str]:
        value = (task_id or "").strip()
        try:
            return int(value), value
        except (TypeError, ValueError):
            return 10 ** 9, value

    @staticmethod
    def _normalized_ids(task_ids: Sequence[str]) -> tuple[str, ...]:
        normalized = {
            str(task_id).strip()
            for task_id in task_ids
            if str(task_id).strip()
        }
        return tuple(
            sorted(
                normalized,
                key=TaskPreviewStatusFormatter.task_id_key,
            )
        )
