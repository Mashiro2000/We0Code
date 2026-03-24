from __future__ import annotations

from abc import ABC
from dataclasses import dataclass
from typing import Mapping

from we0_agent.new_ui.page import ResolvedBox, ResolvedPageLayout
from we0_agent.new_ui.spec import BodyAnchorMode, BoxSlot, BoxVisibility, SurfaceMode
from we0_agent.new_ui.widget import Widget


@dataclass(frozen=True, slots=True)
class SurfaceDescriptor:
    surface_id: str
    slot: BoxSlot
    title: str
    visible: bool
    payload: str = ""
    scroll_offset: int = 0
    body_anchor: BodyAnchorMode = BodyAnchorMode.BOTTOM
    sticky: bool = False


@dataclass(frozen=True, slots=True)
class SurfaceNode(ABC):
    descriptor: SurfaceDescriptor
    box: ResolvedBox
    widgets: tuple[Widget, ...] = ()

    def children(self) -> tuple[SurfaceNode, ...]:
        return tuple()

    @property
    def slot(self) -> BoxSlot:
        return self.descriptor.slot

    def walk(self) -> tuple[SurfaceNode, ...]:
        items: list[SurfaceNode] = [self]
        for child in self.children():
            items.extend(child.walk())
        return tuple(items)


@dataclass(frozen=True, slots=True)
class CompositeSurface(SurfaceNode):
    nodes: tuple[SurfaceNode, ...] = ()

    def children(self) -> tuple[SurfaceNode, ...]:
        return self.nodes


@dataclass(frozen=True, slots=True)
class BodySurface(SurfaceNode):
    pass


@dataclass(frozen=True, slots=True)
class PanelSurface(SurfaceNode):
    pass


@dataclass(frozen=True, slots=True)
class OverlaySurface(SurfaceNode):
    pass


@dataclass(frozen=True, slots=True)
class DockSurface(SurfaceNode):
    pass


@dataclass(frozen=True, slots=True)
class ModalSurface(SurfaceNode):
    pass


@dataclass(frozen=True, slots=True)
class PageSurfaceTree:
    mode: SurfaceMode
    root: CompositeSurface
    active_slot: BoxSlot | None

    def slot(self, slot: BoxSlot) -> SurfaceNode | None:
        for node in self.root.walk():
            if node.slot == slot:
                return node
        return None

    def visible_slots(self) -> tuple[BoxSlot, ...]:
        visible: list[BoxSlot] = []
        for node in self.root.walk():
            if node.descriptor.visible and node.slot not in visible:
                visible.append(node.slot)
        return tuple(visible)

    def widget_ids(self) -> tuple[str, ...]:
        widget_ids: list[str] = []
        for node in self.root.walk():
            widget_ids.extend(widget.widget_id for widget in node.widgets)
        return tuple(widget_ids)


