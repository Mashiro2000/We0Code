"""Cron domain entities"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class CronTask(BaseModel):
    """A single scheduled cron task.

    The ``durable`` field is *runtime-only* — it is stripped before writing to disk.
    """
    id: str = Field(..., description="Unique 8-char hex job ID")
    cron: str = Field(
        ...,
        description='Standard 5-field cron expression in local time: "M H DoM Mon DoW" '
                    '(e.g. "*/5 * * * *" = every 5 minutes, "30 14 28 2 *" = Feb 28 at 2:30pm local once).',
    )
    prompt: str = Field(..., description="The prompt to enqueue at each fire time.")
    created_at: float = Field(..., description="Creation timestamp in milliseconds")
    recurring: Optional[bool] = Field(
        default=None,
        description="true (default) = fire on every cron match until deleted or auto-expired after 3 days. "
                    'false = fire once at the next match, then auto-delete. Use false for "remind me at X" '
                    "one-shot requests with pinned minute/hour/dom/month.",
    )
    permanent: Optional[bool] = Field(default=None, description="True to exempt from 3-day auto-expiry")
    durable: Optional[bool] = Field(default=None, exclude=True,
                                    description="Runtime-only: True = file-backed, False = session-only")


class CronCreateOutput(BaseModel):
    """Return value of CronCreate tool"""
    id: str = Field(..., description="The 8-char hex job ID")
    human_schedule: str = Field(..., description="Human-readable schedule description")
    recurring: bool = Field(..., description="Whether the job is recurring")
    durable: Optional[bool] = Field(default=None, description="Whether the job is persisted to file")


class CronListItem(BaseModel):
    """Single item in CronList output"""
    id: str = Field(..., description="The 8-char hex job ID")
    cron: str = Field(..., description="5-field cron expression")
    human_schedule: str = Field(..., description="Human-readable schedule description")
    prompt: str = Field(..., description="The prompt to enqueue")
    recurring: Optional[bool] = Field(default=None, description="Whether the job is recurring")
    durable: Optional[bool] = Field(default=None, description="Whether the job is persisted to file")
