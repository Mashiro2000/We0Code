from __future__ import annotations

from we0_agent.new_ui import (
    BoxSlot,
    LiveOverlayKind,
    LivePageState,
    ModalKind,
    ModalPageState,
    OverlayLane,
    OverlayTicket,
    PromptPageState,
    RootBoxResolver,
)
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.layout_engine import BoxLayoutEngine, LayoutLayer
from we0_agent.new_ui.surface import SurfaceAssembler, WidgetBundle
from we0_agent.new_ui.widget import ChoiceItem, StreamLine, WidgetFactory


def test_layout_engine_keeps_input_and_footer_docked_to_bottom_on_resize() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState())
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            input=(WidgetFactory.input(widget_id="prompt-input", prompt="❯", text="hello"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="status",
                    items=(ChoiceItem(option_id="a", label="A"),),
                    blocking=False,
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    small = engine.layout(tree, viewport=Size(width=80, height=20))
    large = engine.layout(tree, viewport=Size(width=120, height=40))

    assert small.frame(BoxSlot.FOOTER).rect.bottom == 20
    assert small.frame(BoxSlot.INPUT).rect.bottom == small.frame(BoxSlot.FOOTER).rect.y
    assert large.frame(BoxSlot.FOOTER).rect.bottom == 40
    assert large.frame(BoxSlot.INPUT).rect.bottom == large.frame(BoxSlot.FOOTER).rect.y


def test_layout_engine_footer_reserves_space_for_box_and_content_lines() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState())
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            footer=(
                WidgetFactory.stream(
                    widget_id="footer",
                    title="footer",
                    lines=(
                        StreamLine(
                            line_id="1",
                            source="runtime",
                            text="mode: default",
                        ),
                        StreamLine(
                            line_id="2",
                            source="runtime",
                            text="activity: busy",
                        ),
                    ),
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    plan = engine.layout(tree, viewport=Size(width=60, height=14))

    assert plan.frame(BoxSlot.FOOTER).rect.height == 3


def test_layout_engine_places_flow_panel_between_body_and_input() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState(team_panel_open=True))
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="team",
                    title="team",
                    scope_id="team",
                    items=(),
                    detail_text="member-a\nmember-b",
                ),
            ),
            input=(WidgetFactory.input(widget_id="prompt-input", prompt="❯"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="status",
                    items=(ChoiceItem(option_id="a", label="A"),),
                    blocking=False,
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    plan = engine.layout(tree, viewport=Size(width=100, height=30))
    body = plan.frame(BoxSlot.BODY)
    panel = plan.frame(BoxSlot.PANEL)
    input_frame = plan.frame(BoxSlot.INPUT)

    assert panel.layer == LayoutLayer.PANEL
    assert body.rect.bottom <= panel.rect.y
    assert panel.rect.bottom <= input_frame.rect.y


def test_layout_engine_overlay_floats_without_shrinking_body() -> None:
    base_tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_live(LivePageState(interactive=True)),
        widgets=WidgetBundle(
            input=(WidgetFactory.input(widget_id="live-input", prompt="❯"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="status",
                    items=(ChoiceItem(option_id="a", label="A"),),
                    blocking=False,
                ),
            ),
        ),
    )
    lane = OverlayLane()
    lane.enqueue(
        OverlayTicket(
            overlay_id="permission-1",
            kind=LiveOverlayKind.PERMISSION,
            owner_session_id="lead",
            scope_session_id="lead",
            created_at_ms=1,
        )
    )
    overlay_tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_live(LivePageState(interactive=True, overlay_lane=lane.snapshot())),
        widgets=WidgetBundle(
            overlay=(
                WidgetFactory.choice(
                    widget_id="permission",
                    title="permission",
                    question="allow?",
                    items=(
                        ChoiceItem(option_id="once", label="Allow once"),
                        ChoiceItem(option_id="reject", label="Reject"),
                    ),
                ),
            ),
            input=(WidgetFactory.input(widget_id="live-input", prompt="❯"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="status",
                    items=(ChoiceItem(option_id="a", label="A"),),
                    blocking=False,
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    base_plan = engine.layout(base_tree, viewport=Size(width=100, height=30))
    overlay_plan = engine.layout(overlay_tree, viewport=Size(width=100, height=30))

    assert overlay_plan.frame(BoxSlot.BODY).rect.height >= base_plan.frame(BoxSlot.BODY).rect.height
    assert BoxSlot.INPUT not in {frame.slot for frame in overlay_plan.visible_frames()}
    assert overlay_plan.frame(BoxSlot.OVERLAY).rect.bottom <= overlay_plan.viewport.bottom


def test_layout_engine_centers_modal_in_viewport() -> None:
    layout = RootBoxResolver.resolve_modal(ModalPageState(kind=ModalKind.MODEL_SELECTOR))
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            modal=(
                WidgetFactory.command_browser(
                    widget_id="model",
                    title="model",
                    scope_id="models",
                    items=(),
                    detail_text="gpt-5.4",
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    plan = engine.layout(tree, viewport=Size(width=100, height=30))
    modal = plan.frame(BoxSlot.MODAL)

    assert modal.layer == LayoutLayer.MODAL
    assert modal.rect.x > 0
    assert modal.rect.y > 0
    assert modal.rect.right < 100
    assert modal.rect.bottom < 30


def test_layout_engine_exclusive_panel_fills_remaining_flow() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState(tasks_open=True))
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="tasks",
                    title="tasks",
                    scope_id="tasks",
                    items=(),
                ),
            ),
        ),
    )
    engine = BoxLayoutEngine()

    plan = engine.layout(tree, viewport=Size(width=90, height=24))
    panel = plan.frame(BoxSlot.PANEL)
    body = plan.frame(BoxSlot.BODY)

    assert panel.rect == body.rect
    assert panel.rect.height == 24
