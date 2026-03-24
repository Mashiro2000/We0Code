from __future__ import annotations

from we0_agent.new_ui import (
    InputState,
    InteractionRequestContext,
    InteractionStackController,
    MemoryRenderTarget,
    SessionRuntimeController,
    SessionWindowController,
    Size,
    StreamLine,
    SurfaceMode,
    WidgetBundle,
    WidgetFactory,
    WindowRenderCoordinator,
    WindowRole,
)


def test_session_window_controller_restores_cached_session_input_and_widgets_after_window_reuse() -> None:
    target = MemoryRenderTarget()
    controller = SessionWindowController(
        renderer=WindowRenderCoordinator.with_render_target(
            viewport=Size(56, 18),
            render_target=target,
        )
    )

    lead_interaction = InteractionStackController()
    lead_interaction.set_input_state(
        InputState(
            owner_session_id="lead",
            text="lead draft",
            prompt="❯",
        )
    )
    lead_widgets = WidgetBundle(
        body=(
            WidgetFactory.stream(
                widget_id="lead-body",
                title="body",
                lines=(StreamLine(line_id="1", source="assistant", text="lead body"),),
            ),
        ),
    )
    lead_runtime = SessionRuntimeController(session_id="lead").snapshot()
    first = controller.render(
        window_id="main",
        session_id="lead",
        role=WindowRole.LEAD,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=lead_runtime,
        surface_mode=SurfaceMode.PROMPT,
        interaction=lead_interaction.snapshot(),
        widgets=lead_widgets,
    )

    teammate_interaction = InteractionStackController()
    teammate_interaction.set_input_state(
        InputState(
            owner_session_id="t2",
            text="teammate draft",
            prompt="❯",
        )
    )
    teammate_widgets = WidgetBundle(
        body=(
            WidgetFactory.stream(
                widget_id="t2-body",
                title="body",
                lines=(StreamLine(line_id="2", source="assistant", text="teammate body"),),
            ),
        ),
    )
    teammate_runtime = SessionRuntimeController(session_id="t2").snapshot()
    second = controller.render(
        window_id="main",
        session_id="t2",
        role=WindowRole.TEAMMATE,
        request=InteractionRequestContext(
            window_session_id="t2",
            source_session_id="t2",
            lead_session_id="lead",
        ),
        runtime=teammate_runtime,
        surface_mode=SurfaceMode.PROMPT,
        interaction=teammate_interaction.snapshot(),
        widgets=teammate_widgets,
    )

    restored = controller.render(
        window_id="main",
        session_id="lead",
        role=WindowRole.LEAD,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=lead_runtime,
        surface_mode=SurfaceMode.PROMPT,
    )

    assert first.view_state.window.window_id == second.view_state.window.window_id
    assert second.view_state.window.bound_session_id == "t2"
    assert "lead draft" in first.driver_result.scene.frame.text()
    assert "teammate draft" in second.driver_result.scene.frame.text()
    assert "lead draft" in restored.driver_result.scene.frame.text()
    assert "lead body" in restored.driver_result.scene.frame.text()
    assert "teammate body" not in restored.driver_result.scene.frame.text()


def test_session_window_controller_update_state_preserves_existing_surface_mode() -> None:
    controller = SessionWindowController()
    base = controller.update_state(
        session_id="lead",
        surface_mode=SurfaceMode.LIVE,
    )

    updated = controller.update_state(
        session_id="lead",
        widgets=WidgetBundle(
            footer=(
                WidgetFactory.stream(
                    widget_id="footer",
                    title="footer",
                    lines=(StreamLine(line_id="1", source="runtime", text="mode"),),
                ),
            ),
        ),
    )

    assert base.surface_mode == SurfaceMode.LIVE
    assert updated.surface_mode == SurfaceMode.LIVE
    assert updated.widgets.footer[0].widget_id == "footer"
