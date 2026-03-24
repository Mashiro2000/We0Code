from __future__ import annotations

from dataclasses import dataclass, field, replace

from we0_agent.new_ui.interaction_event import (
    ClearInlineWidgetEvent,
    ClearInputEvent,
    CloseModalEvent,
    ClosePanelEvent,
    DismissActiveOverlayEvent,
    EnqueueOverlayEvent,
    InteractionEventType,
    OpenModalEvent,
    OpenPanelEvent,
    SetInlineWidgetEvent,
    SetInputEvent,
)
from we0_agent.new_ui.interaction_stack import (
    InteractionStackController,
    InteractionStackSnapshot,
    ModalTicket,
    PanelTicket,
)
from we0_agent.new_ui.overlay import OverlayTicket
from we0_agent.new_ui.spec import BoxSlot, SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.widget import Widget
from we0_agent.new_ui.window import (
    InteractionRequestContext,
    InteractionRoute,
    WindowPolicyRegistry,
    WindowRole,
)
from we0_agent.new_ui.window_session import (
    SessionViewportState,
    SessionWindowController,
)


@dataclass(frozen=True, slots=True)
class WindowBinding:
    window_id: str
    session_id: str
    role: WindowRole
    active: bool = False


@dataclass(frozen=True, slots=True)
class WindowHubUpdate:
    route: InteractionRoute
    presenter_binding: WindowBinding
    presenter_state: SessionViewportState


@dataclass(slots=True)
class WindowBindingRegistry:
    _bindings_by_window: dict[str, WindowBinding] = field(default_factory=dict)
    _window_for_session: dict[str, str] = field(default_factory=dict)
    _active_window_id: str | None = None

    def bind(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
            active: bool = False,
    ) -> WindowBinding:
        existing = self._bindings_by_window.get(window_id)
        if existing is not None and existing.session_id != session_id:
            self._window_for_session.pop(existing.session_id, None)
        existing_window_id = self._window_for_session.get(session_id)
        if existing_window_id is not None and existing_window_id != window_id:
            self._bindings_by_window.pop(existing_window_id, None)
            if self._active_window_id == existing_window_id:
                self._active_window_id = None
        binding = WindowBinding(
            window_id=window_id,
            session_id=session_id,
            role=role,
            active=False,
        )
        self._bindings_by_window[window_id] = binding
        self._window_for_session[session_id] = window_id
        if active or self._active_window_id is None or self._active_window_id == window_id:
            return self.activate_window(window_id)
        return binding

    def binding_for_window(self, window_id: str) -> WindowBinding | None:
        return self._bindings_by_window.get(window_id)

    def binding_for_session(self, session_id: str) -> WindowBinding | None:
        window_id = self._window_for_session.get(session_id)
        if window_id is None:
            return None
        return self._bindings_by_window.get(window_id)

    def activate_window(self, window_id: str) -> WindowBinding:
        binding = self._bindings_by_window.get(window_id)
        if binding is None:
            raise LookupError(f"window is not bound: {window_id}")
        updated: dict[str, WindowBinding] = {}
        for current_window_id, current in self._bindings_by_window.items():
            updated[current_window_id] = replace(
                current,
                active=current_window_id == window_id,
            )
        self._bindings_by_window = updated
        self._active_window_id = window_id
        return updated[window_id]

    def activate_session(self, session_id: str) -> WindowBinding:
        binding = self.binding_for_session(session_id)
        if binding is None:
            raise LookupError(f"session is not bound: {session_id}")
        return self.activate_window(binding.window_id)

    def foreground_session_id(self) -> str | None:
        if self._active_window_id is None:
            return None
        binding = self._bindings_by_window.get(self._active_window_id)
        return binding.session_id if binding is not None else None

    def presenter_candidates(self) -> tuple[str, ...]:
        candidates: list[str] = []
        foreground = self.foreground_session_id()
        if foreground:
            candidates.append(foreground)
        for binding in self._bindings_by_window.values():
            if binding.session_id not in candidates:
                candidates.append(binding.session_id)
        return tuple(candidates)


