from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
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
from we0_agent.new_ui.surface_config import LiveSurfaceConfig, PromptSurfaceConfig


class ShellSurfaceProfileBuilder:
    """为 shell 层提供稳定的 prompt/live surface profile。"""

    @staticmethod
    def prompt_session(
            *,
            agent_mode_slash_commands: Sequence[SlashCommandLike],
            shell_mode_slash_commands: Sequence[SlashCommandLike],
            editing_mode: EditingMode,
            session_id_provider: Callable[[], str | None],
            draft_provider: Callable[[], str],
            draft_setter: Callable[[str], None],
            app_name: str,
            task_panel_controller: TaskPanelControllerLike | None = None,
            mcp_panel_controller: McpPanelControllerLike | None = None,
            task_summary_store: TaskSummaryStoreLike | None = None,
    ) -> PromptSurfaceConfig:
        return PromptSurfaceConfig(
            agent_mode_slash_commands=agent_mode_slash_commands,
            shell_mode_slash_commands=shell_mode_slash_commands,
            editing_mode=editing_mode,
            session_id_provider=session_id_provider,
            draft_provider=draft_provider,
            draft_setter=draft_setter,
            app_name=app_name,
            task_panel_controller=task_panel_controller,
            mcp_panel_controller=mcp_panel_controller,
            task_summary_store=task_summary_store,
        )

    @staticmethod
    def interactive_live(
            *,
            session_id: str,
            cancel_event: asyncio.Event,
            processing_status: ActivityStatus,
            streaming_updates: bool,
            session_queue_user_message_cb: Callable[[str, str], Awaitable[None]] | None,
            session_command_handler: Callable[[str, str], Awaitable[str | None]] | None,
            session_btw_handler: Callable[[str, str, BtwPanelLike], Awaitable[None]] | None,
            draft_provider: Callable[[], str],
            draft_setter: Callable[[str], None],
            session_draft_provider: Callable[[str], str] | None,
            session_draft_setter: Callable[[str, str], None] | None,
            session_switch_cb: Callable[[str], Awaitable[None]] | None,
            slash_completions: Sequence[CompletionItemLike],
            file_root: Path | None,
            task_summary_store: TaskSummaryStoreLike | None = None,
            intro_renderable: RenderableType | None = None,
    ) -> LiveSurfaceConfig:
        return LiveSurfaceConfig(
            session_id=session_id,
            cancel_event=cancel_event,
            interactive_keyboard=True,
            streaming_updates=streaming_updates,
            assume_busy_until_session_status=True,
            session_queue_user_message_cb=session_queue_user_message_cb,
            session_command_handler=session_command_handler,
            session_btw_handler=session_btw_handler,
            draft_provider=draft_provider,
            draft_setter=draft_setter,
            session_draft_provider=session_draft_provider,
            session_draft_setter=session_draft_setter,
            session_switch_cb=session_switch_cb,
            task_summary_store=task_summary_store,
            idle_status=None,
            default_content_status=processing_status,
            slash_completions=slash_completions,
            file_root=file_root,
            intro_renderable=intro_renderable,
        )

    @staticmethod
    def background_live(
            *,
            session_id: str,
            cancel_event: asyncio.Event,
            processing_status: ActivityStatus,
            draft_provider: Callable[[], str],
            draft_setter: Callable[[str], None],
            task_summary_store: TaskSummaryStoreLike | None = None,
            welcome_renderable_provider: Callable[[], RenderableType | None] | None = None,
    ) -> LiveSurfaceConfig:
        return LiveSurfaceConfig(
            session_id=session_id,
            cancel_event=cancel_event,
            interactive_keyboard=False,
            streaming_updates=True,
            draft_provider=draft_provider,
            draft_setter=draft_setter,
            task_summary_store=task_summary_store,
            idle_status=processing_status,
            default_content_status=processing_status,
            show_thinking_footer=False,
            welcome_renderable_provider=welcome_renderable_provider,
        )
