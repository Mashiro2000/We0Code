from __future__ import annotations

from dataclasses import dataclass, field

from we0_agent.new_ui.composer import (
    ContributionRegistry,
    LiveInputContribution,
    ModalBrowserContribution,
    PageComposer,
    PromptInputContribution,
    RuntimeFooterContribution,
    RuntimeQueuedEventContribution,
    RuntimeTaskPreviewContribution,
    StaticWidgetContribution,
)
from we0_agent.new_ui.driver import DriverResult, MemoryRenderTarget, RenderDriver, RenderTarget, \
    StaticViewportProvider, ViewportProvider
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.interaction_stack import InteractionStackSnapshot
from we0_agent.new_ui.runtime_state import SessionRuntimeSnapshot
from we0_agent.new_ui.spec import BodyAnchorMode, BoxSlot, SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.window import InteractionRequestContext, SessionWindow
from we0_agent.new_ui.window_runtime import WindowRuntimeBinder, WindowViewState


@dataclass(frozen=True, slots=True)
class WindowRenderResult:
    view_state: WindowViewState
    driver_result: DriverResult


@dataclass(slots=True)
class DefaultWindowContributionFactory:
    def build(
            self,
            view_state: WindowViewState,
            *,
            widgets: WidgetBundle | None = None,
    ) -> ContributionRegistry:
        registry = ContributionRegistry()
        registry.body_scroll_offset = widgets.body_scroll_offset if widgets is not None else 0
        registry.body_anchor = widgets.body_anchor if widgets is not None else BodyAnchorMode.BOTTOM
        registry.register(RuntimeTaskPreviewContribution())
        registry.register(RuntimeQueuedEventContribution())
        if widgets is None or widgets.allow_default_footer:
            registry.register(RuntimeFooterContribution())
        bundle = widgets or WidgetBundle()
        for slot, slot_widgets in (
                (BoxSlot.BODY, bundle.body),
                (BoxSlot.PANEL, bundle.panel),
                (BoxSlot.OVERLAY, bundle.overlay),
                (BoxSlot.INPUT, bundle.input),
                (BoxSlot.FOOTER, bundle.footer),
                (BoxSlot.MODAL, bundle.modal),
        ):
            if not slot_widgets:
                continue
            registry.register(
                StaticWidgetContribution(
                    slot=slot,
                    widgets=slot_widgets,
                    priority=50,
                )
            )

        input_state = view_state.interaction.input_state
        prompt = input_state.prompt if input_state is not None else "❯"
        draft = input_state.text if input_state is not None else ""
        placeholder = input_state.placeholder if input_state is not None else ""
        draft_id = input_state.draft_id if input_state is not None else ""

        if bundle.input:
            return registry

        if not bundle.allow_default_input:
            return registry

        if view_state.surface_mode == SurfaceMode.PROMPT:
            registry.register(
                PromptInputContribution(
                    draft=draft,
                    prompt=prompt,
                    placeholder=placeholder,
                    draft_id=draft_id,
                )
            )
        elif view_state.surface_mode == SurfaceMode.LIVE:
            registry.register(
                LiveInputContribution(
                    draft=draft,
                    prompt=prompt,
                    placeholder=placeholder,
                    draft_id=draft_id,
                )
            )
        elif view_state.surface_mode == SurfaceMode.MODAL and view_state.modal_page is not None:
            registry.register(
                ModalBrowserContribution(
                    widget_id=f"modal:{view_state.modal_page.kind.value}",
                    title=view_state.modal_page.kind.value,
                )
            )
        return registry


@dataclass(slots=True)
class WindowRenderCoordinator:
    binder: WindowRuntimeBinder = field(default_factory=WindowRuntimeBinder)
    contribution_factory: DefaultWindowContributionFactory = field(default_factory=DefaultWindowContributionFactory)
    driver: RenderDriver = field(
        default_factory=lambda: RenderDriver(
            viewport_provider=StaticViewportProvider(Size(80, 24)),
            render_target=MemoryRenderTarget(),
        )
    )

    @classmethod
    def with_render_target(
            cls,
            *,
            viewport: Size,
            render_target: RenderTarget,
            viewport_provider: ViewportProvider | None = None,
    ) -> "WindowRenderCoordinator":
        return cls(
            driver=RenderDriver(
                viewport_provider=viewport_provider or StaticViewportProvider(viewport),
                render_target=render_target,
            )
        )

    def render(
            self,
            *,
            window: SessionWindow,
            request: InteractionRequestContext,
            runtime: SessionRuntimeSnapshot,
            interaction: InteractionStackSnapshot,
            surface_mode: SurfaceMode,
            widgets: WidgetBundle | None = None,
    ) -> WindowRenderResult:
        view_state = self.binder.bind(
            window=window,
            request=request,
            runtime=runtime,
            interaction=interaction,
            surface_mode=surface_mode,
        )
        registry = self.contribution_factory.build(view_state, widgets=widgets)
        self.driver.pipeline.composer = PageComposer(registry=registry)
        driver_result = self.driver.render(view_state.composition_context())
        return WindowRenderResult(
            view_state=view_state,
            driver_result=driver_result,
        )

    def reset(self) -> None:
        self.driver.reset()
