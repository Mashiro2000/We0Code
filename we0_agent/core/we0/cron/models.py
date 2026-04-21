from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator


We0CronScheduleType = Literal["cron", "at", "every"]
We0CronExecutionMode = Literal["main", "isolated"]


class We0CronJob(BaseModel):
    model_config = ConfigDict()

    id: str
    name: str
    schedule_type: We0CronScheduleType = "cron"
    schedule: str
    prompt: str
    execution_mode: We0CronExecutionMode = "isolated"
    recurring: bool = True
    enabled: bool = True
    deliver_to_owner: bool = False
    deliver_to_chat_id: str | None = None
    model: str | None = None
    created_at: float
    updated_at: float
    last_run_at: float | None = None
    last_run_result: str | None = None
    run_count: int = 0

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_shape(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if "schedule" not in payload and "cron" in payload:
            payload["schedule"] = payload["cron"]
        if "schedule_type" not in payload:
            payload["schedule_type"] = "cron"
        if "deliver_to_chat_id" not in payload and "deliverTo" in payload:
            deliver_to = str(payload.get("deliverTo") or "").strip()
            payload["deliver_to_chat_id"] = deliver_to or None
        return payload

    @property
    def cron(self) -> str | None:
        if self.schedule_type != "cron":
            return None
        return self.schedule


class We0CronRun(BaseModel):
    model_config = ConfigDict()

    id: str
    job_id: str
    started_at: float
    completed_at: float
    result: str | None = None
    error: str | None = None
