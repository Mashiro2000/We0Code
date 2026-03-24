from __future__ import annotations

from we0_agent.new_ui import (
    InputState,
    InteractionRequestContext,
    InteractionStackController,
    SetInputEvent,
    SessionRuntimeController,
    SessionSceneRenderRequest,
    SessionSceneRuntime,
    Size,
    StreamLine,
    SurfaceMode,
    WidgetBundle,
    WidgetFactory,
    WindowRole,
)


def test_session_scene_runtime_reuses_driver_state_and_resubmits_on_viewport_change() -> None:
    runtime = SessionSceneRuntime()
    interaction = InteractionStackController()
    interaction.set_input_state(
        InputState(
            owner_session_id="lead",
            text="draft",
            prompt="❯",
        )
    )
    request = SessionSceneRenderRequest(
        window_id="main",
        session_id="lead",
        role=WindowRole.SOLO,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=SessionRuntimeController(session_id="lead").snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
        widgets=WidgetBundle(
            body=(
                WidgetFactory.stream(
                    widget_id="body",
                    title="body",
                    lines=(StreamLine(line_id="1", source="assistant", text="hello"),),
                ),
            ),
        ),
    )

    first = runtime.render(request, viewport=Size(48, 14))
    second = runtime.render(request, viewport=Size(48, 14))
    third = runtime.render(request, viewport=Size(60, 20))

    assert first.driver_result.changed is True
    assert second.driver_result.changed is False
    assert third.driver_result.changed is True
    assert "❯ draft" in first.driver_result.scene.frame.text()


def test_session_scene_runtime_uses_shared_window_hub_state_when_rendering() -> None:
    runtime = SessionSceneRuntime()
    runtime.bind_window(
        window_id="main",
        session_id="lead",
        role=WindowRole.SOLO,
        active=True,
    )
    runtime.apply_event(
        SetInputEvent(
            event_id="evt-input",
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            input_state=InputState(
                owner_session_id="lead",
                text="shared draft",
                prompt="❯",
            ),
        )
    )

    result = runtime.render(
        SessionSceneRenderRequest(
            window_id="main",
            session_id="lead",
            role=WindowRole.SOLO,
            request=InteractionRequestContext(
                window_session_id="lead",
                source_session_id="lead",
            ),
            runtime=SessionRuntimeController(session_id="lead").snapshot(),
            surface_mode=SurfaceMode.PROMPT,
        ),
        viewport=Size(48, 14),
    )

    assert runtime.cached_state("lead") is not None
    assert "❯ shared draft" in result.driver_result.scene.frame.text()
