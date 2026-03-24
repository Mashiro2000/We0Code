from __future__ import annotations

from dataclasses import dataclass, field

from we0_agent.new_ui.driver import MemoryRenderTarget, RenderTarget, StaticViewportProvider
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.interaction_event import InteractionEventType
from we0_agent.new_ui.interaction_stack import InteractionStackSnapshot
from we0_agent.new_ui.runtime_state import SessionRuntimeSnapshot
from we0_agent.new_ui.spec import SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.window import InteractionRequestContext, WindowRole
from we0_agent.new_ui.window_hub import SessionWindowHub, WindowBinding, WindowHubUpdate
from we0_agent.new_ui.window_render import WindowRenderCoordinator, WindowRenderResult
from we0_agent.new_ui.window_session import SessionViewportState, SessionWindowController


@dataclass(frozen=True, slots=True)
class SessionSceneRenderRequest:
    window_id: str
    session_id: str
    role: WindowRole
    request: InteractionRequestContext
    runtime: SessionRuntimeSnapshot
    surface_mode: SurfaceMode
    interaction: InteractionStackSnapshot | None = None
    widgets: WidgetBundle | None = None


@dataclass(slots=True)
class SessionSceneRuntime:
    viewport_provider: StaticViewportProvider = field(
        default_factory=lambda: StaticViewportProvider(Size(80, 24))
    )
    render_target: RenderTarget = field(default_factory=MemoryRenderTarget)
    controller: SessionWindowController = field(init=False)
    hub: SessionWindowHub = field(init=False)

    def __post_init__(self) -> None:
        self.controller = SessionWindowController(
            renderer=WindowRenderCoordinator.with_render_target(
                viewport=self.viewport_provider.viewport,
                render_target=self.render_target,
                viewport_provider=self.viewport_provider,
            )
        )
        self.hub = SessionWindowHub(controller=self.controller)

    def bind_window(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
            active: bool = False,
    ) -> WindowBinding:
        return self.hub.bind_window(
            window_id=window_id,
            session_id=session_id,
            role=role,
            active=active,
        )

    def activate_session(self, session_id: str) -> WindowBinding:
        return self.hub.activate_session(session_id)

    def apply_event(self, event: InteractionEventType) -> WindowHubUpdate:
        return self.hub.apply_event(event)

    def cached_state(self, session_id: str) -> SessionViewportState | None:
        return self.controller.cached_state(session_id)

    def render(
            self,
            request: SessionSceneRenderRequest,
            *,
            viewport: Size | None = None,
    ) -> WindowRenderResult:
        if viewport is not None:
            self.viewport_provider.viewport = viewport
        return self.controller.render(
            window_id=request.window_id,
            session_id=request.session_id,
            role=request.role,
            request=request.request,
            runtime=request.runtime,
            surface_mode=request.surface_mode,
            interaction=request.interaction,
            widgets=request.widgets,
        )

    def reset(self) -> None:
        self.controller.renderer.reset()
