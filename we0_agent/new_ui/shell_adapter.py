from __future__ import annotations

from collections.abc import Iterable
import shutil
from typing import Any, cast

from prompt_toolkit.enums import EditingMode

from we0_agent.new_ui.bridge_surface_runtime import (
    BridgeLiveSurfaceRuntime,
    BridgePromptSurfaceRuntime,
    LiveSurfaceSnapshot,
    PromptSurfaceSnapshot,
)
from we0_agent.new_ui.contracts import LiveSurface, PromptSessionSurface
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.host_types import PromptInputValue
from we0_agent.new_ui.legacy_bridge import LegacyLiveBridge, LegacyPromptBridge
from we0_agent.new_ui.surface_config import LiveSurfaceConfig, PromptSurfaceConfig
from we0_agent.new_ui.surface_status import LiveSurfaceStatus, PromptSurfaceStatus
from we0_agent.ui.prompt import CustomPromptSession as LegacyCustomPromptSession
from we0_agent.ui.visualize import LiveView as LegacyLiveView


PromptSessionSnapshot = PromptSurfaceSnapshot
LiveViewSnapshot = LiveSurfaceSnapshot


class _LegacyHostBoundary:
    """将 typed surface config 收敛到 legacy host 所需的唯一构造缝。"""

    @staticmethod
    def create_prompt_session(config: PromptSurfaceConfig) -> LegacyCustomPromptSession:
        return LegacyCustomPromptSession(
            **_LegacyHostBoundary._prompt_session_kwargs(config)
        )

    @staticmethod
    def create_live_view(config: LiveSurfaceConfig) -> LegacyLiveView:
        return LegacyLiveView(
            config.session_id,
            **_LegacyHostBoundary._live_view_kwargs(config),
        )

    @staticmethod
    def _prompt_session_kwargs(config: PromptSurfaceConfig) -> dict[str, Any]:
        return {
            "agent_mode_slash_commands": tuple(config.agent_mode_slash_commands),
            "shell_mode_slash_commands": tuple(config.shell_mode_slash_commands),
            "editing_mode": config.editing_mode,
            "session_id_provider": config.session_id_provider,
            "draft_provider": config.draft_provider,
            "draft_setter": config.draft_setter,
            "app_name": config.app_name,
            "task_panel_controller": config.task_panel_controller,
            "mcp_panel_controller": config.mcp_panel_controller,
            "task_summary_store": config.task_summary_store,
            "input_enabled": config.input_enabled,
            "input_block_message": config.input_block_message,
        }

    @staticmethod
    def _live_view_kwargs(config: LiveSurfaceConfig) -> dict[str, Any]:
        return {
            "cancel_event": config.cancel_event,
            "interactive_keyboard": config.interactive_keyboard,
            "streaming_updates": config.streaming_updates,
            "assume_busy_until_session_status": config.assume_busy_until_session_status,
            "queue_user_message_cb": config.queue_user_message_cb,
            "command_handler": config.command_handler,
            "btw_handler": config.btw_handler,
            "draft_provider": config.draft_provider,
            "draft_setter": config.draft_setter,
            "session_queue_user_message_cb": config.session_queue_user_message_cb,
            "session_command_handler": config.session_command_handler,
            "session_btw_handler": config.session_btw_handler,
            "session_draft_provider": config.session_draft_provider,
            "session_draft_setter": config.session_draft_setter,
            "session_switch_cb": config.session_switch_cb,
            "task_summary_store": config.task_summary_store,
            "idle_status": config.idle_status,
            "default_content_status": config.default_content_status,
            "show_thinking_footer": config.show_thinking_footer,
            "slash_completions": list(config.slash_completions),
            "file_root": config.file_root,
            "initial_team_notices": list(config.initial_team_notices),
            "welcome_renderable_provider": config.welcome_renderable_provider,
            "intro_renderable": config.intro_renderable,
        }


class ShellPromptSessionAdapter(PromptSessionSurface):
    def __init__(self, config: PromptSurfaceConfig | None = None, **kwargs: Any) -> None:
        self._config = config or PromptSurfaceConfig(**kwargs)
        self._legacy = _LegacyHostBoundary.create_prompt_session(self._config)
        self._bridge = LegacyPromptBridge(self._legacy)
        self._runtime = BridgePromptSurfaceRuntime()

    def __enter__(self) -> "ShellPromptSessionAdapter":
        self._legacy.__enter__()
        return self

    def __exit__(self, *_: object) -> None:
        self._legacy.__exit__()

    async def prompt(self) -> PromptInputValue:
        return cast(PromptInputValue, await self._legacy.prompt())

    def set_editing_mode(self, editing_mode: EditingMode) -> EditingMode:
        return self._legacy.set_editing_mode(editing_mode)

    def waiting_hint(self) -> tuple[str, str]:
        return self._legacy.waiting_hint()

    def status(self) -> PromptSurfaceStatus:
        style, text = self._legacy.waiting_hint()
        return PromptSurfaceStatus(
            waiting_hint_style=style,
            waiting_hint_text=text,
        )

    def restore_agent_mode(self) -> None:
        self._legacy.restore_agent_mode()

    def suppress_rendered_team_notice_ids(self, notice_ids: Iterable[str]) -> None:
        self._legacy.suppress_rendered_team_notice_ids(notice_ids)

    def clear_live_team_overlays(self) -> None:
        self._legacy.clear_live_team_overlays()

    def snapshot(self, *, viewport: Size | None = None) -> PromptSessionSnapshot:
        return self._runtime.snapshot(
            self._bridge,
            viewport=viewport or _terminal_viewport(),
        )


class ShellLiveViewAdapter(LiveSurface):
    def __init__(self, config: LiveSurfaceConfig | None = None, **kwargs: Any) -> None:
        self._config = config or LiveSurfaceConfig(**kwargs)
        self._legacy = _LegacyHostBoundary.create_live_view(self._config)
        self._bridge = LegacyLiveBridge(self._legacy)
        self._runtime = BridgeLiveSurfaceRuntime()

    async def run(self) -> None:
        await self._legacy.run()

    def status(self) -> LiveSurfaceStatus:
        panel = self._bridge.btw_panel()
        return LiveSurfaceStatus(
            rendered_team_notice_part_ids=tuple(self._legacy.rendered_team_notice_part_ids()),
            visible_btw_panel=bool(panel is not None and panel.is_visible),
        )

    def request_idle_exit_after_overlay(self) -> None:
        self._legacy._pending_idle_exit = True
        self._legacy._need_recompose = True

    def snapshot(self, *, viewport: Size | None = None) -> LiveViewSnapshot:
        return self._runtime.snapshot(
            self._bridge,
            viewport=viewport or _terminal_viewport(),
        )


def _terminal_viewport() -> Size:
    terminal = shutil.get_terminal_size(fallback=(80, 24))
    return Size(width=max(terminal.columns, 1), height=max(terminal.lines, 1))