@dataclass(frozen=True, slots=True)
class WidgetBundle:
    body: tuple[Widget, ...] = ()
    panel: tuple[Widget, ...] = ()
    overlay: tuple[Widget, ...] = ()
    input: tuple[Widget, ...] = ()
    footer: tuple[Widget, ...] = ()
    modal: tuple[Widget, ...] = ()
    body_scroll_offset: int = 0
    body_anchor: BodyAnchorMode = BodyAnchorMode.BOTTOM
    allow_default_input: bool = True
    allow_default_footer: bool = True

    def for_slot(self, slot: BoxSlot) -> tuple[Widget, ...]:
        if slot == BoxSlot.BODY:
            return self.body
        if slot == BoxSlot.PANEL:
            return self.panel
        if slot == BoxSlot.OVERLAY:
            return self.overlay
        if slot == BoxSlot.INPUT:
            return self.input
        if slot == BoxSlot.FOOTER:
            return self.footer
        if slot == BoxSlot.MODAL:
            return self.modal
        return tuple()

    def replace_slot(self, slot: BoxSlot, widgets: tuple[Widget, ...]) -> "WidgetBundle":
        if slot == BoxSlot.BODY:
            return WidgetBundle(
                body=widgets,
                panel=self.panel,
                overlay=self.overlay,
                input=self.input,
                footer=self.footer,
                modal=self.modal,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        if slot == BoxSlot.PANEL:
            return WidgetBundle(
                body=self.body,
                panel=widgets,
                overlay=self.overlay,
                input=self.input,
                footer=self.footer,
                modal=self.modal,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        if slot == BoxSlot.OVERLAY:
            return WidgetBundle(
                body=self.body,
                panel=self.panel,
                overlay=widgets,
                input=self.input,
                footer=self.footer,
                modal=self.modal,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        if slot == BoxSlot.INPUT:
            return WidgetBundle(
                body=self.body,
                panel=self.panel,
                overlay=self.overlay,
                input=widgets,
                footer=self.footer,
                modal=self.modal,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        if slot == BoxSlot.FOOTER:
            return WidgetBundle(
                body=self.body,
                panel=self.panel,
                overlay=self.overlay,
                input=self.input,
                footer=widgets,
                modal=self.modal,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        if slot == BoxSlot.MODAL:
            return WidgetBundle(
                body=self.body,
                panel=self.panel,
                overlay=self.overlay,
                input=self.input,
                footer=self.footer,
                modal=widgets,
                body_scroll_offset=self.body_scroll_offset,
                body_anchor=self.body_anchor,
                allow_default_input=self.allow_default_input,
                allow_default_footer=self.allow_default_footer,
            )
        return self

    def clear_slot(self, slot: BoxSlot) -> "WidgetBundle":
        return self.replace_slot(slot, ())

    def with_default_contributions(
            self,
            *,
            allow_input: bool | None = None,
            allow_footer: bool | None = None,
    ) -> "WidgetBundle":
        return WidgetBundle(
            body=self.body,
            panel=self.panel,
            overlay=self.overlay,
            input=self.input,
            footer=self.footer,
            modal=self.modal,
            body_scroll_offset=self.body_scroll_offset,
            body_anchor=self.body_anchor,
            allow_default_input=self.allow_default_input if allow_input is None else allow_input,
            allow_default_footer=self.allow_default_footer if allow_footer is None else allow_footer,
        )

    def with_body_scroll_offset(self, offset: int) -> "WidgetBundle":
        return WidgetBundle(
            body=self.body,
            panel=self.panel,
            overlay=self.overlay,
            input=self.input,
            footer=self.footer,
            modal=self.modal,
            body_scroll_offset=max(offset, 0),
            body_anchor=self.body_anchor,
            allow_default_input=self.allow_default_input,
            allow_default_footer=self.allow_default_footer,
        )

    def with_body_anchor(self, anchor: BodyAnchorMode) -> "WidgetBundle":
        return WidgetBundle(
            body=self.body,
            panel=self.panel,
            overlay=self.overlay,
            input=self.input,
            footer=self.footer,
            modal=self.modal,
            body_scroll_offset=self.body_scroll_offset,
            body_anchor=anchor,
            allow_default_input=self.allow_default_input,
            allow_default_footer=self.allow_default_footer,
        )

    @staticmethod
    def from_mapping(value: Mapping[BoxSlot, tuple[Widget, ...]]) -> WidgetBundle:
        return WidgetBundle(
            body=value.get(BoxSlot.BODY, ()),
            panel=value.get(BoxSlot.PANEL, ()),
            overlay=value.get(BoxSlot.OVERLAY, ()),
            input=value.get(BoxSlot.INPUT, ()),
            footer=value.get(BoxSlot.FOOTER, ()),
            modal=value.get(BoxSlot.MODAL, ()),
        )


class SurfaceAssembler:
    @staticmethod
    def assemble(
            layout: ResolvedPageLayout,
            *,
            widgets: WidgetBundle | None = None,
    ) -> PageSurfaceTree:
        bundle = widgets or WidgetBundle()
        slot_nodes = tuple(
            SurfaceAssembler._node_for_box(
                box,
                widgets=bundle.for_slot(box.slot),
                body_scroll_offset=bundle.body_scroll_offset,
                body_anchor=bundle.body_anchor,
            )
            for box in layout.boxes
        )
        root_box = layout.box(BoxSlot.VIEWPORT)
        root = CompositeSurface(
            descriptor=SurfaceDescriptor(
                surface_id="root",
                slot=BoxSlot.VIEWPORT,
                title=layout.mode.value,
                visible=True,
                sticky=False,
            ),
            box=root_box,
            nodes=slot_nodes[1:],
        )
        return PageSurfaceTree(
            mode=layout.mode,
            root=root,
            active_slot=layout.active_slot,
        )

    @staticmethod
    def _node_for_box(
            box: ResolvedBox,
            *,
            widgets: tuple[Widget, ...],
            body_scroll_offset: int,
            body_anchor: BodyAnchorMode,
    ) -> SurfaceNode:
        descriptor = SurfaceDescriptor(
            surface_id=box.box_id,
            slot=box.slot,
            title=box.box_id,
            visible=box.visibility == BoxVisibility.VISIBLE,
            payload=box.payload,
            scroll_offset=body_scroll_offset if box.slot == BoxSlot.BODY else 0,
            body_anchor=body_anchor if box.slot == BoxSlot.BODY else BodyAnchorMode.BOTTOM,
            sticky=box.sticky,
        )
        if box.slot == BoxSlot.BODY:
            return BodySurface(descriptor=descriptor, box=box, widgets=widgets)
        if box.slot == BoxSlot.PANEL:
            return PanelSurface(descriptor=descriptor, box=box, widgets=widgets)
        if box.slot == BoxSlot.OVERLAY:
            return OverlaySurface(descriptor=descriptor, box=box, widgets=widgets)
        if box.slot in {BoxSlot.INPUT, BoxSlot.FOOTER}:
            return DockSurface(descriptor=descriptor, box=box, widgets=widgets)
        if box.slot == BoxSlot.MODAL:
            return ModalSurface(descriptor=descriptor, box=box, widgets=widgets)
        return CompositeSurface(descriptor=descriptor, box=box, widgets=widgets)
