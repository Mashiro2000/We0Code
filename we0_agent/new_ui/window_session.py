from __future__ import annotations

from dataclasses import dataclass, field, replace

from we0_agent.new_ui.interaction_stack import InteractionStackSnapshot
from we0_agent.new_ui.runtime_state import SessionRuntimeSnapshot
from we0_agent.new_ui.spec import SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.window import (
    InteractionRequestContext,
    SessionWindow,
    WindowReuseCoordinator,
    WindowRole,
)
from we0_agent.new_ui.window_render import WindowRenderCoordinator, WindowRenderResult


@dataclass(frozen=True, slots=True)
class SessionViewportState:
    session_id: str
    surface_mode: SurfaceMode
    interaction: InteractionStackSnapshot = field(default_factory=InteractionStackSnapshot)
    widgets: WidgetBundle = field(default_factory=WidgetBundle)


@dataclass(slots=True)
class SessionViewportStore:
    _states: dict[str, SessionViewportState] = field(default_factory=dict)

    def get(self, session_id: str) -> SessionViewportState | None:
        return self._states.get(session_id)

    def save(self, state: SessionViewportState) -> SessionViewportState:
        self._states[state.session_id] = state
        return state

    def ensure(self, *, session_id: str, surface_mode: SurfaceMode) -> SessionViewportState:
        existing = self._states.get(session_id)
        if existing is not None:
            if existing.surface_mode == surface_mode:
                return existing
            updated = replace(existing, surface_mode=surface_mode)
            self._states[session_id] = updated
            return updated
        created = SessionViewportState(session_id=session_id, surface_mode=surface_mode)
        self._states[session_id] = created
        return created


@dataclass(slots=True)
class SessionWindowController:
    reuse: WindowReuseCoordinator = field(default_factory=WindowReuseCoordinator)
    viewport_store: SessionViewportStore = field(default_factory=SessionViewportStore)
    renderer: WindowRenderCoordinator = field(default_factory=WindowRenderCoordinator)

    def bind_window(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
    ) -> SessionWindow:
        return self.reuse.bind(
            window_id=window_id,
            session_id=session_id,
            role=role,
        )

    def state_for(
            self,
            *,
            session_id: str,
            surface_mode: SurfaceMode,
    ) -> SessionViewportState:
        return self.viewport_store.ensure(
            session_id=session_id,
            surface_mode=surface_mode,
        )

    def cached_state(self, session_id: str) -> SessionViewportState | None:
        return self.viewport_store.get(session_id)

    def update_state(
            self,
            *,
            session_id: str,
            surface_mode: SurfaceMode | None = None,
            interaction: InteractionStackSnapshot | None = None,
            widgets: WidgetBundle | None = None,
    ) -> SessionViewportState:
        existing = self.viewport_store.get(session_id)
        resolved_surface_mode = surface_mode or (existing.surface_mode if existing is not None else SurfaceMode.PROMPT)
        current = self.viewport_store.ensure(
            session_id=session_id,
            surface_mode=resolved_surface_mode,
        )
        updated = SessionViewportState(
            session_id=session_id,
            surface_mode=resolved_surface_mode,
            interaction=interaction or current.interaction,
            widgets=widgets or current.widgets,
        )
        return self.viewport_store.save(updated)

    def render(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
            request: InteractionRequestContext,
            runtime: SessionRuntimeSnapshot,
            surface_mode: SurfaceMode,
            interaction: InteractionStackSnapshot | None = None,
            widgets: WidgetBundle | None = None,
    ) -> WindowRenderResult:
        window = self.bind_window(
            window_id=window_id,
            session_id=session_id,
            role=role,
        )
        state = self.viewport_store.ensure(
            session_id=session_id,
            surface_mode=surface_mode,
        )
        resolved_interaction = interaction or state.interaction
        resolved_widgets = widgets or state.widgets
        result = self.renderer.render(
            window=window,
            request=request,
            runtime=runtime,
            interaction=resolved_interaction,
            surface_mode=surface_mode,
            widgets=resolved_widgets,
        )
        self.viewport_store.save(
            SessionViewportState(
                session_id=session_id,
                surface_mode=surface_mode,
                interaction=resolved_interaction,
                widgets=resolved_widgets,
            )
        )
        return result
