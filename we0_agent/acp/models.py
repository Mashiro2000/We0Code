from __future__ import annotations

import asyncio
from collections.abc import Callable

from acp.schema import (
    AudioContentBlock,
    EmbeddedResourceContentBlock,
    HttpMcpServer,
    ImageContentBlock,
    McpServerStdio,
    PromptResponse,
    ResourceContentBlock,
    SseMcpServer,
    TextContentBlock,
)
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.session import MessageWithParts
from .config_options import ACPConfigState

PromptBlock = TextContentBlock | ImageContentBlock | AudioContentBlock | ResourceContentBlock | EmbeddedResourceContentBlock
McpServer = HttpMcpServer | SseMcpServer | McpServerStdio


class DemoSession(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    cwd: str
    model: MessageModel
    thinking_enabled: bool = False
    mode_id: str
    accumulated_cost: float = 0.0
    config: ACPConfigState = Field(default_factory=ACPConfigState)
    mcp_servers: list[McpServer] = Field(default_factory=list)
    active_prompt: asyncio.Task[PromptResponse] | None = None


class PromptTurnRuntimeResult(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    result: MessageWithParts | None = None
    visible_output_emitted: bool = False


class ACPBridgeState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    assistant_message_ids: set[str] = Field(default_factory=set)
    streamed_text_parts: set[str] = Field(default_factory=set)
    streamed_reasoning_parts: set[str] = Field(default_factory=set)
    tool_states: dict[str, str] = Field(default_factory=dict)
    unsubs: list[Callable[[], None]] = Field(default_factory=list)
    visible_output_emitted: bool = False
    last_usage_key: tuple[int, int, float] | None = None
    last_plan_key: tuple[tuple[str, str, str], ...] | None = None
