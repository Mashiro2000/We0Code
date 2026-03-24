from __future__ import annotations

from dataclasses import dataclass

from we0_agent.new_ui.bridge_snapshot import LiveBridgeSnapshot, LiveBridgeSnapshotFactory, PromptBridgeSnapshot, \
    PromptBridgeSnapshotFactory
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.mcp_panel import McpPanel
from we0_agent.ui.prompt import CustomPromptSession, PromptMode, PromptStatus
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.question_ui import QuestionSelectionUI
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot
from we0_agent.ui.tasks_panel import TaskPanel
from we0_agent.ui.team_panel import TeamPanelSnapshot
from we0_agent.ui.visualize import LiveView, _ContentBlock, _PermissionPanel, _QueuedOverlay, _ToolCallBlock


@dataclass(frozen=True, slots=True)
class LegacyPromptBridge:
    surface: CustomPromptSession

    def snapshot(self) -> PromptBridgeSnapshot:
        return PromptBridgeSnapshotFactory.build(self)

    def session_id(self) -> str:
        return str(self.surface._session_id_provider() or "").strip()

    def mode(self) -> PromptMode:
        return self.surface._mode

    def status(self) -> PromptStatus:
        return self.surface._status

    def input_text(self) -> str:
        return str(self.surface._session.default_buffer.text or "")

    def prompt_permission_panel(self) -> PromptPermissionPanel | None:
        return self.surface._prompt_permission_panel

    def task_panel(self) -> TaskPanel:
        return self.surface._task_panel

    def mcp_panel(self) -> McpPanel:
        return self.surface._mcp_panel

    def task_summary_snapshot(self) -> SessionTaskSummarySnapshot:
        return self.surface._task_summary_snapshot

    def team_panel_selection_active(self) -> bool:
        return self.surface._team_panel_selection_active

    def team_panel_selected_name(self) -> str | None:
        return self.surface._team_panel_selected_name

    def team_panel_snapshot(self) -> TeamPanelSnapshot:
        return self.surface._team_panel_snapshot

    def external_input_block_message(self) -> tuple[str, str] | None:
        return self.surface._external_input_block_message()

    def live_overlay_lines(self) -> list[str]:
        lines: list[str] = []
        for overlay_kind, item_id in self.surface._live_team_overlay_order:
            if overlay_kind == "notice":
                text = self.surface._live_team_notice_blocks.get(item_id, "")
                if text:
                    lines.append(text)
                continue
            if overlay_kind == "response":
                text = self.surface._live_team_response_blocks.get(item_id, "")
                if text:
                    lines.append(text)
                continue
            if overlay_kind == "background_response":
                text = self.surface._live_background_response_blocks.get(item_id, "")
                if text:
                    lines.append(text)
        if self.surface._live_session_error_text.strip():
            lines.append(self.surface._live_session_error_text.strip())
        return lines


@dataclass(frozen=True, slots=True)
class LegacyLiveBridge:
    surface: LiveView

    def snapshot(self) -> LiveBridgeSnapshot:
        return LiveBridgeSnapshotFactory.build(self)

    def session_id(self) -> str:
        return str(self.surface._session_id or "").strip()

    def interactive_keyboard(self) -> bool:
        return self.surface._interactive_keyboard

    def input_text(self) -> str:
        return str(self.surface._input_buffer or "")

    def permission_scope_session_id(self) -> str:
        return str(self.surface._permission_scope_session_id or self.surface._session_id or "").strip()

    def active_overlay_kind(self) -> str | None:
        return self.surface._active_overlay_kind()

    def queued_overlays(self) -> tuple[_QueuedOverlay, ...]:
        return tuple(self.surface._overlay_queue)

    def permission_panel(self) -> _PermissionPanel | None:
        return self.surface._permission_panel

    def question_panel(self) -> QuestionSelectionUI | None:
        return self.surface._question_panel

    def btw_panel(self) -> BtwPanel | None:
        return self.surface._btw_panel

    def team_panel_selection_active(self) -> bool:
        return self.surface._team_panel_selection_active

    def team_panel_selected_name(self) -> str | None:
        return self.surface._team_panel_selected_name

    def team_panel_snapshot(self) -> TeamPanelSnapshot:
        return self.surface._team_panel_snapshot

    def completer_is_active(self) -> bool:
        completer = self.surface._completer
        return bool(completer is not None and completer.is_active)

    def has_active_content_animation(self) -> bool:
        return self.surface._has_active_content_animation()

    def has_live_tool_preview(self) -> bool:
        return self.surface._has_live_tool_preview()

    def tool_blocks(self) -> dict[str, _ToolCallBlock]:
        return self.surface._tool_blocks

    def queued_blocks(self) -> dict[str, str]:
        return self.surface._queued_blocks

    def system_blocks(self) -> dict[str, str]:
        return self.surface._system_blocks

    def team_notice_blocks(self) -> dict[str, str]:
        return self.surface._team_notice_blocks

    def content_blocks(self) -> dict[str, _ContentBlock]:
        return self.surface._content_blocks

    def render_order(self) -> list[tuple[str, str]]:
        return list(self.surface._render_order)
