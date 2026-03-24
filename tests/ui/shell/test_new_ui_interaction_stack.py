from __future__ import annotations

from we0_agent.new_ui import (
    DefaultShortcutProfile,
    InlineWidgetKind,
    InlineWidgetState,
    InteractionLayer,
    InteractionStackController,
    KeyRouter,
    KeyScope,
    LiveOverlayKind,
    ModalKind,
    ModalTicket,
    OverlayTicket,
    PanelSurfaceKind,
    PanelTicket,
)


def test_interaction_stack_dismisses_layers_in_escape_order() -> None:
    controller = InteractionStackController()
    controller.set_input_has_text(True)
    controller.set_inline_widget(
        InlineWidgetState(
            widget_id="completer",
            kind=InlineWidgetKind.COMPLETER,
            owner_session_id="lead",
        )
    )
    controller.open_panel(
        PanelTicket(
            panel_id="team",
            kind=PanelSurfaceKind.TEAM,
            owner_session_id="lead",
            blocks_input=False,
        )
    )
    controller.enqueue_overlay(
        OverlayTicket(
            overlay_id="question-1",
            kind=LiveOverlayKind.QUESTION,
            owner_session_id="lead",
            scope_session_id="lead",
            created_at_ms=1,
        )
    )
    controller.open_modal(
        ModalTicket(
            modal_id="model",
            kind=ModalKind.MODEL_SELECTOR,
            owner_session_id="lead",
        )
    )

    assert controller.dismiss_topmost() == InteractionLayer.MODAL
    assert controller.dismiss_topmost() == InteractionLayer.OVERLAY
    assert controller.dismiss_topmost() == InteractionLayer.PANEL
    assert controller.dismiss_topmost() == InteractionLayer.WIDGET
    assert controller.dismiss_topmost() == InteractionLayer.INPUT
    assert controller.dismiss_topmost() is None


def test_interaction_stack_key_context_keeps_input_alive_for_non_blocking_panel() -> None:
    controller = InteractionStackController()
    controller.open_panel(
        PanelTicket(
            panel_id="team",
            kind=PanelSurfaceKind.TEAM,
            owner_session_id="lead",
            blocks_input=False,
        )
    )
    controller.set_inline_widget(
        InlineWidgetState(
            widget_id="completer",
            kind=InlineWidgetKind.COMPLETER,
            owner_session_id="lead",
        )
    )

    context = controller.snapshot().key_context()

    assert context.panel_active is True
    assert context.panel_blocks_input is False
    assert context.widget_active is True
    assert context.input_active is True


def test_key_router_allows_input_after_panel_when_panel_does_not_block() -> None:
    router = KeyRouter(profile=DefaultShortcutProfile())
    calls: list[str] = []
    router.register(
        scope=KeyScope.PANEL,
        handler_id="panel",
        callback=lambda _ctx, key: calls.append(f"panel:{key}") or False,
    )
    router.register(
        scope=KeyScope.INPUT,
        handler_id="input",
        callback=lambda _ctx, key: calls.append(f"input:{key}") or True,
    )

    result = router.dispatch(
        InteractionStackController()
        .open_panel(
            PanelTicket(
                panel_id="team",
                kind=PanelSurfaceKind.TEAM,
                owner_session_id="lead",
                blocks_input=False,
            )
        )
        .key_context(),
        "a",
    )

    assert result.handled is True
    assert result.scope == KeyScope.INPUT
    assert calls == ["panel:a", "input:a"]


def test_interaction_stack_modal_masks_lower_layers_in_key_context() -> None:
    controller = InteractionStackController()
    controller.open_panel(
        PanelTicket(
            panel_id="tasks",
            kind=PanelSurfaceKind.TASKS,
            owner_session_id="lead",
        )
    )
    controller.enqueue_overlay(
        OverlayTicket(
            overlay_id="permission-1",
            kind=LiveOverlayKind.PERMISSION,
            owner_session_id="lead",
            scope_session_id="lead",
            created_at_ms=1,
        )
    )
    controller.open_modal(
        ModalTicket(
            modal_id="resume",
            kind=ModalKind.SESSION_SELECTOR,
            owner_session_id="lead",
        )
    )

    context = controller.snapshot().key_context()

    assert context.modal_active is True
    assert context.overlay_active is False
    assert context.input_active is False
