from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

from we0_agent.new_ui.geometry import Rect, Size
from we0_agent.new_ui.spec import BoxSlot, BoxVisibility, CoverageMode
from we0_agent.new_ui.surface import PageSurfaceTree, SurfaceNode
from we0_agent.new_ui.widget import (
    ChoiceWidget,
    CommandBrowserWidget,
    FormattedBlockWidget,
    HeroCardWidget,
    StreamWidget,
    TaskPreviewWidget,
    TextInputWidget,
    Widget,
)


class LayoutLayer(str, Enum):
    BODY = "body"
    PANEL = "panel"
    DOCK = "dock"
    OVERLAY = "overlay"
    MODAL = "modal"


@dataclass(frozen=True, slots=True)
class Measurement:
    preferred_width: int | None = None
    preferred_height: int | None = None
    min_width: int = 0
    min_height: int = 0


@dataclass(frozen=True, slots=True)
class SurfaceFrame:
    surface_id: str
    slot: BoxSlot
    rect: Rect
    layer: LayoutLayer
    payload: str = ""
    visible: bool = True


@dataclass(frozen=True, slots=True)
class LayoutPlan:
    viewport: Rect
    frames: tuple[SurfaceFrame, ...]
    active_slot: BoxSlot | None = None

    def frame(self, slot: BoxSlot) -> SurfaceFrame:
        for frame in self.frames:
            if frame.slot == slot:
                return frame
        raise KeyError(slot)

    def visible_frames(self) -> tuple[SurfaceFrame, ...]:
        return tuple(frame for frame in self.frames if frame.visible and not frame.rect.is_empty())


class MeasurementPolicy(ABC):
    @abstractmethod
    def measure_height(self, node: SurfaceNode, *, viewport: Rect) -> int:
        raise NotImplementedError

    @abstractmethod
    def measure_width(self, node: SurfaceNode, *, viewport: Rect) -> int:
        raise NotImplementedError

    @abstractmethod
    def measure_modal(self, node: SurfaceNode, *, viewport: Rect) -> Size:
        raise NotImplementedError


