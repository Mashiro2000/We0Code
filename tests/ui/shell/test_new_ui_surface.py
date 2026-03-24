from __future__ import annotations

from we0_agent.new_ui import BoxSlot, PromptPageState, RootBoxResolver
from we0_agent.new_ui.surface import BodySurface, DockSurface, PanelSurface, SurfaceAssembler, WidgetBundle
from we0_agent.new_ui.widget import ChoiceItem, WidgetFactory


def test_surface_assembler_builds_slot_tree_with_widgets() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState(team_panel_open=True))
    tree = SurfaceAssembler.assemble(
        layout,
        widgets=WidgetBundle(
            body=(WidgetFactory.stream(widget_id="body-stream", title="body", lines=()),),
            panel=(
                WidgetFactory.command_browser(
                    widget_id="team-panel",
                    title="team",
                    scope_id="team",
                    items=(),
                ),
            ),
            input=(WidgetFactory.input(widget_id="prompt-input", prompt="❯"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer-choice",
                    title="footer",
                    question="mode",
                    items=(ChoiceItem(option_id="m", label="mode"),),
                    blocking=False,
                ),
            ),
        ),
    )

    assert tree.active_slot == BoxSlot.PANEL
    assert tree.widget_ids() == ("body-stream", "team-panel", "prompt-input", "footer-choice")
    assert isinstance(tree.slot(BoxSlot.BODY), BodySurface)
    assert isinstance(tree.slot(BoxSlot.PANEL), PanelSurface)
    assert isinstance(tree.slot(BoxSlot.INPUT), DockSurface)
    assert BoxSlot.PANEL in tree.visible_slots()
