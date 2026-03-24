from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import ClassVar

from we0_agent.new_ui.interaction_stack import (
    InlineWidgetState,
    InputState,
    PanelSurfaceKind,
)
from we0_agent.new_ui.spec import LiveOverlayKind, ModalKind, SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.widget import Widget
from we0_agent.new_ui.window import InteractionRequestContext


class InteractionEventKind(str, Enum):
    OPEN_PANEL = "open_panel"
    CLOSE_PANEL = "close_panel"
    ENQUEUE_OVERLAY = "enqueue_overlay"
    DISMISS_OVERLAY = "dismiss_overlay"
    OPEN_MODAL = "open_modal"
    CLOSE_MODAL = "close_modal"
    SET_INLINE_WIDGET = "set_inline_widget"
    CLEAR_INLINE_WIDGET = "clear_inline_widget"
    SET_INPUT = "set_input"
    CLEAR_INPUT = "clear_input"


@dataclass(frozen=True, slots=True)
class InteractionEvent:
    event_id: str
    request: InteractionRequestContext
    surface_mode: SurfaceMode | None = None


@dataclass(frozen=True, slots=True)
class OpenPanelEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.OPEN_PANEL

    panel_id: str = ""
    panel_kind: PanelSurfaceKind = PanelSurfaceKind.TASKS
    title: str = ""
    blocks_input: bool = True
    created_at_ms: int = 0
    widgets: tuple[Widget, ...] = ()


@dataclass(frozen=True, slots=True)
class ClosePanelEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.CLOSE_PANEL


@dataclass(frozen=True, slots=True)
class EnqueueOverlayEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.ENQUEUE_OVERLAY

    overlay_id: str = ""
    overlay_kind: LiveOverlayKind = LiveOverlayKind.PERMISSION
    created_at_ms: int = 0
    scope_session_id: str | None = None
    widgets: tuple[Widget, ...] = ()


@dataclass(frozen=True, slots=True)
class DismissActiveOverlayEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.DISMISS_OVERLAY


@dataclass(frozen=True, slots=True)
class OpenModalEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.OPEN_MODAL

    modal_id: str = ""
    modal_kind: ModalKind = ModalKind.MODEL_SELECTOR
    title: str = ""
    created_at_ms: int = 0
    widgets: tuple[Widget, ...] = ()


@dataclass(frozen=True, slots=True)
class CloseModalEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.CLOSE_MODAL


@dataclass(frozen=True, slots=True)
class SetInlineWidgetEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.SET_INLINE_WIDGET

    widget_state: InlineWidgetState | None = None


@dataclass(frozen=True, slots=True)
class ClearInlineWidgetEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.CLEAR_INLINE_WIDGET


@dataclass(frozen=True, slots=True)
class SetInputEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.SET_INPUT

    input_state: InputState | None = None


@dataclass(frozen=True, slots=True)
class ClearInputEvent(InteractionEvent):
    kind: ClassVar[InteractionEventKind] = InteractionEventKind.CLEAR_INPUT


InteractionEventType = (
        OpenPanelEvent
        | ClosePanelEvent
        | EnqueueOverlayEvent
        | DismissActiveOverlayEvent
        | OpenModalEvent
        | CloseModalEvent
        | SetInlineWidgetEvent
        | ClearInlineWidgetEvent
        | SetInputEvent
        | ClearInputEvent
)


class InteractionWidgetBundle:
    @staticmethod
    def normalize(widgets: tuple[Widget, ...] | WidgetBundle | None) -> tuple[Widget, ...]:
        if widgets is None:
            return ()
        if isinstance(widgets, WidgetBundle):
            combined: list[Widget] = []
            for slot in widgets.body, widgets.panel, widgets.overlay, widgets.input, widgets.footer, widgets.modal:
                combined.extend(slot)
            return tuple(combined)
        return widgets
