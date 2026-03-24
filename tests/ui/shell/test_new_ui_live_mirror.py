from __future__ import annotations

from we0_agent.new_ui import MemoryRenderTarget, SessionSceneRuntime, Size, StaticViewportProvider
from we0_agent.new_ui.bridge_surface_runtime import BridgeLiveSurfaceRuntime, LiveSurfaceSnapshot
from we0_agent.new_ui.shell_adapter import ShellLiveViewAdapter
from we0_agent.ui.visualize import _PermissionPanel


def test_bridge_live_surface_runtime_uses_session_scene_runtime_pipeline() -> None:
    render_target = MemoryRenderTarget()
    runtime = SessionSceneRuntime(
        viewport_provider=StaticViewportProvider(Size(80, 24)),
        render_target=render_target,
    )
    surface_runtime = BridgeLiveSurfaceRuntime(runtime=runtime)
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

    snapshot = surface_runtime.snapshot(adapter._bridge, viewport=Size(90, 26))

    assert isinstance(snapshot, LiveSurfaceSnapshot)
    assert snapshot.page_state.active_overlay() is not None
    assert "live-overlay-permission" in snapshot.scene.composition.tree.widget_ids()
    assert len(render_target.submitted) == 1
