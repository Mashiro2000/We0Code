from __future__ import annotations

from dataclasses import dataclass, field

from we0_agent.new_ui.overlay import OverlayLaneState, OverlayTicket
from we0_agent.new_ui.spec import (
    BoxSlot,
    BoxVisibility,
    CoverageMode,
    FocusPolicy,
    LiveOverlayKind,
    ModalKind,
    PromptPanelKind,
    SurfaceMode,
)


@dataclass(frozen=True, slots=True)
class ResolvedBox:
    box_id: str
    slot: BoxSlot
    visibility: BoxVisibility
    focus: FocusPolicy
    coverage: CoverageMode
    sticky: bool = False
    payload: str = ""


@dataclass(frozen=True, slots=True)
class ResolvedPageLayout:
    mode: SurfaceMode
    boxes: tuple[ResolvedBox, ...]
    active_slot: BoxSlot | None

    def box(self, slot: BoxSlot) -> ResolvedBox:
        for item in self.boxes:
            if item.slot == slot:
                return item
        raise KeyError(slot)

    def visible_boxes(self) -> tuple[ResolvedBox, ...]:
        return tuple(item for item in self.boxes if item.visibility == BoxVisibility.VISIBLE)


@dataclass(frozen=True, slots=True)
class PromptPageState:
    body_visible: bool = True
    prompt_permission_open: bool = False
    tasks_open: bool = False
    mcp_open: bool = False
    team_panel_open: bool = False
    config_open: bool = False
    external_input_blocked: bool = False
    footer_visible: bool = True

    def active_panel(self) -> PromptPanelKind | None:
        if self.prompt_permission_open:
            return PromptPanelKind.PROMPT_PERMISSION
        if self.tasks_open:
            return PromptPanelKind.TASKS
        if self.mcp_open:
            return PromptPanelKind.MCP
        if self.team_panel_open:
            return PromptPanelKind.TEAM
        if self.config_open:
            return PromptPanelKind.CONFIG
        return None


@dataclass(frozen=True, slots=True)
class LivePageState:
    interactive: bool = True
    body_visible: bool = True
    overlay_lane: OverlayLaneState = field(default_factory=OverlayLaneState)
    team_panel_open: bool = False
    completer_open: bool = False
    footer_visible: bool = True

    def active_overlay(self) -> OverlayTicket | None:
        return self.overlay_lane.active


@dataclass(frozen=True, slots=True)
class ModalPageState:
    kind: ModalKind
    body_visible: bool = True


