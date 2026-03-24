from __future__ import annotations

from we0_agent.new_ui import (
    ChoiceItem,
    ClearInputEvent,
    CloseModalEvent,
    DismissActiveOverlayEvent,
    EnqueueOverlayEvent,
    InputState,
    InteractionOrigin,
    InteractionRequestContext,
    LiveOverlayKind,
    ModalKind,
    OpenModalEvent,
    OpenPanelEvent,
    PanelSurfaceKind,
    SessionWindowHub,
    SetInputEvent,
    SurfaceMode,
    WidgetFactory,
    WindowRole,
)


def _permission_widget(widget_id: str, label: str):
    return WidgetFactory.choice(
        widget_id=widget_id,
        title="permission",
        question="Allow?",
        items=(ChoiceItem(option_id=label, label=label),),
    )


def test_window_hub_routes_teammate_subagent_overlay_to_active_presenter() -> None:
    hub = SessionWindowHub()
    hub.bind_window(window_id="lead-window", session_id="lead", role=WindowRole.LEAD)
    hub.bind_window(
        window_id="team-window",
        session_id="t2",
        role=WindowRole.TEAMMATE,
        active=True,
    )

    update = hub.apply_event(
        EnqueueOverlayEvent(
            event_id="evt-1",
            request=InteractionRequestContext(
                window_session_id="t2",
                source_session_id="sub-1",
                origin=InteractionOrigin.SUBAGENT,
                parent_session_id="t2",
                lead_session_id="lead",
            ),
            overlay_id="permission-1",
            overlay_kind=LiveOverlayKind.PERMISSION,
            widgets=(_permission_widget("permission-1-widget", "Once"),),
        )
    )

    assert update.route.owner_session_id == "lead"
    assert update.route.presenter_session_id == "t2"
    assert update.route.bubble_chain == ("sub-1", "t2", "lead")
    assert update.presenter_binding.window_id == "team-window"
    assert update.presenter_state.surface_mode == SurfaceMode.LIVE
    assert update.presenter_state.interaction.overlay_lane.active is not None
    assert update.presenter_state.interaction.overlay_lane.active.overlay_id == "permission-1"
    assert update.presenter_state.interaction.overlay_lane.active.owner_session_id == "lead"
    assert update.presenter_state.interaction.overlay_lane.active.scope_session_id == "sub-1"
    assert update.presenter_state.widgets.overlay[0].widget_id == "permission-1-widget"


def test_window_hub_promotes_queued_overlay_widget_on_dismiss() -> None:
    hub = SessionWindowHub()
    hub.bind_window(
        window_id="main",
        session_id="lead",
        role=WindowRole.SOLO,
        active=True,
    )

    first = hub.apply_event(
        EnqueueOverlayEvent(
            event_id="evt-1",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            overlay_id="permission-1",
            overlay_kind=LiveOverlayKind.PERMISSION,
            widgets=(_permission_widget("permission-1-widget", "Once"),),
        )
    )
    second = hub.apply_event(
        EnqueueOverlayEvent(
            event_id="evt-2",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            overlay_id="permission-2",
            overlay_kind=LiveOverlayKind.QUESTION,
            widgets=(_permission_widget("permission-2-widget", "Always"),),
        )
    )
    promoted = hub.apply_event(
        DismissActiveOverlayEvent(
            event_id="evt-3",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            surface_mode=SurfaceMode.LIVE,
        )
    )

    assert first.presenter_state.interaction.overlay_lane.active is not None
    assert second.presenter_state.interaction.overlay_lane.active is not None
    assert second.presenter_state.interaction.overlay_lane.active.overlay_id == "permission-1"
    assert second.presenter_state.interaction.overlay_lane.queued[0].overlay_id == "permission-2"
    assert second.presenter_state.widgets.overlay[0].widget_id == "permission-1-widget"
    assert promoted.presenter_state.interaction.overlay_lane.active is not None
    assert promoted.presenter_state.interaction.overlay_lane.active.overlay_id == "permission-2"
    assert promoted.presenter_state.interaction.overlay_lane.queued == ()
    assert promoted.presenter_state.widgets.overlay[0].widget_id == "permission-2-widget"


def test_window_hub_restores_previous_surface_mode_after_modal_closes() -> None:
    hub = SessionWindowHub()
    hub.bind_window(
        window_id="main",
        session_id="lead",
        role=WindowRole.SOLO,
        active=True,
    )
    panel_widget = WidgetFactory.command_browser(
        widget_id="tasks-panel",
        title="tasks",
        scope_id="lead",
        items=(),
    )
    modal_widget = WidgetFactory.command_browser(
        widget_id="model-selector",
        title="models",
        scope_id="lead",
        items=(),
    )

    panel = hub.apply_event(
        OpenPanelEvent(
            event_id="evt-panel",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            surface_mode=SurfaceMode.PROMPT,
            panel_id="tasks",
            panel_kind=PanelSurfaceKind.TASKS,
            widgets=(panel_widget,),
        )
    )
    opened = hub.apply_event(
        OpenModalEvent(
            event_id="evt-modal-open",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            modal_id="model",
            modal_kind=ModalKind.MODEL_SELECTOR,
            widgets=(modal_widget,),
        )
    )
    closed = hub.apply_event(
        CloseModalEvent(
            event_id="evt-modal-close",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
        )
    )

    assert panel.presenter_state.surface_mode == SurfaceMode.PROMPT
    assert panel.presenter_state.widgets.panel[0].widget_id == "tasks-panel"
    assert opened.presenter_state.surface_mode == SurfaceMode.MODAL
    assert opened.presenter_state.widgets.modal[0].widget_id == "model-selector"
    assert closed.presenter_state.surface_mode == SurfaceMode.PROMPT
    assert closed.presenter_state.widgets.modal == ()
    assert closed.presenter_state.widgets.panel[0].widget_id == "tasks-panel"


def test_window_hub_updates_and_clears_presenter_input_state() -> None:
    hub = SessionWindowHub()
    hub.bind_window(
        window_id="main",
        session_id="lead",
        role=WindowRole.SOLO,
        active=True,
    )

    updated = hub.apply_event(
        SetInputEvent(
            event_id="evt-input",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            input_state=InputState(
                owner_session_id="lead",
                text="draft",
                prompt="❯",
            ),
        )
    )
    cleared = hub.apply_event(
        ClearInputEvent(
            event_id="evt-clear",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
        )
    )

    assert updated.presenter_state.interaction.input_state is not None
    assert updated.presenter_state.interaction.input_state.text == "draft"
    assert cleared.presenter_state.interaction.input_state is None
