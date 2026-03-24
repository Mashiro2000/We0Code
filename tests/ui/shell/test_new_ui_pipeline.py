from __future__ import annotations

from we0_agent.new_ui import (
    CompositionContext,
    ContributionRegistry,
    LiveInputContribution,
    LivePageState,
    ModalBrowserContribution,
    ModalKind,
    ModalPageState,
    PageComposer,
    PromptInputContribution,
    PromptPageState,
    RenderPipeline,
    RootBoxResolver,
    RuntimeTaskPreviewContribution,
    SessionMode,
    SessionRuntimeController,
    Size,
    SurfaceMode,
)
from we0_agent.new_ui.runtime_state import BackgroundJobKind, BackgroundJobState


def test_render_pipeline_builds_prompt_scene_with_registered_contributions() -> None:
    registry = ContributionRegistry()
    registry.register(PromptInputContribution(draft="hello"))
    runtime = SessionRuntimeController(session_id="s1", mode=SessionMode.DEFAULT)
    runtime.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SHELL,
            owner_session_id="s1",
            title="lint",
            preview="running",
            created_at_ms=1,
        )
    )
    registry.register(RuntimeTaskPreviewContribution())
    pipeline = RenderPipeline(composer=PageComposer(registry=registry))

    scene = pipeline.render_prompt(
        prompt_state=PromptPageState(),
        viewport=Size(width=50, height=14),
        runtime=runtime.snapshot(),
    )

    assert scene.plan.active_slot == scene.composition.tree.active_slot
    assert "❯ hello" in scene.frame.text()
    assert "lint" in scene.frame.text()


def test_render_pipeline_resize_keeps_same_widget_ids() -> None:
    registry = ContributionRegistry()
    registry.register(PromptInputContribution(draft="hello"))
    pipeline = RenderPipeline(composer=PageComposer(registry=registry))

    small = pipeline.render_prompt(
        prompt_state=PromptPageState(),
        viewport=Size(width=40, height=12),
    )
    large = pipeline.render_prompt(
        prompt_state=PromptPageState(),
        viewport=Size(width=80, height=24),
    )

    assert small.composition.tree.widget_ids() == large.composition.tree.widget_ids()
    assert small.plan.viewport.width == 40
    assert large.plan.viewport.width == 80
    assert small.plan.active_slot is not None
    assert large.plan.active_slot is not None
    assert small.plan.frame(small.plan.active_slot).slot == large.plan.frame(large.plan.active_slot).slot


def test_render_pipeline_modal_scene_uses_modal_contribution() -> None:
    registry = ContributionRegistry()
    registry.register(ModalBrowserContribution(widget_id="model", title="model", detail_text="gpt-5.4"))
    pipeline = RenderPipeline(composer=PageComposer(registry=registry))

    scene = pipeline.render_modal(
        modal_state=ModalPageState(kind=ModalKind.MODEL_SELECTOR),
        viewport=Size(width=60, height=18),
    )

    assert scene.composition.widgets.modal[0].widget_id == "model"
    assert "gpt-5.4" in scene.frame.text()


def test_render_pipeline_live_scene_uses_live_input_contribution() -> None:
    registry = ContributionRegistry()
    registry.register(LiveInputContribution(draft="queued"))
    pipeline = RenderPipeline(composer=PageComposer(registry=registry))

    scene = pipeline.render(
        CompositionContext(
            mode=SurfaceMode.LIVE,
            layout=RootBoxResolver.resolve_live(LivePageState()),
            live_state=LivePageState(),
        ),
        viewport=Size(width=48, height=14),
    )

    assert scene.composition.widgets.input[0].widget_id == "live-input"
    assert "❯ queued" in scene.frame.text()
