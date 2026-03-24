from __future__ import annotations

import argparse
from pathlib import Path
from typing import Final, Literal

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.shell_adapter import ShellLiveViewAdapter, ShellPromptSessionAdapter
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.team_panel import TeamPanelMember, TeamPanelSnapshot
from we0_agent.ui.visualize import _PermissionPanel

PreviewScenario = Literal["prompt-permission", "live-permission", "live-team"]
_DEFAULT_SCENARIO: Final[PreviewScenario] = "live-permission"


def render_preview(
    scenario: PreviewScenario,
    *,
    width: int = 100,
    height: int = 28,
) -> str:
    viewport = Size(width=max(width, 40), height=max(height, 12))
    if scenario == "prompt-permission":
        return _render_prompt_permission(viewport)
    if scenario == "live-team":
        return _render_live_team(viewport)
    return _render_live_permission(viewport)


def _render_prompt_permission(viewport: Size) -> str:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "preview-prompt")
    adapter._legacy._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-preview",
            session_id="preview-prompt",
            permission="edit",
            patterns=["we0_agent/new_ui/window_hub.py"],
            message="Need to patch the routing layer.",
        )
    )
    snapshot = adapter.snapshot(viewport=viewport)
    return snapshot.scene.frame.text()


def _render_live_permission(viewport: Size) -> str:
    adapter = ShellLiveViewAdapter(session_id="preview-live", interactive_keyboard=True)
    adapter._legacy._input_buffer = "/team "
    adapter._legacy._team_notice_blocks["team-message-part:preview-1"] = "teammate analyst: routing permission upward"
    adapter._legacy._render_order.append(("team_notice", "team-message-part:preview-1"))
    adapter._legacy._enqueue_overlay(
        "permission",
        _PermissionPanel(
            call_id="perm-preview",
            permission="edit",
            patterns=["we0_agent/new_ui/window_runtime.py"],
            message="Need permission to edit the active presenter routing.",
        ),
    )
    snapshot = adapter.snapshot(viewport=viewport)
    return snapshot.scene.frame.text()


def _render_live_team(viewport: Size) -> str:
    adapter = ShellLiveViewAdapter(session_id="preview-team", interactive_keyboard=True)
    adapter._legacy._input_buffer = "@team-lead 继续拆 overlay"
    adapter._legacy._team_panel_selection_active = True
    adapter._legacy._team_panel_selected_name = "analyst"
    adapter._legacy._team_panel_snapshot = TeamPanelSnapshot(
        team_name="preview",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="busy",
                status_text="Gesticulating for 14s",
            ),
            TeamPanelMember(
                agent_name="analyst",
                session_id="analyst-session",
                status_kind="busy",
                status_text="Reviewing window routing",
                pending_permission_count=1,
                pending_permission_preview="edit · we0_agent/new_ui/window.py",
            ),
            TeamPanelMember(
                agent_name="reviewer",
                session_id="reviewer-session",
                status_kind="idle",
                status_text="Idle for 9s",
            ),
        ),
    )
    snapshot = adapter.snapshot(viewport=viewport)
    return snapshot.scene.frame.text()


def main() -> None:
    parser = argparse.ArgumentParser(description="Render deterministic new_ui preview scenarios.")
    parser.add_argument(
        "scenario",
        nargs="?",
        default=_DEFAULT_SCENARIO,
        choices=("prompt-permission", "live-permission", "live-team"),
        help="Preview scenario to render.",
    )
    parser.add_argument("--width", type=int, default=100, help="Viewport width.")
    parser.add_argument("--height", type=int, default=28, help="Viewport height.")
    args = parser.parse_args()
    print(render_preview(args.scenario, width=args.width, height=args.height))


if __name__ == "__main__":
    main()
