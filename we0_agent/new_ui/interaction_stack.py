from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from we0_agent.new_ui.key_router import KeyContext
from we0_agent.new_ui.overlay import OverlayLane, OverlayLaneState, OverlayTicket
from we0_agent.new_ui.runtime_state import SessionMode
from we0_agent.new_ui.spec import ModalKind


class InteractionLayer(str, Enum):
    MODAL = "modal"
    OVERLAY = "overlay"
    PANEL = "panel"
    WIDGET = "widget"
    INPUT = "input"


class PanelSurfaceKind(str, Enum):
    PROMPT_PERMISSION = "prompt_permission"
    TASKS = "tasks"
    MCP = "mcp"
    TEAM = "team"
    CONFIG = "config"


class InlineWidgetKind(str, Enum):
    COMPLETER = "completer"
    LOCAL_SELECTOR = "local_selector"


@dataclass(frozen=True, slots=True)
class InputState:
    owner_session_id: str
    text: str = ""
    prompt: str = "❯"
    placeholder: str = ""
    draft_id: str = ""
    multiline: bool = True


@dataclass(frozen=True, slots=True)
class PanelTicket:
    panel_id: str
    kind: PanelSurfaceKind
    owner_session_id: str
    title: str = ""
    created_at_ms: int = 0
    blocks_input: bool = True


@dataclass(frozen=True, slots=True)
class ModalTicket:
    modal_id: str
    kind: ModalKind
    owner_session_id: str
    title: str = ""
    created_at_ms: int = 0


@dataclass(frozen=True, slots=True)
class InlineWidgetState:
    widget_id: str
    kind: InlineWidgetKind
    owner_session_id: str
    blocking: bool = False


@dataclass(frozen=True, slots=True)
class InteractionStackSnapshot:
    mode: SessionMode = SessionMode.DEFAULT
    modal: ModalTicket | None = None
    panel: PanelTicket | None = None
    overlay_lane: OverlayLaneState = field(default_factory=OverlayLaneState)
    inline_widget: InlineWidgetState | None = None
    input_state: InputState | None = None

    def has_input_text(self) -> bool:
        return self.input_state is not None and bool(self.input_state.text)

    def top_layer(self) -> InteractionLayer | None:
        if self.modal is not None:
            return InteractionLayer.MODAL
        if self.overlay_lane.active is not None:
            return InteractionLayer.OVERLAY
        if self.panel is not None:
            return InteractionLayer.PANEL
        if self.inline_widget is not None:
            return InteractionLayer.WIDGET
        if self.has_input_text():
            return InteractionLayer.INPUT
        return None

    def next_escape_target(self) -> InteractionLayer | None:
        return self.top_layer()

    def key_context(self) -> KeyContext:
        modal_active = self.modal is not None
        overlay_active = not modal_active and self.overlay_lane.active is not None
        panel_active = not modal_active and self.panel is not None
        widget_active = (
                not modal_active
                and not overlay_active
                and self.inline_widget is not None
        )
        input_active = (
                not modal_active
                and not overlay_active
                and (self.panel is None or not self.panel.blocks_input)
        )
        return KeyContext(
            mode=self.mode,
            modal_active=modal_active,
            overlay_active=overlay_active,
            panel_active=panel_active,
            panel_blocks_input=self.panel.blocks_input if self.panel is not None else False,
            widget_active=widget_active,
            input_active=input_active,
        )


@dataclass(slots=True)
class InteractionStackController:
    mode: SessionMode = SessionMode.DEFAULT
    _modal: ModalTicket | None = None
    _panel: PanelTicket | None = None
    _overlay_lane: OverlayLane = field(default_factory=OverlayLane)
    _inline_widget: InlineWidgetState | None = None
    _input_state: InputState | None = None

    @classmethod
    def from_snapshot(cls, snapshot: InteractionStackSnapshot) -> "InteractionStackController":
        controller = cls(mode=snapshot.mode)
        controller._modal = snapshot.modal
        controller._panel = snapshot.panel
        lane = OverlayLane()
        if snapshot.overlay_lane.active is not None:
            lane.enqueue(snapshot.overlay_lane.active)
        for ticket in snapshot.overlay_lane.queued:
            lane.enqueue(ticket)
        controller._overlay_lane = lane
        controller._inline_widget = snapshot.inline_widget
        controller._input_state = snapshot.input_state
        return controller

    def set_mode(self, mode: SessionMode) -> InteractionStackSnapshot:
        self.mode = mode
        return self.snapshot()

    def open_modal(self, modal: ModalTicket) -> InteractionStackSnapshot:
        self._modal = modal
        return self.snapshot()

    def close_modal(self) -> InteractionStackSnapshot:
        self._modal = None
        return self.snapshot()

    def open_panel(self, panel: PanelTicket) -> InteractionStackSnapshot:
        self._panel = panel
        return self.snapshot()

    def close_panel(self) -> InteractionStackSnapshot:
        self._panel = None
        return self.snapshot()

    def enqueue_overlay(self, ticket: OverlayTicket) -> InteractionStackSnapshot:
        self._overlay_lane.enqueue(ticket)
        return self.snapshot()

    def dismiss_active_overlay(self) -> InteractionStackSnapshot:
        self._overlay_lane.close_active()
        return self.snapshot()

    def set_inline_widget(self, widget: InlineWidgetState | None) -> InteractionStackSnapshot:
        self._inline_widget = widget
        return self.snapshot()

    def set_input_state(self, state: InputState | None) -> InteractionStackSnapshot:
        self._input_state = state
        return self.snapshot()

    def clear_input_state(self) -> InteractionStackSnapshot:
        self._input_state = None
        return self.snapshot()

    def set_input_has_text(self, value: bool) -> InteractionStackSnapshot:
        if value:
            current = self._input_state
            if current is None:
                self._input_state = InputState(owner_session_id="", text="draft")
            elif not current.text:
                self._input_state = InputState(
                    owner_session_id=current.owner_session_id,
                    text="draft",
                    prompt=current.prompt,
                    placeholder=current.placeholder,
                    draft_id=current.draft_id,
                    multiline=current.multiline,
                )
        else:
            current = self._input_state
            if current is not None:
                self._input_state = InputState(
                    owner_session_id=current.owner_session_id,
                    text="",
                    prompt=current.prompt,
                    placeholder=current.placeholder,
                    draft_id=current.draft_id,
                    multiline=current.multiline,
                )
        return self.snapshot()

    def dismiss_topmost(self) -> InteractionLayer | None:
        top = self.snapshot().top_layer()
        if top == InteractionLayer.MODAL:
            self._modal = None
            return top
        if top == InteractionLayer.OVERLAY:
            self._overlay_lane.close_active()
            return top
        if top == InteractionLayer.PANEL:
            self._panel = None
            return top
        if top == InteractionLayer.WIDGET:
            self._inline_widget = None
            return top
        if top == InteractionLayer.INPUT:
            current = self._input_state
            if current is not None:
                self._input_state = InputState(
                    owner_session_id=current.owner_session_id,
                    text="",
                    prompt=current.prompt,
                    placeholder=current.placeholder,
                    draft_id=current.draft_id,
                    multiline=current.multiline,
                )
            return top
        return None

    def snapshot(self) -> InteractionStackSnapshot:
        return InteractionStackSnapshot(
            mode=self.mode,
            modal=self._modal,
            panel=self._panel,
            overlay_lane=self._overlay_lane.snapshot(),
            inline_widget=self._inline_widget,
            input_state=self._input_state,
        )
