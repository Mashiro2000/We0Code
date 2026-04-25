from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import click

from we0_agent.cli._runtime import We0CliRuntime, we0_async_command
from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.cron.models import We0CronExecutionMode, We0CronJob, We0CronRun
from we0_agent.core.we0.cron.schedule import We0CronSchedule
from we0_agent.core.we0.cron.storage import We0CronStorage


class We0CronCliFormatter:
    @staticmethod
    def status_text(job_count: int, run_count: int, active_run_count: int) -> str:
        return We0CliRuntime.format_lines([
            ("profile", Constants.PathConstants.we0_profile_name),
            ("cron_dir", Constants.PathConstants.we0_cron_path),
            ("jobs_path", Constants.PathConstants.we0_cron_jobs_path),
            ("runs_path", Constants.PathConstants.we0_cron_runs_path),
            ("runtime_path", Constants.PathConstants.we0_cron_runtime_path),
            ("job_count", job_count),
            ("run_count", run_count),
            ("active_run_count", active_run_count),
        ])

    @staticmethod
    def list_text(jobs: list[We0CronJob]) -> str:
        if not jobs:
            return "(empty)"
        lines: list[str] = []
        for job in jobs:
            schedule_kind = "recurring" if job.recurring else "one_shot"
            last_run = We0CronCliFormatter._format_timestamp(job.last_run_at)
            lines.append(
                f"{job.id} [{job.execution_mode}] [{schedule_kind}] "
                f"enabled={str(job.enabled).lower()} schedule_type={job.schedule_type} "
                f"schedule={job.schedule} "
                f"name={job.name} deliver_to_owner={str(job.deliver_to_owner).lower()} "
                f"deliver_to_chat_id={job.deliver_to_chat_id or '(none)'} last_run_at={last_run}"
            )
        return "\n".join(lines)

    @staticmethod
    def show_text(job: We0CronJob) -> str:
        return We0CliRuntime.format_lines([
            ("id", job.id),
            ("name", job.name),
            ("schedule_type", job.schedule_type),
            ("schedule", job.schedule),
            ("human_schedule", We0CronSchedule.human_schedule(job)),
            ("execution_mode", job.execution_mode),
            ("recurring", str(job.recurring).lower()),
            ("enabled", str(job.enabled).lower()),
            ("deliver_to_owner", str(job.deliver_to_owner).lower()),
            ("deliver_to_chat_id", job.deliver_to_chat_id or "(none)"),
            ("model", job.model or "(default-fast)"),
            ("created_at", We0CronCliFormatter._format_timestamp(job.created_at)),
            ("updated_at", We0CronCliFormatter._format_timestamp(job.updated_at)),
            ("last_run_at", We0CronCliFormatter._format_timestamp(job.last_run_at)),
            ("run_count", job.run_count),
            ("last_run_result", job.last_run_result or "(none)"),
            ("prompt", job.prompt),
        ])

    @staticmethod
    def runs_text(runs: list[We0CronRun]) -> str:
        if not runs:
            return "(empty)"
        lines: list[str] = []
        for run in runs:
            lines.append(
                f"{run.id} job={run.job_id} "
                f"started_at={We0CronCliFormatter._format_timestamp(run.started_at)} "
                f"completed_at={We0CronCliFormatter._format_timestamp(run.completed_at)} "
                f"result={run.result or '(none)'} error={run.error or '(none)'}"
            )
        return "\n".join(lines)

    @staticmethod
    def _format_timestamp(value: float | None) -> str:
        if value is None:
            return "(none)"
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).astimezone().isoformat()


async def _status_text() -> str:
    jobs = await We0CronStorage.list_jobs()
    runs = await We0CronStorage.list_runs(limit=0)
    active_runs = await We0CronStorage.list_active_runs()
    return We0CronCliFormatter.status_text(len(jobs), len(runs), len(active_runs))


def _validate_delivery_target_options(
        *,
        deliver_to_owner: bool,
        deliver_to_chat_id: str | None,
) -> None:
    if deliver_to_owner and (deliver_to_chat_id or "").strip():
        raise click.ClickException(
            "--deliver-to-owner and --deliver-to-chat-id are mutually exclusive"
        )


@click.group(invoke_without_command=True)
@click.pass_context
def cron(ctx: click.Context) -> None:
    """Manage profile-scoped We0 cron jobs."""
    if ctx.invoked_subcommand is None:
        We0CliRuntime.invoke(_status_text)


