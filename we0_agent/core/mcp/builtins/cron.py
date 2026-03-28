from textwrap import dedent
from time import time
from typing import Annotated, List

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.cron import CronCreateOutput, CronListItem
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.session.cron import CronSession
from we0_agent.core.storage.cron_storage import MAX_JOBS, CronStorageState

mcp = FastMCP()


def _require_ctx(ctx: ToolContext | None) -> ToolContext:
    if ctx is None:
        raise ToolError("Tool context is required")
    return ctx


CRON_CREATE_DESCRIPTION = dedent("""\
Schedule a prompt to be enqueued at a future time. Use for both recurring schedules and one-shot reminders.

Uses standard 5-field cron in the user's local timezone: minute hour day-of-month month day-of-week. \
"0 9 * * *" means 9am local — no timezone conversion needed.

## One-shot tasks (recurring: false)

For "remind me at X" or "at <time>, do Y" requests — fire once then auto-delete.
Pin minute/hour/day-of-month/month to specific values:
  "remind me at 2:30pm today to check the deploy" → cron: "30 14 <today_dom> <today_month> *", recurring: false
  "tomorrow morning, run the smoke test" → cron: "57 8 <tomorrow_dom> <tomorrow_month> *", recurring: false

## Recurring jobs (recurring: true, the default)

For "every N minutes" / "every hour" / "weekdays at 9am" requests:
  "*/5 * * * *" (every 5 min), "0 * * * *" (hourly), "0 9 * * 1-5" (weekdays at 9am local)

## Avoid the :00 and :30 minute marks when the task allows it

Pick a minute that is NOT 0 or 30 when the user's request is approximate.

## Current time

If you do not know the current local time, run `date '+%H:%M %m/%d'` via Bash before building the cron expression.

## Persistence

Jobs are persisted to storage and survive session restarts.

## Runtime behavior

Jobs only fire while the REPL is idle (not mid-query). Recurring tasks auto-expire after 3 days.

Returns a job ID you can pass to CronDelete.""").strip()

CRON_DELETE_DESCRIPTION = "Cancel a cron job previously scheduled with CronCreate. Removes it from the in-memory session store."

CRON_LIST_DESCRIPTION = "List all cron jobs scheduled via CronCreate in this session."


@mcp.tool(name=Constants.ToolNames.CRON_CREATE, description=CRON_CREATE_DESCRIPTION)
async def cron_create(
        cron: Annotated[str, Field(
            description='Standard 5-field cron expression in local time: "M H DoM Mon DoW" '
                        '(e.g. "*/5 * * * *" = every 5 minutes, "30 14 28 2 *" = Feb 28 at 2:30pm local once).',
        )],
        prompt: Annotated[str, Field(description="The prompt to enqueue at each fire time.")],
        recurring: Annotated[bool, Field(
            description="true (default) = fire on every cron match until deleted or auto-expired after 3 days. "
                        'false = fire once at the next match, then auto-delete. Use false for "remind me at X" '
                        "one-shot requests with pinned minute/hour/dom/month.",
        )] = True,
        ctx: ToolContext | None = None,
) -> ToolResult:
    """CronCreate tool — schedule a prompt on a cron expression."""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.CRON,
        patterns=[Constants.ToolNames.CRON_CREATE],
        always=[Constants.ToolNames.CRON_CREATE],
    )

    session_id = ctx.tool_session_id

    if not CronSession.parse_cron(cron):
        raise ToolError(
            f"Invalid cron expression '{cron}'. Expected 5 fields: M H DoM Mon DoW."
        )

    if CronSession.get_next_fire_time(cron, time() * 1000) is None:
        raise ToolError(
            f"Cron expression '{cron}' does not match any calendar date in the next year."
        )

    all_tasks = await CronStorageState.get_all_tasks(session_id)
    if len(all_tasks) >= MAX_JOBS:
        raise ToolError(f"Too many scheduled jobs (max {MAX_JOBS}). Cancel one first.")

    durable = True
    job_id = await CronStorageState.create_task(session_id, cron, prompt, recurring, durable)

    CronSchedulerManager.get_or_create(session_id).start()

    schedule = CronSession.human_schedule(cron)

    await ctx.tool_metadata(title=f"{cron}: {prompt[:60]}")

    if recurring:
        text = (
            f"Scheduled recurring job {job_id} ({schedule}). "
            f"Persisted to storage. Auto-expires after 3 days. Use CronDelete to cancel sooner."
        )
    else:
        text = (
            f"Scheduled one-shot task {job_id} ({schedule}). "
            f"Persisted to storage. It will fire once then auto-delete."
        )

    output = CronCreateOutput(
        id=job_id,
        human_schedule=schedule,
        recurring=recurring,
        durable=durable,
    )
    return ToolResult(
        content=[{"type": "text", "text": text}],
        structured_content=output.model_dump(),
    )


@mcp.tool(name=Constants.ToolNames.CRON_DELETE, description=CRON_DELETE_DESCRIPTION)
async def cron_delete(
        id: Annotated[str, Field(description="Job ID returned by CronCreate.")],
        ctx: ToolContext | None = None,
) -> ToolResult:
    """CronDelete tool — cancel a scheduled job by ID."""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.CRON,
        patterns=[Constants.ToolNames.CRON_DELETE],
        always=[Constants.ToolNames.CRON_DELETE],
    )

    session_id = ctx.tool_session_id

    all_tasks = await CronStorageState.get_all_tasks(session_id)
    if not any(t.id == id for t in all_tasks):
        raise ToolError(f"No scheduled job with id '{id}'")

    await CronStorageState.delete_tasks(session_id, [id])

    await ctx.tool_metadata(title=id)

    return ToolResult(
        content=[{"type": "text", "text": f"Cancelled job {id}."}],
        structured_content={"id": id},
    )


@mcp.tool(name=Constants.ToolNames.CRON_LIST, description=CRON_LIST_DESCRIPTION)
async def cron_list(
        ctx: ToolContext | None = None,
) -> ToolResult:
    """CronList tool — list all active jobs."""
    ctx = _require_ctx(ctx)
    await ctx.tool_ask(
        permission=Constants.PermissionNames.CRON,
        patterns=[Constants.ToolNames.CRON_LIST],
        always=[Constants.ToolNames.CRON_LIST],
    )

    session_id = ctx.tool_session_id

    await ctx.tool_metadata(title="Cron jobs")

    all_tasks = await CronStorageState.get_all_tasks(session_id)

    items: List[CronListItem] = []
    lines: List[str] = []
    for t in all_tasks:
        schedule = CronSession.human_schedule(t.cron)
        item = CronListItem(
            id=t.id,
            cron=t.cron,
            human_schedule=schedule,
            prompt=t.prompt,
            recurring=t.recurring,
            durable=t.durable,
        )
        items.append(item)

        rec_label = " (recurring)" if t.recurring else " (one-shot)"
        lines.append(f"{t.id} — {schedule}{rec_label}: {t.prompt[:80]}")

    text = "\n".join(lines) if lines else "No scheduled jobs."

    return ToolResult(
        content=[{"type": "text", "text": text}],
        structured_content={"jobs": [item.model_dump(exclude_none=True) for item in items]},
    )