class DefaultMeasurementPolicy(MeasurementPolicy):
    def measure_height(self, node: SurfaceNode, *, viewport: Rect) -> int:
        if not node.descriptor.visible:
            return 0
        box = node.box
        if box.slot == BoxSlot.FOOTER:
            if not node.widgets:
                return 0
            content_height = max(self._widget_line_estimate(node.widgets), 1)
            if self._formatted_block_widget(node.widgets) is not None:
                return min(content_height, max(viewport.height, 0))
            return min(content_height + 1, max(viewport.height, 0))
        if box.slot == BoxSlot.INPUT:
            if not node.widgets:
                return 0
            if box.visibility != BoxVisibility.VISIBLE:
                return 0
            content_height = max(self._widget_line_estimate(node.widgets), 1)
            if self._formatted_block_widget(node.widgets) is not None:
                return min(max(content_height, 1), max(viewport.height, 0))
            input_widget = self._input_widget(node.widgets)
            hint_lines = 1 if input_widget is not None and input_widget.hint_text.strip() else 0
            return min(max(content_height + 1 + hint_lines, 2), max(viewport.height, 0))
        if box.slot == BoxSlot.PANEL:
            return self._panel_height(node, viewport=viewport)
        if box.slot == BoxSlot.OVERLAY:
            return self._overlay_height(node, viewport=viewport)
        if box.slot == BoxSlot.MODAL:
            return self.measure_modal(node, viewport=viewport).height
        return max(viewport.height, 0)

    def measure_width(self, node: SurfaceNode, *, viewport: Rect) -> int:
        if not node.descriptor.visible:
            return 0
        if node.box.slot == BoxSlot.OVERLAY:
            estimate = max(self._widget_width_estimate(node.widgets), 24)
            return max(min(estimate, max(viewport.width - 2, 1)), 1)
        if node.box.slot == BoxSlot.MODAL:
            return self.measure_modal(node, viewport=viewport).width
        return max(viewport.width, 0)

    def measure_modal(self, node: SurfaceNode, *, viewport: Rect) -> Size:
        width = max(min(max(self._widget_width_estimate(node.widgets), 42), max(viewport.width - 4, 1)), 1)
        height = max(min(max(self._widget_line_estimate(node.widgets) + 2, 8), max(viewport.height - 4, 1)), 1)
        return Size(width=width, height=height)

    def _panel_height(self, node: SurfaceNode, *, viewport: Rect) -> int:
        coverage = node.box.coverage
        chrome_lines = 0 if node.box.payload in {"team", "team_panel"} else 1
        if coverage == CoverageMode.EXCLUSIVE:
            return max(min(self._widget_line_estimate(node.widgets) + chrome_lines, max(viewport.height, 0)), 0)
        estimate = max(self._widget_line_estimate(node.widgets) + chrome_lines, 5)
        upper_bound = max(viewport.height // 2, 4)
        if coverage == CoverageMode.COVER_INPUT:
            upper_bound = max(viewport.height // 2, 6)
        return max(min(estimate, upper_bound), min(estimate, max(viewport.height, 0)))

    def _overlay_height(self, node: SurfaceNode, *, viewport: Rect) -> int:
        estimate = max(self._widget_line_estimate(node.widgets) + 2, 6)
        return max(min(estimate, max(viewport.height - 2, 1)), 1)

    @classmethod
    def _widget_line_estimate(cls, widgets: tuple[Widget, ...]) -> int:
        if not widgets:
            return 1
        return sum(cls._single_widget_line_estimate(widget) for widget in widgets)

    @classmethod
    def _single_widget_line_estimate(cls, widget: Widget) -> int:
        if isinstance(widget, TextInputWidget):
            content_lines = max((widget.text or widget.placeholder or "").count("\n") + 1, 1)
            return min(max(content_lines, 1), 6)
        if isinstance(widget, ChoiceWidget):
            question_lines = len([line for line in widget.question.splitlines() if line.strip()])
            description_lines = sum(1 for item in widget.items if item.description)
            footer_lines = 2 if widget.footer_hint.strip() else 0
            freeform_lines = 1 if widget.allow_freeform else 0
            return max(
                question_lines + len(widget.items) + description_lines + freeform_lines + footer_lines,
                1,
            )
        if isinstance(widget, CommandBrowserWidget):
            detail_lines = (widget.detail_text.count("\n") + 1) if widget.detail_text else 0
            description_lines = sum(1 for item in widget.items if item.description)
            header_lines = len(widget.header_lines)
            footer_lines = 2 if widget.footer_hint.strip() else 0
            if not header_lines:
                scope = (widget.scope_id or widget.descriptor.title or "").strip().lower()
                if scope in {"tasks", "mcp"}:
                    header_lines = 3 if widget.items else 2
                    footer_lines = max(footer_lines, 2 if widget.items else 0)
                elif scope == "config":
                    header_lines = 2 if widget.items else 1
            return max(
                len(widget.items) + description_lines + header_lines + footer_lines + detail_lines,
                1,
            )
        if isinstance(widget, TaskPreviewWidget):
            return max(min(len(widget.jobs), widget.max_items), 1)
        if isinstance(widget, HeroCardWidget):
            return max(len(widget.logo_lines) + len(widget.meta_lines) + 4, 9)
        if isinstance(widget, StreamWidget):
            return max(min(len(widget.lines), 10), 1)
        if isinstance(widget, FormattedBlockWidget):
            return max(len(widget.lines), 1)
        return 1

    @classmethod
    def _widget_width_estimate(cls, widgets: tuple[Widget, ...]) -> int:
        if not widgets:
            return 24
        widths = [cls._single_widget_width_estimate(widget) for widget in widgets]
        return max(widths, default=24)

    @staticmethod
    def _single_widget_width_estimate(widget: Widget) -> int:
        if isinstance(widget, TextInputWidget):
            return max(len(widget.prompt) + len(widget.text or widget.placeholder) + 4, 24)
        if isinstance(widget, ChoiceWidget):
            labels = [len(item.label) + len(item.description) + 6 for item in widget.items]
            return max([len(widget.question) + 6, *labels], default=32)
        if isinstance(widget, CommandBrowserWidget):
            widths = [len(item.label) + len(item.description) + 4 for item in widget.items]
            widths.extend(len(line) + 2 for line in widget.header_lines)
            if widget.detail_text:
                widths.append(max(len(line) for line in widget.detail_text.splitlines() or [""]))
            if widget.footer_hint:
                widths.append(len(widget.footer_hint) + 2)
            return max([len(widget.descriptor.title) + 8, *widths], default=36)
        if isinstance(widget, TaskPreviewWidget):
            widths = [len(job.title) + len(job.preview) + 8 for job in widget.jobs]
            return max(widths, default=32)
        if isinstance(widget, HeroCardWidget):
            left = max([len(widget.greeting), *[len(line) for line in widget.logo_lines],
                        *[len(line) for line in widget.meta_lines]], default=36)
            right = max([len(widget.tips_title), *[len(line) for line in widget.tips_lines]], default=22)
            return left + right + 9
        if isinstance(widget, StreamWidget):
            widths = [len(line.text) + 4 for line in widget.lines]
            return max(widths, default=30)
        if isinstance(widget, FormattedBlockWidget):
            widths = [sum(len(text) for _style, text in line) for line in widget.lines]
            return max(widths, default=24)
        return 24

    @staticmethod
    def _input_widget(widgets: tuple[Widget, ...]) -> TextInputWidget | None:
        for widget in widgets:
            if isinstance(widget, TextInputWidget):
                return widget
        return None

    @staticmethod
    def _formatted_block_widget(widgets: tuple[Widget, ...]) -> FormattedBlockWidget | None:
        for widget in widgets:
            if isinstance(widget, FormattedBlockWidget):
                return widget
        return None


class BoxLayoutEngine:
    def __init__(self, measurement_policy: MeasurementPolicy | None = None) -> None:
        self._measurement_policy = measurement_policy or DefaultMeasurementPolicy()

    def layout(self, tree: PageSurfaceTree, *, viewport: Size) -> LayoutPlan:
        viewport_rect = Rect(x=0, y=0, width=max(viewport.width, 0), height=max(viewport.height, 0))
        body_node = tree.slot(BoxSlot.BODY)
        panel_node = tree.slot(BoxSlot.PANEL)
        overlay_node = tree.slot(BoxSlot.OVERLAY)
        input_node = tree.slot(BoxSlot.INPUT)
        footer_node = tree.slot(BoxSlot.FOOTER)
        modal_node = tree.slot(BoxSlot.MODAL)

        flow = viewport_rect
        frames: list[SurfaceFrame] = []

        footer_frame = self._allocate_dock(footer_node, flow, layer=LayoutLayer.DOCK)
        if footer_frame is not None:
            flow, _taken = flow.take_bottom(footer_frame.rect.height)
            frames.append(footer_frame)

        input_frame = self._allocate_dock(input_node, flow, layer=LayoutLayer.DOCK)
        if input_frame is not None:
            flow, _taken = flow.take_bottom(input_frame.rect.height)
            frames.append(input_frame)

        panel_frame: SurfaceFrame | None = None
        if panel_node is not None and panel_node.descriptor.visible:
            if panel_node.box.coverage == CoverageMode.EXCLUSIVE:
                panel_frame = SurfaceFrame(
                    surface_id=panel_node.descriptor.surface_id,
                    slot=panel_node.slot,
                    rect=flow,
                    layer=LayoutLayer.PANEL,
                    payload=panel_node.descriptor.payload,
                    visible=True,
                )
            else:
                panel_height = self._measurement_policy.measure_height(panel_node, viewport=flow)
                remaining, taken = flow.take_bottom(panel_height)
                flow = remaining
                panel_frame = SurfaceFrame(
                    surface_id=panel_node.descriptor.surface_id,
                    slot=panel_node.slot,
                    rect=taken,
                    layer=LayoutLayer.PANEL,
                    payload=panel_node.descriptor.payload,
                    visible=panel_height > 0,
                )
        if panel_frame is not None:
            frames.append(panel_frame)

        if body_node is not None:
            body_visible = body_node.descriptor.visible
            body_rect = flow if body_visible else Rect(flow.x, flow.y, flow.width, 0)
            frames.append(
                SurfaceFrame(
                    surface_id=body_node.descriptor.surface_id,
                    slot=body_node.slot,
                    rect=body_rect,
                    layer=LayoutLayer.BODY,
                    payload=body_node.descriptor.payload,
                    visible=body_visible,
                )
            )

        overlay_frame = self._allocate_overlay(
            overlay_node,
            viewport=viewport_rect,
            input_frame=input_frame,
            footer_frame=footer_frame,
        )
        if overlay_frame is not None:
            frames.append(overlay_frame)

        modal_frame = self._allocate_modal(modal_node, viewport=viewport_rect)
        if modal_frame is not None:
            frames.append(modal_frame)

        ordered_frames = self._order_frames(frames)
        return LayoutPlan(
            viewport=viewport_rect,
            frames=tuple(ordered_frames),
            active_slot=tree.active_slot,
        )

    def _allocate_dock(
            self,
            node: SurfaceNode | None,
            flow: Rect,
            *,
            layer: LayoutLayer,
    ) -> SurfaceFrame | None:
        if node is None or not node.descriptor.visible:
            return None
        height = self._measurement_policy.measure_height(node, viewport=flow)
        if height <= 0:
            return SurfaceFrame(
                surface_id=node.descriptor.surface_id,
                slot=node.slot,
                rect=Rect(flow.x, flow.bottom, flow.width, 0),
                layer=layer,
                payload=node.descriptor.payload,
                visible=False,
            )
        _remaining, taken = flow.take_bottom(height)
        return SurfaceFrame(
            surface_id=node.descriptor.surface_id,
            slot=node.slot,
            rect=taken,
            layer=layer,
            payload=node.descriptor.payload,
            visible=True,
        )

    def _allocate_overlay(
            self,
            node: SurfaceNode | None,
            *,
            viewport: Rect,
            input_frame: SurfaceFrame | None,
            footer_frame: SurfaceFrame | None,
    ) -> SurfaceFrame | None:
        if node is None or not node.descriptor.visible:
            return None
        width = self._measurement_policy.measure_width(node, viewport=viewport)
        height = self._measurement_policy.measure_height(node, viewport=viewport)
        if width <= 0 or height <= 0:
            return None

        anchor_bottom = viewport.bottom
        if footer_frame is not None and footer_frame.visible:
            anchor_bottom = min(anchor_bottom, footer_frame.rect.y)
        if input_frame is not None and input_frame.visible:
            anchor_bottom = min(anchor_bottom, input_frame.rect.y)
        y = max(anchor_bottom - height - 1, viewport.y)
        x = viewport.x + max((viewport.width - width) // 2, 0)
        rect = Rect(x=x, y=y, width=min(width, viewport.width), height=min(height, viewport.height))
        return SurfaceFrame(
            surface_id=node.descriptor.surface_id,
            slot=node.slot,
            rect=rect,
            layer=LayoutLayer.OVERLAY,
            payload=node.descriptor.payload,
            visible=True,
        )

    def _allocate_modal(self, node: SurfaceNode | None, *, viewport: Rect) -> SurfaceFrame | None:
        if node is None or not node.descriptor.visible:
            return None
        size = self._measurement_policy.measure_modal(node, viewport=viewport)
        rect = viewport.center(size)
        return SurfaceFrame(
            surface_id=node.descriptor.surface_id,
            slot=node.slot,
            rect=rect,
            layer=LayoutLayer.MODAL,
            payload=node.descriptor.payload,
            visible=True,
        )

    @staticmethod
    def _order_frames(frames: list[SurfaceFrame]) -> list[SurfaceFrame]:
        layer_order = {
            LayoutLayer.BODY: 0,
            LayoutLayer.PANEL: 10,
            LayoutLayer.DOCK: 20,
            LayoutLayer.OVERLAY: 30,
            LayoutLayer.MODAL: 40,
        }
        return sorted(frames, key=lambda frame: (layer_order[frame.layer], frame.slot.value))
