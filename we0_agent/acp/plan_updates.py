from __future__ import annotations

from typing import Any, Literal

import acp
from acp.schema import AgentPlanUpdate, PlanEntry

from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.common.domain.entities.todos import TodoInfo

PlanPriority = Literal["high", "medium", "low"]
PlanStatus = Literal["pending", "in_progress", "completed"]


def _task_priority(task: TaskV2) -> PlanPriority:
    metadata = task.metadata if isinstance(task.metadata, dict) else {}
    priority = metadata.get("priority")
    if priority in {"high", "medium", "low"}:
        return priority
    return "medium"


def _task_status(task: TaskV2) -> PlanStatus:
    if task.status == "in_progress":
        return "in_progress"
    if task.status == "completed":
        return "completed"
    return "pending"


def _task_content(task: TaskV2) -> str:
    label = (task.subject or "").strip() or (task.description or "").strip() or f"Task #{task.id}"
    if not label.startswith(f"#{task.id} "):
        label = f"#{task.id} {label}"

    if task.blocked_by:
        blockers = ", ".join(f"#{task_id}" for task_id in task.blocked_by)
        return f"{label} (blocked by {blockers})"
    return label


def _task_sort_key(task: TaskV2) -> tuple[int, str]:
    try:
        return (int(task.id), task.id)
    except ValueError:
        return (2 ** 31 - 1, task.id)


def build_plan_entries(tasks: list[TaskV2]) -> list[PlanEntry]:
    entries: list[PlanEntry] = []
    for task in sorted(tasks, key=_task_sort_key):
        entries.append(acp.plan_entry(
            _task_content(task),
            priority=_task_priority(task),
            status=_task_status(task),
        ))
    return entries


def _todo_status(todo: TodoInfo) -> PlanStatus:
    if todo.status == "in_progress":
        return "in_progress"
    if todo.status == "completed":
        return "completed"
    return "pending"


def _todo_content(todo: TodoInfo) -> str:
    label = (todo.content or "").strip() or f"Todo #{todo.id}"
    if not label.startswith(f"#{todo.id} "):
        label = f"#{todo.id} {label}"
    return label


def _todo_sort_key(todo: TodoInfo) -> tuple[int, str]:
    try:
        return (int(todo.id), todo.id)
    except ValueError:
        return (2 ** 31 - 1, todo.id)


def build_todo_plan_entries(todos: list[TodoInfo]) -> list[PlanEntry]:
    entries: list[PlanEntry] = []
    for todo in sorted(todos, key=_todo_sort_key):
        entries.append(acp.plan_entry(
            _todo_content(todo),
            priority=todo.priority,
            status=_todo_status(todo),
        ))
    return entries


def build_todo_plan_entries_from_tool_input(tool_input: dict[str, Any] | None) -> list[PlanEntry] | None:
    if not isinstance(tool_input, dict):
        return None

    raw_todos = tool_input.get("todos")
    if not isinstance(raw_todos, list):
        return None

    todos: list[TodoInfo] = []
    for raw_todo in raw_todos:
        try:
            todo = raw_todo if isinstance(raw_todo, TodoInfo) else TodoInfo.model_validate(raw_todo)
        except Exception:
            continue
        todos.append(todo)

    return build_todo_plan_entries(todos)


def build_plan_update(entries: list[PlanEntry]) -> AgentPlanUpdate:
    return acp.update_plan(entries)


def plan_entries_key(entries: list[PlanEntry]) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (entry.content, entry.priority, entry.status)
        for entry in entries
    )
