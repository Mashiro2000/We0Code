from __future__ import annotations

from dataclasses import dataclass, field

from we0_agent.new_ui.canvas_renderer import CanvasRenderResult, CanvasRenderer
from we0_agent.new_ui.composer import CompositionContext, CompositionResult, PageComposer
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.layout_engine import BoxLayoutEngine, LayoutPlan
from we0_agent.new_ui.page import (
    LivePageState,
    ModalPageState,
    PromptPageState,
    ResolvedPageLayout,
    RootBoxResolver,
)
from we0_agent.new_ui.runtime_state import SessionRuntimeSnapshot
from we0_agent.new_ui.spec import SurfaceMode


@dataclass(frozen=True, slots=True)
class RenderScene:
    context: CompositionContext
    composition: CompositionResult
    plan: LayoutPlan
    frame: CanvasRenderResult


@dataclass(slots=True)
class RenderPipeline:
    composer: PageComposer = field(default_factory=PageComposer)
    layout_engine: BoxLayoutEngine = field(default_factory=BoxLayoutEngine)
    renderer: CanvasRenderer = field(default_factory=CanvasRenderer)

    def render(self, context: CompositionContext, *, viewport: Size) -> RenderScene:
        composition = self.composer.compose(context)
        plan = self.layout_engine.layout(composition.tree, viewport=viewport)
        frame = self.renderer.render(composition.tree, plan)
        return RenderScene(
            context=context,
            composition=composition,
            plan=plan,
            frame=frame,
        )

    def render_prompt(
            self,
            *,
            prompt_state: PromptPageState,
            viewport: Size,
            runtime: SessionRuntimeSnapshot | None = None,
    ) -> RenderScene:
        layout = RootBoxResolver.resolve_prompt(prompt_state)
        context = CompositionContext(
            mode=SurfaceMode.PROMPT,
            layout=layout,
            runtime=runtime,
            prompt_state=prompt_state,
        )
        return self.render(context, viewport=viewport)

    def render_live(
            self,
            *,
            live_state: LivePageState,
            viewport: Size,
            runtime: SessionRuntimeSnapshot | None = None,
    ) -> RenderScene:
        layout = RootBoxResolver.resolve_live(live_state)
        context = CompositionContext(
            mode=SurfaceMode.LIVE,
            layout=layout,
            runtime=runtime,
            live_state=live_state,
        )
        return self.render(context, viewport=viewport)

    def render_modal(
            self,
            *,
            modal_state: ModalPageState,
            viewport: Size,
            runtime: SessionRuntimeSnapshot | None = None,
    ) -> RenderScene:
        layout = RootBoxResolver.resolve_modal(modal_state)
        context = CompositionContext(
            mode=SurfaceMode.MODAL,
            layout=layout,
            runtime=runtime,
            modal_state=modal_state,
        )
        return self.render(context, viewport=viewport)


class PageLayoutResolver:
    @staticmethod
    def resolve_prompt(prompt_state: PromptPageState) -> ResolvedPageLayout:
        return RootBoxResolver.resolve_prompt(prompt_state)

    @staticmethod
    def resolve_live(live_state: LivePageState) -> ResolvedPageLayout:
        return RootBoxResolver.resolve_live(live_state)

    @staticmethod
    def resolve_modal(modal_state: ModalPageState) -> ResolvedPageLayout:
        return RootBoxResolver.resolve_modal(modal_state)
