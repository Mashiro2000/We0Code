from __future__ import annotations

import time

from we0_agent.new_ui.bridge_snapshot import BridgeWidgetMapper, LiveBridgeSnapshot
from we0_agent.new_ui.interaction_stack import (
    InlineWidgetKind,
    InlineWidgetState,
    InputState,
    InteractionStackController,
    InteractionStackSnapshot,
    PanelSurfaceKind,
    PanelTicket,
)
from we0_agent.new_ui.legacy_surface_common import (
    LegacySurfaceCommon,
    LegacySurfaceRenderState,
    LiveRenderState,
)
from we0_agent.new_ui.page import LivePageState
from we0_agent.new_ui.runtime_state import (
    InputBlockReason,
    InputBlocker,
)
from we0_agent.new_ui.scene_runtime import SessionSceneRenderRequest
from we0_agent.new_ui.spec import SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.widget import Widget
from we0_agent.ui.prompt import (
    get_current_prompt_hint,
)


class LegacyLiveStateBuilder:
    @staticmethod
    def build(snapshot: LiveBridgeSnapshot) -> LiveRenderState:
        session_id = snapshot.session_id
        page_state = LivePageState(
            interactive=snapshot.interactive_keyboard,
            body_visible=True,
            overlay_lane=snapshot.overlay_lane,
            team_panel_open=snapshot.team_panel_open,
            completer_open=snapshot.completer_open,
            footer_visible=True,
        )
        controller = LegacySurfaceCommon.create_runtime_controller(
            session_id=session_id,
            mode=snapshot.session_mode,
        )
        for job in snapshot.background_jobs:
            controller.add_background_job(job)
        for event in snapshot.queued_events:
            controller.queue_event(event)
        active_overlay = page_state.active_overlay()
        if active_overlay is not None:
            controller.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.OVERLAY,
                    source_id=active_overlay.overlay_id,
                    message=active_overlay.kind.value,
                    priority=120,
                )
            )
        elif snapshot.team_panel_open:
            controller.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.PANEL,
                    source_id="team_panel",
                    message="team_panel",
                    priority=50,
                )
            )
        if snapshot.busy:
            controller.mark_busy("live")
        return LiveRenderState(page_state=page_state, runtime_snapshot=controller.snapshot())


class LegacyLiveWidgetBuilder:
    @staticmethod
    def body_widget(snapshot: LiveBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.body)

    @staticmethod
    def panel_widget(snapshot: LiveBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.panel)

    @staticmethod
    def bundle(snapshot: LiveBridgeSnapshot) -> WidgetBundle:
        body = LegacyLiveWidgetBuilder.body_widget(snapshot)
        panel = LegacyLiveWidgetBuilder.panel_widget(snapshot)
        overlay = LegacyLiveWidgetBuilder.overlay_widget(snapshot)
        footer = LegacyLiveWidgetBuilder.footer_widget(snapshot)
        return WidgetBundle(
            body=(body,) if body is not None else (),
            panel=(panel,) if panel is not None else (),
            overlay=(overlay,) if overlay is not None else (),
            footer=(footer,) if footer is not None else (),
        )

    @staticmethod
    def overlay_widget(snapshot: LiveBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.overlay)

    @staticmethod
    def footer_widget(snapshot: LiveBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.footer)


class LegacyLiveInteractionBuilder:
    @staticmethod
    def build(
        snapshot: LiveBridgeSnapshot,
        render_state: LiveRenderState,
    ) -> InteractionStackSnapshot:
        session_id = snapshot.session_id
        controller = InteractionStackController(mode=render_state.runtime_snapshot.mode)
        overlay_lane = render_state.page_state.overlay_lane
        if overlay_lane.active is not None:
            controller.enqueue_overlay(overlay_lane.active)
        for queued in overlay_lane.queued:
            controller.enqueue_overlay(queued)
        if snapshot.team_panel_open:
            controller.open_panel(
                PanelTicket(
                    panel_id="live-panel:team",
                    kind=PanelSurfaceKind.TEAM,
                    owner_session_id=session_id,
                    title="team",
                    blocks_input=False,
                )
            )
        if snapshot.completer_open:
            controller.set_inline_widget(
                InlineWidgetState(
                    widget_id="live-inline:completer",
                    kind=InlineWidgetKind.COMPLETER,
                    owner_session_id=session_id,
                )
            )
        if snapshot.interactive_keyboard:
            controller.set_input_state(
                InputState(
                    owner_session_id=session_id,
                    text=snapshot.input_text,
                    prompt="❯",
                )
            )
        return controller.snapshot()


class LegacyLiveSurfaceBuilder:
    @staticmethod
    def build(snapshot: LiveBridgeSnapshot) -> LegacySurfaceRenderState:
        session_id = snapshot.session_id
        render_state = LegacyLiveStateBuilder.build(snapshot)
        interaction = LegacyLiveInteractionBuilder.build(snapshot, render_state)
        request = SessionSceneRenderRequest(
            window_id=f"live:{session_id}",
            session_id=session_id,
            role=LegacySurfaceCommon.window_role(session_id),
            request=LegacySurfaceCommon.interaction_request(session_id),
            runtime=render_state.runtime_snapshot,
            interaction=interaction,
            surface_mode=SurfaceMode.LIVE,
            widgets=LegacyLiveWidgetBuilder.bundle(snapshot),
        )
        return LegacySurfaceRenderState(
            request=request,
            runtime_snapshot=render_state.runtime_snapshot,
            interaction_snapshot=interaction,
        )
