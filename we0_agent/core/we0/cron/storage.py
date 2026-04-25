from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import TypeVar

import aiofiles
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock
from we0_agent.core.we0.cron.models import (
    We0CronExecutionMode,
    We0CronJob,
    We0CronRun,
    We0CronScheduleType,
)

_MAX_RUNS_PER_JOB = 100
TDocument = TypeVar("TDocument", bound=BaseModel)


class We0CronDocument(BaseModel):
    model_config = ConfigDict()

    jobs: list[We0CronJob] = Field(default_factory=list)


class We0CronRunsDocument(BaseModel):
    model_config = ConfigDict()

    runs: list[We0CronRun] = Field(default_factory=list)


class We0CronActiveRun(BaseModel):
    model_config = ConfigDict()

    job_id: str
    session_id: str
    execution_mode: We0CronExecutionMode
    started_at: float


class We0CronRuntimeDocument(BaseModel):
    model_config = ConfigDict()

    active_runs: dict[str, We0CronActiveRun] = Field(default_factory=dict)


class We0CronStorage:
    ROOT: Path | None = None

    @classmethod
    def root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.we0_cron_path)

    @classmethod
    def jobs_path(cls) -> Path:
        return Path(Constants.PathConstants.we0_cron_jobs_path)

    @classmethod
    def runs_path(cls) -> Path:
        return Path(Constants.PathConstants.we0_cron_runs_path)

    @classmethod
    def runtime_path(cls) -> Path:
        return Path(Constants.PathConstants.we0_cron_runtime_path)

    @classmethod
    async def list_jobs(cls) -> list[We0CronJob]:
        return list((await cls._read_jobs_document()).jobs)

    @classmethod
    async def get_job(cls, job_id: str) -> We0CronJob | None:
        for job in (await cls._read_jobs_document()).jobs:
            if job.id == job_id:
                return job
        return None

    @classmethod
    async def create_job(
            cls,
            *,
            name: str,
            schedule_type: We0CronScheduleType,
            schedule: str,
            prompt: str,
            execution_mode: We0CronExecutionMode,
            recurring: bool,
            deliver_to_owner: bool,
            deliver_to_chat_id: str | None = None,
            model: str | None = None,
            enabled: bool = True,
    ) -> We0CronJob:
        now_ms = time.time() * 1000
        job = We0CronJob(
            id=uuid.uuid4().hex[:8],
            name=name,
            schedule_type=schedule_type,
            schedule=schedule,
            prompt=prompt,
            execution_mode=execution_mode,
            recurring=recurring,
            enabled=enabled,
            deliver_to_owner=deliver_to_owner,
            deliver_to_chat_id=(deliver_to_chat_id or "").strip() or None,
            model=model,
            created_at=now_ms,
            updated_at=now_ms,
        )
        document = await cls._read_jobs_document()
        document.jobs.append(job)
        await cls._write_jobs_document(document)
        return job

    @classmethod
    async def update_job(
            cls,
            job_id: str,
            *,
            name: str | None = None,
            schedule_type: We0CronScheduleType | None = None,
            schedule: str | None = None,
            prompt: str | None = None,
            execution_mode: We0CronExecutionMode | None = None,
            recurring: bool | None = None,
            deliver_to_owner: bool | None = None,
            deliver_to_chat_id: str | None = None,
            model: str | None = None,
            enabled: bool | None = None,
            last_run_at: float | None = None,
            last_run_result: str | None = None,
            run_count: int | None = None,
    ) -> We0CronJob | None:
        document = await cls._read_jobs_document()
        for index, job in enumerate(document.jobs):
            if job.id != job_id:
                continue
            updated = job.model_copy(update={
                "name": name if name is not None else job.name,
                "schedule_type": schedule_type if schedule_type is not None else job.schedule_type,
                "schedule": schedule if schedule is not None else job.schedule,
                "prompt": prompt if prompt is not None else job.prompt,
                "execution_mode": execution_mode if execution_mode is not None else job.execution_mode,
                "recurring": recurring if recurring is not None else job.recurring,
                "deliver_to_owner": (
                    deliver_to_owner if deliver_to_owner is not None else job.deliver_to_owner
                ),
                "deliver_to_chat_id": (
                    (deliver_to_chat_id or "").strip() or None
                    if deliver_to_chat_id is not None
                    else job.deliver_to_chat_id
                ),
                "model": model if model is not None else job.model,
                "enabled": enabled if enabled is not None else job.enabled,
                "last_run_at": last_run_at if last_run_at is not None else job.last_run_at,
                "last_run_result": (
                    last_run_result if last_run_result is not None else job.last_run_result
                ),
                "run_count": run_count if run_count is not None else job.run_count,
                "updated_at": time.time() * 1000,
            })
            document.jobs[index] = updated
            await cls._write_jobs_document(document)
            return updated
        return None

    @classmethod
    async def delete_job(
            cls,
            job_id: str,
            *,
            prune_runs: bool = True,
    ) -> bool:
        document = await cls._read_jobs_document()
        kept = [job for job in document.jobs if job.id != job_id]
        if len(kept) == len(document.jobs):
            return False
        document.jobs = kept
        await cls._write_jobs_document(document)
        if prune_runs:
            await cls._delete_runs_for_job(job_id)
        else:
            await cls.clear_active_run(job_id)
        return True

    @classmethod
    async def list_runs(cls, job_id: str | None = None, *, limit: int = 20) -> list[We0CronRun]:
        runs = list((await cls._read_runs_document()).runs)
        if job_id is not None:
            runs = [run for run in runs if run.job_id == job_id]
        runs.sort(key=lambda item: item.started_at, reverse=True)
        if limit > 0:
            return runs[:limit]
        return runs

    @classmethod
    async def append_run(
            cls,
            *,
            job_id: str,
            started_at: float,
            completed_at: float,
            result: str | None,
            error: str | None,
    ) -> We0CronRun:
        document = await cls._read_runs_document()
        run = We0CronRun(
            id=uuid.uuid4().hex[:8],
            job_id=job_id,
            started_at=started_at,
            completed_at=completed_at,
            result=result,
            error=error,
        )
        document.runs.append(run)
        document.runs = cls._prune_runs(document.runs)
        await cls._write_runs_document(document)
        return run

    @classmethod
    async def list_active_runs(cls) -> list[We0CronActiveRun]:
        document = await cls._read_runtime_document()
        return list(document.active_runs.values())

    @classmethod
    async def mark_active_run(
            cls,
            *,
            job_id: str,
            session_id: str,
            execution_mode: We0CronExecutionMode,
            started_at: float,
    ) -> We0CronActiveRun:
        document = await cls._read_runtime_document()
        entry = We0CronActiveRun(
            job_id=job_id,
            session_id=session_id,
            execution_mode=execution_mode,
            started_at=started_at,
        )
        document.active_runs[job_id] = entry
        await cls._write_runtime_document(document)
        return entry

    @classmethod
    async def clear_active_run(cls, job_id: str) -> None:
        document = await cls._read_runtime_document()
        if job_id not in document.active_runs:
            return
        document.active_runs.pop(job_id, None)
        await cls._write_runtime_document(document)

    @classmethod
    async def clear_all_active_runs(cls) -> None:
        document = await cls._read_runtime_document()
        if not document.active_runs:
            return
        document.active_runs.clear()
        await cls._write_runtime_document(document)

    @classmethod
    async def _delete_runs_for_job(cls, job_id: str) -> None:
        document = await cls._read_runs_document()
        kept = [run for run in document.runs if run.job_id != job_id]
        if len(kept) == len(document.runs):
            return
        document.runs = kept
        await cls._write_runs_document(document)
        await cls.clear_active_run(job_id)

    @classmethod
    async def _read_jobs_document(cls) -> We0CronDocument:
        return await cls._read_document(
            cls.jobs_path(),
            We0CronDocument,
        )

    @classmethod
    async def _write_jobs_document(cls, document: We0CronDocument) -> None:
        await cls._write_document(cls.jobs_path(), document)

    @classmethod
    async def _read_runs_document(cls) -> We0CronRunsDocument:
        return await cls._read_document(
            cls.runs_path(),
            We0CronRunsDocument,
        )

    @classmethod
    async def _write_runs_document(cls, document: We0CronRunsDocument) -> None:
        document.runs = cls._prune_runs(document.runs)
        await cls._write_document(cls.runs_path(), document)

    @classmethod
    async def _read_runtime_document(cls) -> We0CronRuntimeDocument:
        return await cls._read_document(
            cls.runtime_path(),
            We0CronRuntimeDocument,
        )

    @classmethod
    async def _write_runtime_document(cls, document: We0CronRuntimeDocument) -> None:
        await cls._write_document(cls.runtime_path(), document)

    @classmethod
    async def _read_document(
            cls,
            path: Path,
            document_type: type[TDocument],
    ) -> TDocument:
        if not path.is_file():
            return document_type()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = (await handle.read()).strip()
        if not raw:
            return document_type()
        try:
            return document_type.model_validate_json(raw)
        except Exception:
            return document_type()

    @classmethod
    async def _write_document(
            cls,
            path: Path,
            document: BaseModel,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")

    @staticmethod
    def _prune_runs(runs: list[We0CronRun]) -> list[We0CronRun]:
        grouped: dict[str, list[We0CronRun]] = {}
        for run in runs:
            grouped.setdefault(run.job_id, []).append(run)

        kept: list[We0CronRun] = []
        for items in grouped.values():
            items.sort(key=lambda item: item.started_at, reverse=True)
            kept.extend(items[:_MAX_RUNS_PER_JOB])
        kept.sort(key=lambda item: item.started_at, reverse=True)
        return kept
