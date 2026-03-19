from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.core.session.task import TaskSession
from we0_agent.core.team.teammate_manager import teammate_manager

SessionTaskTone = Literal["running", "open", "blocked", "running_blocked", "completed"]
TaskListProvider = Callable[[str], Awaitable[list[TaskV2]]]


@dataclass(frozen=True, slots=True)
class SessionTaskSummaryItem:
    id: str
    subject: str
    status: str
    owner: str | None
    blocked_by: tuple[str, ...]
    blocks: tuple[str, ...]

    @property
    def tone(self) -> SessionTaskTone:
        if self.status == "completed":
            return "completed"
        if self.status == "in_progress":
            return "running_blocked" if self.blocked_by else "running"
        return "blocked" if self.blocked_by else "open"

    @property
    def symbol(self) -> str:
        return {
            "running": "◼",
            "running_blocked": "◼",
            "open": "◻",
            "blocked": "◻",
            "completed": "✔",
        }[self.tone]

    @property
    def detail_text(self) -> str:
        if self.blocked_by:
            blockers = ", ".join(f"#{task_id}" for task_id in self.blocked_by)
            return f"blocked by {blockers}"
        if self.owner and self.status != "completed":
            return f"owner: {self.owner}"
        if self.status == "completed" and self.blocks:
            unblocked = ", ".join(f"#{task_id}" for task_id in self.blocks)
            return f"unblocked {unblocked}"
        return ""

    @property
    def sort_index(self) -> tuple[int, int, str]:
        order = {
            "running": 0,
            "running_blocked": 1,
            "open": 2,
            "blocked": 3,
            "completed": 4,
        }
        return (order[self.tone], _task_id_key(self.id), self.id)


@dataclass(frozen=True, slots=True)
class SessionTaskSummarySnapshot:
    session_id: str = ""
    items: tuple[SessionTaskSummaryItem, ...] = ()

    @property
    def total_count(self) -> int:
        return len(self.items)

    @property
    def open_count(self) -> int:
        return sum(1 for item in self.items if item.status == "pending")

    @property
    def in_progress_count(self) -> int:
        return sum(1 for item in self.items if item.status == "in_progress")

    @property
    def completed_count(self) -> int:
        return sum(1 for item in self.items if item.status == "completed")

    @property
    def has_session(self) -> bool:
        return bool(self.session_id)

    def visible_items(self, *, limit: int) -> tuple[SessionTaskSummaryItem, ...]:
        if limit <= 0:
            return ()
        return self.items[:limit]


class SessionTaskSummaryStore:
    def __init__(
            self,
            *,
            list_tasks: TaskListProvider | None = None,
    ) -> None:
        self._list_tasks = list_tasks or TaskSession.list_all
        self._snapshot = SessionTaskSummarySnapshot()

    @property
    def snapshot(self) -> SessionTaskSummarySnapshot:
        return self._snapshot

    async def refresh(self, session_id: str | None) -> SessionTaskSummarySnapshot:
        current_session_id = (session_id or "").strip()
        if not current_session_id:
            self._snapshot = SessionTaskSummarySnapshot()
            return self._snapshot

        list_id = teammate_manager.team_name_for_session(current_session_id) or current_session_id
        try:
            tasks = await self._list_tasks(list_id)
        except Exception:
            logger.exception("[ui] failed to refresh session task summary")
            if self._snapshot.session_id != list_id:
                self._snapshot = SessionTaskSummarySnapshot(session_id=list_id)
            return self._snapshot

        self._snapshot = build_session_task_summary(list_id, tasks)
        return self._snapshot


def build_session_task_summary(
        session_id: str,
        tasks: list[TaskV2],
) -> SessionTaskSummarySnapshot:
    items = [
        SessionTaskSummaryItem(
            id=task.id,
            subject=task.subject.strip() or f"Task #{task.id}",
            status=task.status,
            owner=(task.owner or "").strip() or None,
            blocked_by=tuple(_sorted_task_ids(task.blocked_by)),
            blocks=tuple(_sorted_task_ids(task.blocks)),
        )
        for task in tasks
        if task.status != "deleted"
    ]
    items.sort(key=lambda item: item.sort_index)
    return SessionTaskSummarySnapshot(
        session_id=session_id,
        items=tuple(items),
    )


def _sorted_task_ids(task_ids: list[str]) -> list[str]:
    return sorted(task_ids, key=_task_id_key)


def _task_id_key(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 10 ** 9
