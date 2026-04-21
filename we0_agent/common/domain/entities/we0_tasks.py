"""We0 task models for We0-style ongoing work tracking."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


We0TaskStatus = Literal["pending", "in_progress", "done", "blocked"]


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class We0Task(BaseModel):
    """One lightweight we0 task card."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    title: str
    status: We0TaskStatus = "pending"
    steps: list[str] = Field(default_factory=list)
    current_step: int = Field(default=0, alias="currentStep", serialization_alias="currentStep")
    thread: str | None = None
    created_at: str = Field(default_factory=_timestamp, alias="createdAt", serialization_alias="createdAt")
    updated_at: str = Field(default_factory=_timestamp, alias="updatedAt", serialization_alias="updatedAt")


class We0TaskDocument(BaseModel):
    """Serialized we0 task file."""

    model_config = ConfigDict(populate_by_name=True)

    tasks: list[We0Task] = Field(default_factory=list)
