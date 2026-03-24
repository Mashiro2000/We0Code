from __future__ import annotations

from dataclasses import dataclass

from we0_agent.new_ui.composer import CompositionContext, PageComposer, StaticWidgetContribution
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.pipeline import RenderPipeline, RenderScene
from we0_agent.new_ui.spec import BoxSlot
from we0_agent.new_ui.widget import Widget


@dataclass(frozen=True, slots=True)
class SceneWidgetSet:
    body: Widget | None = None
    panel: Widget | None = None
    overlay: Widget | None = None
    input: Widget | None = None
    footer: Widget | None = None
    modal: Widget | None = None


class SurfaceScenePresenter:
    _PRIORITIES: dict[BoxSlot, int] = {
        BoxSlot.BODY: 40,
        BoxSlot.PANEL: 50,
        BoxSlot.OVERLAY: 60,
        BoxSlot.INPUT: 30,
        BoxSlot.FOOTER: 20,
        BoxSlot.MODAL: 70,
    }

    def render(
            self,
            *,
            context: CompositionContext,
            widgets: SceneWidgetSet,
            viewport: Size,
    ) -> RenderScene:
        composer = PageComposer()
        for slot, widget in (
                (BoxSlot.BODY, widgets.body),
                (BoxSlot.PANEL, widgets.panel),
                (BoxSlot.OVERLAY, widgets.overlay),
                (BoxSlot.INPUT, widgets.input),
                (BoxSlot.FOOTER, widgets.footer),
                (BoxSlot.MODAL, widgets.modal),
        ):
            composer.registry.register(
                StaticWidgetContribution(
                    slot=slot,
                    widgets=(widget,) if widget is not None else tuple(),
                    priority=self._PRIORITIES[slot],
                )
            )
        pipeline = RenderPipeline(composer=composer)
        return pipeline.render(context, viewport=viewport)