@dataclass(slots=True)
class SessionWindowHub:
    controller: SessionWindowController = field(default_factory=SessionWindowController)
    bindings: WindowBindingRegistry = field(default_factory=WindowBindingRegistry)
    policies: WindowPolicyRegistry = field(default_factory=WindowPolicyRegistry)
    _overlay_widgets: dict[str, dict[str, tuple[Widget, ...]]] = field(default_factory=dict)
    _base_surface_modes: dict[str, SurfaceMode] = field(default_factory=dict)

    def bind_window(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
            active: bool = False,
    ) -> WindowBinding:
        self.controller.bind_window(
            window_id=window_id,
            session_id=session_id,
            role=role,
        )
        return self.bindings.bind(
            window_id=window_id,
            session_id=session_id,
            role=role,
            active=active,
        )

    def activate_session(self, session_id: str) -> WindowBinding:
        return self.bindings.activate_session(session_id)

    def binding_for_session(self, session_id: str) -> WindowBinding | None:
        return self.bindings.binding_for_session(session_id)

    def apply_event(self, event: InteractionEventType) -> WindowHubUpdate:
        route, presenter_binding = self._resolve_route(event.request)
        current = self.controller.cached_state(presenter_binding.session_id)
        current_surface_mode = current.surface_mode if current is not None else SurfaceMode.PROMPT
        current_interaction = current.interaction if current is not None else InteractionStackSnapshot()
        current_widgets = current.widgets if current is not None else WidgetBundle()

        next_interaction, next_widgets, next_surface_mode = self._apply(
            event=event,
            presenter_session_id=presenter_binding.session_id,
            route=route,
            interaction=current_interaction,
            widgets=current_widgets,
            current_surface_mode=current_surface_mode,
        )
        presenter_state = self.controller.update_state(
            session_id=presenter_binding.session_id,
            surface_mode=next_surface_mode,
            interaction=next_interaction,
            widgets=next_widgets,
        )
        return WindowHubUpdate(
            route=route,
            presenter_binding=presenter_binding,
            presenter_state=presenter_state,
        )

    def _resolve_route(
            self,
            request: InteractionRequestContext,
    ) -> tuple[InteractionRoute, WindowBinding]:
        normalized = self._normalize_request(request)
        role = self._role_for_request(normalized)
        route = self.policies.get(role).resolve_route(normalized)
        presenter_binding = self.bindings.binding_for_session(route.presenter_session_id)
        if presenter_binding is None:
            raise LookupError(
                f"presenter session is not bound: {route.presenter_session_id}"
            )
        return route, presenter_binding

    def _normalize_request(self, request: InteractionRequestContext) -> InteractionRequestContext:
        presenter_candidates = request.presenter_candidates or self.bindings.presenter_candidates()
        foreground_session_id = request.foreground_session_id or self.bindings.foreground_session_id()
        window_session_id = request.window_session_id or request.source_session_id
        return replace(
            request,
            window_session_id=window_session_id,
            foreground_session_id=foreground_session_id,
            presenter_candidates=presenter_candidates,
        )

    def _role_for_request(self, request: InteractionRequestContext) -> WindowRole:
        binding = self.bindings.binding_for_session(request.window_session_id)
        if binding is not None:
            return binding.role
        if request.lead_session_id and request.lead_session_id == request.window_session_id:
            return WindowRole.LEAD
        if request.lead_session_id:
            return WindowRole.TEAMMATE
        return WindowRole.SOLO

    def _apply(
            self,
            *,
            event: InteractionEventType,
            presenter_session_id: str,
            route: InteractionRoute,
            interaction: InteractionStackSnapshot,
            widgets: WidgetBundle,
            current_surface_mode: SurfaceMode,
    ) -> tuple[InteractionStackSnapshot, WidgetBundle, SurfaceMode]:
        controller = InteractionStackController.from_snapshot(interaction)
        surface_mode = event.surface_mode or current_surface_mode

        if surface_mode != SurfaceMode.MODAL:
            self._base_surface_modes[presenter_session_id] = surface_mode

        if isinstance(event, OpenPanelEvent):
            controller.open_panel(
                PanelTicket(
                    panel_id=event.panel_id,
                    kind=event.panel_kind,
                    owner_session_id=route.owner_session_id,
                    title=event.title,
                    created_at_ms=event.created_at_ms,
                    blocks_input=event.blocks_input,
                )
            )
            return (
                controller.snapshot(),
                widgets.replace_slot(BoxSlot.PANEL, event.widgets),
                surface_mode,
            )

        if isinstance(event, ClosePanelEvent):
            controller.close_panel()
            return (
                controller.snapshot(),
                widgets.clear_slot(BoxSlot.PANEL),
                surface_mode,
            )

        if isinstance(event, EnqueueOverlayEvent):
            active_before = interaction.overlay_lane.active
            controller.enqueue_overlay(
                OverlayTicket(
                    overlay_id=event.overlay_id,
                    kind=event.overlay_kind,
                    owner_session_id=route.owner_session_id,
                    scope_session_id=event.scope_session_id or event.request.source_session_id,
                    created_at_ms=event.created_at_ms,
                )
            )
            overlay_widgets = self._overlay_widgets.setdefault(presenter_session_id, {})
            overlay_widgets[event.overlay_id] = event.widgets
            next_widgets = widgets
            if active_before is None:
                next_widgets = widgets.replace_slot(BoxSlot.OVERLAY, event.widgets)
            return (
                controller.snapshot(),
                next_widgets,
                event.surface_mode or SurfaceMode.LIVE,
            )

        if isinstance(event, DismissActiveOverlayEvent):
            active_before = interaction.overlay_lane.active
            controller.dismiss_active_overlay()
            overlay_widgets = self._overlay_widgets.setdefault(presenter_session_id, {})
            if active_before is not None:
                overlay_widgets.pop(active_before.overlay_id, None)
            next_interaction = controller.snapshot()
            active_after = next_interaction.overlay_lane.active
            next_overlay_widgets = ()
            if active_after is not None:
                next_overlay_widgets = overlay_widgets.get(active_after.overlay_id, ())
            return (
                next_interaction,
                widgets.replace_slot(BoxSlot.OVERLAY, next_overlay_widgets),
                surface_mode,
            )

        if isinstance(event, OpenModalEvent):
            self._base_surface_modes[presenter_session_id] = current_surface_mode
            controller.open_modal(
                ModalTicket(
                    modal_id=event.modal_id,
                    kind=event.modal_kind,
                    owner_session_id=route.owner_session_id,
                    title=event.title,
                    created_at_ms=event.created_at_ms,
                )
            )
            return (
                controller.snapshot(),
                widgets.replace_slot(BoxSlot.MODAL, event.widgets),
                SurfaceMode.MODAL,
            )

        if isinstance(event, CloseModalEvent):
            controller.close_modal()
            restored_mode = self._base_surface_modes.get(
                presenter_session_id,
                SurfaceMode.PROMPT,
            )
            if restored_mode == SurfaceMode.MODAL:
                restored_mode = SurfaceMode.PROMPT
            self._base_surface_modes[presenter_session_id] = restored_mode
            return (
                controller.snapshot(),
                widgets.clear_slot(BoxSlot.MODAL),
                restored_mode,
            )

        if isinstance(event, SetInlineWidgetEvent):
            controller.set_inline_widget(event.widget_state)
            return controller.snapshot(), widgets, surface_mode

        if isinstance(event, ClearInlineWidgetEvent):
            controller.set_inline_widget(None)
            return controller.snapshot(), widgets, surface_mode

        if isinstance(event, SetInputEvent):
            controller.set_input_state(event.input_state)
            return controller.snapshot(), widgets, surface_mode

        if isinstance(event, ClearInputEvent):
            controller.clear_input_state()
            return controller.snapshot(), widgets, surface_mode

        raise TypeError(f"unsupported interaction event: {type(event)!r}")
