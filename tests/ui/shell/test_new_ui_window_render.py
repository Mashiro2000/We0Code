from __future__ import annotations

from we0_agent.new_ui import (
    BackgroundJobKind,
    BackgroundJobState,
    ChoiceItem,
    InputState,
    InteractionRequestContext,
    InteractionStackController,
    MemoryRenderTarget,
    ModalKind,
    ModalTicket,
    SessionRuntimeController,
    SessionWindowFactory,
    Size,
    StreamLine,
    SurfaceMode,
    WidgetBundle,
    WidgetFactory,
    WindowRenderCoordinator,
    WindowRole,
)
from we0_agent.new_ui.runtime_state import QueuedEvent, QueuedEventKind


def test_window_render_coordinator_renders_prompt_input_and_runtime_task_preview() -> None:
    target = MemoryRenderTarget()
    coordinator = WindowRenderCoordinator.with_render_target(
        viewport=Size(48, 14),
        render_target=target,
    )
    window = SessionWindowFactory().create(
        window_id="w1",
        bound_session_id="lead",
        role=WindowRole.SOLO,
    )
    runtime = SessionRuntimeController(session_id="lead")
    runtime.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SHELL,
            owner_session_id="lead",
            title="lint",
            preview="running",
            created_at_ms=1,
        )
    )
    runtime.queue_event(
        QueuedEvent(
            event_id="queued-1",
            kind=QueuedEventKind.USER_MESSAGE,
            source_session_id="lead",
            text="follow up question",
            created_at_ms=2,
        )
    )
    interaction = InteractionStackController()
    interaction.set_input_state(
        InputState(
            owner_session_id="lead",
            text="hello",
            prompt="❯",
            draft_id="lead-draft",
        )
    )

    first = coordinator.render(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
    )
    second = coordinator.render(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
    )

    assert first.driver_result.changed is True
    assert second.driver_result.changed is False
    assert first.view_state.surface_mode == SurfaceMode.PROMPT
    assert "❯ hello" in first.driver_result.scene.frame.text()
    assert "lint" in first.driver_result.scene.frame.text()
    assert "follow up question" in first.driver_result.scene.frame.text()
    assert "mode: default" in first.driver_result.scene.frame.text()
    assert "activity: busy (shell:lint)" in first.driver_result.scene.frame.text()
    assert len(target.submitted) == 1


def test_window_render_coordinator_modal_overrides_requested_surface_and_submits_modal_frame() -> None:
    target = MemoryRenderTarget()
    coordinator = WindowRenderCoordinator.with_render_target(
        viewport=Size(56, 18),
        render_target=target,
    )
    window = SessionWindowFactory().create(
        window_id="w1",
        bound_session_id="lead",
        role=WindowRole.LEAD,
    )
    runtime = SessionRuntimeController(session_id="lead")
    interaction = InteractionStackController()
    interaction.open_modal(
        ModalTicket(
            modal_id="resume",
            kind=ModalKind.SESSION_SELECTOR,
            owner_session_id="lead",
        )
    )

    result = coordinator.render(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.LIVE,
    )

    assert result.view_state.surface_mode == SurfaceMode.MODAL
    assert result.driver_result.changed is True
    assert "Resume" in result.driver_result.scene.frame.text()
    assert len(target.submitted) == 1


def test_window_render_coordinator_accepts_explicit_slot_widgets() -> None:
    target = MemoryRenderTarget()
    coordinator = WindowRenderCoordinator.with_render_target(
        viewport=Size(56, 18),
        render_target=target,
    )
    window = SessionWindowFactory().create(
        window_id="w1",
        bound_session_id="lead",
        role=WindowRole.SOLO,
    )
    runtime = SessionRuntimeController(session_id="lead")
    interaction = InteractionStackController()
    interaction.set_input_state(InputState(owner_session_id="lead", text="draft"))

    result = coordinator.render(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
        widgets=WidgetBundle(
            body=(
                WidgetFactory.stream(
                    widget_id="body-stream",
                    title="body",
                    lines=(StreamLine(line_id="1", source="assistant", text="hello body"),),
                ),
            ),
            panel=(
                WidgetFactory.choice(
                    widget_id="panel-choice",
                    title="choice",
                    question="Pick one",
                    items=(ChoiceItem(option_id="1", label="One"),),
                ),
            ),
            footer=(
                WidgetFactory.stream(
                    widget_id="footer-stream",
                    title="footer",
                    lines=(StreamLine(line_id="2", source="system", text="status line"),),
                ),
            ),
        ),
    )

    assert "body-stream" in result.driver_result.scene.composition.tree.widget_ids()
    assert "panel-choice" in result.driver_result.scene.composition.tree.widget_ids()
    assert "footer-stream" in result.driver_result.scene.composition.tree.widget_ids()


def test_window_render_coordinator_uses_explicit_input_widget_when_provided() -> None:
    target = MemoryRenderTarget()
    coordinator = WindowRenderCoordinator.with_render_target(
        viewport=Size(56, 18),
        render_target=target,
    )
    window = SessionWindowFactory().create(
        window_id="w1",
        bound_session_id="lead",
        role=WindowRole.SOLO,
    )
    runtime = SessionRuntimeController(session_id="lead")
    interaction = InteractionStackController()
    interaction.set_input_state(InputState(owner_session_id="lead", text="", prompt="❯"))

    result = coordinator.render(
        window=window,
        request=InteractionRequestContext(
            window_session_id="lead",
            source_session_id="lead",
        ),
        runtime=runtime.snapshot(),
        interaction=interaction.snapshot(),
        surface_mode=SurfaceMode.PROMPT,
        widgets=WidgetBundle(
            input=(
                WidgetFactory.input(
                    widget_id="explicit-input",
                    prompt="❯",
                    placeholder="hello",
                    cursor_visible=True,
                ),
            ),
        ),
    )

    assert "explicit-input" in result.driver_result.scene.composition.tree.widget_ids()
    assert "█" in result.driver_result.scene.frame.text()
