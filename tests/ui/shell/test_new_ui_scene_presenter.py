from __future__ import annotations

from we0_agent.new_ui import (
    CompositionContext,
    LivePageState,
    LiveOverlayKind,
    OverlayLane,
    OverlayTicket,
    PromptPageState,
    RootBoxResolver,
    SceneWidgetSet,
    Size,
    SurfaceMode,
    SurfaceScenePresenter,
)
from we0_agent.new_ui.spec import BoxSlot
from we0_agent.new_ui.widget import ChoiceItem, WidgetFactory


def test_surface_scene_presenter_renders_prompt_slots_through_single_entry() -> None:
    presenter = SurfaceScenePresenter()
    scene = presenter.render(
        context=CompositionContext(
            mode=SurfaceMode.PROMPT,
            layout=RootBoxResolver.resolve_prompt(PromptPageState(prompt_permission_open=True)),
            prompt_state=PromptPageState(prompt_permission_open=True),
        ),
        widgets=SceneWidgetSet(
            body=WidgetFactory.stream(
                widget_id="body",
                title="body",
                lines=(),
            ),
            panel=WidgetFactory.choice(
                widget_id="permission",
                title="permission",
                question="Do you want to make this edit?",
                items=(
                    ChoiceItem(option_id="once", label="Allow once"),
                    ChoiceItem(option_id="reject", label="Reject"),
                ),
            ),
            input=WidgetFactory.input(widget_id="prompt-input", prompt="❯", text="hello"),
            footer=WidgetFactory.stream(
                widget_id="footer",
                title="footer",
                lines=(),
            ),
        ),
        viewport=Size(80, 24),
    )

    assert scene.plan.active_slot == BoxSlot.PANEL
    assert "Allow once" in scene.frame.text()
    assert "Do you want to make this edit?" in scene.frame.text()


def test_surface_scene_presenter_keeps_overlay_above_input() -> None:
    presenter = SurfaceScenePresenter()
    lane = OverlayLane()
    lane.enqueue(
        OverlayTicket(
            overlay_id="permission:1",
            kind=LiveOverlayKind.PERMISSION,
            owner_session_id="s1",
            scope_session_id="s1",
            created_at_ms=1,
        )
    )
    live_state = LivePageState(overlay_lane=lane.snapshot())
    scene = presenter.render(
        context=CompositionContext(
            mode=SurfaceMode.LIVE,
            layout=RootBoxResolver.resolve_live(live_state),
            live_state=live_state,
        ),
        widgets=SceneWidgetSet(
            body=WidgetFactory.stream(
                widget_id="body",
                title="body",
                lines=(),
            ),
            overlay=WidgetFactory.choice(
                widget_id="overlay",
                title="permission",
                question="Run command?",
                items=(
                    ChoiceItem(option_id="once", label="Allow once"),
                    ChoiceItem(option_id="always", label="Always allow"),
                ),
            ),
            input=WidgetFactory.input(widget_id="live-input", prompt="❯", text="queued"),
        ),
        viewport=Size(80, 24),
    )

    overlay_frame = scene.plan.frame(BoxSlot.OVERLAY)

    assert BoxSlot.INPUT not in {frame.slot for frame in scene.plan.visible_frames()}
    assert overlay_frame.rect.bottom <= scene.plan.viewport.bottom