@cron.command("status")
@we0_async_command()
async def cron_status() -> str:
    """Show profile cron storage status."""
    return await _status_text()


@cron.command("list")
@we0_async_command()
async def cron_list() -> str:
    """List all profile cron jobs."""
    return We0CronCliFormatter.list_text(await We0CronStorage.list_jobs())


@cron.command("show")
@we0_async_command()
@click.argument("job_id")
async def cron_show(job_id: str) -> str:
    """Show one profile cron job."""
    job = await We0CronStorage.get_job(job_id)
    if job is None:
        raise click.ClickException(f"cron job not found: {job_id}")
    return We0CronCliFormatter.show_text(job)


@cron.command("add")
@we0_async_command()
@click.argument("name")
@click.argument("cron_expr")
@click.argument("prompt")
@click.option(
    "--mode",
    "execution_mode",
    type=click.Choice(["main", "isolated"]),
    default="isolated",
    show_default=True,
)
@click.option("--once", is_flag=True, default=False, help="Fire once at the next cron match, then delete.")
@click.option("--deliver-to-owner", is_flag=True, default=False, help="DM the owner with the cron result.")
@click.option("--deliver-to-chat-id", default=None, help="Send the cron result directly to a Telegram chat id.")
@click.option("--model", default=None, help="Optional provider:model override.")
@click.option("--disabled", is_flag=True, default=False, help="Create the job in disabled state.")
async def cron_add(
        name: str,
        cron_expr: str,
        prompt: str,
        execution_mode: We0CronExecutionMode,
        once: bool,
        deliver_to_owner: bool,
        deliver_to_chat_id: str | None,
        model: str | None,
        disabled: bool,
) -> str:
    """Create one profile-scoped cron job."""
    _validate_delivery_target_options(
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=deliver_to_chat_id,
    )
    candidate = We0CronJob(
        id="preview",
        name=name.strip(),
        schedule_type="cron",
        schedule=cron_expr.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=not once,
        enabled=not disabled,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        created_at=0.0,
        updated_at=0.0,
    )
    try:
        We0CronSchedule.validate(candidate)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    job = await We0CronStorage.create_job(
        name=name.strip(),
        schedule_type="cron",
        schedule=cron_expr.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=not once,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        enabled=not disabled,
    )
    return We0CliRuntime.format_lines([
        ("ok", "true"),
        ("id", job.id),
        ("name", job.name),
        ("execution_mode", job.execution_mode),
        ("recurring", str(job.recurring).lower()),
        ("enabled", str(job.enabled).lower()),
    ])


@cron.command("add-at")
@we0_async_command()
@click.argument("name")
@click.argument("when_text")
@click.argument("prompt")
@click.option(
    "--mode",
    "execution_mode",
    type=click.Choice(["main", "isolated"]),
    default="isolated",
    show_default=True,
)
@click.option("--deliver-to-owner", is_flag=True, default=False, help="DM the owner with the cron result.")
@click.option("--deliver-to-chat-id", default=None, help="Send the cron result directly to a Telegram chat id.")
@click.option("--model", default=None, help="Optional provider:model override.")
@click.option("--disabled", is_flag=True, default=False, help="Create the job in disabled state.")
async def cron_add_at(
        name: str,
        when_text: str,
        prompt: str,
        execution_mode: We0CronExecutionMode,
        deliver_to_owner: bool,
        deliver_to_chat_id: str | None,
        model: str | None,
        disabled: bool,
) -> str:
    """Create one `at` job. Examples: 10m, 2h, 2026-04-02T23:30:00."""
    _validate_delivery_target_options(
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=deliver_to_chat_id,
    )
    candidate = We0CronJob(
        id="preview",
        name=name.strip(),
        schedule_type="at",
        schedule=when_text.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=False,
        enabled=not disabled,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        created_at=0.0,
        updated_at=0.0,
    )
    try:
        We0CronSchedule.validate(candidate)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    job = await We0CronStorage.create_job(
        name=name.strip(),
        schedule_type="at",
        schedule=when_text.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=False,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        enabled=not disabled,
    )
    return We0CliRuntime.format_lines([
        ("ok", "true"),
        ("id", job.id),
        ("name", job.name),
        ("schedule_type", job.schedule_type),
        ("schedule", job.schedule),
        ("execution_mode", job.execution_mode),
        ("recurring", str(job.recurring).lower()),
        ("enabled", str(job.enabled).lower()),
    ])


