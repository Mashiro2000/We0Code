from __future__ import annotations

import asyncio
import random
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.processors import BeforeInput
from rich import box
from rich.align import Align
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.commands import CommandRegistry, CommandSpec, SlashCommandParser
from we0_agent.core.log import current_log_file
from we0_agent.core.project.bootstrap import instance_bootstrap_background, instance_bootstrap_foreground
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.thinking_state import get_thinking_enabled
from we0_agent.core.storage import db as storage_db
from we0_agent.new_ui.app_runtime import (
    AppRuntimeSnapshot,
    AppSessionChoice,
    AppSessionRuntimeHost,
    AppTaskItem,
)
from we0_agent.new_ui.canvas_renderer import DefaultWidgetPresenter
from we0_agent.new_ui.driver import MemoryRenderTarget, StaticViewportProvider
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.interaction_event import (
    CloseModalEvent,
    ClosePanelEvent,
    DismissActiveOverlayEvent,
    EnqueueOverlayEvent,
    OpenModalEvent,
    OpenPanelEvent,
    SetInputEvent,
)
from we0_agent.new_ui.interaction_stack import (
    InputState,
    InteractionStackSnapshot,
    PanelSurfaceKind,
)
from we0_agent.new_ui.key_router import DefaultShortcutProfile, KeyRouter, KeyScope
from we0_agent.new_ui.runtime_state import (
    BackgroundJobKind,
    BackgroundJobState,
    InputBlockReason,
    InputBlocker,
    QueuedEvent,
    QueuedEventKind,
    SessionActivityKind,
    SessionMode,
    SessionRuntimeController,
)
from we0_agent.new_ui.scene_runtime import SessionSceneRenderRequest, SessionSceneRuntime
from we0_agent.new_ui.spec import BodyAnchorMode, BoxSlot, LiveOverlayKind, ModalKind, SurfaceMode
from we0_agent.new_ui.surface import WidgetBundle
from we0_agent.new_ui.theme import ChromeTheme, ThemeLibrary
from we0_agent.new_ui.widget import ChoiceItem, CommandItem, StreamLine, Widget, WidgetFactory
from we0_agent.new_ui.window import InteractionOrigin, InteractionRequestContext, WindowRole
from we0_agent.new_ui.window_hub import WindowHubUpdate
from we0_agent.ui.activity_animation import scan_activity_formatted_text
from we0_agent.ui.activity_status import (
    ACTIVITY_STATUS_INTERRUPT_HINT,
    ActivityStatus,
    activity_status_frame,
    activity_status_label,
    format_activity_status_head,
    format_activity_status_suffix,
)
from we0_agent.ui.console import render_assistant_text, render_markdown, renderable_to_formatted_lines
from we0_agent.ui.layout import (
    DEFAULT_LOGO_LINES,
    InputFrameRenderer,
    WelcomeCardModel,
    WelcomeCardRenderer,
    _leading_logo_padding,
    _random_frame_style,
    _random_greeting_style,
    _random_logo_style,
    _random_title_style,
)
from we0_agent.ui.mcp_panel import McpPanelActions, McpPanelSnapshot, McpServerItem, build_mcp_snapshot
from we0_agent.ui.prompt import (
    PROMPT_SYMBOL,
    PROMPT_SYMBOL_SHELL,
    _footer_status_box_fragments,
    _render_footer_status_row,
    build_waiting_prompt_hint,
    format_prompt_badge,
    toggle_thinking_stream_enabled,
)
from we0_agent.ui.transcript import render_teammate_messages

_OVERLAY_PRIORITY: Final[int] = 200
_PANEL_PRIORITY: Final[int] = 100
_MODAL_PRIORITY: Final[int] = 300
_MAX_COMPLETION_ROWS: Final[int] = 8
_DOUBLE_ESCAPE_WINDOW: Final[float] = 0.35
_CTRL_C_EXIT_WINDOW: Final[float] = 2.0
_MODE_CYCLE: Final[tuple[SurfaceMode, ...]] = (SurfaceMode.LIVE, SurfaceMode.PROMPT)
_ROLE_CYCLE: Final[tuple[WindowRole, ...]] = (WindowRole.SOLO, WindowRole.LEAD, WindowRole.TEAMMATE)
_WELCOME_CARD_BLOCK_THRESHOLD: Final[int] = 4
_WELCOME_GREETINGS: Final[tuple[str, ...]] = (
    "Ready when you are.",
    "Here with you.",
    "We begin here.",
    "Start anywhere.",
    "Build from here.",
    "Let the work unfold.",
    "The signal is clear.",
    "In good company.",
)


@dataclass(frozen=True, slots=True)
class AppWindowProfile:
    window_id: str
    session_id: str
    role: WindowRole
    label: str


@dataclass(frozen=True, slots=True)
class TaskPanelViewState:
    view: Literal["list", "detail"] = "list"
    detail_job_id: str | None = None


@dataclass(frozen=True, slots=True)
class McpPanelViewState:
    view: Literal["list", "detail", "tools"] = "list"
    server_id: str | None = None


@dataclass(frozen=True, slots=True)
class StableWelcomeStyle:
    frame_style: str
    title_style: str
    logo_style: str
    greeting_style: str


@dataclass(frozen=True, slots=True)
class ActivityBannerState:
    status: ActivityStatus | None = None
    started_at: float = 0.0


@dataclass(frozen=True, slots=True)
class WaitingHintState:
    mode: str
    style: str
    text: str


