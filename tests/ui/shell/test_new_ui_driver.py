from __future__ import annotations

from we0_agent.new_ui import (
    CompositionContext,
    ContributionRegistry,
    MemoryRenderTarget,
    PageComposer,
    PromptInputContribution,
    PromptPageState,
    RenderDriver,
    RenderPipeline,
    RootBoxResolver,
    Size,
    StaticViewportProvider,
    SurfaceMode,
)


def test_render_driver_submits_first_frame() -> None:
    registry = ContributionRegistry()
    registry.register(PromptInputContribution(draft="hello"))
    target = MemoryRenderTarget()
    driver = RenderDriver(
        viewport_provider=StaticViewportProvider(Size(40, 12)),
        render_target=target,
        pipeline=RenderPipeline(composer=PageComposer(registry=registry)),
    )

    result = driver.render(
        CompositionContext(
            mode=SurfaceMode.PROMPT,
            layout=RootBoxResolver.resolve_prompt(PromptPageState()),
            prompt_state=PromptPageState(),
        )
    )

    assert result.changed is True
    assert len(target.submitted) == 1


def test_render_driver_skips_identical_frame() -> None:
    registry = ContributionRegistry()
    registry.register(PromptInputContribution(draft="hello"))
    target = MemoryRenderTarget()
    driver = RenderDriver(
        viewport_provider=StaticViewportProvider(Size(40, 12)),
        render_target=target,
        pipeline=RenderPipeline(composer=PageComposer(registry=registry)),
    )
    context = CompositionContext(
        mode=SurfaceMode.PROMPT,
        layout=RootBoxResolver.resolve_prompt(PromptPageState()),
        prompt_state=PromptPageState(),
    )

    first = driver.render(context)
    second = driver.render(context)

    assert first.changed is True
    assert second.changed is False
    assert len(target.submitted) == 1


def test_render_driver_submits_again_when_viewport_changes() -> None:
    registry = ContributionRegistry()
    registry.register(PromptInputContribution(draft="hello"))
    target = MemoryRenderTarget()
    viewport = StaticViewportProvider(Size(40, 12))
    driver = RenderDriver(
        viewport_provider=viewport,
        render_target=target,
        pipeline=RenderPipeline(composer=PageComposer(registry=registry)),
    )
    context = CompositionContext(
        mode=SurfaceMode.PROMPT,
        layout=RootBoxResolver.resolve_prompt(PromptPageState()),
        prompt_state=PromptPageState(),
    )

    first = driver.render(context)
    viewport.viewport = Size(60, 20)
    second = driver.render(context)

    assert first.changed is True
    assert second.changed is True
    assert len(target.submitted) == 2
