from typing import Optional

from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource


class LoopInput(BaseModel):
    session_id: str
    resume_existing: Optional[bool] = Field(default=None)
    mode: Optional[AgentMode] = Field(default=None)
    source: Optional[ChannelSource] = Field(default=None)
    user_id: Optional[str] = None  # e.g. "telegram:123456" for memory isolation