class RootBoxResolver:
    @staticmethod
    def resolve_prompt(state: PromptPageState) -> ResolvedPageLayout:
        panel = state.active_panel()
        panel_visibility = BoxVisibility.VISIBLE if panel is not None else BoxVisibility.HIDDEN
        input_visibility = RootBoxResolver._prompt_input_visibility(panel)
        footer_visibility = RootBoxResolver._prompt_footer_visibility(panel, state.footer_visible)
        input_focus = RootBoxResolver._prompt_input_focus(
            panel=panel,
            external_input_blocked=state.external_input_blocked,
        )
        boxes = (
            RootBoxResolver._viewport_box(),
            RootBoxResolver._body_box(state.body_visible),
            ResolvedBox(
                box_id="panel",
                slot=BoxSlot.PANEL,
                visibility=panel_visibility,
                focus=FocusPolicy.ACTIVE if panel_visibility == BoxVisibility.VISIBLE else FocusPolicy.PASSIVE,
                coverage=RootBoxResolver._prompt_panel_coverage(panel),
                payload=panel.value if panel is not None else "",
            ),
            RootBoxResolver._overlay_box(None),
            ResolvedBox(
                box_id="input",
                slot=BoxSlot.INPUT,
                visibility=input_visibility,
                focus=input_focus,
                coverage=CoverageMode.FLOW,
                sticky=True,
                payload="prompt_input",
            ),
            ResolvedBox(
                box_id="footer",
                slot=BoxSlot.FOOTER,
                visibility=footer_visibility,
                focus=FocusPolicy.PASSIVE,
                coverage=CoverageMode.FLOW,
                sticky=True,
                payload="prompt_footer",
            ),
            RootBoxResolver._modal_box(None),
        )
        return ResolvedPageLayout(
            mode=SurfaceMode.PROMPT,
            boxes=boxes,
            active_slot=RootBoxResolver._active_slot_for_prompt(
                panel_visibility=panel_visibility,
                input_focus=input_focus,
            ),
        )

    @staticmethod
    def resolve_live(state: LivePageState) -> ResolvedPageLayout:
        active_overlay = state.active_overlay()
        panel_visible = state.team_panel_open and active_overlay is None
        input_visibility = (
            BoxVisibility.VISIBLE
            if state.interactive and active_overlay is None
            else BoxVisibility.COLLAPSED
        )
        input_focus = RootBoxResolver._live_input_focus(
            interactive=state.interactive,
            active_overlay=active_overlay,
            team_panel_open=panel_visible,
        )
        boxes = (
            RootBoxResolver._viewport_box(),
            RootBoxResolver._body_box(state.body_visible),
            ResolvedBox(
                box_id="panel",
                slot=BoxSlot.PANEL,
                visibility=BoxVisibility.VISIBLE if panel_visible else BoxVisibility.HIDDEN,
                focus=FocusPolicy.ACTIVE if panel_visible else FocusPolicy.PASSIVE,
                coverage=CoverageMode.FLOW,
                payload="team_panel" if panel_visible else "",
            ),
            RootBoxResolver._overlay_box(active_overlay.kind if active_overlay is not None else None),
            ResolvedBox(
                box_id="input",
                slot=BoxSlot.INPUT,
                visibility=input_visibility,
                focus=input_focus,
                coverage=CoverageMode.FLOW,
                sticky=True,
                payload="live_input",
            ),
            ResolvedBox(
                box_id="footer",
                slot=BoxSlot.FOOTER,
                visibility=(
                    BoxVisibility.VISIBLE
                    if state.footer_visible and active_overlay is None
                    else BoxVisibility.HIDDEN
                ),
                focus=FocusPolicy.PASSIVE,
                coverage=CoverageMode.FLOW,
                sticky=True,
                payload="live_footer",
            ),
            RootBoxResolver._modal_box(None),
        )
        return ResolvedPageLayout(
            mode=SurfaceMode.LIVE,
            boxes=boxes,
            active_slot=RootBoxResolver._active_slot_for_live(
                active_overlay=active_overlay,
                panel_visible=panel_visible,
                input_focus=input_focus,
            ),
        )

    @staticmethod
    def resolve_modal(state: ModalPageState) -> ResolvedPageLayout:
        boxes = (
            RootBoxResolver._viewport_box(),
            RootBoxResolver._body_box(state.body_visible),
            ResolvedBox(
                box_id="panel",
                slot=BoxSlot.PANEL,
                visibility=BoxVisibility.HIDDEN,
                focus=FocusPolicy.PASSIVE,
                coverage=CoverageMode.FLOW,
            ),
            RootBoxResolver._overlay_box(None),
            ResolvedBox(
                box_id="input",
                slot=BoxSlot.INPUT,
                visibility=BoxVisibility.COLLAPSED,
                focus=FocusPolicy.BLOCKED,
                coverage=CoverageMode.FLOW,
                sticky=True,
            ),
            ResolvedBox(
                box_id="footer",
                slot=BoxSlot.FOOTER,
                visibility=BoxVisibility.HIDDEN,
                focus=FocusPolicy.PASSIVE,
                coverage=CoverageMode.FLOW,
                sticky=True,
            ),
            RootBoxResolver._modal_box(state.kind),
        )
        return ResolvedPageLayout(
            mode=SurfaceMode.MODAL,
            boxes=boxes,
            active_slot=BoxSlot.MODAL,
        )

    @staticmethod
    def _viewport_box() -> ResolvedBox:
        return ResolvedBox(
            box_id="viewport",
            slot=BoxSlot.VIEWPORT,
            visibility=BoxVisibility.VISIBLE,
            focus=FocusPolicy.PASSIVE,
            coverage=CoverageMode.FLOW,
        )

    @staticmethod
    def _body_box(body_visible: bool) -> ResolvedBox:
        return ResolvedBox(
            box_id="body",
            slot=BoxSlot.BODY,
            visibility=BoxVisibility.VISIBLE if body_visible else BoxVisibility.HIDDEN,
            focus=FocusPolicy.PASSIVE,
            coverage=CoverageMode.FLOW,
            payload="body",
        )

    @staticmethod
    def _overlay_box(kind: LiveOverlayKind | None) -> ResolvedBox:
        return ResolvedBox(
            box_id="overlay",
            slot=BoxSlot.OVERLAY,
            visibility=BoxVisibility.VISIBLE if kind is not None else BoxVisibility.HIDDEN,
            focus=FocusPolicy.ACTIVE if kind is not None else FocusPolicy.PASSIVE,
            coverage=CoverageMode.FLOAT,
            payload=kind.value if kind is not None else "",
        )

    @staticmethod
    def _modal_box(kind: ModalKind | None) -> ResolvedBox:
        return ResolvedBox(
            box_id="modal",
            slot=BoxSlot.MODAL,
            visibility=BoxVisibility.VISIBLE if kind is not None else BoxVisibility.HIDDEN,
            focus=FocusPolicy.ACTIVE if kind is not None else FocusPolicy.PASSIVE,
            coverage=CoverageMode.EXCLUSIVE,
            payload=kind.value if kind is not None else "",
        )

    @staticmethod
    def _prompt_panel_coverage(panel: PromptPanelKind | None) -> CoverageMode:
        if panel in {PromptPanelKind.TASKS, PromptPanelKind.MCP}:
            return CoverageMode.EXCLUSIVE
        if panel == PromptPanelKind.PROMPT_PERMISSION:
            return CoverageMode.COVER_INPUT
        return CoverageMode.FLOW

    @staticmethod
    def _prompt_input_visibility(panel: PromptPanelKind | None) -> BoxVisibility:
        if panel in {
            PromptPanelKind.PROMPT_PERMISSION,
            PromptPanelKind.TASKS,
            PromptPanelKind.MCP,
        }:
            return BoxVisibility.COLLAPSED
        return BoxVisibility.VISIBLE

    @staticmethod
    def _prompt_footer_visibility(
            panel: PromptPanelKind | None,
            footer_visible: bool,
    ) -> BoxVisibility:
        if not footer_visible:
            return BoxVisibility.HIDDEN
        if panel in {PromptPanelKind.TASKS, PromptPanelKind.MCP}:
            return BoxVisibility.HIDDEN
        return BoxVisibility.VISIBLE

    @staticmethod
    def _prompt_input_focus(
            *,
            panel: PromptPanelKind | None,
            external_input_blocked: bool,
    ) -> FocusPolicy:
        if panel in {
            PromptPanelKind.PROMPT_PERMISSION,
            PromptPanelKind.TASKS,
            PromptPanelKind.MCP,
        }:
            return FocusPolicy.BLOCKED
        if external_input_blocked:
            return FocusPolicy.BLOCKED
        return FocusPolicy.ACTIVE

    @staticmethod
    def _live_input_focus(
            *,
            interactive: bool,
            active_overlay: OverlayTicket | None,
            team_panel_open: bool,
    ) -> FocusPolicy:
        if not interactive:
            return FocusPolicy.BLOCKED
        if active_overlay is not None or team_panel_open:
            return FocusPolicy.BLOCKED
        return FocusPolicy.ACTIVE

    @staticmethod
    def _active_slot_for_prompt(
            *,
            panel_visibility: BoxVisibility,
            input_focus: FocusPolicy,
    ) -> BoxSlot:
        if panel_visibility == BoxVisibility.VISIBLE:
            return BoxSlot.PANEL
        if input_focus == FocusPolicy.ACTIVE:
            return BoxSlot.INPUT
        return BoxSlot.BODY

    @staticmethod
    def _active_slot_for_live(
            *,
            active_overlay: OverlayTicket | None,
            panel_visible: bool,
            input_focus: FocusPolicy,
    ) -> BoxSlot:
        if active_overlay is not None:
            return BoxSlot.OVERLAY
        if panel_visible:
            return BoxSlot.PANEL
        if input_focus == FocusPolicy.ACTIVE:
            return BoxSlot.INPUT
        return BoxSlot.BODY
