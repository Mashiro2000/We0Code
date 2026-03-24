from __future__ import annotations

from we0_agent.new_ui import (
    BackgroundJobKind,
    BackgroundJobState,
    InlineWidgetKind,
    InlineWidgetState,
    InteractionOrigin,
    InteractionRequestContext,
    InteractionStackController,
    ModalKind,
    ModalTicket,
    PanelSurfaceKind,
    PanelTicket,
    SessionMode,
    SessionRuntimeController,
    SessionWindowFactory,
    SurfaceMode,
    WindowRole,
    WindowRuntimeBinder,
)
from we0_agent.new_ui.runtime_state import InputBlockReason, InputBlocker


def test_window_runtime_binder_maps_prompt_permission_panel_to_prompt_page() -> None:
    factory = SessionWindowFactory()
    binder = WindowRuntimeBinder()
    window = factory.create(window_id="w1", bound_session_id="lead", role=WindowRole.SOLO)
    runtime = SessionRuntimeController(session_id="lead", mode=SessionMode.PLAN)
    runtime.push_input_blocker(
        InputBlocker(
            reason=InputBlockReason.EXTERNAL_INIT,
            source_id="bootstrap",
            message="waiting for setup",
            priority=10,
        )
    )
    interaction = InteractionStackController(mode=SessionMode.DEFAULT)
    interaction.open_panel(
        PanelTicket(
            panel_id="prompt-permission",
            kind=PanelSurfaceKind.PROMPT_PERMISSION,
            owner_session_id="lead",
            blocks_input=True,
        )
    )

    view = binder.bind(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
    )

    assert view.surface_mode == SurfaceMode.PROMPT
    assert view.route.owner_session_id == "lead"
    assert view.key_context.mode == SessionMode.PLAN
    assert view.key_context.panel_active is True
    assert view.key_context.input_active is False
    assert view.prompt_page is not None
    assert view.prompt_page.prompt_permission_open is True
    assert view.prompt_page.external_input_blocked is True
    assert view.layout().active_slot is not None


def test_window_runtime_binder_keeps_input_for_team_panel_and_preserves_presenter() -> None:
    factory = SessionWindowFactory()
    binder = WindowRuntimeBinder()
    window = factory.create(window_id="w-team", bound_session_id="t2", role=WindowRole.TEAMMATE)
    runtime = SessionRuntimeController(session_id="t2", mode=SessionMode.TEAM)
    runtime.bind_foreground(foreground_session_id="t2", presenter_session_id="t2")
    runtime.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SUBAGENT,
            owner_session_id="t2",
            title="research",
            created_at_ms=1,
        )
    )
    interaction = InteractionStackController()
    interaction.open_panel(
        PanelTicket(
            panel_id="team",
            kind=PanelSurfaceKind.TEAM,
            owner_session_id="t2",
            blocks_input=False,
        )
    )
    interaction.set_inline_widget(
        InlineWidgetState(
            widget_id="completer",
            kind=InlineWidgetKind.COMPLETER,
            owner_session_id="t2",
        )
    )

    view = binder.bind(
        window=window,
        request=InteractionRequestContext(
            window_session_id="t2",
            source_session_id="sub-1",
            origin=InteractionOrigin.SUBAGENT,
            parent_session_id="t2",
            lead_session_id="lead",
            presenter_candidates=("lead", "t2"),
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.LIVE,
    )

    assert view.surface_mode == SurfaceMode.LIVE
    assert view.route.owner_session_id == "lead"
    assert view.route.presenter_session_id == "t2"
    assert view.key_context.mode == SessionMode.TEAM
    assert view.key_context.panel_active is True
    assert view.key_context.input_active is True
    assert view.live_page is not None
    assert view.live_page.team_panel_open is True
    assert view.live_page.completer_open is True
    assert view.runtime.has_background_activity() is True


def test_window_runtime_binder_modal_overrides_requested_surface() -> None:
    factory = SessionWindowFactory()
    binder = WindowRuntimeBinder()
    window = factory.create(window_id="w1", bound_session_id="lead", role=WindowRole.LEAD)
    runtime = SessionRuntimeController(session_id="lead")
    interaction = InteractionStackController()
    interaction.open_modal(
        ModalTicket(
            modal_id="model",
            kind=ModalKind.MODEL_SELECTOR,
            owner_session_id="lead",
        )
    )

    view = binder.bind(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.LIVE,
    )

    assert view.surface_mode == SurfaceMode.MODAL
    assert view.modal_page is not None
    assert view.modal_page.kind == ModalKind.MODEL_SELECTOR
    assert view.key_context.modal_active is True
    assert view.key_context.input_active is False
    assert view.layout().active_slot is not None
