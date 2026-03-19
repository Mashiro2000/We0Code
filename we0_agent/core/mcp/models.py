from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SessionToolOverlay(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    tools: list[Any] = Field(default_factory=list)
    lazy_tool_names: set[str] = Field(default_factory=set)
    shadowed_tool_names: set[str] = Field(default_factory=set)
    attachment: Any = None
