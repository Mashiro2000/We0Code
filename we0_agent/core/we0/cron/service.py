from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from loguru import logger

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.core.agent.agent import Agent
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.session.status import SessionStatus, StatusIdle
from we0_agent.core.we0.cron.models import We0CronJob
from we0_agent.core.we0.cron.schedule import We0CronSchedule
from we0_agent.core.we0.cron.storage import We0CronActiveRun, We0CronStorage
from we0_agent.core.we0.heartbeat.service import HeartbeatService
from we0_agent.core.we0.im.models import IMConversationRef
from we0_agent.core.we0.im.owner_report import OwnerReportService
from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
from we0_agent.core.we0.im.render import render_assistant_text
from we0_agent.core.we0.storage.chat_log_storage import ChatLogStorage
from we0_agent.core.we0.storage.group_log_storage import GroupLogStorage

_TICK_INTERVAL_SECONDS = 1.0
_EXECUTION_TIMEOUT_SECONDS = 600.0
_BUSY_RETRY_DELAY_MS = 30_000.0
_RUNTIME_CLEANUP_INTERVAL_MS = 60_000.0
_EMPTY_OUTPUT = "(no output)"
_NO_OUTPUT_PATTERNS = (
    re.compile(r"^\s*\(no output\)\s*$", re.IGNORECASE),
    re.compile(r"^\s*no.?output\s*$", re.IGNORECASE),
    re.compile(r"^\s*skip\s*$", re.IGNORECASE),
    re.compile(r"^\s*无需.*$", re.IGNORECASE),
    re.compile(r"^\s*暂(时|无).*$", re.IGNORECASE),
    re.compile(r"^\s*不提醒.*$", re.IGNORECASE),
    re.compile(r"^\s*不发.*$", re.IGNORECASE),
    re.compile(r"^\s*没有(新|更新).*$", re.IGNORECASE),
    re.compile(r"^\s*没(看到|发现).{0,20}(更新|新.*版).*$", re.IGNORECASE),
    re.compile(r"^\s*未(发现|检测).*$", re.IGNORECASE),
    re.compile(r"^\s*本次不.*$", re.IGNORECASE),
    re.compile(r"^\s*nothing.to.(send|report|deliver).*$", re.IGNORECASE),
    re.compile(r"^\s*no.?(new|newer).?version.*$", re.IGNORECASE),
    re.compile(r"^\s*no.?update.*$", re.IGNORECASE),
    re.compile(r"^\s*目前.*没有.*$", re.IGNORECASE),
    re.compile(r"^\s*当前.*没有.*$", re.IGNORECASE),
)
_MAX_DELIVERY_CHARS = 4000


@dataclass(slots=True)
class _RunningJob:
    job_id: str
    task: asyncio.Task[None]
    started_at: float


class We0CronPromptBuilder:
    @staticmethod
    def build(job: We0CronJob) -> str:
        header = f'[System Event - We0Cron "{job.name}"]'
        deliver_target = (job.deliver_to_chat_id or "").strip()
        if deliver_target:
            if job.execution_mode == "isolated":
                return (
                    f"{header} {job.prompt}\n\n"
                    f"[System: This is a cron job. Your ENTIRE response will be sent directly to Telegram chat {deliver_target}. "
                    "Output ONLY the final content. No meta-commentary, no explanation of your internal process, "
                    'no "行", no "我去做了", and no explanation of what you are doing. '
                    "If you need to run commands, do so silently and output only the result. "
                    f'If there is nothing worth sending, output EXACTLY "{_EMPTY_OUTPUT}" and nothing else.]'
                )
            return (
                f"{header} {job.prompt}\n\n"
                f"[System: This is a cron job. Your ENTIRE response will be sent directly to Telegram chat {deliver_target}. "
                "Output ONLY the final content. No meta-commentary, no explanation of your internal process. "
                f'If there is nothing worth sending, output EXACTLY "{_EMPTY_OUTPUT}" and nothing else.]'
            )
        if not job.deliver_to_owner:
            return f"{header} {job.prompt}".strip()
        return (
            f"{header} {job.prompt}\n\n"
            "[System: This is a profile cron job. Your ENTIRE response will be sent to the owner if it contains "
            "something worth reporting. Output ONLY the final owner-facing content. No meta-commentary, no "
            '\"I did it\", no explanation of your internal process. If there is nothing worth sending, output '
            f'EXACTLY "{_EMPTY_OUTPUT}" and nothing else.]'
        )


