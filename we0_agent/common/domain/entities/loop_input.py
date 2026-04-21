from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.runtime_context import RuntimeExecutionContext


class LoopInput(BaseModel):
    session_id: str
    resume_existing: Optional[bool] = Field(default=None)
    retry_of_message_id: Optional[str] = Field(default=None)
    mode: Optional[AgentMode] = Field(default=None)
    source: Optional[ChannelSource] = Field(default=None)
    user_id: Optional[str] = None  # e.g. "telegram:123456" for memory isolation
    fork_context_messages: Optional[List[Dict[str, Any]]] = Field(default=None)
    runtime_context: Optional[RuntimeExecutionContext] = Field(default=None)
    """Pre-serialized model messages from parent session to prepend to API calls.

    1:1 with CC's ``cacheSafeParams.forkContextMessages``. When set, these
    messages are prepended to the model message list on every turn, giving
    the fork agent visibility into the parent conversation without writing
    to DB or modifying the system prompt (cache-safe).
    """