@dataclass(slots=True)
class NewUiAppModel:
    session_id: str = "solo-session"
    surface_mode: SurfaceMode = field(init=False)
    window_role: WindowRole = field(init=False)
    _runtime: SessionRuntimeController = field(init=False)
    _runtime_by_session: dict[str, SessionRuntimeController] = field(init=False)
    _scene_runtime: SessionSceneRuntime = field(init=False)
    _router: KeyRouter = field(init=False)
    _window_profiles: tuple[AppWindowProfile, ...] = field(init=False)
    _active_window_index: int = field(init=False)
    _event_origin: InteractionOrigin = field(init=False)
    _last_update: WindowHubUpdate | None = field(init=False)
    _message_index: int = field(init=False)
    _theme: ChromeTheme = field(init=False)
    _panel_focus: dict[str, int] = field(init=False)
    _overlay_focus: dict[str, int] = field(init=False)
    _modal_focus: dict[str, int] = field(init=False)
    _slash_focus: dict[str, int] = field(init=False)
    _body_scroll_offset: dict[str, int] = field(init=False)
    _task_panel_state: dict[str, TaskPanelViewState] = field(init=False)
    _mcp_panel_state: dict[str, McpPanelViewState] = field(init=False)
    _mcp_snapshot: McpPanelSnapshot = field(init=False)
    _transcript: dict[str, list[StreamLine]] = field(init=False)
    _backend_transcript: dict[str, tuple[StreamLine, ...]] = field(init=False)
    _backend_snapshot: dict[str, AppRuntimeSnapshot] = field(init=False)
    _runtime_submitter: Callable[[str], None] | None = field(init=False)
    _new_session_requester: Callable[[], None] | None = field(init=False)
    _resume_session_requester: Callable[[str], None] | None = field(init=False)
    _mcp_refresh_requester: Callable[[], None] | None = field(init=False)
    _mcp_action_requester: Callable[[str, str], None] | None = field(init=False)
    _recent_sessions: tuple[AppSessionChoice, ...] = field(init=False)
    _exit_requested: bool = field(init=False)
    _welcome_style: StableWelcomeStyle = field(init=False)
    _welcome_greeting: str = field(init=False)
    _activity_banner_state: dict[str, ActivityBannerState] = field(init=False)
    _waiting_hint_state: dict[str, WaitingHintState] = field(init=False)
    _pending_escape_sequence: bool = field(init=False)
    _pending_escape_started_at: float | None = field(init=False)
    _ctrl_c_armed_at: float | None = field(init=False)

    def __post_init__(self) -> None:
        self.surface_mode = SurfaceMode.PROMPT
        self.window_role = WindowRole.SOLO
        self._theme = ThemeLibrary.we0_randomized()
        self._runtime = SessionRuntimeController(session_id=self.session_id)
        self._runtime_by_session = {}
        self._scene_runtime = SessionSceneRuntime(
            viewport_provider=StaticViewportProvider(Size(80, 24)),
            render_target=MemoryRenderTarget(),
        )
        self._window_profiles = (
            AppWindowProfile(
                window_id="new-ui-solo",
                session_id=self.session_id,
                role=WindowRole.SOLO,
                label="solo",
            ),
            AppWindowProfile(
                window_id="new-ui-lead",
                session_id="lead-session",
                role=WindowRole.LEAD,
                label="lead",
            ),
            AppWindowProfile(
                window_id="new-ui-team",
                session_id="teammate-session",
                role=WindowRole.TEAMMATE,
                label="teammate",
            ),
        )
        self._active_window_index = 0
        self._event_origin = InteractionOrigin.SELF
        self._last_update = None
        self._message_index = 0
        self._panel_focus = {}
        self._overlay_focus = {}
        self._modal_focus = {}
        self._slash_focus = {}
        self._body_scroll_offset = {}
        self._task_panel_state = {}
        self._mcp_panel_state = {}
        self._mcp_snapshot = McpPanelSnapshot()
        self._transcript = {}
        self._backend_transcript = {}
        self._backend_snapshot = {}
        self._runtime_submitter = None
        self._new_session_requester = None
        self._resume_session_requester = None
        self._mcp_refresh_requester = None
        self._mcp_action_requester = None
        self._recent_sessions = ()
        self._exit_requested = False
        self._welcome_style = StableWelcomeStyle(
            frame_style=_random_frame_style(),
            title_style=_random_title_style(),
            logo_style=_random_logo_style(),
            greeting_style=_random_greeting_style(),
        )
        self._welcome_greeting = random.choice(_WELCOME_GREETINGS)
        self._activity_banner_state = {}
        self._waiting_hint_state = {}
        self._pending_escape_sequence = False
        self._pending_escape_started_at = None
        self._ctrl_c_armed_at = None
        self._bind_scene_windows()
        self._router = KeyRouter(profile=DefaultShortcutProfile())
        self._register_key_handlers()

    @property
    def exit_requested(self) -> bool:
        return self._exit_requested

    @property
    def current_session_id(self) -> str:
        return self._current_profile().session_id

    def bind_runtime_submitter(self, submitter: Callable[[str], None] | None) -> None:
        self._runtime_submitter = submitter

    def bind_session_actions(
            self,
            *,
            new_session: Callable[[], None] | None = None,
            resume_session: Callable[[str], None] | None = None,
    ) -> None:
        self._new_session_requester = new_session
        self._resume_session_requester = resume_session

    def bind_mcp_actions(
            self,
            *,
            refresh: Callable[[], None] | None = None,
            run_action: Callable[[str, str], None] | None = None,
    ) -> None:
        self._mcp_refresh_requester = refresh
        self._mcp_action_requester = run_action

    def apply_mcp_snapshot(self, snapshot: McpPanelSnapshot) -> None:
        self._mcp_snapshot = snapshot
        valid_keys = {item.key for item in snapshot.items}
        for session_id, state in tuple(self._mcp_panel_state.items()):
            if state.server_id is None or state.server_id in valid_keys:
                continue
            self._mcp_panel_state[session_id] = McpPanelViewState()
            self._panel_focus[session_id] = 0

    def set_recent_sessions(self, sessions: tuple[AppSessionChoice, ...]) -> None:
        self._recent_sessions = sessions

    def apply_backend_snapshot(self, snapshot: AppRuntimeSnapshot) -> None:
        if snapshot.session_id is None:
            return
        session_id = snapshot.session_id
        self._backend_snapshot[session_id] = snapshot
        self._backend_transcript[session_id] = tuple(
            StreamLine(line_id=line.line_id, source=line.source, text=line.text)
            for line in snapshot.transcript
        )
        runtime = self._runtime_for(session_id)
        if snapshot.status_kind == "idle":
            runtime.mark_idle()
            self._set_activity_banner_status(session_id, None)
        else:
            status: ActivityStatus = "responding" if snapshot.status_kind == "busy" else "processing"
            runtime.mark_busy(status)
            self._set_activity_banner_status(session_id, status)
        self._sync_surface_mode_from_backend(session_id, snapshot.status_kind)
        self._sync_backend_jobs(session_id, snapshot)

    def _sync_backend_jobs(self, session_id: str, snapshot: AppRuntimeSnapshot) -> None:
        runtime = self._runtime_for(session_id)
        next_ids = {item.job_id for item in snapshot.task_items}
        existing_backend_ids = {
            job.job_id
            for job in runtime.snapshot().background_jobs
            if job.job_id.startswith(("shell:", "agent:"))
        }
        for job_id in sorted(existing_backend_ids - next_ids):
            runtime.remove_background_job(job_id)
        for item in snapshot.task_items:
            runtime.add_background_job(
                BackgroundJobState(
                    job_id=item.job_id,
                    kind=self._background_job_kind_from_task_kind(item.kind),
                    owner_session_id=session_id,
                    title=item.title,
                    preview=item.description,
                    running=item.status == "running",
                    created_at_ms=self._message_index,
                )
            )

    def _has_backend_for_current_session(self) -> bool:
        return self.current_session_id in self._backend_snapshot

    def handle_key(self, key: str) -> bool:
        if key != "c-c":
            self._ctrl_c_armed_at = None
        if self._pending_escape_sequence:
            started_at = self._pending_escape_started_at or 0.0
            if time.monotonic() - started_at > _DOUBLE_ESCAPE_WINDOW:
                self._pending_escape_sequence = False
                self._pending_escape_started_at = None
            else:
                if key == "enter":
                    self._pending_escape_sequence = False
                    self._pending_escape_started_at = None
                    return self._insert_newline()
                if key == "escape":
                    self._pending_escape_sequence = False
                    self._pending_escape_started_at = None
                    if self._runtime_for(self.current_session_id).snapshot().mode != SessionMode.SHELL:
                        self._open_modal(ModalKind.REWIND_SELECTOR)
                        return True
                    return False
                self._pending_escape_sequence = False
                self._pending_escape_started_at = None
        result = self._router.dispatch(self._interaction_snapshot().key_context(), key)
        if not result.handled and key == "escape" and self._can_start_escape_sequence():
            self._pending_escape_sequence = True
            self._pending_escape_started_at = time.monotonic()
            return True
        return result.handled

    def render_text(self, viewport: Size) -> str:
        return self._render_scene(viewport, animated_cursor=False).driver_result.scene.frame.text()

    def render_formatted(self, viewport: Size) -> list[tuple[str, str]]:
        return self._render_scene(viewport, animated_cursor=True).driver_result.scene.frame.formatted_text()

    def render_formatted_without_docks(self, viewport: Size) -> list[tuple[str, str]]:
        return self._render_scene(
            viewport,
            animated_cursor=False,
            include_docks=False,
        ).driver_result.scene.frame.formatted_text()

    def _render_scene(self, viewport: Size, *, animated_cursor: bool, include_docks: bool = True):
        profile = self._current_profile()
        return self._scene_runtime.render(
            SessionSceneRenderRequest(
                window_id=profile.window_id,
                session_id=profile.session_id,
                role=profile.role,
                request=self._request_context(),
                runtime=self._runtime_for(profile.session_id).snapshot(),
                surface_mode=self._current_surface_mode(),
                interaction=self._interaction_snapshot(),
                widgets=self._widget_bundle(
                    viewport=viewport,
                    animated_cursor=animated_cursor,
                    include_docks=include_docks,
                ),
            ),
            viewport=viewport,
        )

    def submit_input(self) -> None:
        state = self._interaction_snapshot().input_state
        if state is None:
            return
        text = state.text.strip()
        if not text:
            return
        self._set_input_text("")
        self._body_scroll_offset[self.current_session_id] = 0
        if self._is_internal_debug_command(text):
            self._handle_command(text)
            return
        if self._handle_slash_command(text):
            return
        if self._runtime_submitter is not None:
            session_id = self.current_session_id
            self._set_activity_banner_status(session_id, "processing")
            self._runtime_for(session_id).mark_busy("processing")
            self._runtime_submitter(text)
            return
        self._append_body("user", text)
        self._append_body("assistant", f"[new_ui] echo: {text}")

    def cycle_surface_mode(self) -> None:
        current = _MODE_CYCLE.index(self.surface_mode)
        self._set_surface_mode(_MODE_CYCLE[(current + 1) % len(_MODE_CYCLE)])
        self._append_system(f"surface -> {self.surface_mode.value}")
        if self.surface_mode == SurfaceMode.PROMPT:
            self._close_overlay_and_modal()

    def cycle_role(self) -> None:
        current = _ROLE_CYCLE.index(self.window_role)
        self._activate_window(_ROLE_CYCLE[(current + 1) % len(_ROLE_CYCLE)])
        self._append_system(f"window role -> {self.window_role.value}")

    def request_exit(self) -> None:
        self._exit_requested = True

    def rebind_primary_session(self, session_id: str) -> None:
        normalized = session_id.strip()
        if not normalized or normalized == self.session_id:
            return
        self.session_id = normalized
        self._runtime = self._runtime_by_session.get(normalized, SessionRuntimeController(session_id=normalized))
        self._runtime.session_id = normalized
        self._runtime_by_session[normalized] = self._runtime
        self._window_profiles = tuple(
            AppWindowProfile(
                window_id=profile.window_id,
                session_id=normalized if profile.role == WindowRole.SOLO else profile.session_id,
                role=profile.role,
                label=profile.label,
            )
            for profile in self._window_profiles
        )
        self._transcript.setdefault(normalized, [])
        self._backend_transcript.setdefault(normalized, ())
        self._panel_focus.setdefault(normalized, 0)
        self._overlay_focus.setdefault(normalized, 0)
        self._modal_focus.setdefault(normalized, 0)
        self._body_scroll_offset.setdefault(normalized, 0)
        self._task_panel_state.setdefault(normalized, TaskPanelViewState())
        self._mcp_panel_state.setdefault(normalized, McpPanelViewState())
        self._activity_banner_state.setdefault(normalized, ActivityBannerState())
        self._bind_scene_windows()
        if self.window_role == WindowRole.SOLO:
            self._scene_runtime.activate_session(normalized)
            self.surface_mode = self._current_surface_mode()
            if self._interaction_snapshot().input_state is None:
                self._set_input_text("", session_id=normalized)

    def dismiss_topmost(self) -> bool:
        snapshot = self._interaction_snapshot()
        if snapshot.modal is not None:
            self._apply_event(
                CloseModalEvent(
                    event_id=self._next_event_id("close-modal"),
                    request=self._request_context(),
                )
            )
            return True
        if snapshot.overlay_lane.active is not None:
            self._apply_event(
                DismissActiveOverlayEvent(
                    event_id=self._next_event_id("dismiss-overlay"),
                    request=self._request_context(),
                    surface_mode=SurfaceMode.LIVE,
                )
            )
            return True
        if snapshot.panel is not None:
            self._apply_event(
                ClosePanelEvent(
                    event_id=self._next_event_id("close-panel"),
                    request=self._request_context(),
                )
            )
            return True
        input_state = snapshot.input_state
        if input_state is not None and input_state.text:
            self._set_input_text("")
            return True
        return False

    def move_focus(self, delta: int) -> bool:
        snapshot = self._interaction_snapshot()
        session_id = self.current_session_id
        if snapshot.modal is not None:
            size = len(self._modal_items(snapshot.modal.kind))
            self._modal_focus[session_id] = self._move_index(
                self._modal_focus.get(session_id, 0),
                delta=delta,
                size=size,
            )
            return size > 0
        active_overlay = snapshot.overlay_lane.active
        if active_overlay is not None:
            size = len(self._overlay_items(active_overlay.kind))
            self._overlay_focus[session_id] = self._move_index(
                self._overlay_focus.get(session_id, 0),
                delta=delta,
                size=size,
            )
            return size > 0
        panel = snapshot.panel
        if panel is not None:
            size = len(self._panel_items(panel.kind))
            self._panel_focus[session_id] = self._move_index(
                self._panel_focus.get(session_id, 0),
                delta=delta,
                size=size,
            )
            return size > 0
        return False

    def activate_current(self) -> bool:
        snapshot = self._interaction_snapshot()
        if snapshot.modal is not None:
            return self._activate_modal(snapshot.modal.kind)
        active_overlay = snapshot.overlay_lane.active
        if active_overlay is not None:
            return self._activate_overlay(active_overlay.kind)
        panel = snapshot.panel
        if panel is not None:
            return self._activate_panel(panel.kind)
        self.submit_input()
        return True

    def insert_text(self, text: str) -> bool:
        snapshot = self._interaction_snapshot()
        if not snapshot.key_context().input_active or snapshot.input_state is None:
            return False
        if len(text) != 1 or not text.isprintable():
            return False
        self._set_input_text(snapshot.input_state.text + text)
        return True

    def delete_backward(self) -> bool:
        snapshot = self._interaction_snapshot()
        if snapshot.input_state is None or not snapshot.key_context().input_active:
            return False
        if not snapshot.input_state.text:
            return False
        self._set_input_text(snapshot.input_state.text[:-1])
        return True

    def _register_key_handlers(self) -> None:
        self._router.register(scope=KeyScope.RESERVED, handler_id="ctrl-c-exit", callback=self._handle_reserved)
        self._router.register(scope=KeyScope.RESERVED, handler_id="escape-cascade", callback=self._handle_escape)
        self._router.register(scope=KeyScope.FALLBACK, handler_id="shortcuts", callback=self._handle_shortcuts)
        self._router.register(scope=KeyScope.MODAL, handler_id="modal-nav", callback=self._handle_modal)
        self._router.register(scope=KeyScope.OVERLAY, handler_id="overlay-nav", callback=self._handle_overlay)
        self._router.register(scope=KeyScope.PANEL, handler_id="panel-nav", callback=self._handle_panel)
        self._router.register(scope=KeyScope.INPUT, handler_id="input-edit", callback=self._handle_input)

    def _handle_reserved(self, _ctx: object, key: str) -> bool:
        if key == "c-c":
            now = time.monotonic()
            input_state = self._interaction_snapshot().input_state
            if input_state is not None and input_state.text:
                self._set_input_text("")
                self._ctrl_c_armed_at = None
                return True
            if self._ctrl_c_armed_at is not None and now - self._ctrl_c_armed_at <= _CTRL_C_EXIT_WINDOW:
                self._ctrl_c_armed_at = None
                self.request_exit()
                return True
            self._ctrl_c_armed_at = now
            self._append_system("Press Ctrl-C again to exit")
            return True
        if key == "c-d":
            self.request_exit()
            return True
        return False

    def _handle_escape(self, _ctx: object, key: str) -> bool:
        if key != "escape":
            return False
        snapshot = self._interaction_snapshot()
        if snapshot.modal is not None or snapshot.overlay_lane.active is not None or snapshot.panel is not None:
            return self.dismiss_topmost()
        return False

    def _handle_shortcuts(self, _ctx: object, key: str) -> bool:
        if key == "pageup":
            return self._scroll_body(8)
        if key == "pagedown":
            return self._scroll_body(-8)
        if key == "home":
            return self._scroll_body_to_oldest()
        if key == "end":
            return self._scroll_body_to_latest()
        if key == "c-g":
            self._toggle_shell_mode()
            return True
        if key == "c-t":
            toggle_thinking_stream_enabled()
            return True
        if key == "s-tab":
            self._cycle_runtime_mode()
            return True
        if key == "f1":
            self._handle_command("/__ui help")
            return True
        if key == "f2":
            self.cycle_surface_mode()
            return True
        if key == "f3":
            self.cycle_role()
            return True
        if key == "f4":
            self._open_overlay(LiveOverlayKind.PERMISSION)
            return True
        if key == "f5":
            self._open_panel(PanelSurfaceKind.TEAM)
            return True
        if key == "f6":
            self._open_panel(PanelSurfaceKind.TASKS)
            return True
        if key == "f7":
            self._open_modal(ModalKind.MODEL_SELECTOR)
            return True
        return False

    def _handle_modal(self, _ctx: object, key: str) -> bool:
        if key == "up":
            return self.move_focus(-1)
        if key == "down":
            return self.move_focus(1)
        if key == "enter":
            return self.activate_current()
        return False

    def _handle_overlay(self, _ctx: object, key: str) -> bool:
        if key == "up":
            return self.move_focus(-1)
        if key == "down":
            return self.move_focus(1)
        if key == "enter":
            return self.activate_current()
        return False

    def _handle_panel(self, _ctx: object, key: str) -> bool:
        if key in {"up", "k"}:
            return self.move_focus(-1)
        if key in {"down", "j"}:
            return self.move_focus(1)
        if key in {"left", "backspace"}:
            return self._panel_back()
        if key == "x":
            return self._stop_selected_panel_item()
        if key == "c-f":
            return self._stop_all_agent_tasks()
        if key == "q":
            self._close_panel()
            return True
        if key == "enter":
            return self.activate_current()
        return False

    def _handle_input(self, _ctx: object, key: str) -> bool:
        if key == "up" and self._has_slash_completion():
            return self._move_slash_focus(-1)
        if key == "down" and self._has_slash_completion():
            return self._move_slash_focus(1)
        if key == "c-j":
            return self._insert_newline()
        if key == "tab":
            return self._accept_slash_completion()
        if key == "backspace":
            return self.delete_backward()
        if key == "enter":
            if self._should_accept_slash_on_enter():
                return self._accept_slash_completion()
            self.submit_input()
            return True
        return self.insert_text(key)

    def _toggle_shell_mode(self) -> None:
        runtime = self._runtime_for(self.current_session_id)
        if runtime.mode == SessionMode.SHELL:
            runtime.set_mode(SessionMode.DEFAULT)
            return
        runtime.set_mode(SessionMode.SHELL)

    def _scroll_body(self, delta: int) -> bool:
        session_id = self.current_session_id
        current = self._body_scroll_offset.get(session_id, 0)
        next_offset = max(current + delta, 0)
        if next_offset == current:
            return False
        self._body_scroll_offset[session_id] = next_offset
        return True

    def _scroll_body_to_latest(self) -> bool:
        session_id = self.current_session_id
        current = self._body_scroll_offset.get(session_id, 0)
        if current == 0:
            return False
        self._body_scroll_offset[session_id] = 0
        return True

    def _scroll_body_to_oldest(self) -> bool:
        self._body_scroll_offset[self.current_session_id] = 10_000
        return True

    def _insert_newline(self) -> bool:
        snapshot = self._interaction_snapshot()
        if snapshot.input_state is None or not snapshot.key_context().input_active:
            return False
        self._set_input_text(snapshot.input_state.text + "\n")
        return True

    def _can_start_escape_sequence(self) -> bool:
        snapshot = self._interaction_snapshot()
        return (
                snapshot.modal is None
                and snapshot.overlay_lane.active is None
                and snapshot.panel is None
                and snapshot.input_state is not None
                and snapshot.key_context().input_active
        )

    def _handle_command(self, command: str) -> None:
        parts = command.strip().split()
        if not parts:
            return
        if parts[0].lower() not in {"/__ui", "/__newui"}:
            self._append_system(f"unknown internal command: {command}")
            return
        if len(parts) == 1:
            name = "help"
            args: list[str] = []
        else:
            name = parts[1].lower()
            args = parts[2:]
        if name == "help":
            self._append_system("/__ui surface live|prompt")
            self._append_system("/__ui role solo|lead|teammate")
            self._append_system("/__ui origin self|subagent|teammate")
            self._append_system("/__ui mode default|plan|accept_edits|shell|team")
            self._append_system("/__ui panel tasks|mcp|team|config|permission|close")
            self._append_system("/__ui overlay permission|question|btw|close")
            self._append_system("/__ui modal model|resume|rewind|btw|close")
            self._append_system("/__ui task add shell|subagent|tool <title> | /__ui task clear")
            self._append_system("/__ui queue <text> | /__ui busy <reason> | /__ui idle | /__ui clear | /__ui quit")
            return
        if name == "surface" and args:
            resolved = self._surface_mode_from_arg(args[0])
            if resolved is None:
                self._append_system(f"unknown surface: {args[0]}")
                return
            self._set_surface_mode(resolved)
            self._append_system(f"surface -> {self.surface_mode.value}")
            if self.surface_mode == SurfaceMode.PROMPT:
                self._close_overlay_and_modal()
            return
        if name == "role" and args:
            resolved_role = self._window_role_from_arg(args[0])
            if resolved_role is None:
                self._append_system(f"unknown role: {args[0]}")
                return
            self._activate_window(resolved_role)
            self._append_system(f"window role -> {self.window_role.value}")
            return
        if name == "origin" and args:
            resolved_origin = self._origin_from_arg(args[0])
            if resolved_origin is None:
                self._append_system(f"unknown origin: {args[0]}")
                return
            self._event_origin = resolved_origin
            self._append_system(f"event origin -> {self._event_origin.value}")
            return
        if name == "mode" and args:
            resolved_mode = self._session_mode_from_arg(args[0])
            if resolved_mode is None:
                self._append_system(f"unknown runtime mode: {args[0]}")
                return
            self._runtime_for(self.current_session_id).set_mode(resolved_mode)
            self._append_system(f"runtime mode -> {self._runtime_for(self.current_session_id).mode.value}")
            return
        if name == "panel":
            if not args or args[0].lower() == "close":
                self._apply_event(
                    ClosePanelEvent(
                        event_id=self._next_event_id("close-panel"),
                        request=self._request_context(),
                    )
                )
                return
            kind = self._panel_kind_from_arg(args[0])
            if kind is not None:
                self._open_panel(kind)
            return
        if name == "overlay":
            if not args or args[0].lower() == "close":
                self._apply_event(
                    DismissActiveOverlayEvent(
                        event_id=self._next_event_id("dismiss-overlay"),
                        request=self._request_context(),
                        surface_mode=SurfaceMode.LIVE,
                    )
                )
                return
            kind = self._overlay_kind_from_arg(args[0])
            if kind is not None:
                self._open_overlay(kind)
            return
        if name == "modal":
            if not args or args[0].lower() == "close":
                self._apply_event(
                    CloseModalEvent(
                        event_id=self._next_event_id("close-modal"),
                        request=self._request_context(),
                    )
                )
                return
            kind = self._modal_kind_from_arg(args[0])
            if kind is not None:
                self._open_modal(kind)
            return
        if name == "busy":
            reason = " ".join(args).strip() or "manual busy"
            self._runtime_for(self.current_session_id).mark_busy(reason)
            self._set_activity_banner_status(
                self.current_session_id,
                self._activity_status_from_reason(reason),
            )
            return
        if name == "idle":
            self._runtime_for(self.current_session_id).mark_idle()
            self._set_activity_banner_status(self.current_session_id, None)
            return
        if name == "task" and args:
            if args[0].lower() == "clear":
                runtime = self._runtime_for(self.current_session_id)
                for job in tuple(runtime.snapshot().background_jobs):
                    runtime.remove_background_job(job.job_id)
                runtime.mark_idle()
                self._set_activity_banner_status(self.current_session_id, None)
                return
            if len(args) >= 3 and args[0].lower() == "add":
                kind = self._job_kind_from_arg(args[1])
                if kind is not None:
                    title = " ".join(args[2:]).strip()
                    self._add_background_job(kind, title=title or kind.value)
                return
        if name == "queue":
            text = " ".join(args).strip()
            if text:
                self._queue_event(text)
            return
        if name == "clear":
            self._transcript[self.current_session_id].clear()
            self._body_scroll_offset[self.current_session_id] = 0
            self._append_system("cleared transcript")
            return
        if name == "quit":
            self.request_exit()
            return
        if self._has_backend_for_current_session() and self._runtime_submitter is not None:
            self._runtime_submitter(command)
            return
        self._append_system(f"unknown internal command: {command}")

    @staticmethod
    def _is_internal_debug_command(text: str) -> bool:
        normalized = text.strip().lower()
        return normalized.startswith("/__ui") or normalized.startswith("/__newui")

    def _handle_slash_command(self, text: str) -> bool:
        commands = self._available_tui_commands()
        invocation = SlashCommandParser.parse(
            text,
            known_command_names={
                name
                for command in commands
                for name in command.names()
            },
        )
        if invocation is None:
            return False

        command = CommandRegistry.build_invocation_map(commands).get(invocation.name)
        if command is None:
            self._append_system(f'unknown slash command "/{invocation.name}"')
            return True
        if command.kind != "builtin":
            self._append_system(f'markdown slash "/{command.name}" is not wired in new_ui yet')
            return True
        return self._run_builtin_slash_command(command, invocation.arguments.strip())

    def _run_builtin_slash_command(self, command: CommandSpec, arguments: str) -> bool:
        name = command.name
        if name == "help":
            self._append_help_lines()
            return True
        if name == "tasks":
            if arguments:
                self._append_system("/tasks does not take arguments")
            self._open_panel(PanelSurfaceKind.TASKS)
            return True
        if name == "mcp":
            return self._run_mcp_slash_command(arguments)
        if name == "model":
            if arguments:
                self._append_system("/model does not take args; opening selector…")
            self._open_modal(ModalKind.MODEL_SELECTOR)
            return True
        if name == "resume":
            if arguments:
                if self._resume_session_requester is None:
                    self._append_system("/resume is not wired in new_ui yet")
                    return True
                self._resume_session_requester(arguments)
                return True
            self._open_modal(ModalKind.SESSION_SELECTOR)
            return True
        if name == "new":
            if arguments:
                self._append_system("/new does not take arguments")
            if self._new_session_requester is None:
                self._append_system("/new is not wired in new_ui yet")
                return True
            self._new_session_requester()
            return True
        if name == "btw":
            if not arguments:
                self._append_system("Usage: /btw <question>")
                return True
            self._append_system(f"btw: {arguments}")
            self._open_modal(ModalKind.BTW_STANDALONE)
            return True
        if name == "exit":
            self.request_exit()
            return True
        self._append_system(f'/{name} is not wired in new_ui yet')
        return True

    def _run_mcp_slash_command(self, arguments: str) -> bool:
        raw = arguments.strip()
        if not raw:
            if self._mcp_refresh_requester is not None:
                self._mcp_refresh_requester()
            self._open_panel(PanelSurfaceKind.MCP)
            return True

        parts = raw.split(None, 1)
        action = parts[0].lower()
        server_name = parts[1].strip() if len(parts) > 1 else ""
        if action not in {"enable", "disable"}:
            self._append_system("Usage: /mcp [enable|disable [server-name]]")
            return True
        if not server_name:
            self._append_system("Usage: /mcp enable <server-name> or /mcp disable <server-name>")
            return True

        server = self._resolve_mcp_server(server_name)
        if server is None:
            self._append_system(f'Unknown MCP server "{server_name}"')
            return True

        if self._mcp_action_requester is None:
            self._append_system("/mcp actions are not wired in new_ui yet")
            return True

        self._mcp_panel_state[self.current_session_id] = McpPanelViewState()
        self._panel_focus[self.current_session_id] = self._mcp_list_index(server.key)
        self._mcp_action_requester(action, server.key)
        self._open_panel(PanelSurfaceKind.MCP)
        return True

    def _append_help_lines(self) -> None:
        surface = self._command_surface()
        self._append_system("Quick Help")
        self._append_system("Keys: Esc close · ↑/↓ navigate · Enter confirm · Ctrl+C exit")
        for command in self._available_tui_commands():
            hint = command.hint_for(surface)
            label = f"/{command.name}"
            if hint:
                label = f"{label} {hint}"
            description = command.description_for(surface)
            self._append_system(f"{label} — {description}")

    def _command_surface(self) -> Literal["tui", "shell"]:
        runtime = self._runtime_for(self.current_session_id).snapshot()
        if runtime.mode == SessionMode.SHELL:
            return "shell"
        return "tui"

    def _available_tui_commands(self) -> list[CommandSpec]:
        surface = self._command_surface()
        return CommandRegistry.list_for_surface(surface=surface, cwd=self._command_root())

    def _slash_completion_items(self) -> tuple[CommandItem, ...]:
        input_state = self._interaction_snapshot().input_state
        if input_state is None:
            return ()
        stripped = input_state.text.lstrip()
        if not stripped.startswith("/") or " " in stripped:
            return ()
        prefix = stripped[1:].lower()
        commands = self._available_tui_commands()
        known_names = {
            name.lower()
            for command in commands
            for name in command.names()
        }
        if prefix and prefix in known_names:
            return ()
        filtered: list[tuple[CommandSpec, str]] = []
        for command in commands:
            matched_name = next(
                (
                    name
                    for name in command.names()
                    if not prefix or name.lower().startswith(prefix) or prefix in name.lower()
                ),
                None,
            )
            if matched_name is None:
                continue
            filtered.append((command, matched_name))
        return tuple(
            CommandItem(
                command_id=f"slash:{matched_name}",
                label=f"/{matched_name}",
                description=command.description_for(self._command_surface()),
                status=command.hint_for(self._command_surface()) or "",
            )
            for command, matched_name in filtered[:8]
        )

    def _has_slash_completion(self) -> bool:
        return bool(self._slash_completion_items())

    def _move_slash_focus(self, delta: int) -> bool:
        items = self._slash_completion_items()
        if not items:
            return False
        self._slash_focus[self.current_session_id] = self._move_index(
            self._slash_focus.get(self.current_session_id, 0),
            delta=delta,
            size=len(items),
        )
        return True

    def _accept_slash_completion(self) -> bool:
        items = self._slash_completion_items()
        if not items:
            return False
        item = items[self._slash_focus.get(self.current_session_id, 0) % len(items)]
        command_name = item.command_id.split(":", 1)[1]
        self._set_input_text(f"/{command_name} ")
        return True

    def _should_accept_slash_on_enter(self) -> bool:
        items = self._slash_completion_items()
        input_state = self._interaction_snapshot().input_state
        if not items or input_state is None:
            return False
        stripped = input_state.text.strip()
        if " " in stripped:
            return False
        command_names = {
            f"/{name}"
            for command in self._available_tui_commands()
            for name in command.names()
        }
        return stripped not in command_names

    def _cycle_runtime_mode(self) -> None:
        runtime = self._runtime_for(self.current_session_id)
        current = runtime.mode
        if current == SessionMode.DEFAULT:
            runtime.set_mode(SessionMode.ACCEPT_EDITS)
            return
        if current == SessionMode.ACCEPT_EDITS:
            runtime.set_mode(SessionMode.PLAN)
            return
        runtime.set_mode(SessionMode.DEFAULT)

    def _command_root(self) -> str:
        try:
            return str(Path(Instance.directory()).resolve())
        except LookupError:
            return str(Path.cwd().resolve())

    def _open_panel(self, kind: PanelSurfaceKind) -> None:
        if kind in {PanelSurfaceKind.TASKS, PanelSurfaceKind.MCP, PanelSurfaceKind.CONFIG,
                    PanelSurfaceKind.PROMPT_PERMISSION}:
            self.surface_mode = SurfaceMode.PROMPT
        if kind == PanelSurfaceKind.TASKS:
            self._task_panel_state[self.current_session_id] = TaskPanelViewState()
        if kind == PanelSurfaceKind.MCP:
            self._mcp_panel_state[self.current_session_id] = McpPanelViewState()
            if self._mcp_refresh_requester is not None:
                self._mcp_refresh_requester()
        self._panel_focus[self.current_session_id] = 0
        self._apply_event(
            OpenPanelEvent(
                event_id=self._next_event_id(f"open-panel:{kind.value}"),
                request=self._request_context(),
                surface_mode=self.surface_mode,
                panel_id=f"panel:{kind.value}",
                panel_kind=kind,
                title=kind.value,
                blocks_input=True,
                widgets=self._panel_widget_bundle(kind),
            )
        )

    def _open_overlay(self, kind: LiveOverlayKind) -> None:
        self.surface_mode = SurfaceMode.LIVE
        self._overlay_focus[self.current_session_id] = 0
        snapshot = self._interaction_snapshot()
        overlay_index = len(snapshot.overlay_lane.queued) + (1 if snapshot.overlay_lane.active is not None else 0) + 1
        request = self._request_context()
        self._apply_event(
            EnqueueOverlayEvent(
                event_id=self._next_event_id(f"open-overlay:{kind.value}"),
                request=request,
                surface_mode=SurfaceMode.LIVE,
                overlay_id=f"overlay:{kind.value}:{overlay_index}",
                overlay_kind=kind,
                created_at_ms=self._message_index,
                scope_session_id=request.source_session_id,
                widgets=self._overlay_widget_bundle(kind),
            )
        )

    def _open_modal(self, kind: ModalKind) -> None:
        self._modal_focus[self.current_session_id] = 0
        self._apply_event(
            OpenModalEvent(
                event_id=self._next_event_id(f"open-modal:{kind.value}"),
                request=self._request_context(),
                modal_id=f"modal:{kind.value}",
                modal_kind=kind,
                title=kind.value,
                widgets=self._modal_widget_bundle(kind),
            )
        )

    def _close_overlay_and_modal(self) -> None:
        if self._interaction_snapshot().modal is not None:
            self._apply_event(
                CloseModalEvent(
                    event_id=self._next_event_id("close-modal"),
                    request=self._request_context(),
                )
            )
        while self._interaction_snapshot().overlay_lane.active is not None:
            self._apply_event(
                DismissActiveOverlayEvent(
                    event_id=self._next_event_id("dismiss-overlay"),
                    request=self._request_context(),
                    surface_mode=SurfaceMode.LIVE,
                )
            )

    def _activate_panel(self, kind: PanelSurfaceKind) -> bool:
        if kind == PanelSurfaceKind.TASKS:
            return self._activate_tasks_panel()
        if kind == PanelSurfaceKind.MCP:
            return self._activate_mcp_panel()
        items = self._panel_items(kind)
        if not items:
            self._close_panel()
            return True
        item = items[self._panel_focus.get(self.current_session_id, 0) % len(items)]
        self._append_system(f"panel:{kind.value} -> {item.label}")
        if kind == PanelSurfaceKind.PROMPT_PERMISSION:
            self._close_panel()
        return True

    def _close_panel(self) -> None:
        self._apply_event(
            ClosePanelEvent(
                event_id=self._next_event_id("close-panel"),
                request=self._request_context(),
            )
        )

    def _panel_back(self) -> bool:
        panel = self._interaction_snapshot().panel
        if panel is None:
            return False
        if panel.kind == PanelSurfaceKind.TASKS:
            state = self._task_panel_state[self.current_session_id]
            if state.view == "detail":
                self._task_panel_state[self.current_session_id] = TaskPanelViewState()
                return True
            self._close_panel()
            return True
        if panel.kind == PanelSurfaceKind.MCP:
            state = self._mcp_panel_state[self.current_session_id]
            if state.view == "tools" and state.server_id is not None:
                self._mcp_panel_state[self.current_session_id] = McpPanelViewState(
                    view="detail",
                    server_id=state.server_id,
                )
                self._panel_focus[self.current_session_id] = 0
                return True
            if state.view == "detail":
                self._mcp_panel_state[self.current_session_id] = McpPanelViewState()
                self._panel_focus[self.current_session_id] = self._mcp_list_index(state.server_id)
                return True
            self._close_panel()
            return True
        self._close_panel()
        return True

    def _stop_selected_panel_item(self) -> bool:
        panel = self._interaction_snapshot().panel
        if panel is None or panel.kind != PanelSurfaceKind.TASKS:
            return False
        state = self._task_panel_state[self.current_session_id]
        job = self._task_detail_job() if state.view == "detail" else self._task_selected_job()
        if job is None:
            return False
        self._append_system(f"stop requested: {job.title}")
        self._remove_task(job.job_id)
        if state.view == "detail":
            self._task_panel_state[self.current_session_id] = TaskPanelViewState()
        return True

    def _stop_all_agent_tasks(self) -> bool:
        panel = self._interaction_snapshot().panel
        if panel is None or panel.kind != PanelSurfaceKind.TASKS:
            return False
        agent_jobs = tuple(job for job in self._task_panel_jobs() if job.kind == "agent")
        if not agent_jobs:
            return False
        for job in agent_jobs:
            self._remove_task(job.job_id)
        self._append_system("stop requested: all agent tasks")
        self._task_panel_state[self.current_session_id] = TaskPanelViewState()
        return True

    def _activate_tasks_panel(self) -> bool:
        state = self._task_panel_state[self.current_session_id]
        if state.view == "detail":
            return False
        job = self._task_selected_job()
        if job is None:
            self._close_panel()
            return True
        self._task_panel_state[self.current_session_id] = TaskPanelViewState(
            view="detail",
            detail_job_id=job.job_id,
        )
        return True

    def _activate_mcp_panel(self) -> bool:
        state = self._mcp_panel_state[self.current_session_id]
        if state.view == "list":
            item = self._selected_item(
                self._panel_items(PanelSurfaceKind.MCP),
                focus=self._panel_focus.get(self.current_session_id, 0),
            )
            if item is None:
                self._close_panel()
                return True
            server_id = item.command_id.split(":", 1)[1]
            self._mcp_panel_state[self.current_session_id] = McpPanelViewState(
                view="detail",
                server_id=server_id,
            )
            self._panel_focus[self.current_session_id] = 0
            return True
        if state.server_id is None:
            self._mcp_panel_state[self.current_session_id] = McpPanelViewState()
            return True
        if state.view == "tools":
            return False
        item = self._selected_item(
            self._panel_items(PanelSurfaceKind.MCP),
            focus=self._panel_focus.get(self.current_session_id, 0),
        )
        if item is None:
            return False
        if item.command_id == "mcp:view-tools":
            self._mcp_panel_state[self.current_session_id] = McpPanelViewState(
                view="tools",
                server_id=state.server_id,
            )
            self._panel_focus[self.current_session_id] = 0
            return True
        if item.command_id == "mcp:reconnect":
            if self._mcp_action_requester is None:
                self._append_system("mcp actions are not wired in new_ui yet")
                return True
            self._mcp_action_requester("reconnect", state.server_id)
            return True
        if item.command_id == "mcp:toggle":
            server = self._mcp_server(state.server_id)
            if server is None:
                return False
            if self._mcp_action_requester is None:
                self._append_system("mcp actions are not wired in new_ui yet")
                return True
            self._mcp_action_requester("disable" if server.enabled else "enable", state.server_id)
            return True
        return False

    def _activate_overlay(self, kind: LiveOverlayKind) -> bool:
        if kind == LiveOverlayKind.BTW:
            self._append_system("btw dismissed")
            self._apply_event(
                DismissActiveOverlayEvent(
                    event_id=self._next_event_id("dismiss-overlay"),
                    request=self._request_context(),
                    surface_mode=SurfaceMode.LIVE,
                )
            )
            return True
        items = self._overlay_items(kind)
        if not items:
            return False
        item = items[self._overlay_focus.get(self.current_session_id, 0) % len(items)]
        self._append_system(f"overlay:{kind.value} -> {item.label}")
        self._apply_event(
            DismissActiveOverlayEvent(
                event_id=self._next_event_id("dismiss-overlay"),
                request=self._request_context(),
                surface_mode=SurfaceMode.LIVE,
            )
        )
        return True

    def _activate_modal(self, kind: ModalKind) -> bool:
        items = self._modal_items(kind)
        if items:
            item = items[self._modal_focus.get(self.current_session_id, 0) % len(items)]
            if kind == ModalKind.SESSION_SELECTOR and item.command_id.startswith("resume:"):
                if item.command_id == "resume:none":
                    self._apply_event(
                        CloseModalEvent(
                            event_id=self._next_event_id("close-modal"),
                            request=self._request_context(),
                        )
                    )
                    return True
                if self._resume_session_requester is not None:
                    self._resume_session_requester(item.command_id.split(":", 1)[1])
                self._apply_event(
                    CloseModalEvent(
                        event_id=self._next_event_id("close-modal"),
                        request=self._request_context(),
                    )
                )
                return True
            self._append_system(f"modal:{kind.value} -> {item.label}")
        self._apply_event(
            CloseModalEvent(
                event_id=self._next_event_id("close-modal"),
                request=self._request_context(),
            )
        )
        return True

    def _sync_runtime_blockers(self) -> None:
        runtime = self._runtime_for(self.current_session_id)
        runtime.clear_input_blocker(reason=InputBlockReason.MODAL, source_id="app")
        runtime.clear_input_blocker(reason=InputBlockReason.OVERLAY, source_id="app")
        runtime.clear_input_blocker(reason=InputBlockReason.PANEL, source_id="app")
        snapshot = self._interaction_snapshot()
        if snapshot.modal is not None:
            runtime.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.MODAL,
                    source_id="app",
                    message=snapshot.modal.kind.value,
                    priority=_MODAL_PRIORITY,
                )
            )
            return
        if snapshot.overlay_lane.active is not None:
            runtime.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.OVERLAY,
                    source_id="app",
                    message=snapshot.overlay_lane.active.kind.value,
                    priority=_OVERLAY_PRIORITY,
                )
            )
            return
        if snapshot.panel is not None and snapshot.panel.blocks_input:
            runtime.push_input_blocker(
                InputBlocker(
                    reason=InputBlockReason.PANEL,
                    source_id="app",
                    message=snapshot.panel.kind.value,
                    priority=_PANEL_PRIORITY,
                )
            )

    def _widget_bundle(
            self,
            *,
            viewport: Size,
            animated_cursor: bool = False,
            include_docks: bool = True,
    ) -> WidgetBundle:
        state = self._cached_state()
        input_widgets = self._input_widgets(viewport, animated_cursor=animated_cursor) if include_docks else ()
        footer_widgets = self._footer_widgets(viewport) if include_docks else ()
        if state is None:
            return WidgetBundle(
                body=self._body_widgets(viewport),
                panel=self._panel_widgets(),
                overlay=self._overlay_widgets(),
                input=input_widgets,
                footer=footer_widgets,
                modal=self._modal_widgets(),
                body_scroll_offset=self._body_scroll_offset.get(self.current_session_id, 0),
                body_anchor=self._body_anchor_mode(),
                allow_default_input=include_docks,
                allow_default_footer=include_docks,
            )
        return (
            state.widgets.with_default_contributions(
                allow_input=include_docks,
                allow_footer=include_docks,
            )
            .with_body_scroll_offset(self._body_scroll_offset.get(self.current_session_id, 0))
            .with_body_anchor(self._body_anchor_mode())
            .replace_slot(BoxSlot.BODY, self._body_widgets(viewport))
            .replace_slot(BoxSlot.PANEL, self._panel_widgets())
            .replace_slot(BoxSlot.OVERLAY, self._overlay_widgets())
            .replace_slot(BoxSlot.INPUT, input_widgets)
            .replace_slot(BoxSlot.FOOTER, footer_widgets)
            .replace_slot(BoxSlot.MODAL, self._modal_widgets())
        )

    def _input_widgets(self, viewport: Size, *, animated_cursor: bool) -> tuple[Widget, ...]:
        input_state = self._interaction_snapshot().input_state
        if input_state is None:
            return ()
        input_active = self._interaction_snapshot().key_context().input_active
        cursor_visible = animated_cursor and input_active and int(time.monotonic() * 2) % 2 == 0
        width = max(viewport.width, 1)
        lines: list[tuple[tuple[str, str], ...]] = list(self._input_chrome_lines(width))
        lines.extend(self._legacy_input_prompt_lines(
            text=input_state.text,
            placeholder=input_state.placeholder,
            cursor_visible=cursor_visible,
        ))
        return (
            WidgetFactory.formatted_block(
                widget_id=f"input:{self.current_session_id}",
                title="input",
                lines=tuple(lines),
            ),
        )

    def _input_chrome_lines(self, width: int) -> list[tuple[tuple[str, str], ...]]:
        lines: list[tuple[tuple[str, str], ...]] = []
        processing_lines = self._processing_banner_lines(width=width)
        if processing_lines:
            lines.append(tuple())
            lines.extend(processing_lines)
            lines.append(tuple())
        else:
            hint_text, hint_style = self._input_hint()
            if hint_text:
                lines.extend(self._formatted_text_lines(FormattedText([(hint_style, hint_text)]), width=width))
        lines.extend(self._legacy_input_top_lines(width))
        return lines

    def _body_widgets(self, viewport: Size) -> tuple[Widget, ...]:
        widgets: list[Widget] = []
        body_width = max(viewport.width, 1)
        local_lines = self._local_body_lines(width=body_width)
        session_lines = self._backend_body_lines(width=body_width)
        if self._should_keep_welcome_card(
                session_lines=session_lines,
                local_lines=local_lines,
        ):
            widgets.append(self._welcome_widget(viewport))
        elif session_lines or local_lines:
            widgets.append(self._brand_widget())
            widgets.append(self._body_spacer_widget())
        if session_lines:
            widgets.append(
                WidgetFactory.stream(
                    widget_id=f"session:{self.current_session_id}",
                    title="session",
                    lines=session_lines,
                )
            )
        if local_lines:
            widgets.append(
                WidgetFactory.stream(
                    widget_id=f"local:{self.current_session_id}",
                    title="local",
                    lines=local_lines,
                )
            )
        if widgets:
            return tuple(widgets)
        return (
            self._welcome_widget(viewport),
        )

    def _body_anchor_mode(self) -> BodyAnchorMode:
        return BodyAnchorMode.TOP if self._should_keep_welcome_card() else BodyAnchorMode.BOTTOM

    def _should_keep_welcome_card(
            self,
            *,
            session_lines: tuple[StreamLine, ...] | None = None,
            local_lines: tuple[StreamLine, ...] | None = None,
    ) -> bool:
        block_count = len(self._transcript[self.current_session_id]) + len(
            self._backend_transcript.get(self.current_session_id, ())
        )
        if block_count == 0:
            return True
        if block_count <= _WELCOME_CARD_BLOCK_THRESHOLD:
            return True
        resolved_session_lines = session_lines or tuple()
        resolved_local_lines = local_lines or tuple()
        runtime = self._runtime_for(self.current_session_id).snapshot()
        return (
                runtime.activity.kind != SessionActivityKind.IDLE
                and not resolved_session_lines
                and not resolved_local_lines
        )

    @staticmethod
    def _body_spacer_widget() -> Widget:
        return WidgetFactory.formatted_block(
            widget_id="body:spacer",
            title="body_spacer",
            lines=(tuple(),),
        )

    def _brand_widget(self) -> Widget:
        renderable = Group(
            Text("\n".join(DEFAULT_LOGO_LINES), style=self._welcome_style.logo_style),
            Text(""),
        )
        return WidgetFactory.rich_block(
            widget_id=f"brand:{self.current_session_id}",
            title="brand",
            renderable=renderable,
        )

    def _panel_widgets(self) -> tuple[Widget, ...]:
        panel = self._interaction_snapshot().panel
        if panel is None:
            return ()
        return self._panel_widget_bundle(panel.kind)

    def _overlay_widgets(self) -> tuple[Widget, ...]:
        active = self._interaction_snapshot().overlay_lane.active
        if active is None:
            return ()
        return self._overlay_widget_bundle(active.kind)

    def _modal_widgets(self) -> tuple[Widget, ...]:
        modal = self._interaction_snapshot().modal
        if modal is None:
            return ()
        return self._modal_widget_bundle(modal.kind)

    def _footer_widgets(self, viewport: Size) -> tuple[Widget, ...]:
        return (
            WidgetFactory.formatted_block(
                widget_id=f"footer:{self.current_session_id}",
                title="footer",
                lines=tuple(self._legacy_footer_lines(max(viewport.width, 1))),
            ),
        )

    def _panel_widget_bundle(self, kind: PanelSurfaceKind) -> tuple[Widget, ...]:
        if kind == PanelSurfaceKind.PROMPT_PERMISSION:
            return (
                WidgetFactory.stream(
                    widget_id="panel:prompt_permission:detail",
                    title="permission_detail",
                    lines=self._permission_detail_lines(prompt_surface=True),
                ),
                WidgetFactory.choice(
                    widget_id="panel:prompt_permission",
                    title="prompt_permission",
                    question="",
                    items=tuple(
                        ChoiceItem(option_id=item.command_id, label=item.label, description=item.description)
                        for item in self._panel_items(kind)
                    ),
                    focused_index=self._panel_focus.get(self.current_session_id, 0),
                ),
                WidgetFactory.stream(
                    widget_id="panel:prompt_permission:hint",
                    title="permission_hint",
                    lines=(
                        StreamLine(
                            line_id="panel:prompt_permission:hint",
                            source="muted",
                            text="  ↑/↓ navigate · Enter confirm · Esc reject",
                        ),
                    ),
                ),
            )
        return (
            WidgetFactory.command_browser(
                widget_id=f"panel:{kind.value}",
                title=kind.value,
                scope_id=kind.value,
                items=tuple(self._panel_items(kind)),
                focused_index=self._panel_focus.get(self.current_session_id, 0),
                detail_text=self._panel_detail(kind),
                header_lines=self._panel_header_lines(kind),
                footer_hint=self._panel_footer_hint(kind),
                view_kind=self._panel_view_kind(kind),
            ),
        )

    def _overlay_widget_bundle(self, kind: LiveOverlayKind) -> tuple[Widget, ...]:
        if kind == LiveOverlayKind.BTW:
            return (
                WidgetFactory.stream(
                    widget_id="overlay:btw",
                    title="btw",
                    lines=(
                        StreamLine(line_id="btw:question", source="system", text="What if presenter is not the owner?"),
                        StreamLine(line_id="btw:answer", source="assistant",
                                   text="Route by owner, present in active window."),
                        StreamLine(line_id="btw:hint", source="system", text="Press Enter or Esc to dismiss."),
                    ),
                ),
            )
        if kind == LiveOverlayKind.PERMISSION:
            return (
                WidgetFactory.stream(
                    widget_id="overlay:permission:detail",
                    title="permission_detail",
                    lines=self._permission_detail_lines(prompt_surface=False),
                ),
                WidgetFactory.choice(
                    widget_id="overlay:permission",
                    title="permission",
                    question="",
                    items=tuple(
                        ChoiceItem(option_id=item.command_id, label=item.label, description=item.description)
                        for item in self._overlay_items(kind)
                    ),
                    focused_index=self._overlay_focus.get(self.current_session_id, 0),
                ),
                WidgetFactory.stream(
                    widget_id="overlay:permission:hint",
                    title="permission_hint",
                    lines=(
                        StreamLine(
                            line_id="overlay:permission:hint",
                            source="muted",
                            text="  ↑/↓ navigate · Enter confirm · Esc reject",
                        ),
                    ),
                ),
            )
        if kind == LiveOverlayKind.QUESTION:
            return (
                WidgetFactory.stream(
                    widget_id="overlay:question:detail",
                    title="question_detail",
                    lines=(
                        StreamLine(
                            line_id="overlay:question:line:0",
                            source="info",
                            text="Teammate asks where the permission window should be shown.",
                        ),
                        StreamLine(
                            line_id="overlay:question:line:1",
                            source="question",
                            text=self._overlay_question(kind),
                        ),
                        StreamLine(
                            line_id="overlay:question:line:2",
                            source="muted",
                            text="",
                        ),
                    ),
                ),
                WidgetFactory.choice(
                    widget_id=f"overlay:{kind.value}",
                    title=kind.value,
                    question="",
                    items=tuple(
                        ChoiceItem(option_id=item.command_id, label=item.label, description=item.description)
                        for item in self._overlay_items(kind)
                    ),
                    focused_index=self._overlay_focus.get(self.current_session_id, 0),
                    allow_freeform=True,
                ),
                WidgetFactory.stream(
                    widget_id="overlay:question:hint",
                    title="question_hint",
                    lines=(
                        StreamLine(
                            line_id="overlay:question:hint",
                            source="muted",
                            text="  ↑/↓ navigate · Enter confirm · Esc reject",
                        ),
                    ),
                ),
            )
        return (
            WidgetFactory.choice(
                widget_id=f"overlay:{kind.value}",
                title=kind.value,
                question=self._overlay_question(kind),
                items=tuple(
                    ChoiceItem(option_id=item.command_id, label=item.label, description=item.description)
                    for item in self._overlay_items(kind)
                ),
                focused_index=self._overlay_focus.get(self.current_session_id, 0),
                allow_freeform=kind == LiveOverlayKind.QUESTION,
            ),
        )

    def _modal_widget_bundle(self, kind: ModalKind) -> tuple[Widget, ...]:
        return (
            WidgetFactory.command_browser(
                widget_id=f"modal:{kind.value}",
                title=kind.value,
                scope_id=kind.value,
                items=tuple(self._modal_items(kind)),
                focused_index=self._modal_focus.get(self.current_session_id, 0),
                detail_text="Enter to accept, Esc to dismiss",
            ),
        )

    def _local_body_lines(self, *, width: int) -> tuple[StreamLine, ...]:
        return self._render_transcript_lines(
            self._transcript[self.current_session_id],
            width=width,
        )

    def _backend_body_lines(self, *, width: int) -> tuple[StreamLine, ...]:
        session_lines = self._backend_transcript.get(self.current_session_id, ())
        return self._render_transcript_lines(
            session_lines,
            width=width,
        )

    def _render_transcript_lines(
            self,
            transcript_lines: list[StreamLine] | tuple[StreamLine, ...],
            *,
            width: int,
    ) -> tuple[StreamLine, ...]:
        rendered: list[StreamLine] = []
        previous_group: str | None = None
        previous_source: str | None = None
        for line in transcript_lines:
            current_group = self._transcript_group_key(line)
            if (
                    rendered
                    and previous_group is not None
                    and current_group != previous_group
                    and previous_source is not None
                    and line.source != previous_source
            ):
                rendered.append(
                    StreamLine(
                        line_id=f"{line.line_id}:spacer",
                        source="spacer",
                        text="",
                        fragments=tuple(),
                    )
                )
            rendered.extend(self._expand_transcript_line(line, width=width))
            previous_group = current_group
            previous_source = line.source
        return tuple(rendered)

    @staticmethod
    def _transcript_group_key(line: StreamLine) -> str:
        line_id = line.line_id
        if ":tool:" in line_id:
            return line_id.split(":tool:", 1)[0] + ":tool"
        if ":assistant:" in line_id:
            return line_id.split(":assistant:", 1)[0] + ":assistant"
        if ":reasoning:" in line_id:
            return line_id.split(":reasoning:", 1)[0] + ":reasoning"
        if ":user:" in line_id:
            return line_id.split(":user:", 1)[0] + ":user"
        if ":team:" in line_id:
            return line_id.split(":team:", 1)[0] + ":team"
        return line_id

    def _expand_transcript_line(
            self,
            line: StreamLine,
            *,
            width: int,
    ) -> tuple[StreamLine, ...]:
        formatted_lines = self._transcript_formatted_lines(line.source, line.text, width=width)
        if not formatted_lines:
            return (
                StreamLine(
                    line_id=line.line_id,
                    source=line.source,
                    text="",
                    fragments=tuple(),
                ),
            )
        expanded: list[StreamLine] = []
        for index, fragments in enumerate(formatted_lines):
            expanded.append(
                StreamLine(
                    line_id=f"{line.line_id}:{index}",
                    source=line.source,
                    text="".join(text for _style, text in fragments),
                    fragments=fragments,
                )
            )
        return tuple(expanded)

    def _welcome_widget(self, viewport: Size) -> Widget:
        width = max(viewport.width, 1)
        card = WelcomeCardModel(
            app_name="we0",
            model_name=self._backend_snapshot.get(self.current_session_id, AppRuntimeSnapshot(session_id=None,
                                                                                              status_kind="idle")).model_label or "unknown",
            cwd=str(Path.cwd()),
            log_path=str(current_log_file(self.current_session_id)),
            tips_title="Tips for getting started",
            tips_body="Run /init to create an AGENTS.md file for this repository",
            greeting=self._welcome_greeting,
        )
        panel = self._stable_welcome_panel(card, terminal_width=width)
        renderable = Group(
            panel,
            Text(""),
            Text(str(current_log_file(self.current_session_id)), style="grey50"),
        )
        return WidgetFactory.rich_block(
            widget_id=f"hero:{self.current_session_id}",
            title="welcome",
            renderable=renderable,
        )

    def _stable_welcome_panel(self, card: WelcomeCardModel, *, terminal_width: int) -> Panel:
        logo_padding = _leading_logo_padding(DEFAULT_LOGO_LINES)
        left_group = Group(
            Text(f"{logo_padding}{card.greeting}", style=self._welcome_style.greeting_style),
            Text(""),
            Text("\n".join(DEFAULT_LOGO_LINES), style=self._welcome_style.logo_style),
            Text(""),
            Text(f"{logo_padding}{card.cwd}", style="grey70", overflow="fold", no_wrap=False),
        )
        right_group = Group(
            Text(card.tips_title, style=self._welcome_style.title_style),
            Text(card.tips_body, style="white"),
        )

        layout = Table.grid(expand=True, padding=(0, 1))
        layout.add_column(ratio=8)
        layout.add_column(width=1)
        layout.add_column(ratio=4)
        layout.add_row(
            Align.left(left_group, vertical="middle"),
            Text("│", style=self._welcome_style.frame_style),
            right_group,
        )

        panel_width = WelcomeCardRenderer()._preferred_panel_width(card, terminal_width=terminal_width)
        return Panel(
            layout,
            box=box.ROUNDED,
            border_style=self._welcome_style.frame_style,
            title=Text("we0 CLI", style=self._welcome_style.title_style),
            title_align="left",
            width=panel_width,
            padding=(1, 1),
        )

    def _legacy_input_top_lines(self, width: int) -> list[tuple[tuple[str, str], ...]]:
        frame = self._legacy_input_frame_renderer()
        label, accent_style, _separator_style = self._input_frame_chrome()
        if label:
            formatted = frame.render_header_line(
                width=width,
                right_text=label,
                right_style=accent_style,
            )
        else:
            formatted = frame.render_top_border_formatted(width)
        return self._formatted_text_lines(formatted, width=width)

    def _legacy_input_prompt_lines(
            self,
            *,
            text: str,
            placeholder: str,
            cursor_visible: bool,
    ) -> list[tuple[tuple[str, str], ...]]:
        runtime = self._runtime_for(self.current_session_id).snapshot()
        if runtime.mode == SessionMode.SHELL:
            symbol = PROMPT_SYMBOL_SHELL
            symbol_style = "bold fg:#f0c040"
        else:
            symbol = PROMPT_SYMBOL
            symbol_style = self._legacy_prompt_symbol_style()
        fragments: list[tuple[str, str]] = [(symbol_style, f"{symbol} ")]
        if text:
            fragments.append(("fg:#ffffff", text))
            if cursor_visible:
                fragments.append(("fg:#9ca3af", "█"))
        else:
            if cursor_visible:
                fragments.append(("fg:#9ca3af", "█"))
            elif placeholder:
                fragments.append(("fg:#6b7280", placeholder))
        return [tuple(fragments)]

    def _legacy_footer_lines(self, width: int) -> list[tuple[tuple[str, str], ...]]:
        frame = self._legacy_input_frame_renderer()
        lines = self._formatted_text_lines(frame.render_top_border_formatted(width), width=width)
        left_style, left_text = self._legacy_prompt_badge()
        right_fragments = _footer_status_box_fragments(self._input_footer_status_text())
        if left_text:
            row = _render_footer_status_row(
                width=width,
                left_fragments=FormattedText([(left_style, left_text)]),
                right_fragments=right_fragments,
                box_left=False,
            )
        else:
            row = _render_footer_status_row(
                width=width,
                right_fragments=right_fragments,
            )
        lines.extend(self._formatted_text_lines(row, width=width))
        lines.extend(self._legacy_completion_lines())
        return lines

    def _legacy_completion_lines(self) -> list[tuple[tuple[str, str], ...]]:
        items = self._slash_completion_items()
        if not items:
            return []
        total = len(items)
        current = self._slash_focus.get(self.current_session_id, 0) % total
        window = min(_MAX_COMPLETION_ROWS, total)
        start = max(0, current - window // 2)
        if start + window > total:
            start = total - window
        end = start + window
        lines: list[tuple[tuple[str, str], ...]] = []
        for index, item in enumerate(items[start:end], start=start):
            label = item.label
            if not label.lstrip().startswith("+"):
                label = f"+ {label}"
            meta = item.status or item.description
            text = f"{label}  {meta}" if meta else label
            style = "bold fg:#4fc3f7" if index == current else "fg:#bbbbbb"
            lines.append(((style, text),))
        if total > window:
            lines.append((("fg:#6b7280", f"{start + 1}-{end} / {total}"),))
        return lines

    def _legacy_input_frame_renderer(self) -> InputFrameRenderer:
        _label, accent_style, _separator_style = self._input_frame_chrome()
        if not accent_style:
            return InputFrameRenderer()
        return InputFrameRenderer(
            border_style=accent_style.replace("bold ", ""),
        )

    def _legacy_prompt_badge(self) -> tuple[str, str]:
        runtime = self._runtime_for(self.current_session_id).snapshot()
        if runtime.mode == SessionMode.SHELL:
            return "", ""
        if runtime.mode == SessionMode.PLAN:
            return format_prompt_badge(
                mode=self._prompt_mode_for_runtime(),
                status=self._prompt_status_for_runtime(runtime.mode),
            )
        if runtime.mode == SessionMode.ACCEPT_EDITS:
            return format_prompt_badge(
                mode=self._prompt_mode_for_runtime(),
                status=self._prompt_status_for_runtime(runtime.mode),
            )
        return "", ""

    def _prompt_mode_for_runtime(self):
        runtime = self._runtime_for(self.current_session_id).snapshot()
        from we0_agent.ui.prompt import PromptMode

        return PromptMode.SHELL if runtime.mode == SessionMode.SHELL else PromptMode.AGENT

    @staticmethod
    def _prompt_status_for_runtime(mode: SessionMode):
        from we0_agent.ui.prompt import PromptStatus

        if mode == SessionMode.ACCEPT_EDITS:
            return PromptStatus.ACCEPT_EDITS
        if mode == SessionMode.PLAN:
            return PromptStatus.PLAN
        return PromptStatus.DEFAULT

    def _input_footer_status_text(self) -> str:
        backend = self._backend_snapshot.get(self.current_session_id)
        parts = ["0 tokens"]
        if backend is not None and backend.model_label:
            parts.append(f"model: {backend.model_label}")
        parts.append(f"think {'on' if get_thinking_enabled(Path.cwd()) else 'off'}")
        return " | ".join(parts)

    def _legacy_prompt_symbol_style(self) -> str:
        _label, accent_style, _separator_style = self._input_frame_chrome()
        return accent_style or "bold fg:#ffffff"

    @staticmethod
    def _plain_formatted_fragments(value: FormattedText) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        for item in value:
            if len(item) < 2:
                continue
            style, text = item[0], item[1]
            fragments.append((style, text))
        return fragments

    @classmethod
    def _formatted_text_lines(
            cls,
            value: FormattedText,
            *,
            width: int,
    ) -> list[tuple[tuple[str, str], ...]]:
        lines: list[list[tuple[str, str]]] = [[]]
        for style, text in cls._plain_formatted_fragments(value):
            if not text:
                continue
            chunks = text.split("\n")
            for index, chunk in enumerate(chunks):
                if chunk:
                    if lines[-1] and lines[-1][-1][0] == style:
                        prev_style, prev_text = lines[-1][-1]
                        lines[-1][-1] = (prev_style, prev_text + chunk)
                    else:
                        lines[-1].append((style, chunk))
                if index != len(chunks) - 1:
                    lines.append([])
        trimmed: list[tuple[tuple[str, str], ...]] = []
        for line in lines:
            remaining = width
            current: list[tuple[str, str]] = []
            for style, text in line:
                if remaining <= 0:
                    break
                if not text:
                    continue
                part = text[:remaining]
                if part:
                    current.append((style, part))
                    remaining -= len(part)
            trimmed.append(tuple(current))
        return trimmed

    @staticmethod
    def _flatten_formatted_lines(
            lines: list[tuple[tuple[str, str], ...]] | tuple[tuple[tuple[str, str], ...], ...],
    ) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        normalized = list(lines)
        for index, line in enumerate(normalized):
            fragments.extend(line)
            if index != len(normalized) - 1:
                fragments.append(("", "\n"))
        return fragments

    def _transcript_formatted_lines(
            self,
            source: str,
            text: str,
            *,
            width: int,
    ) -> tuple[tuple[tuple[str, str], ...], ...]:
        normalized = text.rstrip("\n")
        if source == "user":
            return self._user_transcript_formatted_lines(normalized, width=width)
        if source == "assistant":
            return renderable_to_formatted_lines(
                render_assistant_text(normalized, prefix="⏺ "),
                width=width,
            )
        if source == "reasoning":
            return renderable_to_formatted_lines(Text(normalized, style="italic red"), width=width)
        if source == "tool":
            return renderable_to_formatted_lines(
                render_markdown(normalized, prefix="  ⎿ "),
                width=width,
            )
        if source == "team":
            return renderable_to_formatted_lines(render_teammate_messages(normalized), width=width)
        if source in {"system", "runtime"}:
            return renderable_to_formatted_lines(
                render_markdown(normalized, prefix="› "),
                width=width,
            )
        return ((("", normalized[: max(width, 0)]),),) if normalized else (tuple(),)

    def _user_transcript_formatted_lines(
            self,
            text: str,
            *,
            width: int,
    ) -> tuple[tuple[tuple[str, str], ...], ...]:
        lines = text.splitlines() or [""]
        fragments: list[tuple[tuple[str, str], ...]] = []
        for index, line in enumerate(lines):
            prefix = f"{PROMPT_SYMBOL} " if index == 0 else "  "
            fragments.append((("fg:#d1d5db", f"{prefix}{line}"),))
        trimmed: list[tuple[tuple[str, str], ...]] = []
        for line in fragments:
            remaining = width
            current: list[tuple[str, str]] = []
            for style, value in line:
                if remaining <= 0:
                    break
                part = value[:remaining]
                if part:
                    current.append((style, part))
                    remaining -= len(part)
            trimmed.append(tuple(current))
        return tuple(trimmed)

    def _permission_detail_lines(self, *, prompt_surface: bool) -> tuple[StreamLine, ...]:
        prefix = "panel" if prompt_surface else "overlay"
        lines: list[StreamLine] = []
        if self._event_origin == InteractionOrigin.TEAMMATE:
            lines.append(
                StreamLine(
                    line_id=f"{prefix}:permission:requester",
                    source="accent",
                    text='Teammate "analyst" is requesting permission.',
                )
            )
            lines.append(
                StreamLine(
                    line_id=f"{prefix}:permission:requester-gap",
                    source="muted",
                    text="",
                )
            )
        lines.extend((
            StreamLine(
                line_id=f"{prefix}:permission:message",
                source="info",
                text="Update presenter routing so active window owns the surface presentation.",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:message-gap",
                source="muted",
                text="",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:detail-1",
                source="muted",
                text="  Permission: edit",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:detail-2",
                source="muted",
                text=f"  Target: {Path.cwd() / 'we0_agent/new_ui/app.py'}",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:detail-gap",
                source="muted",
                text="",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:question",
                source="question",
                text="Do you want to make this edit to app.py?",
            ),
            StreamLine(
                line_id=f"{prefix}:permission:question-gap",
                source="muted",
                text="",
            ),
        ))
        return tuple(lines)

    def _panel_items(self, kind: PanelSurfaceKind) -> tuple[CommandItem, ...]:
        if kind == PanelSurfaceKind.TEAM:
            return (
                CommandItem(command_id="team:lead", label="team-lead", status="busy"),
                CommandItem(command_id="team:analyst", label="analyst", status="permission pending"),
                CommandItem(command_id="team:reviewer", label="reviewer", status="idle"),
            )
        if kind == PanelSurfaceKind.TASKS:
            state = self._task_panel_state[self.current_session_id]
            if state.view == "detail":
                return ()
            jobs = self._task_panel_jobs()
            if not jobs:
                return (CommandItem(command_id="job:none", label="No tasks", status="idle"),)
            shell_count = len([job for job in jobs if job.kind == "shell"])
            agent_count = len([job for job in jobs if job.kind == "agent"])
            items: list[CommandItem] = []
            current_section = ""
            for job in jobs:
                if job.kind == "shell":
                    section_title = "    Bashes ({})".format(shell_count)
                else:
                    section_title = "    Local agents ({})".format(agent_count)
                if current_section == section_title:
                    section_title = ""
                else:
                    current_section = section_title
                items.append(
                    CommandItem(
                        command_id=f"job:{job.job_id}",
                        label=job.title,
                        status=job.status,
                        section_title=section_title,
                        line_style=self._task_line_style(job.status),
                    )
                )
            return tuple(items)
        if kind == PanelSurfaceKind.MCP:
            state = self._mcp_panel_state[self.current_session_id]
            if state.view == "detail":
                return self._mcp_action_items(state.server_id)
            if state.view == "tools":
                return self._mcp_tool_items(state.server_id)
            items: list[CommandItem] = []
            for section in self._mcp_snapshot.sections:
                section_title = f"    {section.title}" if section.title != "builtin" else "  builtin"
                for server in section.items:
                    items.append(
                        CommandItem(
                            command_id=f"mcp:{server.key}",
                            label=server.name,
                            status=self._mcp_status_text(server),
                            section_title=section_title,
                            line_style=self._mcp_line_style(server),
                        )
                    )
            return tuple(items)
        if kind == PanelSurfaceKind.CONFIG:
            backend = self._backend_snapshot.get(self.current_session_id)
            return (
                CommandItem(
                    command_id="cfg:model",
                    label="Model",
                    status=backend.model_label if backend is not None else "gpt-5.4",
                ),
                CommandItem(
                    command_id="cfg:mode",
                    label="Mode",
                    status=self._runtime_for(self.current_session_id).mode.value,
                ),
                CommandItem(
                    command_id="cfg:origin",
                    label="Origin",
                    status=self._event_origin.value,
                ),
            )
        if kind == PanelSurfaceKind.PROMPT_PERMISSION:
            return (
                CommandItem(command_id="perm:once", label="Allow once"),
                CommandItem(command_id="perm:always", label="Always allow in this project"),
                CommandItem(command_id="perm:reject", label="Reject"),
            )
        return ()

    def _panel_detail(self, kind: PanelSurfaceKind) -> str:
        if kind == PanelSurfaceKind.TASKS:
            job = self._task_detail_job()
            if job is None:
                return ""
            return self._task_detail_text(job)
        details = {
            PanelSurfaceKind.TEAM: "Lead/session routing and teammate selection",
            PanelSurfaceKind.CONFIG: "Project/runtime settings surface",
            PanelSurfaceKind.PROMPT_PERMISSION: "Prompt-side permission panel",
        }
        return details.get(kind, "")

    def _panel_header_lines(self, kind: PanelSurfaceKind) -> tuple[str, ...]:
        if kind == PanelSurfaceKind.TASKS:
            job = self._task_detail_job()
            if job is not None:
                return self._task_detail_header_lines(job)
            jobs = self._task_panel_jobs()
            active_count = len(jobs)
            return (
                "  Background tasks",
                f"  {active_count} active task" + ("s" if active_count != 1 else ""),
            )
        if kind == PanelSurfaceKind.MCP:
            state = self._mcp_panel_state[self.current_session_id]
            if state.view == "detail":
                return self._mcp_detail_header_lines(state.server_id)
            if state.view == "tools":
                return self._mcp_tools_header_lines(state.server_id)
            lines = [
                "  Manage MCP servers",
                f"  {self._mcp_snapshot.total_count} server" + ("s" if self._mcp_snapshot.total_count != 1 else ""),
            ]
            if any(section.title in {"stdio", "sse", "http"} for section in self._mcp_snapshot.sections):
                lines.extend(("", "  mcp"))
            return tuple(lines)
        if kind == PanelSurfaceKind.CONFIG:
            return ("  Config",)
        return ()

    def _panel_footer_hint(self, kind: PanelSurfaceKind) -> str:
        if kind == PanelSurfaceKind.TASKS:
            if self._task_panel_state[self.current_session_id].view == "detail":
                return "  ← to go back · x to stop"
            has_agents = any(job.kind == "agent" for job in self._task_panel_jobs())
            if has_agents:
                return "  ↑/↓ to select · Enter to view · x to stop · ctrl+f to stop all agents · Esc to close"
            return "  ↑/↓ to select · Enter to view · x to stop · Esc to close"
        if kind == PanelSurfaceKind.MCP:
            state = self._mcp_panel_state[self.current_session_id]
            if state.view == "detail":
                return "  ↑↓ to navigate · Enter to select · Esc to back"
            if state.view == "tools":
                return "  ↑↓ to navigate · Esc to back"
            return "  ↑↓ to navigate · Enter to confirm · Esc to cancel"
        return ""

    def _panel_view_kind(self, kind: PanelSurfaceKind) -> str:
        if kind == PanelSurfaceKind.TASKS:
            job = self._task_detail_job()
            if job is None:
                return "tasks_list"
            return "tasks_shell_detail" if job.kind == "shell" else "tasks_agent_detail"
        if kind == PanelSurfaceKind.MCP:
            return f"mcp_{self._mcp_panel_state[self.current_session_id].view}"
        return f"{kind.value}_list"

    def _task_panel_jobs(self) -> tuple[AppTaskItem, ...]:
        backend = self._backend_snapshot.get(self.current_session_id)
        if backend is not None and backend.task_items:
            return backend.task_items
        runtime = self._runtime_for(self.current_session_id).snapshot()
        return tuple(
            AppTaskItem(
                job_id=job.job_id,
                kind="shell" if job.kind == BackgroundJobKind.SHELL else "agent",
                title=job.title,
                status="running" if job.running else "completed",
                description=job.preview,
            )
            for job in runtime.background_jobs
            if job.kind in {BackgroundJobKind.SHELL, BackgroundJobKind.SUBAGENT}
        )

    def _task_selected_job(self) -> AppTaskItem | None:
        items = self._panel_items(PanelSurfaceKind.TASKS)
        item = self._selected_item(
            items,
            focus=self._panel_focus.get(self.current_session_id, 0),
        )
        if item is None or not item.command_id.startswith("job:"):
            return None
        selected_job_id = item.command_id.split(":", 1)[1]
        for job in self._task_panel_jobs():
            if job.job_id == selected_job_id:
                return job
        return None

    def _task_detail_job(self) -> AppTaskItem | None:
        state = self._task_panel_state[self.current_session_id]
        detail_job_id = state.detail_job_id
        if not detail_job_id:
            return None
        for job in self._task_panel_jobs():
            if job.job_id == detail_job_id:
                return job
        return None

    @staticmethod
    def _task_line_style(status: str) -> str:
        value = status.lower()
        if value in {"failed", "error"}:
            return "fg:#fca5a5"
        if value == "running":
            return "fg:#ffffff"
        return "fg:#9ca3af"

    def _task_detail_header_lines(self, job: AppTaskItem) -> tuple[str, ...]:
        if job.kind == "shell":
            command = job.command or job.title
            return (
                "  Shell details",
                "",
                f"  Status: {job.status}",
                f"  Runtime: {self._format_duration(job.duration_seconds)}",
                f"  Command: {command}",
                "",
                "  Output:",
            )
        title = f"{job.agent_type} › {job.title}" if job.agent_type else job.title
        header_lines = [
            f"  {title}",
            f"  {self._format_duration(job.duration_seconds)} · {self._format_tokens(job.token_count)} · {max(job.tool_use_count, 0)} tools",
        ]
        if job.status != "running":
            header_lines.append("  Status: " + job.status)
        return tuple(header_lines)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(int(seconds), 0)
        if total < 60:
            return f"{total}s"
        minutes, remainder = divmod(total, 60)
        if minutes < 60:
            return f"{minutes}m {remainder}s"
        hours, minutes = divmod(minutes, 60)
        return f"{hours}h {minutes}m"

    @staticmethod
    def _format_tokens(tokens: int) -> str:
        value = max(int(tokens), 0)
        if value < 1_000:
            return f"{value} tokens"
        if value < 1_000_000:
            return f"{value / 1_000:.1f}k tokens"
        return f"{value / 1_000_000:.1f}M tokens"

    @staticmethod
    def _truncate_detail_line(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return text[:1]
        return text[: width - 1] + "…"

    @staticmethod
    def _render_output_box(lines: tuple[str, ...]) -> tuple[str, ...]:
        visible = list(lines[-9:])
        while len(visible) < 9:
            visible.append("")
        content_width = 62
        top = f"  ╭{'─' * (content_width + 2)}╮"
        bottom = f"  ╰{'─' * (content_width + 2)}╯"
        body = [
            f"  │ {NewUiAppModel._truncate_detail_line(line, content_width).ljust(content_width)} │"
            for line in visible
        ]
        return tuple([top, *body, bottom])

    def _task_detail_text(self, job: AppTaskItem) -> str:
        if job.kind == "shell":
            output_lines = tuple(
                line.rstrip()
                for line in (job.output_lines or tuple(job.description.splitlines()))
            )
            rendered_output = self._render_output_box(output_lines or ("No output yet",))
            line_count = job.output_line_count or len(output_lines)
            return "\n".join((*rendered_output, f"  Showing {line_count} lines"))
        detail_lines: list[str] = []
        if job.recent_tools:
            detail_lines.append("  Progress")
            for tool in job.recent_tools:
                prefix = "  ›" if tool.status == "running" else "  │"
                suffix = "" if tool.status == "running" else f" ({tool.status})"
                detail_lines.append(f"{prefix} {tool.title}{suffix}")
        if job.prompt_lines:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Prompt")
            detail_lines.extend(f"  │ {line}" for line in job.prompt_lines[:6])
        if job.error:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Error")
            detail_lines.extend(f"  │ {line}" for line in str(job.error).splitlines()[:4])
        elif job.result:
            if detail_lines:
                detail_lines.append("")
            detail_lines.append("  Result")
            detail_lines.extend(f"  │ {line}" for line in str(job.result).splitlines()[:4])
        elif job.description:
            description_lines = tuple(
                line.rstrip()
                for line in job.description.splitlines()
                if line.rstrip()
            )
            if description_lines:
                if detail_lines:
                    detail_lines.append("")
                detail_lines.append("  Result")
                detail_lines.extend(f"  │ {line}" for line in description_lines[:4])
        return "\n".join(detail_lines)

    def _remove_task(self, job_id: str) -> None:
        runtime = self._runtime_for(self.current_session_id)
        runtime.remove_background_job(job_id)
        if self._task_panel_state[self.current_session_id].detail_job_id == job_id:
            self._task_panel_state[self.current_session_id] = TaskPanelViewState()
        backend = self._backend_snapshot.get(self.current_session_id)
        if backend is not None:
            filtered_items = tuple(
                item
                for item in backend.task_items
                if item.job_id != job_id
            )
            self._backend_snapshot[self.current_session_id] = AppRuntimeSnapshot(
                session_id=backend.session_id,
                status_kind=backend.status_kind,
                model_label=backend.model_label,
                transcript=backend.transcript,
                task_items=filtered_items,
            )
        if not self._task_panel_jobs():
            runtime.mark_idle()

    def _mcp_server(self, server_id: str | None) -> McpServerItem | None:
        if server_id is None:
            return None
        for server in self._mcp_snapshot.items:
            if server.key == server_id:
                return server
        return None

    def _resolve_mcp_server(self, name: str) -> McpServerItem | None:
        normalized = name.strip().lower()
        if not normalized:
            return None
        for server in self._mcp_snapshot.items:
            if normalized in {server.key.lower(), server.name.lower()}:
                return server
        return None

    @staticmethod
    def _mcp_status_text(server: McpServerItem) -> str:
        return server.status_text

    @staticmethod
    def _mcp_line_style(server: McpServerItem) -> str:
        return server.status_style

    def _mcp_action_items(self, server_id: str | None) -> tuple[CommandItem, ...]:
        server = self._mcp_server(server_id)
        if server is None:
            return ()
        items = [
            CommandItem(command_id="mcp:view-tools", label="1. View tools"),
        ]
        if not server.is_builtin and server.enabled:
            items.append(CommandItem(command_id="mcp:reconnect", label="2. Reconnect"))
        toggle_label = "Disable" if server.enabled else "Enable"
        items.append(
            CommandItem(
                command_id="mcp:toggle",
                label=f"{len(items) + 1}. {toggle_label}",
            )
        )
        return tuple(items)

    def _mcp_tool_items(self, server_id: str | None) -> tuple[CommandItem, ...]:
        server = self._mcp_server(server_id)
        if server is None:
            return ()
        return tuple(
            CommandItem(
                command_id=f"mcp:tool:{index}",
                label=f"{index + 1}. {tool_name}",
                line_style="fg:#d1d5db",
            )
            for index, tool_name in enumerate(server.tools)
        )

    def _mcp_detail_header_lines(self, server_id: str | None) -> tuple[str, ...]:
        server = self._mcp_server(server_id)
        if server is None:
            return ("  No MCP server selected",)
        tool_count = server.active_tool_count if server.active_tool_count else len(server.tools)
        lines = [
            f"  {server.name} MCP Server" if not server.is_builtin else f"  {server.name}",
            "",
            f"  Status: {self._mcp_status_text(server)}",
            f"  Type: {server.transport_kind}",
        ]
        if server.command:
            lines.append(f"  Command: {server.command}")
        if server.args:
            lines.append(f"  Args: {' '.join(server.args)}")
        if server.url:
            lines.append(f"  URL: {server.url}")
        lines.append(f"  Tools: {tool_count} tool" + ("s" if tool_count != 1 else ""))
        if server.error:
            lines.append(f"  Error: {server.error}")
        lines.append("")
        return tuple(lines)

    def _mcp_tools_header_lines(self, server_id: str | None) -> tuple[str, ...]:
        server = self._mcp_server(server_id)
        if server is None:
            return ("  No MCP server selected",)
        return (
            f"  Tools for {server.name}",
            f"  {len(server.tools)} tool" + ("s" if len(server.tools) != 1 else ""),
        )

    def _mcp_list_index(self, server_id: str | None) -> int:
        if server_id is None:
            return 0
        for index, server in enumerate(self._mcp_snapshot.items):
            if server.key == server_id:
                return index
        return 0

    @staticmethod
    def _selected_item(items: tuple[CommandItem, ...], focus: int = 0) -> CommandItem | None:
        if not items:
            return None
        return items[focus % len(items)]

    def _overlay_items(self, kind: LiveOverlayKind) -> tuple[CommandItem, ...]:
        if kind == LiveOverlayKind.PERMISSION:
            return (
                CommandItem(command_id="overlay:perm:once", label="Allow once"),
                CommandItem(command_id="overlay:perm:always", label="Always allow in this project"),
                CommandItem(command_id="overlay:perm:reject", label="Reject"),
            )
        if kind == LiveOverlayKind.QUESTION:
            return (
                CommandItem(command_id="overlay:question:route", label="Bubble to lead"),
                CommandItem(command_id="overlay:question:present", label="Present in active window"),
                CommandItem(command_id="overlay:question:both", label="Owner=lead, presenter=foreground"),
            )
        return ()

    @staticmethod
    def _overlay_question(kind: LiveOverlayKind) -> str:
        if kind == LiveOverlayKind.PERMISSION:
            return "Need permission to edit the presenter routing logic."
        if kind == LiveOverlayKind.QUESTION:
            return "Teammate asks: where should the permission window be shown?"
        return ""

    def _modal_items(self, kind: ModalKind) -> tuple[CommandItem, ...]:
        if kind == ModalKind.MODEL_SELECTOR:
            return (
                CommandItem(command_id="model:gpt-5.4", label="gpt-5.4", status="default"),
                CommandItem(command_id="model:gpt-5.4-mini", label="gpt-5.4-mini"),
            )
        if kind == ModalKind.SESSION_SELECTOR:
            if not self._recent_sessions:
                return (CommandItem(command_id="resume:none", label="No sessions"),)
            return tuple(
                CommandItem(
                    command_id=f"resume:{item.session_id}",
                    label=item.title,
                    status=item.session_id,
                )
                for item in self._recent_sessions
            )
        if kind == ModalKind.REWIND_SELECTOR:
            return (
                CommandItem(command_id="rewind:1", label="Rewind 1 turn"),
                CommandItem(command_id="rewind:5", label="Rewind 5 turns"),
            )
        if kind == ModalKind.BTW_STANDALONE:
            return (
                CommandItem(command_id="btw:close", label="Dismiss"),
            )
        return ()

    def _request_context(self) -> InteractionRequestContext:
        profile = self._current_profile()
        lead_session_id = self._lead_session_id()
        origin = self._event_origin
        if profile.role == WindowRole.TEAMMATE and origin == InteractionOrigin.SELF:
            origin = InteractionOrigin.TEAMMATE
        source_session_id = profile.session_id
        if origin == InteractionOrigin.SUBAGENT:
            source_session_id = f"{profile.session_id}:subagent"
        return InteractionRequestContext(
            window_session_id=profile.session_id,
            source_session_id=source_session_id,
            origin=origin,
            parent_session_id=profile.session_id if origin == InteractionOrigin.SUBAGENT else None,
            lead_session_id=lead_session_id,
            foreground_session_id=self.current_session_id,
            presenter_candidates=tuple(
                candidate
                for candidate in (self.current_session_id, lead_session_id)
                if candidate is not None
            ),
        )

    def _input_frame_chrome(self) -> tuple[str, str, str]:
        profile = self._current_profile()
        if profile.role == WindowRole.LEAD:
            return "@main", "bold fg:#22d3ee", "fg:#22d3ee"
        if profile.role == WindowRole.TEAMMATE:
            return "@teammate", "bold fg:#60a5fa", "fg:#60a5fa"
        return "", "", ""

    def _input_hint(self) -> tuple[str, str]:
        return "", ""

    @staticmethod
    def _activity_status_from_reason(reason: str) -> ActivityStatus | None:
        normalized = reason.strip().lower()
        if not normalized:
            return None
        if "compact" in normalized:
            return "compacting"
        if "respond" in normalized:
            return "responding"
        return "processing"

    def _set_activity_banner_status(
            self,
            session_id: str,
            status: ActivityStatus | None,
    ) -> None:
        current = self._activity_banner_state.get(session_id, ActivityBannerState())
        if status is None:
            self._activity_banner_state[session_id] = ActivityBannerState()
            return
        started_at = current.started_at if current.status is not None and current.started_at > 0 else time.monotonic()
        self._activity_banner_state[session_id] = ActivityBannerState(
            status=status,
            started_at=started_at,
        )

    def _processing_banner_lines(self, *, width: int) -> list[tuple[tuple[str, str], ...]]:
        snapshot = self._interaction_snapshot()
        if snapshot.overlay_lane.active is not None or snapshot.modal is not None:
            return []
        if snapshot.panel is not None and snapshot.panel.kind == PanelSurfaceKind.PROMPT_PERMISSION:
            return []
        runtime = self._runtime_for(self.current_session_id).snapshot()
        banner = self._activity_banner_state.get(self.current_session_id, ActivityBannerState())
        status = banner.status
        if status is None and runtime.activity.kind.value != "idle":
            status = self._activity_status_from_reason(runtime.activity.reason)
        if status is None:
            return []
        label = activity_status_label(status)
        if not label:
            return []
        elapsed = max(time.monotonic() - banner.started_at, 0.0) if banner.started_at > 0 else 0.0
        head = format_activity_status_head(label, frame=activity_status_frame())
        suffix = format_activity_status_suffix(
            elapsed,
            interrupt_hint=ACTIVITY_STATUS_INTERRUPT_HINT,
        )
        fragments = self._plain_formatted_fragments(scan_activity_formatted_text(head))
        if suffix:
            fragments.append(("", suffix))
        lines = self._formatted_text_lines(FormattedText(fragments), width=width)
        detail_style, detail_text = self._processing_banner_detail(runtime)
        if detail_text:
            lines.extend(
                self._formatted_text_lines(
                    FormattedText([(detail_style or "fg:#6b7280", detail_text)]),
                    width=width,
                )
            )
        return lines

    def _processing_banner_detail(self, runtime) -> tuple[str, str]:
        running_jobs = [
            job
            for job in runtime.background_jobs
            if job.running and job.surface_kind().value == "body_item"
        ]
        if running_jobs:
            running_jobs.sort(key=lambda item: (item.created_at_ms, item.job_id))
            current = running_jobs[0]
            text = f"  ⎿  {self._theme.activity_bullet} {current.title}"
            if current.preview:
                text = f"{text} · {current.preview}"
            overflow = len(running_jobs) - 1
            if overflow > 0:
                text = f"{text} · +{overflow} more"
            return self._theme.task_preview_style, text
        hint_style, hint_text = self._processing_waiting_hint()
        if not hint_text:
            return "", ""
        return hint_style, f"  ⎿  {hint_text}"

    def _processing_waiting_hint(self) -> tuple[str, str]:
        prompt_mode = self._prompt_mode_for_runtime()
        mode_key = str(prompt_mode)
        state = self._waiting_hint_state.get(self.current_session_id)
        if state is not None and state.mode == mode_key and state.text:
            return state.style, state.text
        style, text = build_waiting_prompt_hint(prompt_mode)
        next_state = WaitingHintState(
            mode=mode_key,
            style=style,
            text=text,
        )
        self._waiting_hint_state[self.current_session_id] = next_state
        return next_state.style, next_state.text

    @staticmethod
    def _mode_badge(mode: SessionMode) -> str:
        if mode == SessionMode.ACCEPT_EDITS:
            return "⏵⏵ accept edits on (shift+tab to cycle)"
        if mode == SessionMode.PLAN:
            return "⏸ plan mode on (shift+tab to cycle)"
        return ""

    @staticmethod
    def _compact_team_toolbar(role: WindowRole) -> str:
        if role == WindowRole.SOLO:
            return ""
        return "@main @teammate · ↓ to expand"

    def _request_context_for_session(self, session_id: str) -> InteractionRequestContext:
        profile = next(profile for profile in self._window_profiles if profile.session_id == session_id)
        lead_session_id = "lead-session" if profile.role == WindowRole.TEAMMATE else (
            session_id if profile.role == WindowRole.LEAD else None
        )
        return InteractionRequestContext(
            window_session_id=session_id,
            source_session_id=session_id,
            origin=InteractionOrigin.SELF,
            parent_session_id=None,
            lead_session_id=lead_session_id,
            foreground_session_id=self.current_session_id,
            presenter_candidates=tuple(
                candidate
                for candidate in (self.current_session_id, lead_session_id)
                if candidate is not None
            ),
        )

    def _set_input_text(self, text: str, *, session_id: str | None = None) -> None:
        target_session_id = session_id or self.current_session_id
        state = self._scene_runtime.cached_state(target_session_id)
        input_state = state.interaction.input_state if state is not None else None
        profile = self._current_profile() if target_session_id == self.current_session_id else next(
            profile for profile in self._window_profiles if profile.session_id == target_session_id
        )
        if input_state is None:
            next_state = InputState(
                owner_session_id=target_session_id,
                text=text,
                prompt=self._theme.prompt_symbol,
                placeholder="",
                draft_id=f"{target_session_id}:draft",
            )
        else:
            next_state = InputState(
                owner_session_id=input_state.owner_session_id,
                text=text,
                prompt=input_state.prompt,
                placeholder=input_state.placeholder,
                draft_id=input_state.draft_id,
                multiline=input_state.multiline,
            )
        self._apply_event(
            SetInputEvent(
                event_id=self._next_event_id("set-input"),
                request=self._request_context_for_session(target_session_id),
                input_state=next_state,
            )
        )

    def _append_body(self, source: str, text: str) -> None:
        self._message_index += 1
        self._transcript[self.current_session_id].append(
            StreamLine(
                line_id=f"{source}:{self._message_index}",
                source=source,
                text=text,
            )
        )

    def _append_system(self, text: str) -> None:
        self._append_body("system", text)

    def _add_background_job(self, kind: BackgroundJobKind, *, title: str) -> None:
        runtime = self._runtime_for(self.current_session_id)
        job_id = f"job-{len(runtime.snapshot().background_jobs) + 1}"
        runtime.add_background_job(
            BackgroundJobState(
                job_id=job_id,
                kind=kind,
                owner_session_id=self.current_session_id,
                title=title,
                preview="running",
                created_at_ms=self._message_index,
            )
        )
        runtime.mark_busy(f"{kind.value}:{title}")

    def _queue_event(self, text: str) -> None:
        runtime = self._runtime_for(self.current_session_id)
        event_id = f"queue-{len(runtime.snapshot().queued_events) + 1}"
        runtime.queue_event(
            QueuedEvent(
                event_id=event_id,
                kind=QueuedEventKind.USER_MESSAGE,
                source_session_id=self.current_session_id,
                text=text,
                created_at_ms=self._message_index,
            )
        )

    def _sync_backend_jobs(self, session_id: str, snapshot: AppRuntimeSnapshot) -> None:
        runtime = self._runtime_for(session_id)
        existing = {job.job_id for job in runtime.snapshot().background_jobs}
        incoming = {job.job_id for job in snapshot.task_items}
        for job_id in existing - incoming:
            runtime.remove_background_job(job_id)
        for job in snapshot.task_items:
            runtime.add_background_job(
                BackgroundJobState(
                    job_id=job.job_id,
                    kind=BackgroundJobKind.SHELL if job.kind == "shell" else BackgroundJobKind.SUBAGENT,
                    owner_session_id=session_id,
                    title=job.title,
                    preview=job.description or job.status,
                    running=job.status == "running",
                    created_at_ms=0,
                )
            )

    @staticmethod
    def _background_job_kind_from_task_kind(kind: str) -> BackgroundJobKind:
        if kind == "shell":
            return BackgroundJobKind.SHELL
        if kind == "agent":
            return BackgroundJobKind.SUBAGENT
        return BackgroundJobKind.TASK

    @staticmethod
    def _move_index(current: int, *, delta: int, size: int) -> int:
        if size <= 0:
            return 0
        return (current + delta) % size

    @staticmethod
    def _panel_kind_from_arg(value: str) -> PanelSurfaceKind | None:
        mapping = {
            "tasks": PanelSurfaceKind.TASKS,
            "mcp": PanelSurfaceKind.MCP,
            "team": PanelSurfaceKind.TEAM,
            "config": PanelSurfaceKind.CONFIG,
            "permission": PanelSurfaceKind.PROMPT_PERMISSION,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _overlay_kind_from_arg(value: str) -> LiveOverlayKind | None:
        mapping = {
            "permission": LiveOverlayKind.PERMISSION,
            "question": LiveOverlayKind.QUESTION,
            "btw": LiveOverlayKind.BTW,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _modal_kind_from_arg(value: str) -> ModalKind | None:
        mapping = {
            "model": ModalKind.MODEL_SELECTOR,
            "resume": ModalKind.SESSION_SELECTOR,
            "rewind": ModalKind.REWIND_SELECTOR,
            "btw": ModalKind.BTW_STANDALONE,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _job_kind_from_arg(value: str) -> BackgroundJobKind | None:
        mapping = {
            "shell": BackgroundJobKind.SHELL,
            "subagent": BackgroundJobKind.SUBAGENT,
            "tool": BackgroundJobKind.TOOL,
            "task": BackgroundJobKind.TASK,
            "team": BackgroundJobKind.TEAM,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _background_job_kind_from_task_kind(value: str) -> BackgroundJobKind:
        mapping = {
            "shell": BackgroundJobKind.SHELL,
            "agent": BackgroundJobKind.SUBAGENT,
            "tool": BackgroundJobKind.TOOL,
            "task": BackgroundJobKind.TASK,
            "team": BackgroundJobKind.TEAM,
        }
        return mapping.get(value.lower(), BackgroundJobKind.TASK)

    @staticmethod
    def _surface_mode_from_arg(value: str) -> SurfaceMode | None:
        mapping = {
            "live": SurfaceMode.LIVE,
            "prompt": SurfaceMode.PROMPT,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _window_role_from_arg(value: str) -> WindowRole | None:
        mapping = {
            "solo": WindowRole.SOLO,
            "lead": WindowRole.LEAD,
            "teammate": WindowRole.TEAMMATE,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _origin_from_arg(value: str) -> InteractionOrigin | None:
        mapping = {
            "self": InteractionOrigin.SELF,
            "subagent": InteractionOrigin.SUBAGENT,
            "teammate": InteractionOrigin.TEAMMATE,
        }
        return mapping.get(value.lower())

    @staticmethod
    def _session_mode_from_arg(value: str) -> SessionMode | None:
        mapping = {
            "default": SessionMode.DEFAULT,
            "plan": SessionMode.PLAN,
            "accept_edits": SessionMode.ACCEPT_EDITS,
            "shell": SessionMode.SHELL,
            "team": SessionMode.TEAM,
        }
        return mapping.get(value.lower())

    def _bind_scene_windows(self) -> None:
        active_session_id = self.current_session_id
        for index, profile in enumerate(self._window_profiles):
            runtime = self._runtime if profile.session_id == self.session_id else self._runtime_by_session.get(
                profile.session_id)
            if runtime is None:
                runtime = SessionRuntimeController(session_id=profile.session_id)
            self._runtime_by_session[profile.session_id] = runtime
            runtime.bind_foreground(
                foreground_session_id=active_session_id,
                foreground_owner_session_id=self._lead_session_id() or active_session_id,
                presenter_session_id=profile.session_id,
            )
            self._transcript.setdefault(profile.session_id, [])
            self._backend_transcript.setdefault(profile.session_id, ())
            self._panel_focus.setdefault(profile.session_id, 0)
            self._overlay_focus.setdefault(profile.session_id, 0)
            self._modal_focus.setdefault(profile.session_id, 0)
            self._body_scroll_offset.setdefault(profile.session_id, 0)
            self._task_panel_state.setdefault(profile.session_id, TaskPanelViewState())
            self._mcp_panel_state.setdefault(profile.session_id, McpPanelViewState())
            self._activity_banner_state.setdefault(profile.session_id, ActivityBannerState())
            self._scene_runtime.bind_window(
                window_id=profile.window_id,
                session_id=profile.session_id,
                role=profile.role,
                active=index == self._active_window_index,
            )
            state = self._scene_runtime.cached_state(profile.session_id)
            if state is None:
                self._scene_runtime.controller.update_state(
                    session_id=profile.session_id,
                    surface_mode=SurfaceMode.PROMPT,
                )
                if index == self._active_window_index and not self._transcript[profile.session_id]:
                    self._set_input_text("", session_id=profile.session_id)

    def _cached_state(self):
        return self._scene_runtime.cached_state(self.current_session_id)

    def _interaction_snapshot(self):
        state = self._cached_state()
        if state is None:
            return InteractionStackSnapshot()
        return state.interaction

    def _current_surface_mode(self) -> SurfaceMode:
        state = self._cached_state()
        if state is None:
            return self.surface_mode
        return state.surface_mode

    def _next_event_id(self, prefix: str) -> str:
        self._message_index += 1
        return f"{prefix}:{self._message_index}"

    def _apply_event(self, event) -> None:
        update = self._scene_runtime.apply_event(event)
        self._activate_session(update.presenter_binding.session_id)
        self.surface_mode = update.presenter_state.surface_mode
        self._last_update = update
        self._sync_runtime_blockers()

    def _lead_session_id(self) -> str | None:
        if self.window_role == WindowRole.LEAD:
            return self.current_session_id
        if self.window_role == WindowRole.TEAMMATE:
            return "lead-session"
        return None

    def _runtime_for(self, session_id: str) -> SessionRuntimeController:
        return self._runtime_by_session[session_id]

    def _sync_surface_mode_from_backend(self, session_id: str, status_kind: str) -> None:
        state = self._scene_runtime.cached_state(session_id)
        if state is None:
            return
        target = SurfaceMode.PROMPT if status_kind == "idle" else SurfaceMode.LIVE
        if target == SurfaceMode.PROMPT and (
                state.interaction.modal is not None
                or state.interaction.overlay_lane.active is not None
                or state.interaction.panel is not None
        ):
            return
        if state.surface_mode == target:
            return
        self._scene_runtime.controller.update_state(
            session_id=session_id,
            surface_mode=target,
        )
        if session_id == self.current_session_id:
            self.surface_mode = target

    def _current_profile(self) -> AppWindowProfile:
        return self._window_profiles[self._active_window_index]

    def _activate_window(self, role: WindowRole) -> None:
        for index, profile in enumerate(self._window_profiles):
            if profile.role != role:
                continue
            self._active_window_index = index
            self.window_role = profile.role
            self._bind_scene_windows()
            self._scene_runtime.activate_session(profile.session_id)
            if self._interaction_snapshot().input_state is None:
                self._set_input_text("", session_id=profile.session_id)
            return
        raise LookupError(f"window role is not configured: {role.value}")

    def _activate_session(self, session_id: str) -> None:
        for index, profile in enumerate(self._window_profiles):
            if profile.session_id != session_id:
                continue
            self._active_window_index = index
            self.window_role = profile.role
            self._bind_scene_windows()
            self._scene_runtime.activate_session(profile.session_id)
            return

    def _set_surface_mode(self, mode: SurfaceMode) -> None:
        self.surface_mode = mode
        self._scene_runtime.controller.update_state(
            session_id=self.current_session_id,
            surface_mode=mode,
        )


class NewUiTerminalApp:
    def __init__(
            self,
            model: NewUiAppModel | None = None,
            *,
            backend: AppSessionRuntimeHost | None = None,
    ) -> None:
        self.model = model or NewUiAppModel()
        self._backend = backend
        self._backend_poll_task: asyncio.Task[None] | None = None
        self._buffer_syncing = False
        self._scene_presenter = DefaultWidgetPresenter(self.model._theme)
        self._scene_control = FormattedTextControl(
            text=self._render_scene_text,
            show_cursor=False,
            focusable=True,
        )
        self._dock_chrome_control = FormattedTextControl(
            text=self._render_dock_chrome_text,
            show_cursor=False,
        )
        self._footer_control = FormattedTextControl(
            text=self._render_footer_text,
            show_cursor=False,
        )
        self._input_buffer = Buffer(multiline=True)
        self._input_buffer.on_text_changed += self._on_buffer_text_changed
        self._input_control = BufferControl(
            buffer=self._input_buffer,
            input_processors=[BeforeInput(self._render_input_prefix)],
            include_default_input_processors=True,
            focus_on_click=True,
        )
        self._scene_window = Window(
            content=self._scene_control,
            wrap_lines=False,
            always_hide_cursor=True,
            dont_extend_height=True,
            height=lambda: self._scene_window_height(),
        )
        self._dock_chrome_window = Window(
            content=self._dock_chrome_control,
            wrap_lines=False,
            always_hide_cursor=True,
            dont_extend_height=True,
            height=lambda: self._dock_chrome_height(),
        )
        self._input_window = Window(
            content=self._input_control,
            wrap_lines=False,
            dont_extend_height=True,
            height=lambda: self._input_window_height(),
        )
        self._footer_window = Window(
            content=self._footer_control,
            wrap_lines=False,
            always_hide_cursor=True,
            dont_extend_height=True,
            height=lambda: self._footer_height(),
        )
        self._bottom_spacer_window = Window(
            content=FormattedTextControl(text=[]),
            wrap_lines=False,
            always_hide_cursor=True,
            height=Dimension(weight=1),
        )
        self._bindings = self._build_key_bindings()
        self._application = Application(
            layout=Layout(
                HSplit(
                    [
                        self._scene_window,
                        self._dock_chrome_window,
                        self._input_window,
                        self._footer_window,
                        self._bottom_spacer_window,
                    ],
                    padding=0,
                ),
                focused_element=self._input_window,
            ),
            key_bindings=self._bindings,
            full_screen=True,
            refresh_interval=0.1,
            terminal_size_polling_interval=0.2,
        )
        self._sync_buffer_from_model()
        self._sync_focus()
        self.model.bind_runtime_submitter(self._schedule_backend_submit if self._backend is not None else None)
        self.model.bind_session_actions(
            new_session=self._schedule_new_session if self._backend is not None else None,
            resume_session=self._schedule_resume_session if self._backend is not None else None,
        )
        self.model.bind_mcp_actions(
            refresh=self._schedule_mcp_refresh,
            run_action=self._schedule_mcp_action,
        )

    def run(self) -> None:
        asyncio.run(self.run_async())

    async def run_async(self) -> None:
        try:
            if self._backend is not None:
                await self._refresh_recent_sessions()
                await self._sync_backend_snapshot()
            await self._sync_mcp_snapshot()
            if self._backend is not None and self._backend_poll_task is None:
                self._backend_poll_task = asyncio.create_task(self._poll_backend())
            self._sync_buffer_from_model()
            self._sync_focus()
            await self._application.run_async()
        finally:
            if self._backend_poll_task is not None:
                self._backend_poll_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._backend_poll_task
            if self._backend is not None:
                await self._backend.close()

    def _build_key_bindings(self) -> KeyBindings:
        bindings = KeyBindings()
        non_input_active = Condition(lambda: not self._input_active())
        slash_navigation_active = Condition(
            lambda: (not self._input_active()) or self.model._has_slash_completion()
        )

        def _dispatch(key: str, *, exit_on_request: bool = True) -> None:
            if self.model.handle_key(key):
                self._sync_buffer_from_model()
                self._sync_focus()
                if exit_on_request and self.model.exit_requested:
                    self._application.exit()
                else:
                    self._application.invalidate()

        @bindings.add("c-c")
        def _ctrl_c(event) -> None:
            _dispatch("c-c")
            if self.model.exit_requested and not event.app.is_done:
                event.app.exit()

        @bindings.add("c-d")
        def _ctrl_d(event) -> None:
            _dispatch("c-d")
            if self.model.exit_requested and not event.app.is_done:
                event.app.exit()

        @bindings.add("c-g")
        def _ctrl_g(_event) -> None:
            _dispatch("c-g", exit_on_request=False)

        @bindings.add("c-j")
        def _ctrl_j(_event) -> None:
            _dispatch("c-j", exit_on_request=False)

        @bindings.add("c-t")
        def _ctrl_t(_event) -> None:
            _dispatch("c-t", exit_on_request=False)

        @bindings.add("escape")
        def _escape(_event) -> None:
            _dispatch("escape", exit_on_request=False)

        @bindings.add("enter")
        def _enter(_event) -> None:
            _dispatch("enter", exit_on_request=False)

        @bindings.add("backspace", filter=non_input_active)
        def _backspace(_event) -> None:
            _dispatch("backspace", exit_on_request=False)

        @bindings.add("tab")
        def _tab(_event) -> None:
            _dispatch("tab", exit_on_request=False)

        @bindings.add("s-tab")
        def _shift_tab(_event) -> None:
            _dispatch("s-tab", exit_on_request=False)

        @bindings.add("pageup")
        def _page_up(_event) -> None:
            _dispatch("pageup", exit_on_request=False)

        @bindings.add("pagedown")
        def _page_down(_event) -> None:
            _dispatch("pagedown", exit_on_request=False)

        @bindings.add("home")
        def _home(_event) -> None:
            _dispatch("home", exit_on_request=False)

        @bindings.add("end")
        def _end(_event) -> None:
            _dispatch("end", exit_on_request=False)

        @bindings.add("up", filter=slash_navigation_active)
        def _up(_event) -> None:
            _dispatch("up", exit_on_request=False)

        @bindings.add("down", filter=slash_navigation_active)
        def _down(_event) -> None:
            _dispatch("down", exit_on_request=False)

        @bindings.add("left", filter=non_input_active)
        def _left(_event) -> None:
            _dispatch("left", exit_on_request=False)

        @bindings.add("c-f")
        def _ctrl_f(_event) -> None:
            _dispatch("c-f", exit_on_request=False)

        for key_name in ("f1", "f2", "f3", "f4", "f5", "f6", "f7"):
            @bindings.add(key_name)
            def _function_key(event, _key_name: str = key_name) -> None:
                _dispatch(_key_name, exit_on_request=False)

        @bindings.add(Keys.Any, filter=non_input_active)
        def _text(event) -> None:
            data = event.data
            if data:
                _dispatch(data, exit_on_request=False)

        return bindings

    def _input_active(self) -> bool:
        return self.model._interaction_snapshot().key_context().input_active

    def _current_terminal_size(self) -> Size:
        app = get_app_or_none()
        if app is None:
            return Size(80, 24)
        size = app.output.get_size()
        return Size(width=max(size.columns, 1), height=max(size.rows, 1))

    def _current_width(self) -> int:
        return max(self._current_terminal_size().width, 1)

    def _dock_chrome_height(self) -> int:
        return len(self.model._input_chrome_lines(self._current_width()))

    def _input_window_height(self) -> int:
        text = self._input_buffer.text or ""
        return max(min(text.count("\n") + 1, 6), 1)

    def _footer_height(self) -> int:
        return max(len(self.model._legacy_footer_lines(self._current_width())), 1)

    def _scene_available_height(self) -> int:
        terminal = self._current_terminal_size()
        dock_height = self._dock_chrome_height() + self._input_window_height() + self._footer_height()
        return max(terminal.height - dock_height, 1)

    def _scene_natural_height(self) -> int:
        width = self._current_width()
        bundle = self.model._widget_bundle(
            viewport=Size(width=width, height=self._scene_available_height()),
            animated_cursor=False,
            include_docks=False,
        )
        line_count = 0
        for widgets in (bundle.body, bundle.panel, bundle.overlay, bundle.modal):
            for widget in widgets:
                line_count += len(self._scene_presenter.present(widget, width=width))
        return max(line_count, 1)

    def _scene_window_height(self) -> int:
        return max(min(self._scene_natural_height(), self._scene_available_height()), 1)

    def _scene_viewport(self) -> Size:
        terminal = self._current_terminal_size()
        return Size(width=terminal.width, height=self._scene_window_height())

    def _render_scene_text(self):
        return self.model.render_formatted_without_docks(self._scene_viewport())

    def _render_dock_chrome_text(self):
        return self.model._flatten_formatted_lines(
            self.model._input_chrome_lines(self._current_width())
        )

    def _render_footer_text(self):
        return self.model._flatten_formatted_lines(
            self.model._legacy_footer_lines(self._current_width())
        )

    def _render_input_prefix(self):
        runtime = self.model._runtime_for(self.model.current_session_id).snapshot()
        if runtime.mode == SessionMode.SHELL:
            return [("bold fg:#f0c040", f"{PROMPT_SYMBOL_SHELL} ")]
        return [(self.model._legacy_prompt_symbol_style(), f"{PROMPT_SYMBOL} ")]

    def _on_buffer_text_changed(self, _buffer: Buffer) -> None:
        if self._buffer_syncing:
            return
        input_state = self.model._interaction_snapshot().input_state
        current_text = input_state.text if input_state is not None else ""
        if current_text == self._input_buffer.text:
            return
        self.model._set_input_text(self._input_buffer.text)
        self._sync_focus()
        app = get_app_or_none()
        if app is not None and not app.is_done:
            app.invalidate()

    def _sync_buffer_from_model(self) -> None:
        input_state = self.model._interaction_snapshot().input_state
        target_text = input_state.text if input_state is not None else ""
        if self._input_buffer.text == target_text:
            return
        self._buffer_syncing = True
        try:
            self._input_buffer.set_document(
                Document(text=target_text, cursor_position=len(target_text)),
                bypass_readonly=True,
            )
        finally:
            self._buffer_syncing = False

    def _sync_focus(self) -> None:
        app = get_app_or_none() or self._application
        if app is None:
            return
        target = self._input_window if self._input_active() else self._scene_window
        current = app.layout.current_window
        if current is not target:
            app.layout.focus(target)

    async def _poll_backend(self) -> None:
        if self._backend is None:
            return
        while not self.model.exit_requested and not self._application.is_done:
            await self._sync_backend_snapshot()
            self._sync_buffer_from_model()
            self._sync_focus()
            self._application.invalidate()
            await asyncio.sleep(0.2)

    def _schedule_backend_submit(self, text: str) -> None:
        if self._backend is None:
            return
        asyncio.create_task(self._submit_to_backend(text))

    def _schedule_new_session(self) -> None:
        if self._backend is None:
            return
        asyncio.create_task(self._create_new_session())

    def _schedule_resume_session(self, session_id: str) -> None:
        if self._backend is None:
            return
        asyncio.create_task(self._resume_session(session_id))

    async def _submit_to_backend(self, text: str) -> None:
        if self._backend is None:
            return
        try:
            await self._backend.submit_text(text)
            await self._sync_backend_snapshot(refresh_sessions=True)
        except Exception as exc:
            self.model._append_system(f"backend error: {type(exc).__name__}: {exc}")
        finally:
            self._application.invalidate()

    async def _create_new_session(self) -> None:
        if self._backend is None:
            return
        try:
            session_id = await self._backend.create_new_session()
            self.model.rebind_primary_session(session_id)
            await self._refresh_recent_sessions()
            await self._sync_backend_snapshot()
        except Exception as exc:
            self.model._append_system(f"new session failed: {type(exc).__name__}: {exc}")
        finally:
            self._application.invalidate()

    async def _resume_session(self, session_id: str) -> None:
        if self._backend is None:
            return
        try:
            resolved_id = await self._backend.switch_session(session_id)
            self.model.rebind_primary_session(resolved_id)
            await self._refresh_recent_sessions()
            await self._sync_backend_snapshot()
        except Exception as exc:
            self.model._append_system(f"resume failed: {type(exc).__name__}: {exc}")
        finally:
            self._application.invalidate()

    async def _refresh_recent_sessions(self) -> None:
        if self._backend is None:
            return
        self.model.set_recent_sessions(await self._backend.list_recent_sessions())

    def _schedule_mcp_refresh(self) -> None:
        asyncio.create_task(self._refresh_mcp_snapshot())

    def _schedule_mcp_action(self, action: str, server_name: str) -> None:
        asyncio.create_task(self._run_mcp_action(action, server_name))

    async def _refresh_mcp_snapshot(self) -> None:
        try:
            await self._sync_mcp_snapshot()
        except Exception as exc:
            self.model._append_system(f"mcp refresh failed: {type(exc).__name__}: {exc}")
        finally:
            self._application.invalidate()

    async def _run_mcp_action(self, action: str, server_name: str) -> None:
        try:
            if action == "reconnect":
                message = await McpPanelActions.reconnect(server_name)
            elif action == "enable":
                message = await McpPanelActions.set_enabled(server_name, True)
            elif action == "disable":
                message = await McpPanelActions.set_enabled(server_name, False)
            else:
                self.model._append_system(f"unknown mcp action: {action}")
                return
            self.model._append_system(message)
            await self._sync_mcp_snapshot()
        except Exception as exc:
            self.model._append_system(f"mcp action failed: {type(exc).__name__}: {exc}")
        finally:
            self._application.invalidate()

    async def _sync_mcp_snapshot(self) -> None:
        self.model.apply_mcp_snapshot(await build_mcp_snapshot())

    async def _sync_backend_snapshot(self, *, refresh_sessions: bool = False) -> None:
        if self._backend is None:
            return
        snapshot = await self._backend.snapshot()
        if snapshot.session_id is not None and snapshot.session_id != self.model.session_id:
            self.model.rebind_primary_session(snapshot.session_id)
        self.model.apply_backend_snapshot(snapshot)
        if refresh_sessions:
            await self._refresh_recent_sessions()


async def _run_new_ui(session_id: str | None = None) -> None:
    await storage_db.init()
    await instance_bootstrap_foreground()
    runtime_init_task = asyncio.create_task(instance_bootstrap_background())
    backend = AppSessionRuntimeHost(session_id=session_id)
    resolved_session_id = await backend.initialize()
    app = NewUiTerminalApp(
        model=NewUiAppModel(session_id=resolved_session_id or "solo-session"),
        backend=backend,
    )
    try:
        await app.run_async()
    finally:
        CronSchedulerManager.stop_all()
        if runtime_init_task.done():
            with suppress(asyncio.CancelledError, Exception):
                await runtime_init_task
        else:
            runtime_init_task.cancel()
            with suppress(asyncio.CancelledError):
                await runtime_init_task


async def _async_main(session_id: str | None = None) -> None:
    await Instance.provide(".", lambda: _run_new_ui(session_id))


def main(session_id: str | None = None) -> None:
    asyncio.run(_async_main(session_id))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