@cron.command("add-every")
@we0_async_command()
@click.argument("name")
@click.argument("interval_text")
@click.argument("prompt")
@click.option(
    "--mode",
    "execution_mode",
    type=click.Choice(["main", "isolated"]),
    default="isolated",
    show_default=True,
)
@click.option("--deliver-to-owner", is_flag=True, default=False, help="DM the owner with the cron result.")
@click.option("--deliver-to-chat-id", default=None, help="Send the cron result directly to a Telegram chat id.")
@click.option("--model", default=None, help="Optional provider:model override.")
@click.option("--disabled", is_flag=True, default=False, help="Create the job in disabled state.")
async def cron_add_every(
        name: str,
        interval_text: str,
        prompt: str,
        execution_mode: We0CronExecutionMode,
        deliver_to_owner: bool,
        deliver_to_chat_id: str | None,
        model: str | None,
        disabled: bool,
) -> str:
    """Create one `every` job. Examples: 10m, 2h, 1d."""
    _validate_delivery_target_options(
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=deliver_to_chat_id,
    )
    candidate = We0CronJob(
        id="preview",
        name=name.strip(),
        schedule_type="every",
        schedule=interval_text.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=True,
        enabled=not disabled,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        created_at=0.0,
        updated_at=0.0,
    )
    try:
        We0CronSchedule.validate(candidate)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    job = await We0CronStorage.create_job(
        name=name.strip(),
        schedule_type="every",
        schedule=interval_text.strip(),
        prompt=prompt.strip(),
        execution_mode=execution_mode,
        recurring=True,
        deliver_to_owner=deliver_to_owner,
        deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
        model=(model or "").strip() or None,
        enabled=not disabled,
    )
    return We0CliRuntime.format_lines([
        ("ok", "true"),
        ("id", job.id),
        ("name", job.name),
        ("schedule_type", job.schedule_type),
        ("schedule", job.schedule),
        ("execution_mode", job.execution_mode),
        ("recurring", str(job.recurring).lower()),
        ("enabled", str(job.enabled).lower()),
    ])


@cron.command("delete")
@we0_async_command()
@click.argument("job_id")
async def cron_delete(job_id: str) -> str:
    """Delete one profile cron job."""
    deleted = await We0CronStorage.delete_job(job_id)
    if not deleted:
        raise click.ClickException(f"cron job not found: {job_id}")
    return f"ok deleted={job_id}"


@cron.command("enable")
@we0_async_command()
@click.argument("job_id")
async def cron_enable(job_id: str) -> str:
    """Enable one profile cron job."""
    job = await We0CronStorage.update_job(job_id, enabled=True)
    if job is None:
        raise click.ClickException(f"cron job not found: {job_id}")
    return f"ok enabled={job.id}"


@cron.command("disable")
@we0_async_command()
@click.argument("job_id")
async def cron_disable(job_id: str) -> str:
    """Disable one profile cron job."""
    job = await We0CronStorage.update_job(job_id, enabled=False)
    if job is None:
        raise click.ClickException(f"cron job not found: {job_id}")
    return f"ok disabled={job.id}"


@cron.command("runs")
@we0_async_command()
@click.argument("job_id", required=False)
@click.option("--limit", default=20, show_default=True, type=int)
async def cron_runs(job_id: str | None, limit: int) -> str:
    """Show recent cron runs."""
    runs = await We0CronStorage.list_runs(job_id=job_id, limit=limit)
    return We0CronCliFormatter.runs_text(runs)


@cron.command("run")
@we0_async_command(ensure_config=False)
@click.argument("job_id")
@click.option("--project-dir", default=".", show_default=True)
async def cron_run(job_id: str, project_dir: str) -> str:
    """Run one profile cron job immediately."""
    from we0_agent.core.project.bootstrap import instance_bootstrap
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.storage import db as storage_db
    from we0_agent.core.we0.cron.service import We0CronService

    resolved_project_dir = str(Path(project_dir).expanduser().resolve())

    async def _run() -> str:
        await storage_db.init()
        service = We0CronService.get_or_create(project_dir=resolved_project_dir)
        result = await service.run_job_now(job_id)
        return f"ok result={result}"

    return await Instance.provide(resolved_project_dir, _run, init=instance_bootstrap)
