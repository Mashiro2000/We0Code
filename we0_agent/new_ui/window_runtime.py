from __future__ import annotations

from dataclasses import dataclass, field, replace

from we0_agent.new_ui.composer import CompositionContext
from we0_agent.new_ui.interaction_stack import InlineWidgetKind, InteractionStackSnapshot, PanelSurfaceKind
from we0_agent.new_ui.key_router import KeyContext
from we0_agent.new_ui.page import LivePageState, ModalPageState, PromptPageState, ResolvedPageLayout, RootBoxResolver
from we0_agent.new_ui.runtime_state import InputBlockReason, SessionRuntimeSnapshot
from we0_agent.new_ui.spec import SurfaceMode
from we0_agent.new_ui.window import (
    InteractionRequestContext,
    InteractionRoute,
    SessionWindow,
    WindowPolicyRegistry,
)


@dataclass(frozen=True, slots=True)
class WindowViewState:
    window: SessionWindow
    route: InteractionRoute
    runtime: SessionRuntimeSnapshot
    interaction: InteractionStackSnapshot
    key_context: KeyContext
    surface_mode: SurfaceMode
    prompt_page: PromptPageState | None = None
    live_page: LivePageState | None = None
    modal_page: ModalPageState | None = None

    def layout(self) -> ResolvedPageLayout:
        if self.surface_mode == SurfaceMode.PROMPT:
            if self.prompt_page is None:
                raise ValueError("Prompt surface requires prompt_page")
            return RootBoxResolver.resolve_prompt(self.prompt_page)
        if self.surface_mode == SurfaceMode.LIVE:
            if self.live_page is None:
                raise ValueError("Live surface requires live_page")
            return RootBoxResolver.resolve_live(self.live_page)
        if self.modal_page is None:
            raise ValueError("Modal surface requires modal_page")
        return RootBoxResolver.resolve_modal(self.modal_page)

    def composition_context(self) -> CompositionContext:
        layout = self.layout()
        return CompositionContext(
            mode=self.surface_mode,
            layout=layout,
            runtime=self.runtime,
            prompt_state=self.prompt_page,
            live_state=self.live_page,
            modal_state=self.modal_page,
        )


@dataclass(slots=True)
class WindowRuntimeBinder:
    registry: WindowPolicyRegistry = field(default_factory=WindowPolicyRegistry)

    def bind(
            self,
            *,
            window: SessionWindow,
            request: InteractionRequestContext,
            runtime: SessionRuntimeSnapshot,
            interaction: InteractionStackSnapshot,
            surface_mode: SurfaceMode,
    ) -> WindowViewState:
        policy = self.registry.get(window.role)
        normalized_request = self._normalize_request(
            window=window,
            request=request,
            runtime=runtime,
        )
        route = policy.resolve_route(normalized_request)
        normalized_interaction = replace(interaction, mode=runtime.mode)
        resolved_mode = SurfaceMode.MODAL if normalized_interaction.modal is not None else surface_mode
        prompt_page = self._prompt_page(normalized_interaction,
                                        runtime) if resolved_mode == SurfaceMode.PROMPT else None
        live_page = self._live_page(normalized_interaction) if resolved_mode == SurfaceMode.LIVE else None
        modal_page = (
            ModalPageState(kind=normalized_interaction.modal.kind)
            if resolved_mode == SurfaceMode.MODAL and normalized_interaction.modal is not None
            else None
        )
        return WindowViewState(
            window=window,
            route=route,
            runtime=runtime,
            interaction=normalized_interaction,
            key_context=normalized_interaction.key_context(),
            surface_mode=resolved_mode,
            prompt_page=prompt_page,
            live_page=live_page,
            modal_page=modal_page,
        )

    @staticmethod
    def _normalize_request(
            *,
            window: SessionWindow,
            request: InteractionRequestContext,
            runtime: SessionRuntimeSnapshot,
    ) -> InteractionRequestContext:
        presenter_candidates = request.presenter_candidates or tuple(
            candidate
            for candidate in (
                window.bound_session_id,
                runtime.presenter_session_id,
                runtime.foreground_session_id,
            )
            if candidate
        )
        return replace(
            request,
            window_session_id=request.window_session_id or window.bound_session_id,
            foreground_session_id=request.foreground_session_id or runtime.foreground_session_id,
            presenter_candidates=presenter_candidates,
        )

    @staticmethod
    def _prompt_page(
            interaction: InteractionStackSnapshot,
            runtime: SessionRuntimeSnapshot,
    ) -> PromptPageState:
        panel_kind = interaction.panel.kind if interaction.panel is not None else None
        primary_blocker = runtime.primary_blocker()
        return PromptPageState(
            body_visible=True,
            prompt_permission_open=panel_kind == PanelSurfaceKind.PROMPT_PERMISSION,
            tasks_open=panel_kind == PanelSurfaceKind.TASKS,
            mcp_open=panel_kind == PanelSurfaceKind.MCP,
            team_panel_open=panel_kind == PanelSurfaceKind.TEAM,
            config_open=panel_kind == PanelSurfaceKind.CONFIG,
            external_input_blocked=(
                    primary_blocker is not None
                    and primary_blocker.reason == InputBlockReason.EXTERNAL_INIT
            ),
            footer_visible=True,
        )

    @staticmethod
    def _live_page(interaction: InteractionStackSnapshot) -> LivePageState:
        panel_kind = interaction.panel.kind if interaction.panel is not None else None
        inline_widget = interaction.inline_widget
        return LivePageState(
            interactive=interaction.input_state is not None,
            body_visible=True,
            overlay_lane=interaction.overlay_lane,
            team_panel_open=panel_kind == PanelSurfaceKind.TEAM,
            completer_open=(
                    inline_widget is not None
                    and inline_widget.kind == InlineWidgetKind.COMPLETER
            ),
            footer_visible=True,
        )
