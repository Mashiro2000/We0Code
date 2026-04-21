"""We0 task CLI commands."""

from __future__ import annotations

import click
from typing import cast

from we0_agent.cli._runtime import We0CliRuntime, we0_async_command
from we0_agent.common.domain.entities.we0_tasks import We0TaskStatus


def _split_steps(raw: str) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def _format_task(task) -> str:
    lines = [
        f"id={task.id}",
        f"title={task.title}",
        f"status={task.status}",
        f"thread={task.thread or '(none)'}",
        f"current_step={task.current_step}",
        f"created_at={task.created_at}",
        f"updated_at={task.updated_at}",
    ]
    if task.steps:
        lines.append(f"steps={','.join(task.steps)}")
    else:
        lines.append("steps=(none)")
    return "\n".join(lines)


async def _tasks_list_text(scope: str = "active") -> str:
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    normalized_scope = (scope or "active").strip().lower()
    items = await We0TaskStorage.list_tasks()
    if normalized_scope == "active":
        items = [task for task in items if task.status != "done"]
    elif normalized_scope == "done":
        items = [task for task in items if task.status == "done"]
    elif normalized_scope != "all":
        raise click.ClickException("scope must be one of: active, all, done")

    if not items:
        return "(empty)"

    lines: list[str] = []
    for task in items:
        step_suffix = ""
        if task.steps:
            clamped_index = min(max(task.current_step, 0), len(task.steps) - 1)
            step_suffix = f" [step {clamped_index + 1}/{len(task.steps)}: {task.steps[clamped_index]}]"
        lines.append(f"{task.id} [{task.status}] {task.title}{step_suffix}")
    return "\n".join(lines)


@click.group(invoke_without_command=True)
@click.pass_context
def tasks(ctx: click.Context) -> None:
    """Manage We0-style ongoing we0 tasks."""
    if ctx.invoked_subcommand is None:
        We0CliRuntime.invoke(_tasks_list_text)


@tasks.command("list")
@we0_async_command()
@click.argument("scope", required=False, default="active")
async def tasks_list(scope: str = "active") -> str:
    """List we0 tasks."""
    return await _tasks_list_text(scope)


@tasks.command("add")
@we0_async_command()
@click.argument("title")
async def tasks_add(title: str) -> str:
    """Create one we0 task."""
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    task = await We0TaskStorage.add(title)
    return f"ok id={task.id}"


@tasks.command("show")
@we0_async_command()
@click.argument("task_id")
async def tasks_show(task_id: str) -> str:
    """Show one we0 task."""
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    task = await We0TaskStorage.get(task_id)
    if task is None:
        raise click.ClickException(f"task not found: {task_id}")
    return _format_task(task)


@tasks.command("update")
@we0_async_command()
@click.argument("task_id")
@click.option("--title", default=None, help="Update task title.")
@click.option("--steps", default=None, help='Comma-separated steps, e.g. "Plan,Build,Test".')
@click.option("--step", "current_step", default=None, type=int, help="0-indexed current step.")
@click.option(
    "--status",
    default=None,
    type=click.Choice(["pending", "in_progress", "done", "blocked"], case_sensitive=False),
)
@click.option("--thread", default=None, help="Link the task to a thread ID.")
async def tasks_update(
        task_id: str,
        title: str | None,
        steps: str | None,
        current_step: int | None,
        status: str | None,
        thread: str | None,
) -> str:
    """Update one we0 task."""
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    if all(value is None for value in (title, steps, current_step, status, thread)):
        raise click.ClickException("provide at least one field to update")

    task = await We0TaskStorage.update(
        task_id,
        title=title,
        steps=_split_steps(steps) if steps is not None else None,
        current_step=current_step,
        status=(cast(We0TaskStatus, status.lower()) if status is not None else None),
        thread=thread,
    )
    if task is None:
        raise click.ClickException(f"task not found: {task_id}")
    return "ok"


@tasks.command("done")
@we0_async_command()
@click.argument("task_id")
async def tasks_done(task_id: str) -> str:
    """Mark one we0 task done."""
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    task = await We0TaskStorage.mark_done(task_id)
    if task is None:
        raise click.ClickException(f"task not found: {task_id}")
    return "ok"


@tasks.command("delete")
@we0_async_command()
@click.argument("task_id")
async def tasks_delete(task_id: str) -> str:
    """Delete one we0 task."""
    from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

    deleted = await We0TaskStorage.delete(task_id)
    return "ok" if deleted else "missing"
