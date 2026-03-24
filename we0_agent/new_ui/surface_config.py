from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from prompt_toolkit.enums import EditingMode
from rich.console import RenderableType

from we0_agent.new_ui.host_types import (
    ActivityStatus,
    BtwPanelLike,
    CompletionItemLike,
    McpPanelControllerLike,
    SlashCommandLike,
    TaskPanelControllerLike,
    TaskSummaryStoreLike,
)


def _default_session_id() -> str | None:
    return None


def _default_text() -> str:
    return ""


def _consume_text(_text: str) -> None:
    return None


def _input_enabled() -> bool:
    return True


@dataclass(frozen=True, slots=True)
class PromptSurfaceConfig:
    agent_mode_slash_commands: Sequence[SlashCommandLike] = ()
    shell_mode_slash_commands: Sequence[SlashCommandLike] = ()
    editing_mode: EditingMode = EditingMode.EMACS
    session_id_provider: Callable[[], str | None] = _default_session_id
    draft_provider: Callable[[], str] = _default_text
    draft_setter: Callable[[str], None] = _consume_text
    app_name: str = "we0"
    task_panel_controller: TaskPanelControllerLike | None = None
    mcp_panel_controller: McpPanelControllerLike | None = None
    task_summary_store: TaskSummaryStoreLike | None = None
    input_enabled: Callable[[], bool] = _input_enabled
    input_block_message: Callable[[], tuple[str, str] | None] | None = None


@dataclass(frozen=True, slots=True)
class LiveSurfaceConfig:
    session_id: str
    cancel_event: asyncio.Event | None = None
    interactive_keyboard: bool = True
    streaming_updates: bool = True
    assume_busy_until_session_status: bool = False
    queue_user_message_cb: Callable[[str], Awaitable[None]] | None = None
    command_handler: Callable[[str], Awaitable[str | None]] | None = None
    btw_handler: Callable[[str, BtwPanelLike], Awaitable[None]] | None = None
    draft_provider: Callable[[], str] = _default_text
    draft_setter: Callable[[str], None] = _consume_text
    session_queue_user_message_cb: Callable[[str, str], Awaitable[None]] | None = None
    session_command_handler: Callable[[str, str], Awaitable[str | None]] | None = None
    session_btw_handler: Callable[[str, str, BtwPanelLike], Awaitable[None]] | None = None
    session_draft_provider: Callable[[str], str] | None = None
    session_draft_setter: Callable[[str, str], None] | None = None
    session_switch_cb: Callable[[str], Awaitable[None]] | None = None
    task_summary_store: TaskSummaryStoreLike | None = None
    idle_status: ActivityStatus | None = None
    default_content_status: ActivityStatus = "responding"
    show_thinking_footer: bool = True
    slash_completions: Sequence[CompletionItemLike] = field(default_factory=tuple)
    file_root: Path | None = None
    initial_team_notices: Sequence[tuple[str, str]] = field(default_factory=tuple)
    welcome_renderable_provider: Callable[[], RenderableType | None] | None = None
    intro_renderable: RenderableType | None = None
