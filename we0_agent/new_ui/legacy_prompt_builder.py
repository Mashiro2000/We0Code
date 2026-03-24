from __future__ import annotations

from we0_agent.new_ui.bridge_snapshot import BridgeWidgetMapper, PromptBridgeSnapshot
from we0_agent.new_ui.interaction_stack import (
    InputState,
    InteractionStackController,
    InteractionStackSnapshot,
    PanelSurfaceKind,
    PanelTicket,
)
from we0_agent.new_ui.legacy_surface_common import (
    LegacySurfaceCommon,
    LegacySurfaceRenderState,
    PromptRenderState,
)
from we0_agent.new_ui.page import PromptPageState
from we0_agent.new_ui.runtime_state import InputBlockReason, InputBlocker
from we0_agent.new_ui.scene_runtime import SessionSceneRenderRequest
from we0_agent.new_ui.spec import SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.widget import Widget


class LegacyPromptStateBuilder:
    @staticmethod
    def build(snapshot: PromptBridgeSnapshot) -> PromptRenderState:
        session_id = snapshot.session_id
        page_state = PromptPageState(
            body_visible=True,
            prompt_permission_open=snapshot.panel_kind == PanelSurfaceKind.PROMPT_PERMISSION,
            tasks_open=snapshot.panel_kind == PanelSurfaceKind.TASKS,
            mcp_open=snapshot.panel_kind == PanelSurfaceKind.MCP,
            team_panel_open=snapshot.panel_kind == PanelSurfaceKind.TEAM,
            external_input_blocked=bool(snapshot.external_input_message),
            footer_visible=True,
        )
        controller = LegacySurfaceCommon.create_runtime_controller(
            session_id=session_id,
            mode=snapshot.session_mode,
        )
        for job in snapshot.background_jobs:
            controller.add_background_job(job)
        if snapshot.panel_kind is not None:
            controller.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.PANEL,
                    source_id=snapshot.panel_kind.value,
                    message=snapshot.panel_kind.value,
                    priority=100,
                )
            )
        if snapshot.external_input_message:
            controller.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.EXTERNAL_INIT,
                    source_id="external_init",
                    message=snapshot.external_input_message,
                    priority=60,
                )
            )
        return PromptRenderState(page_state=page_state, runtime_snapshot=controller.snapshot())


class LegacyPromptWidgetBuilder:
    @staticmethod
    def body_widget(snapshot: PromptBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.body)

    @staticmethod
    def bundle(snapshot: PromptBridgeSnapshot) -> WidgetBundle:
        body = LegacyPromptWidgetBuilder.body_widget(snapshot)
        panel = LegacyPromptWidgetBuilder.panel_widget(snapshot)
        footer = LegacyPromptWidgetBuilder.footer_widget(snapshot)
        return WidgetBundle(
            body=(body,) if body is not None else (),
            panel=(panel,) if panel is not None else (),
            footer=(footer,) if footer is not None else (),
        )

    @staticmethod
    def panel_widget(snapshot: PromptBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.panel)

    @staticmethod
    def footer_widget(snapshot: PromptBridgeSnapshot) -> Widget | None:
        return BridgeWidgetMapper.to_widget(snapshot.footer)


class LegacyPromptInteractionBuilder:
    @staticmethod
    def build(
            snapshot: PromptBridgeSnapshot,
            render_state: PromptRenderState,
    ) -> InteractionStackSnapshot:
        session_id = snapshot.session_id
        controller = InteractionStackController(mode=render_state.runtime_snapshot.mode)
        if snapshot.panel_kind is not None:
            controller.open_panel(
                PanelTicket(
                    panel_id=f"prompt-panel:{snapshot.panel_kind.value}",
                    kind=snapshot.panel_kind,
                    owner_session_id=session_id,
                    title=snapshot.panel_kind.value,
                    blocks_input=snapshot.panel_kind != PanelSurfaceKind.TEAM,
                )
            )
        controller.set_input_state(
            InputState(
                owner_session_id=session_id,
                text=snapshot.input_text,
                prompt="❯",
            )
        )
        return controller.snapshot()


class LegacyPromptSurfaceBuilder:
    @staticmethod
    def build(snapshot: PromptBridgeSnapshot) -> LegacySurfaceRenderState:
        session_id = snapshot.session_id
        render_state = LegacyPromptStateBuilder.build(snapshot)
        interaction = LegacyPromptInteractionBuilder.build(snapshot, render_state)
        request = SessionSceneRenderRequest(
            window_id=f"prompt:{session_id}",
            session_id=session_id,
            role=LegacySurfaceCommon.window_role(session_id),
            request=LegacySurfaceCommon.interaction_request(session_id),
            runtime=render_state.runtime_snapshot,
            interaction=interaction,
            surface_mode=SurfaceMode.PROMPT,
            widgets=LegacyPromptWidgetBuilder.bundle(snapshot),
        )
        return LegacySurfaceRenderState(
            request=request,
            runtime_snapshot=render_state.runtime_snapshot,
            interaction_snapshot=interaction,
        )
