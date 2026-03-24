from __future__ import annotations

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.new_ui.interaction_stack import PanelSurfaceKind
from we0_agent.new_ui.legacy_live_builder import LegacyLiveSurfaceBuilder
from we0_agent.new_ui.legacy_prompt_builder import LegacyPromptSurfaceBuilder
from we0_agent.new_ui.shell_adapter import ShellLiveViewAdapter, ShellPromptSessionAdapter
from we0_agent.new_ui.spec import LiveOverlayKind, SurfaceMode
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.visualize import _PermissionPanel


def test_legacy_prompt_surface_builder_emits_panel_interaction_and_widget_bundle() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    adapter._legacy._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="prompt-session",
            permission="edit",
            patterns=["src/app.py"],
            message="Need to patch the file.",
        )
    )

    state = LegacyPromptSurfaceBuilder.build(adapter._bridge.snapshot())

    assert state.request.surface_mode == SurfaceMode.PROMPT
    assert state.request.role.value == "solo"
    assert state.interaction_snapshot.panel is not None
    assert state.interaction_snapshot.panel.kind == PanelSurfaceKind.PROMPT_PERMISSION
    assert state.request.widgets is not None
    assert state.request.widgets.panel[0].widget_id == "prompt-panel-permission"


def test_legacy_live_surface_builder_emits_overlay_lane_and_widget_bundle() -> None:
    adapter = ShellLiveViewAdapter(session_id="live-session", interactive_keyboard=True)
    adapter._legacy._enqueue_overlay(
        "permission",
        _PermissionPanel(
            call_id="perm-1",
            permission="edit",
            patterns=["src/app.py"],
            message="Need permission",
        ),
    )

    state = LegacyLiveSurfaceBuilder.build(adapter._bridge.snapshot())

    assert state.request.surface_mode == SurfaceMode.LIVE
    assert state.interaction_snapshot.overlay_lane.active is not None
    assert state.interaction_snapshot.overlay_lane.active.kind == LiveOverlayKind.PERMISSION
    assert state.request.widgets is not None
    assert state.request.widgets.overlay[0].widget_id == "live-overlay-permission"


def test_legacy_builders_are_the_direct_entrypoints_after_state_builder_removal() -> None:
    assert LegacyPromptSurfaceBuilder.__module__ == "we0_agent.new_ui.legacy_prompt_builder"
    assert LegacyLiveSurfaceBuilder.__module__ == "we0_agent.new_ui.legacy_live_builder"
