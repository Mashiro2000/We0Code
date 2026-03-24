from __future__ import annotations

"""
bridge surface runtime。

这个文件只负责把 bridge 输入侧接到新的窗口主链：

bridge -> bridge snapshot -> builder -> SessionSceneRuntime -> surface snapshot

它不是 new_ui 的长期真相层，只是 cutover 前的输入边界 runtime facade。

TODO:
当 prompt/live 的真实运行时输入已经直接产出 typed runtime request 后，
删除或替换本文件，让上层直接进入 `scene_runtime.py`。
"""

from dataclasses import dataclass, field

from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.legacy_bridge import LegacyLiveBridge, LegacyPromptBridge
from we0_agent.new_ui.legacy_live_builder import LegacyLiveSurfaceBuilder
from we0_agent.new_ui.legacy_prompt_builder import LegacyPromptSurfaceBuilder
from we0_agent.new_ui.page import LivePageState, PromptPageState
from we0_agent.new_ui.pipeline import RenderScene
from we0_agent.new_ui.runtime_state import SessionRuntimeSnapshot
from we0_agent.new_ui.scene_runtime import SessionSceneRuntime


@dataclass(frozen=True, slots=True)
class PromptSurfaceSnapshot:
    page_state: PromptPageState
    runtime_snapshot: SessionRuntimeSnapshot
    scene: RenderScene


@dataclass(frozen=True, slots=True)
class LiveSurfaceSnapshot:
    page_state: LivePageState
    runtime_snapshot: SessionRuntimeSnapshot
    scene: RenderScene


@dataclass(slots=True)
class BridgePromptSurfaceRuntime:
    """Prompt 侧 bridge 输入的临时 runtime facade。"""

    runtime: SessionSceneRuntime = field(default_factory=SessionSceneRuntime)

    def snapshot(
            self,
            bridge: LegacyPromptBridge,
            *,
            viewport: Size,
    ) -> PromptSurfaceSnapshot:
        render_state = LegacyPromptSurfaceBuilder.build(bridge.snapshot())
        result = self.runtime.render(render_state.request, viewport=viewport)
        page_state = result.view_state.prompt_page
        if page_state is None:
            raise ValueError("prompt surface runtime requires prompt page state")
        return PromptSurfaceSnapshot(
            page_state=page_state,
            runtime_snapshot=render_state.runtime_snapshot,
            scene=result.driver_result.scene,
        )


@dataclass(slots=True)
class BridgeLiveSurfaceRuntime:
    """Live 侧 bridge 输入的临时 runtime facade。"""

    runtime: SessionSceneRuntime = field(default_factory=SessionSceneRuntime)

    def snapshot(
            self,
            bridge: LegacyLiveBridge,
            *,
            viewport: Size,
    ) -> LiveSurfaceSnapshot:
        render_state = LegacyLiveSurfaceBuilder.build(bridge.snapshot())
        result = self.runtime.render(render_state.request, viewport=viewport)
        page_state = result.view_state.live_page
        if page_state is None:
            raise ValueError("live surface runtime requires live page state")
        return LiveSurfaceSnapshot(
            page_state=page_state,
            runtime_snapshot=render_state.runtime_snapshot,
            scene=result.driver_result.scene,
        )