class We0CronDeliveryPolicy:
    @staticmethod
    def normalized_output(text: str | None) -> str:
        normalized = " ".join((text or "").split()).strip()
        return normalized or _EMPTY_OUTPUT

    @classmethod
    def should_deliver(cls, text: str | None) -> bool:
        normalized = cls.normalized_output(text)
        return not any(pattern.match(normalized) for pattern in _NO_OUTPUT_PATTERNS)

    @staticmethod
    def delivery_text(text: str | None) -> str:
        normalized = We0CronDeliveryPolicy.normalized_output(text)
        if len(normalized) <= _MAX_DELIVERY_CHARS:
            return normalized
        return normalized[:_MAX_DELIVERY_CHARS].rstrip() + "\n\n... (truncated)"


class We0CronRetirementPolicy:
    @staticmethod
    def should_disable_after_attempt(
            job: We0CronJob,
            *,
            past_due_at: bool,
    ) -> bool:
        return job.schedule_type == "at" and past_due_at

    @staticmethod
    def should_delete_after_attempt(
            job: We0CronJob,
            *,
            past_due_at: bool,
    ) -> bool:
        if We0CronRetirementPolicy.should_disable_after_attempt(job, past_due_at=past_due_at):
            return False
        return not job.recurring


class We0CronService:
    _instances: ClassVar[dict[tuple[str, str], "We0CronService"]] = {}

    def __init__(self, *, project_dir: str) -> None:
        self._project_dir = str(Path(project_dir).expanduser().resolve())
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._next_fire_times: dict[str, float] = {}
        self._running: dict[str, _RunningJob] = {}
        self._next_runtime_cleanup_at = 0.0
        self._startup_catchup_evaluated_job_ids: set[str] = set()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop())
        logger.info("[We0Cron] started for {}", self._project_dir)

    def stop(self) -> None:
        self._stopped = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
        for running in self._running.values():
            if not running.task.done():
                running.task.cancel()
        self._running.clear()
        self._next_fire_times.clear()
        self._next_runtime_cleanup_at = 0.0
        self._startup_catchup_evaluated_job_ids.clear()
        self._task = None
        logger.info("[We0Cron] stopped for {}", self._project_dir)

    async def tick_once(self) -> None:
        await self._tick()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_job_now(self, job_id: str) -> str:
        job = await We0CronStorage.get_job(job_id)
        if job is None:
            raise RuntimeError(f"cron job not found: {job_id}")
        result = await self._execute_job(job)
        if result.error:
            raise RuntimeError(result.error)
        return result.result

    async def _loop(self) -> None:
        try:
            await self._startup_recover()
            await self._tick()
            while not self._stopped:
                await asyncio.sleep(_TICK_INTERVAL_SECONDS)
                await self._tick()
        except asyncio.CancelledError:
            return

    async def _startup_recover(self) -> None:
        active_runs = await We0CronStorage.list_active_runs()
        if not active_runs:
            await self._cleanup_orphaned_isolated_sessions()
            return

        logger.warning(
            "[We0Cron] recovered {} orphaned active run(s) during startup",
            len(active_runs),
        )
        completed_at = time.time() * 1000
        for active_run in active_runs:
            job = await We0CronStorage.get_job(active_run.job_id)
            if job is None:
                continue
            error_text = (
                f"startup cleanup: previous {active_run.execution_mode} cron run was interrupted "
                "before completion"
            )
            await We0CronStorage.append_run(
                job_id=job.id,
                started_at=active_run.started_at,
                completed_at=completed_at,
                result=None,
                error=error_text,
            )
            await We0CronStorage.update_job(
                job.id,
                last_run_at=completed_at,
                last_run_result=error_text,
                run_count=job.run_count + 1,
            )
            self._maybe_reset_session_status(active_run.session_id)
        await We0CronStorage.clear_all_active_runs()
        await self._cleanup_orphaned_isolated_sessions()

    async def _tick(self) -> None:
        now_ms = time.time() * 1000
        await self._maybe_cleanup_orphaned_active_runs(now_ms)
        jobs = await We0CronStorage.list_jobs()
        if not jobs:
            self._next_fire_times.clear()
            return

        seen: set[str] = set()
        for job in jobs:
            if not job.enabled:
                self._next_fire_times.pop(job.id, None)
                continue

            seen.add(job.id)
            if job.id in self._running:
                continue

            fire_time = self._next_fire_times.get(job.id)
            if fire_time is None:
                fire_time = self._next_fire_time(job, now_ms=now_ms)
                if fire_time is None:
                    continue
                self._next_fire_times[job.id] = fire_time

            if now_ms < fire_time:
                continue

            running_task = asyncio.create_task(
                self._run_due_job(
                    job.id,
                    past_due_at=We0CronSchedule.is_past_due_at(job, now_ms=now_ms),
                )
            )
            self._running[job.id] = _RunningJob(
                job_id=job.id,
                task=running_task,
                started_at=now_ms,
            )
            self._next_fire_times.pop(job.id, None)
            running_task.add_done_callback(
                lambda _, job_id=job.id: self._running.pop(job_id, None)
            )

        stale_job_ids = [job_id for job_id in self._next_fire_times if job_id not in seen]
        for job_id in stale_job_ids:
            self._next_fire_times.pop(job_id, None)

    def _next_fire_time(
            self,
            job: We0CronJob,
            *,
            now_ms: float,
    ) -> float | None:
        startup_catch_up = self._startup_catch_up_fire_time(job, now_ms=now_ms)
        if startup_catch_up is not None:
            return startup_catch_up
        return We0CronSchedule.next_fire_time_ms(job, now_ms=now_ms)

    def _startup_catch_up_fire_time(
            self,
            job: We0CronJob,
            *,
            now_ms: float,
    ) -> float | None:
        if job.id in self._startup_catchup_evaluated_job_ids:
            return None
        self._startup_catchup_evaluated_job_ids.add(job.id)
        if not We0CronSchedule.has_missed_recurring_fire(job, now_ms=now_ms):
            return None
        logger.info(
            "[We0Cron] startup catch-up queued for recurring job {} ({})",
            job.id,
            job.name,
        )
        return now_ms

    async def _run_due_job(
            self,
            job_id: str,
            *,
            past_due_at: bool = False,
    ) -> None:
        job = await We0CronStorage.get_job(job_id)
        if job is None or not job.enabled:
            return

        try:
            target_session_id = await self._target_session_id(job)
        except Exception as exc:
            await self._record_failure(job, str(exc))
            await self._retire_after_attempt(job, past_due_at=past_due_at)
            return

        if self._is_session_prompt_active(target_session_id):
            self._next_fire_times[job.id] = time.time() * 1000 + _BUSY_RETRY_DELAY_MS
            logger.info(
                "[We0Cron] target session busy for job {}, retrying later",
                job.id,
            )
            return

        started_at = time.time() * 1000
        await We0CronStorage.mark_active_run(
            job_id=job.id,
            session_id=target_session_id,
            execution_mode=job.execution_mode,
            started_at=started_at,
        )
        try:
            result = await self._execute_job(
                job,
                session_id=target_session_id,
                started_at=started_at,
            )
            if result.error:
                logger.warning("[We0Cron] job {} failed: {}", job.id, result.error)
            await self._retire_after_attempt(job, past_due_at=past_due_at)
        finally:
            await We0CronStorage.clear_active_run(job.id)

    async def _execute_job(
            self,
            job: We0CronJob,
            *,
            session_id: str | None = None,
            started_at: float | None = None,
    ) -> We0CronRunResult:
        effective_started_at = started_at if started_at is not None else time.time() * 1000
        resolved_session_id = session_id or await self._target_session_id(job)
        result_text: str | None = None
        error_text: str | None = None

        try:
            result_text = await asyncio.wait_for(
                self._prompt_job(job, resolved_session_id),
                timeout=_EXECUTION_TIMEOUT_SECONDS,
            )
            normalized_result = We0CronDeliveryPolicy.normalized_output(result_text)
            if job.deliver_to_owner and We0CronDeliveryPolicy.should_deliver(normalized_result):
                await OwnerReportService.send_telegram_report(
                    We0CronDeliveryPolicy.delivery_text(normalized_result),
                    project_root=self._project_dir,
                )
            if job.deliver_to_chat_id and We0CronDeliveryPolicy.should_deliver(normalized_result):
                await self._deliver_to_chat(
                    chat_id=job.deliver_to_chat_id,
                    text=We0CronDeliveryPolicy.delivery_text(normalized_result),
                )
            result_text = normalized_result
        except asyncio.TimeoutError:
            error_text = (
                f"cron job timed out after {_EXECUTION_TIMEOUT_SECONDS:.0f}s"
            )
            if self._is_session_prompt_active(resolved_session_id):
                self._cancel_session_prompt(resolved_session_id)
        except Exception as exc:
            error_text = str(exc)

        completed_at = time.time() * 1000
        await We0CronStorage.append_run(
            job_id=job.id,
            started_at=effective_started_at,
            completed_at=completed_at,
            result=result_text,
            error=error_text,
        )
        await We0CronStorage.update_job(
            job.id,
            last_run_at=completed_at,
            last_run_result=result_text if error_text is None else error_text,
            run_count=job.run_count + 1,
        )
        return We0CronRunResult(
            result=result_text or _EMPTY_OUTPUT,
            error=error_text,
        )

    async def _record_failure(
            self,
            job: We0CronJob,
            error_text: str,
            *,
            started_at: float | None = None,
    ) -> None:
        completed_at = time.time() * 1000
        await We0CronStorage.append_run(
            job_id=job.id,
            started_at=started_at if started_at is not None else completed_at,
            completed_at=completed_at,
            result=None,
            error=error_text,
        )
        await We0CronStorage.update_job(
            job.id,
            last_run_at=completed_at,
            last_run_result=error_text,
            run_count=job.run_count + 1,
        )

    async def _retire_after_attempt(
            self,
            job: We0CronJob,
            *,
            past_due_at: bool,
    ) -> None:
        if We0CronRetirementPolicy.should_disable_after_attempt(job, past_due_at=past_due_at):
            await We0CronStorage.update_job(job.id, enabled=False)
            return
        if We0CronRetirementPolicy.should_delete_after_attempt(job, past_due_at=past_due_at):
            await We0CronStorage.delete_job(job.id, prune_runs=False)

    async def _maybe_cleanup_orphaned_active_runs(self, now_ms: float) -> None:
        if now_ms < self._next_runtime_cleanup_at:
            return
        self._next_runtime_cleanup_at = now_ms + _RUNTIME_CLEANUP_INTERVAL_MS

        active_runs = await We0CronStorage.list_active_runs()
        if not active_runs:
            await self._cleanup_orphaned_isolated_sessions()
            return

        for active_run in active_runs:
            await self._cleanup_active_run(active_run, now_ms=now_ms)
        await self._cleanup_orphaned_isolated_sessions()

    async def _cleanup_orphaned_isolated_sessions(self) -> None:
        try:
            sessions = await Session.list(self._project_dir)
        except Exception:
            logger.opt(exception=True).debug(
                "[We0Cron] failed to list sessions for orphan cleanup project_dir={}",
                self._project_dir,
            )
            return

        active_session_ids = {
            active_run.session_id
            for active_run in await We0CronStorage.list_active_runs()
        }
        for session in sessions:
            session_title = str(getattr(session, "title", "") or "")
            if not session_title.startswith("⏰ Cron:"):
                continue
            session_id = str(getattr(session, "id", "") or "").strip()
            if not session_id or session_id in active_session_ids:
                continue
            prompt_active = self._is_session_prompt_active(session_id)
            status = SessionStatus.get(session_id)
            if not prompt_active and status.type == "idle":
                continue
            logger.warning(
                "[We0Cron] force-cleaning orphaned cron session session_id={} title={}",
                session_id,
                session_title,
            )
            if prompt_active:
                self._cancel_session_prompt(session_id)
            self._maybe_reset_session_status(session_id)

    async def _cleanup_active_run(
            self,
            active_run: We0CronActiveRun,
            *,
            now_ms: float,
    ) -> None:
        running = self._running.get(active_run.job_id)
        if running is not None:
            if running.task.done():
                await We0CronStorage.clear_active_run(active_run.job_id)
                self._maybe_reset_session_status(active_run.session_id)
            return

        timeout_ms = _EXECUTION_TIMEOUT_SECONDS * 1000
        if now_ms - active_run.started_at < timeout_ms:
            return

        logger.warning(
            "[We0Cron] force-cleaning orphaned active run job={} session={}",
            active_run.job_id,
            active_run.session_id,
        )
        if self._is_session_prompt_active(active_run.session_id):
            self._cancel_session_prompt(active_run.session_id)

        job = await We0CronStorage.get_job(active_run.job_id)
        if job is not None:
            error_text = (
                f"runtime cleanup: previous {active_run.execution_mode} cron run timed out "
                f"after {_EXECUTION_TIMEOUT_SECONDS:.0f}s and was force-cleaned"
            )
            await self._record_failure(
                job,
                error_text,
                started_at=active_run.started_at,
            )
            await self._retire_after_attempt(
                job,
                past_due_at=We0CronSchedule.is_past_due_at(job, now_ms=now_ms),
            )

        await We0CronStorage.clear_active_run(active_run.job_id)
        self._maybe_reset_session_status(active_run.session_id)

    async def _prompt_job(self, job: We0CronJob, session_id: str) -> str:
        prompt_input = PromptInput(
            session_id=session_id,
            model=await self._resolve_model(session_id, override=job.model),
            agent=await self._resolve_agent(session_id),
            variant="we0_profile_cron",
            parts=[
                TextPart(
                    id="",
                    message_id="",
                    session_id="",
                    text=We0CronPromptBuilder.build(job),
                    synthetic=True,
                ),
            ],
            mode=AgentMode.IM,
        )
        response = await SessionPrompt.prompt(prompt_input)
        rendered = render_assistant_text(response) if response is not None else None
        return We0CronDeliveryPolicy.normalized_output(rendered)

    async def _deliver_to_chat(self, *, chat_id: str, text: str) -> None:
        await TelegramNativeControl.send_message_from_settings(
            chat_id=chat_id,
            text=text,
            project_root=self._project_dir,
        )
        conversation = IMConversationRef(platform="telegram", chat_id=chat_id)
        if str(chat_id).startswith("-"):
            await GroupLogStorage.record_outbound(conversation, text)
            return
        await ChatLogStorage.record_outbound(conversation, text)

    async def _target_session_id(self, job: We0CronJob) -> str:
        if job.execution_mode == "main":
            heartbeat = HeartbeatService.get_or_create(project_dir=self._project_dir)
            return await heartbeat.ensure_internal_session_id()
        row = await Session.create(
            title=f"⏰ Cron: {job.name}",
            is_incognito=True,
        )
        return row.id

    @staticmethod
    async def _resolve_model(session_id: str, *, override: str | None = None) -> MessageModel:
        if override:
            provider_id, model_id = We0CronService._split_model_ref(override)
            if provider_id and model_id:
                return MessageModel(provider_id=provider_id, model_id=model_id)
        try:
            return await Session.get_last_model(session_id)
        except Exception:
            provider_id, model_id = model_card_manager.get_tier_model_ids("fast")
            return MessageModel(provider_id=provider_id, model_id=model_id)

    @staticmethod
    async def _resolve_agent(session_id: str) -> str:
        last_agent = await Session.get_last_user_agent(session_id)
        if last_agent:
            return last_agent
        return await Agent.default_agent()

    @staticmethod
    def _split_model_ref(value: str) -> tuple[str | None, str | None]:
        provider_id, _, model_id = value.partition(":")
        normalized_provider = provider_id.strip()
        normalized_model = model_id.strip()
        if not normalized_provider or not normalized_model:
            return None, None
        return normalized_provider, normalized_model

    @staticmethod
    def _maybe_reset_session_status(session_id: str) -> None:
        try:
            SessionStatus.set(session_id, StatusIdle())
        except LookupError:
            return

    @staticmethod
    def _is_session_prompt_active(session_id: str) -> bool:
        try:
            return SessionPrompt.is_active(session_id)
        except LookupError:
            return False

    @staticmethod
    def _cancel_session_prompt(session_id: str) -> None:
        try:
            SessionPrompt.cancel(session_id)
        except LookupError:
            return

    @classmethod
    def get_or_create(cls, *, project_dir: str) -> "We0CronService":
        key = cls._instance_key(project_dir)
        if key not in cls._instances:
            cls._instances[key] = cls(project_dir=project_dir)
        return cls._instances[key]

    @staticmethod
    def _instance_key(project_dir: str) -> tuple[str, str]:
        return (
            str(Path(project_dir).expanduser().resolve()),
            Constants.PathConstants.we0_profile_name,
        )

    @classmethod
    def stop_for_project(cls, project_dir: str) -> None:
        key = cls._instance_key(project_dir)
        service = cls._instances.pop(key, None)
        if service is None:
            return
        service.stop()


@dataclass(slots=True)
class We0CronRunResult:
    result: str
    error: str | None = None
