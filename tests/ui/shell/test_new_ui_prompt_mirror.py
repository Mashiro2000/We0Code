from __future__ import annotations

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.new_ui import MemoryRenderTarget, SessionSceneRuntime, Size, StaticViewportProvider
from we0_agent.new_ui.bridge_surface_runtime import BridgePromptSurfaceRuntime, PromptSurfaceSnapshot
from we0_agent.new_ui.shell_adapter import ShellPromptSessionAdapter
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel


def test_bridge_prompt_surface_runtime_uses_session_scene_runtime_pipeline() -> None:
    render_target = MemoryRenderTarget()
    runtime = SessionSceneRuntime(
        viewport_provider=StaticViewportProvider(Size(80, 24)),
        render_target=render_target,
    )
    surface_runtime = BridgePromptSurfaceRuntime(runtime=runtime)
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

    snapshot = surface_runtime.snapshot(adapter._bridge, viewport=Size(90, 26))

    assert isinstance(snapshot, PromptSurfaceSnapshot)
    assert snapshot.page_state.prompt_permission_open is True
    assert "prompt-panel-permission" in snapshot.scene.composition.tree.widget_ids()
    assert len(render_target.submitted) == 1
