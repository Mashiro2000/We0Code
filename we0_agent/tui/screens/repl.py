from __future__ import annotations

import asyncio
from bisect import bisect_right
import json
import os
import re
import shutil
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import sys
import time
from typing import Any, Callable, Literal, NamedTuple, cast
from uuid import uuid4

from loguru import logger
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.auto_suggest import Suggestion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.formatted_text.base import StyleAndTextTuples
from prompt_toolkit.filters import Condition, FilterOrBool
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.application import Application
from prompt_toolkit.clipboard.base import ClipboardData
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.layout.processors import (
    Processor,
    Transformation,
    TransformationInput,
    explode_text_fragments,
    fragment_list_to_text,
)
from prompt_toolkit.mouse_events import MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea

from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeModeChangedPayload,
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.common.domain.entities.tasks import TaskUpdateInput
from we0_agent.common.domain.entities.permission import Reply
from we0_agent.common.domain.entities.permission import (
    PermissionAskedPayload,
    PermissionRepliedPayload,
)
from we0_agent.common.domain.entities.question import (
    QuestionAskedPayload,
    QuestionRejectedPayload,
    QuestionRepliedPayload,
)
from we0_agent.common.settings.models import ProjectSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.common.settings.ui_theme import ThemeSetting
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.background.shell_manager import get_shell_manager
from we0_agent.core.commands import CommandRegistry
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
from we0_agent.core.team.dispatcher import TeamMessageNotification, team_message_dispatcher
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.session import Session
from we0_agent.core.session.task import TaskSession
from we0_agent.core.session.prompt_suggestion import (
    PromptSuggestionState,
    clear_prompt_suggestion,
    get_prompt_suggestion,
    init_prompt_suggestion_enabled,
    mark_prompt_suggestion_accepted,
    mark_prompt_suggestion_shown,
)
from we0_agent.tui.backend import ModelPickerEntry, ReplBackend
from we0_agent.tui.btw_panel import BtwPanel
from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.tui.components.overlay import (
    OverlayChromeFormatter,
    model_picker_body_line_count,
    render_permission_overlay_options_formatted_text,
    render_permission_overlay_preview_formatted_text,
    render_overlay_formatted_text,
    render_model_picker_panel_formatted_text,
    render_prompt_local_picker_formatted_text,
    render_question_overlay_options_formatted_text,
    render_theme_picker_panel_formatted_text,
    theme_picker_body_line_count,
)
_MODEL_PICKER_HINT_GAP_HEIGHT = 1
from we0_agent.tui.components.chrome import (
    FooterPillsFormatter,
    PromptFooterFormatter,
    PromptHelpMenuFormatter,
    prompt_footer_row_count,
    render_prompt_footer_row_left,
    render_prompt_footer_row_right,
    prompt_footer_row_right_width,
    render_queued_commands,
)
from we0_agent.tui.components.session_tasks import SpinnerTaskFormatter, TeammateTreeFormatter
from we0_agent.tui.components.sidebar import (
    TaskSidebarFormatter,
    render_sidebar_formatted_text,
)
from we0_agent.tui.fullscreen import (
    FullscreenCapability,
    FullscreenCapabilityResolver,
    PromptToolkitOutputFactory,
)
from we0_agent.tui.input_modes import PromptInputModeCodec
from we0_agent.tui.task_preview_status import TaskPreviewStatusFormatter
from we0_agent.tui.components.message_surface import (
    BusyTranscriptFormatter,
    BusySpinnerAnimationFormatter,
    TranscriptChromeFormatter,
    displayed_message_blocks,
    render_prompt_logo_formatted_text,
    render_message_surface_formatted_text,
    render_message_surface_search_text,
    render_message_surface_with_cursor,
)
from we0_agent.tui.components.message_surface_lines import TranscriptBlockBuilder
from we0_agent.tui.repl_controllers import (
    ReplComposerController,
    ReplOverlayController,
    ReplSurfaceController,
)
from we0_agent.tui.spinner_verbs import spinner_verb_for_started_at
from we0_agent.tui.teammate_colors import resolve_teammate_display_color
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import resolve_teammate_color
from we0_agent.tui.team_message_notice import TeamMessageNoticeFormatter
from we0_agent.tui.prompt_history import PromptHistoryStore
from we0_agent.tui.repl_keybindings import ReplKeyBindingsFactory
from we0_agent.tui.repl_layout import ReplLayoutFactory, ReplStyleFactory
from we0_agent.tui.models import (
    OverlayItem,
    PendingImageAttachment,
    PendingPastedTextAttachment,
    PermissionModeLabel,
    PromptDockLayoutState,
    PromptLocalPickerLayoutState,
    PermissionDialogOption,
    QueuedCommandPreview,
    ReplViewState,
    SessionTaskPreviewItem,
    SurfaceName,
    TranscriptBlock,
)
from we0_agent.tui.viewport_lines import FixedWindowViewport
from we0_agent.tui.runtime import BackendSnapshot, TuiBackendAdapter
from we0_agent.tui.screen_route import ScreenRoute
from we0_agent.tui.screen import TuiScreen
from we0_agent.tui.clipboard import (
    ClipboardDependencyError,
    ImagePayload,
    read_clipboard_image,
    read_image_file,
    split_pasted_paths,
)
from we0_agent.tui.components.suggestions import SuggestionFormatter
from we0_agent.tui.image_refs import InlineImageReference, InlineImageReferenceCodec
from we0_agent.tui.pasted_text_refs import PastedTextReference, PastedTextReferenceCodec
from we0_agent.tui.keyboard import KeyEvent as UiKeyEvent
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.config_panel import ConfigPanel, ConfigPanelController
from we0_agent.tui.mcp_panel import McpPanel, McpPanelController
from we0_agent.tui.prompt_question_panel import PromptQuestionPanel
from we0_agent.tui.provider_panel import ProviderPanel, ProviderPanelController
from we0_agent.tui.rewind_panel import RewindPanel, RewindPanelController
from we0_agent.tui.resume_panel import ResumePanel, ResumePanelController
from we0_agent.tui.status_panel import (
    StatusPanel,
    StatusPanelController,
    build_status_panel_snapshot,
)
from we0_agent.tui.teams_panel import TeamsPanel, TeamsPanelAction, TeamsPanelController
from we0_agent.tui.tasks.actions import TaskActions
from we0_agent.tui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.tui.tasks.render import TaskPanelFormatter
from we0_agent.tui.prompt import (
    PromptMode,
    PromptStatus,
    UserInput,
    get_current_model_label,
    get_current_prompt_indicator,
    get_thinking_stream_enabled,
    prompt_status_runtime_permissions,
    set_current_model_label,
    set_current_prompt_indicator,
    set_thinking_stream_enabled,
)
from we0_agent.tui.slash import (
    RewindChoice,
    RewindRequest,
    apply_rewind_request,
    list_rewind_choices,
    parse_slash_command_call,
)


class SpinnerFrameSequence:
    @staticmethod
    def frames() -> tuple[str, ...]:
        if os.environ.get("TERM") == "xterm-ghostty":
            base = ("·", "✢", "✳", "✶", "✻", "*")
        elif sys.platform == "darwin":
            base = ("·", "✢", "✳", "✶", "✻", "✽")
        else:
            base = ("·", "✢", "*", "✶", "✻", "✽")
        return (*base, *tuple(reversed(base)))


@dataclass(frozen=True, slots=True)
class _PromptBusyState:
    visible: bool = False
    followups_visible: bool = False
    started_at: float | None = None
    message: str = ""
    interrupt_target: tuple[str, str] | None = None
    task_items: tuple[SessionTaskPreviewItem, ...] = ()
    tip: str = ""


def _team_mode_label(mode: str) -> str:
    normalized = (mode or "").strip()
    return {
        "acceptEdits": "Accept edits",
        "plan": "Plan mode",
        "bypassPermissions": "Bypass permissions",
        "default": "Default",
    }.get(normalized, normalized or "Default")


_ULTRATHINK_INPUT_RE = re.compile(r"\bultrathink\b", re.IGNORECASE)
_SLASH_COMMAND_INPUT_RE = re.compile(r"(^|[\s])(\/[a-zA-Z][a-zA-Z0-9:\-_]*)")
_TEAM_MEMBER_MENTION_INPUT_RE = re.compile(r"(^|\s)@([\w-]+)")
_DIRECT_TEAM_MESSAGE_RE = re.compile(r"^@([\w-]+)\s+(.+)$", re.DOTALL)


class DirectTeammateMessage(NamedTuple):
    recipient_name: str
    message: str


class ComposerInlineReferenceProcessor(Processor):
    def __init__(self, image_ids_getter, pasted_text_ids_getter, team_member_colors_getter=None) -> None:
        self._image_ids_getter = image_ids_getter
        self._pasted_text_ids_getter = pasted_text_ids_getter
        self._team_member_colors_getter = team_member_colors_getter or (lambda: {})

    def apply_transformation(
        self,
        transformation_input: TransformationInput,
    ) -> Transformation:
        _buffer_control, document, lineno, source_to_display, fragments, _width, _height = (
            transformation_input.unpack()
        )
        line_text = fragment_list_to_text(fragments)
        cursor_column = (
            source_to_display(document.cursor_position_col)
            if document.cursor_position_row == lineno
            else None
        )
        if not line_text:
            if cursor_column == 0:
                return Transformation([("class:composer.visual_cursor", " ")])
            return Transformation(fragments)
        exploded = explode_text_fragments(fragments)
        self._apply_ultrathink_style(
            exploded=exploded,
            line_text=line_text,
        )
        self._apply_slash_command_style(
            exploded=exploded,
            line_text=line_text,
        )
        self._apply_team_member_mention_style(
            exploded=exploded,
            line_text=line_text,
            team_member_colors=self._team_member_colors_getter(),
        )
        valid_image_ids = set(self._image_ids_getter())
        valid_pasted_text_ids = set(self._pasted_text_ids_getter())
        if not valid_image_ids and not valid_pasted_text_ids:
            if cursor_column is not None:
                self._apply_visual_cursor(
                    exploded=exploded,
                    cursor_column=cursor_column,
                    line_text=line_text,
                )
                return Transformation(exploded)
            return Transformation(fragments)
        for reference in InlineImageReferenceCodec.parse(line_text):
            if reference.id not in valid_image_ids:
                continue
            self._apply_ref_style(
                exploded=exploded,
                line_text=line_text,
                reference_start=reference.start,
                reference_end=reference.end,
                selected=cursor_column == reference.start,
                base_style="composer.image_ref",
            )
        for reference in PastedTextReferenceCodec.parse(line_text):
            if reference.id not in valid_pasted_text_ids:
                continue
            self._apply_ref_style(
                exploded=exploded,
                line_text=line_text,
                reference_start=reference.start,
                reference_end=reference.end,
                selected=cursor_column == reference.start,
                base_style="composer.pasted_ref",
            )
        if cursor_column is not None:
            self._apply_visual_cursor(
                exploded=exploded,
                cursor_column=cursor_column,
                line_text=line_text,
            )
        return Transformation(exploded)

    @staticmethod
    def _apply_ultrathink_style(
        *,
        exploded,
        line_text: str,
    ) -> None:
        palette = TuiThemeCatalog.palette()
        rainbow_colors = (
            palette.rainbow_red,
            palette.rainbow_orange,
            palette.rainbow_yellow,
            palette.rainbow_green,
            palette.rainbow_blue,
            palette.rainbow_indigo,
            palette.rainbow_violet,
        )
        for match in _ULTRATHINK_INPUT_RE.finditer(line_text):
            for offset, index in enumerate(range(match.start(), match.end())):
                old_style, text, *_rest = exploded[index]
                color = rainbow_colors[offset % len(rainbow_colors)]
                exploded[index] = (old_style + f" fg:{color}", text)

    @staticmethod
    def _apply_slash_command_style(
        *,
        exploded,
        line_text: str,
    ) -> None:
        for match in _SLASH_COMMAND_INPUT_RE.finditer(line_text):
            leading = match.group(1) or ""
            command = match.group(2) or ""
            if not command:
                continue
            start = match.start() + len(leading)
            end = start + len(command)
            for index in range(start, end):
                old_style, text, *_rest = exploded[index]
                exploded[index] = (old_style + " class:composer.slash_command", text)

    @staticmethod
    def _apply_team_member_mention_style(
        *,
        exploded,
        line_text: str,
        team_member_colors: dict[str, str],
    ) -> None:
        if not team_member_colors:
            return
        for match in _TEAM_MEMBER_MENTION_INPUT_RE.finditer(line_text):
            leading = match.group(1) or ""
            name = match.group(2) or ""
            color = team_member_colors.get(name)
            if not color:
                continue
            full_match = (match.group(0) or "").lstrip()
            start = match.start() + len(leading)
            end = start + len(full_match)
            for index in range(start, min(end, len(exploded))):
                old_style, text, *_rest = exploded[index]
                exploded[index] = (old_style + f" fg:{color}", text)

    @staticmethod
    def _apply_ref_style(
        *,
        exploded,
        line_text: str,
        reference_start: int,
        reference_end: int,
        selected: bool,
        base_style: str,
    ) -> None:
        for index in range(reference_start, reference_end):
            old_style, text, *_rest = exploded[index]
            exploded[index] = (old_style + f" class:{base_style}", text)
        if not selected:
            return
        style_start = reference_start + 1 if line_text[reference_start:reference_start + 1] == "[" else reference_start
        style_end = reference_end - 1 if line_text[max(reference_end - 1, 0):reference_end] == "]" else reference_end
        for index in range(style_start, style_end):
            old_style, text, *_rest = exploded[index]
            exploded[index] = (old_style + f" class:{base_style}.selected", text)

    @staticmethod
    def _apply_visual_cursor(
        *,
        exploded,
        cursor_column: int,
        line_text: str,
    ) -> None:
        if cursor_column < 0:
            return
        if cursor_column >= len(exploded):
            exploded.append(("class:composer.visual_cursor", " "))
            return
        old_style, text, *_rest = exploded[cursor_column]
        rendered = text or " "
        exploded[cursor_column] = (old_style + " class:composer.visual_cursor", rendered)


class ScrollableFormattedTextControl(FormattedTextControl):
    def __init__(
            self,
            text,
            *,
            on_scroll_up,
            on_scroll_down,
            on_click=None,
            focusable: FilterOrBool = True,
            show_cursor: bool = False,
            key_bindings=None,
    ) -> None:
        super().__init__(
            text,
            focusable=focusable,
            show_cursor=show_cursor,
            key_bindings=key_bindings,
        )
        self._on_scroll_up = on_scroll_up
        self._on_scroll_down = on_scroll_down
        self._on_click = on_click

    def mouse_handler(self, mouse_event: MouseEvent):
        if mouse_event.event_type == MouseEventType.MOUSE_UP and self._on_click is not None:
            handled = self._on_click(mouse_event)
            if handled:
                app = get_app_or_none()
                if app is not None:
                    app.invalidate()
                return None
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            handled = self._on_scroll_up()
            if handled:
                return None
            return NotImplemented
        if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            handled = self._on_scroll_down()
            if handled:
                return None
            return NotImplemented
        return super().mouse_handler(mouse_event)


class ClickableFormattedTextControl(FormattedTextControl):
    def __init__(
            self,
            text,
            *,
            on_click,
            focusable: FilterOrBool = True,
            show_cursor: bool = False,
            key_bindings=None,
    ) -> None:
        super().__init__(
            text,
            focusable=focusable,
            show_cursor=show_cursor,
            key_bindings=key_bindings,
        )
        self._on_click = on_click

    def mouse_handler(self, mouse_event: MouseEvent):
        if mouse_event.event_type == MouseEventType.MOUSE_UP:
            handled = self._on_click()
            if handled:
                app = get_app_or_none()
                if app is not None:
                    app.invalidate()
                return None
        return super().mouse_handler(mouse_event)


class PassiveScrollWindow(Window):
    """A display-only window that preserves explicit scroll state across renders."""

    class _WrappedLineLayout(NamedTuple):
        line_heights: tuple[int, ...]
        prefix_heights: tuple[int, ...]
        total_visual_lines: int

    class _WrappedScrollMetrics(NamedTuple):
        line_heights: tuple[int, ...]
        prefix_heights: tuple[int, ...]
        visual_offset: int
        max_visual_offset: int

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._wrapped_layout_cache_key: tuple[int, int, int] | None = None
        self._wrapped_layout_cache_value: PassiveScrollWindow._WrappedLineLayout | None = None

    @staticmethod
    def _wrapped_line_layout_from_line_heights(
            line_heights: tuple[int, ...],
    ) -> _WrappedLineLayout:
        prefix = [0]
        running_total = 0
        for line_height in line_heights:
            running_total += line_height
            prefix.append(running_total)
        return PassiveScrollWindow._WrappedLineLayout(
            line_heights=line_heights,
            prefix_heights=tuple(prefix),
            total_visual_lines=running_total,
        )

    @staticmethod
    def _compute_wrapped_line_layout(
            ui_content,
            *,
            width: int,
            get_line_prefix,
    ) -> _WrappedLineLayout:
        if ui_content.line_count <= 0 or width <= 0:
            return PassiveScrollWindow._WrappedLineLayout(
                line_heights=(),
                prefix_heights=(0,),
                total_visual_lines=0,
            )
        line_heights = tuple(
            max(ui_content.get_height_for_line(lineno, width, get_line_prefix), 1)
            for lineno in range(ui_content.line_count)
        )
        return PassiveScrollWindow._wrapped_line_layout_from_line_heights(line_heights)

    def _cached_wrapped_line_layout(
            self,
            ui_content,
            *,
            width: int,
    ) -> _WrappedLineLayout:
        cache_key = (id(ui_content), int(ui_content.line_count), int(width))
        if self._wrapped_layout_cache_key == cache_key and self._wrapped_layout_cache_value is not None:
            return self._wrapped_layout_cache_value
        layout = PassiveScrollWindow._compute_wrapped_line_layout(
            ui_content,
            width=width,
            get_line_prefix=self.get_line_prefix,
        )
        self._wrapped_layout_cache_key = cache_key
        self._wrapped_layout_cache_value = layout
        return layout

    @staticmethod
    def _wrapped_visual_offset(
            line_heights: tuple[int, ...],
            *,
            vertical_scroll: int,
            vertical_scroll_2: int,
            prefix_heights: tuple[int, ...] | None = None,
    ) -> int:
        if not line_heights:
            return 0
        prefix = (
            prefix_heights
            if prefix_heights is not None and len(prefix_heights) == len(line_heights) + 1
            else PassiveScrollWindow._wrapped_line_layout_from_line_heights(line_heights).prefix_heights
        )
        line_index = int(vertical_scroll)
        if line_index <= 0:
            line_index = 0
        elif line_index >= len(line_heights):
            return prefix[-1] + max(0, int(vertical_scroll_2))
        intra_line_offset = max(0, int(vertical_scroll_2))
        return prefix[line_index] + min(
            intra_line_offset,
            max(line_heights[line_index] - 1, 0),
        )

    @staticmethod
    def _wrapped_position_for_visual_offset(
            line_heights: tuple[int, ...],
            *,
            visual_offset: int,
            prefix_heights: tuple[int, ...] | None = None,
    ) -> tuple[int, int]:
        if not line_heights:
            return (0, 0)
        prefix = (
            prefix_heights
            if prefix_heights is not None and len(prefix_heights) == len(line_heights) + 1
            else PassiveScrollWindow._wrapped_line_layout_from_line_heights(line_heights).prefix_heights
        )
        offset = max(0, int(visual_offset))
        line_index = bisect_right(prefix, offset) - 1
        if line_index < 0:
            line_index = 0
        if line_index >= len(line_heights):
            line_index = len(line_heights) - 1
        line_start_offset = prefix[line_index]
        intra_line_offset = offset - line_start_offset
        if intra_line_offset >= line_heights[line_index]:
            intra_line_offset = max(line_heights[line_index] - 1, 0)
        return (line_index, intra_line_offset)

    @staticmethod
    def _wrapped_scroll_metrics_from_line_heights(
            line_heights: tuple[int, ...],
            *,
            window_height: int,
            vertical_scroll: int,
            vertical_scroll_2: int,
    ) -> _WrappedScrollMetrics:
        line_layout = PassiveScrollWindow._wrapped_line_layout_from_line_heights(line_heights)
        return PassiveScrollWindow._wrapped_scroll_metrics_from_line_layout(
            line_layout,
            window_height=window_height,
            vertical_scroll=vertical_scroll,
            vertical_scroll_2=vertical_scroll_2,
        )

    @staticmethod
    def _wrapped_scroll_metrics_from_line_layout(
            line_layout: _WrappedLineLayout,
            *,
            window_height: int,
            vertical_scroll: int,
            vertical_scroll_2: int,
    ) -> _WrappedScrollMetrics:
        line_heights = line_layout.line_heights
        if not line_heights:
            return PassiveScrollWindow._WrappedScrollMetrics(
                line_heights=(),
                prefix_heights=(0,),
                visual_offset=0,
                max_visual_offset=0,
            )
        total_visual_lines = line_layout.total_visual_lines
        max_visual_offset = max(total_visual_lines - max(window_height, 1), 0)
        visual_offset = PassiveScrollWindow._wrapped_visual_offset(
            line_heights,
            vertical_scroll=vertical_scroll,
            vertical_scroll_2=vertical_scroll_2,
            prefix_heights=line_layout.prefix_heights,
        )
        return PassiveScrollWindow._WrappedScrollMetrics(
            line_heights=line_heights,
            prefix_heights=line_layout.prefix_heights,
            visual_offset=max(0, min(visual_offset, max_visual_offset)),
            max_visual_offset=max_visual_offset,
        )

    @staticmethod
    def wrapped_scroll_metrics(
            window: Window,
            *,
            ui_content,
            width: int,
            height: int,
    ) -> _WrappedScrollMetrics:
        if isinstance(window, PassiveScrollWindow):
            line_layout = window._cached_wrapped_line_layout(
                ui_content,
                width=width,
            )
        else:
            line_layout = PassiveScrollWindow._compute_wrapped_line_layout(
                ui_content,
                width=width,
                get_line_prefix=window.get_line_prefix,
            )
        return PassiveScrollWindow._wrapped_scroll_metrics_from_line_layout(
            line_layout,
            window_height=height,
            vertical_scroll=window.vertical_scroll,
            vertical_scroll_2=window.vertical_scroll_2,
        )

    def _scroll(self, ui_content, width: int, height: int) -> None:
        if ui_content.line_count <= 0:
            self.vertical_scroll = 0
            self.horizontal_scroll = 0
            self.vertical_scroll_2 = 0
            return

        if self.wrap_lines():
            self.horizontal_scroll = 0

            if width <= 0:
                self.vertical_scroll = 0
                self.vertical_scroll_2 = 0
                return

            if self.get_vertical_scroll is not None:
                self.vertical_scroll = self.get_vertical_scroll(self)
                assert isinstance(self.vertical_scroll, int)

            metrics = PassiveScrollWindow.wrapped_scroll_metrics(
                self,
                ui_content=ui_content,
                width=width,
                height=height,
            )
            self.vertical_scroll, self.vertical_scroll_2 = (
                PassiveScrollWindow._wrapped_position_for_visual_offset(
                    metrics.line_heights,
                    visual_offset=metrics.visual_offset,
                    prefix_heights=metrics.prefix_heights,
                )
            )
            return

        self.vertical_scroll_2 = 0
        if self.get_vertical_scroll is not None:
            self.vertical_scroll = self.get_vertical_scroll(self)
            assert isinstance(self.vertical_scroll, int)
        self.vertical_scroll = max(0, min(self.vertical_scroll, max(ui_content.line_count - height, 0)))

        if self.get_horizontal_scroll is not None:
            self.horizontal_scroll = self.get_horizontal_scroll(self)
            assert isinstance(self.horizontal_scroll, int)
        self.horizontal_scroll = max(0, self.horizontal_scroll)


class ReplScreen(TuiScreen):
    """Surface-faithful REPL shell for the new TUI module."""

    name = "repl"
    _SPINNER_FRAMES = SpinnerFrameSequence.frames()
    _PROMPT_BUSY_TIP = "Send messages to We0 while it works to steer it in real-time"
    _BOTTOM_INSET = 2
    _COMPOSER_MODE_WIDTH = 2
    _COMPOSER_ROW_GAP = 0
    _EXIT_DOUBLE_PRESS_WINDOW_SECONDS = 0.8
    _KILL_AGENTS_CONFIRM_WINDOW_SECONDS = 3.0
    _PROMPT_SUPPRESSION_SECONDS = 1.5
    _KILL_AGENTS_CONFIRM_MESSAGE = "Press Ctrl-X Ctrl-K again to stop background agents"
    _ESCAPE_SEQUENCE_TIMEOUT_SECONDS = 0.25
    _ESCAPE_TERMINAL_TIMEOUT_SECONDS = 0.05
    _SPINNER_ANIMATION_INTERVAL_SECONDS = 0.12
    _SPINNER_FRAME_STEP_SECONDS = 0.12
    _BUSY_POLL_INTERVAL_SECONDS = 0.25
    _IDLE_POLL_INTERVAL_SECONDS = 0.5
    _SCROLL_REDRAW_SUPPRESSION_SECONDS = 0.25
    _SCROLL_DRAIN_INTERVAL_SECONDS = 0.016
    _SCROLL_DRAIN_STEP_CAP = 6
    _FOOTER_TRANSIENT_MESSAGE_SECONDS = 2.0
    _PROMPT_NOTICE_TRANSIENT_MESSAGE_SECONDS = 2.0
    _OPTIMISTIC_SUBMIT_GRACE_SECONDS = 2.0
    _COMPOSER_TARGET_BADGE_MAX_WIDTH = 20
    _PROMPT_NOTICE_MAX_WIDTH = 48
    _STICKY_PROMPT_VISIBILITY_HEADROOM = 2
    _ACTIVE_PANEL_TRANSCRIPT_PEEK = 3
    _PROMPT_MODE_SUFFIX = " "
    _PASTE_THRESHOLD = 800
    # CC upstream currently ships SessionBackgroundHint behind a disabled gate
    # (`isEnvTruthy("false")`), so prompt-mode fullscreen should not invent a
    # local session-background flow until the runtime can support it safely.
    _SESSION_BACKGROUNDING_ENABLED = False

    class _ScrollInfo(NamedTuple):
        start_line: int
        end_line: int
        total_lines: int
        window_height: int
        at_bottom: bool

    class _WindowBounds(NamedTuple):
        left: int
        top: int
        width: int
        height: int

    class _FooterTeammateEntry(NamedTuple):
        label: str
        session_id: str

    def __init__(
        self,
        *,
        session_id: str | None = None,
        history_store: PromptHistoryStore | None = None,
        load_history: bool = False,
    ) -> None:
        self._backend: ReplBackend = TuiBackendAdapter(session_id=session_id)
        self._state = ReplViewState()
        self._state.show_message_surface_intro = True
        size = shutil.get_terminal_size((120, 40))
        self._last_terminal_size: tuple[int, int] | None = (size.columns, size.lines)
        self._sync_sidebar_item_limit()
        self._fullscreen_capability: FullscreenCapability = (
            FullscreenCapabilityResolver.resolve()
        )
        self._state.footer_features.tmux_control_mode = (
            self._fullscreen_capability.tmux_control_mode
        )
        self._application_output = PromptToolkitOutputFactory.create(
            self._fullscreen_capability
        )
        self._application: Application[None] | None = None
        self._last_snapshot: BackendSnapshot | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._spinner_animation_task: asyncio.Task[None] | None = None
        self._active_turn_task: asyncio.Task[None] | None = None
        self._submit_task: asyncio.Task[None] | None = None
        self._bus_unsubs: list[Callable[[], None]] = []
        self._bus_refresh_task: asyncio.Task[None] | None = None
        self._btw_task: asyncio.Task[None] | None = None
        self._btw_animation_task: asyncio.Task[None] | None = None
        self._btw_abort: asyncio.Event | None = None
        self._pending_route: ScreenRoute | None = None
        self._model_picker_entries: list[ModelPickerEntry] = []
        self._model_picker_current_value = ""
        self._rewind_choices: list[RewindChoice] = []
        self._rewind_current_message_id: str | None = None
        self._rewind_pending_choice: RewindChoice | None = None
        self._pending_prompt_local_overlay_kind = ""
        self._pending_escape_at: float | None = None
        self._pending_escape_invalidate_task: asyncio.Task[None] | None = None
        self._pending_kill_agents_at: float | None = None
        self._kill_agents_confirm_task: asyncio.Task[None] | None = None
        self._footer_message_task: asyncio.Task[None] | None = None
        self._footer_message_deadline: float | None = None
        self._prompt_notice_task: asyncio.Task[None] | None = None
        self._prompt_notice_deadline: float | None = None
        self._prompt_notice_text = ""
        self._prompt_notice_error = False
        self._ctrl_c_exit_armed_until: float | None = None
        self._scroll_redraw_suppressed_until: float | None = None
        self._resize_redraw_suppressed_until: float | None = None
        self._pending_transcript_scroll_delta = 0
        self._pending_sidebar_scroll_delta = 0
        self._scroll_drain_task: asyncio.Task[None] | None = None
        self._optimistic_submitted_block: TranscriptBlock | None = None
        self._optimistic_submit_deadline: float | None = None
        self._optimistic_submit_started_at_monotonic: float | None = None
        self._local_command_feedback_session_id = ""
        self._prompt_activity_latched_tasks: tuple[SessionTaskPreviewItem, ...] = ()
        self._exited_session_id: str | None = None
        self._next_pending_image_id = 1
        self._next_pending_pasted_text_id = 1
        self._last_composer_text = ""
        self._last_composer_cursor = 0
        self._suppress_composer_text_normalization = False
        self._suppress_search_field_change = False
        self._message_surface_follow_tail = True
        shared_history = InMemoryHistory()
        self._composer_histories = {
            PromptMode.AGENT: shared_history,
            PromptMode.SHELL: shared_history,
        }
        history_enabled = load_history or history_store is not None
        self._prompt_history_store = history_store or PromptHistoryStore(enabled=history_enabled)
        if history_enabled:
            self._hydrate_prompt_histories(self._prompt_history_store.load_entries())
        self._composer_history_indexes = {
            PromptMode.AGENT: None,
            PromptMode.SHELL: None,
        }
        self._composer_history_pending_text = {
            PromptMode.AGENT: "",
            PromptMode.SHELL: "",
        }
        self._composer_history_pending_mode = PromptMode.AGENT
        self._preserve_history_navigation_state = False
        self._active_prompt_mode = PromptMode.AGENT
        self._entry_follow_tail_pending = bool(load_history or session_id)
        self._plan_context_active = False
        self._session_agent_synced = False
        self._last_session_agent: str | None = None
        self._prompt_status_sync_session_id = ""
        self._pending_prompt_status: PromptStatus | None = None
        self._pending_status_agent: str | None = None
        self._pending_outbound_agent: str | None = None
        self._viewed_teammate_mode_overrides: dict[str, str] = {}
        self._config_panel_controller = ConfigPanelController()
        self._config_panel_toast_text = ""
        self._config_panel = ConfigPanel(
            self._config_panel_controller,
            notify=self._notify_config_panel,
            apply_runtime_preferences=self._apply_saved_config_runtime_preferences,
        )
        self._status_panel_controller = StatusPanelController()
        self._status_panel = StatusPanel(self._status_panel_controller)
        self._mcp_panel_controller = McpPanelController()
        self._mcp_panel_toast_text = ""
        self._mcp_panel = McpPanel(
            self._mcp_panel_controller,
            notify=self._notify_mcp_panel,
        )
        self._provider_panel_controller = ProviderPanelController()
        self._provider_panel_toast_text = ""
        self._provider_panel = ProviderPanel(
            self._provider_panel_controller,
            notify=self._notify_provider_panel,
            request_refresh=self._request_provider_panel_refresh,
        )
        self._resume_panel_controller = ResumePanelController()
        self._resume_panel_toast_text = ""
        self._resume_panel = ResumePanel(
            self._resume_panel_controller,
            current_directory=os.getcwd(),
            notify=self._notify_resume_panel,
        )
        self._rewind_panel_controller = RewindPanelController()
        self._rewind_panel_toast_text = ""
        self._rewind_panel = RewindPanel(
            self._rewind_panel_controller,
            notify=self._notify_rewind_panel,
        )
        self._tasks_panel_open = False
        self._teams_panel_controller = TeamsPanelController()
        self._teams_panel_toast_text = ""
        self._teams_panel = TeamsPanel(
            self._teams_panel_controller,
            notify=self._notify_teams_panel,
        )
        self._prompt_question_panel: PromptQuestionPanel | None = None
        self._question_panel_frame = InputFrameRenderer()
        self._btw_panel = BtwPanel(spinner_frames=self._SPINNER_FRAMES)
        self._task_actions = TaskActions(
            shell_manager_getter=get_shell_manager,
            agent_manager_getter=get_agent_manager,
        )
        self._teammate_tree_cache_key: tuple[Any, ...] | None = None
        self._teammate_tree_cache_value = FormattedText([])
        self._message_surface_cache_key: tuple[Any, ...] | None = None
        self._message_surface_cache_value = FormattedText([])
        self._message_surface_logo_cache_key: tuple[Any, ...] | None = None
        self._message_surface_logo_cache_value = FormattedText([])
        self._message_surface_body_cache_key: tuple[Any, ...] | None = None
        self._message_surface_body_cache_value = FormattedText([])
        self._prompt_activity_cache_key: tuple[Any, ...] | None = None
        self._prompt_activity_cache_value = FormattedText([])
        self._footer_main_cache_key: tuple[Any, ...] | None = None
        self._footer_main_cache_value = FormattedText([])
        self._footer_pills_cache_key: tuple[Any, ...] | None = None
        self._footer_pills_cache_value = FormattedText([])
        self._footer_row_left_cache: dict[tuple[Any, ...], FormattedText] = {}
        self._footer_row_right_cache: dict[tuple[Any, ...], FormattedText] = {}
        self._sidebar_surface_cache_key: tuple[Any, ...] | None = None
        self._sidebar_surface_cache_value = FormattedText([])
        self._model_picker_render_cache_key: tuple[Any, ...] | None = None
        self._model_picker_render_cache_value = FormattedText([])
        self._model_picker_line_count_cache_key: tuple[Any, ...] | None = None
        self._model_picker_line_count_cache_value = 0

        self._message_surface_control = ScrollableFormattedTextControl(
            self._render_message_surface_formatted_text,
            on_scroll_up=lambda: self._scroll_message_surface_lines(-1),
            on_scroll_down=lambda: self._scroll_message_surface_lines(1),
            on_click=self._handle_message_surface_click,
            focusable=False,
            show_cursor=False,
        )
        self._message_surface_window = PassiveScrollWindow(
            content=self._message_surface_control,
            wrap_lines=True,
            always_hide_cursor=True,
            style="class:transcript",
        )
        self._message_surface_header_control = FormattedTextControl(
            self._render_message_surface_header_formatted_text,
            focusable=False,
            show_cursor=False,
        )
        self._message_surface_header_window = Window(
            content=self._message_surface_header_control,
            height=lambda: self._transcript_header_height(),
            dont_extend_height=True,
            wrap_lines=True,
            always_hide_cursor=True,
            char=" ",
            style="class:panel.transcript",
        )
        self._prompt_activity_control = FormattedTextControl(
            self._render_prompt_activity_formatted_text,
            focusable=False,
            show_cursor=False,
        )
        self._prompt_activity_window = Window(
            content=self._prompt_activity_control,
            height=lambda: self._prompt_activity_height(),
            dont_extend_height=True,
            wrap_lines=True,
            always_hide_cursor=True,
            style="class:panel.transcript",
        )
        self._search_field = TextArea(
            text="",
            multiline=False,
            prompt="/ ",
            style="class:search-input",
        )
        self._palette_field = TextArea(
            text="",
            multiline=False,
            prompt="> ",
            style="class:search-input",
        )
        self._overlay_picker_control = ScrollableFormattedTextControl(
            self._render_overlay_picker_formatted_text,
            on_scroll_up=lambda: self._move_overlay_selection(-1),
            on_scroll_down=lambda: self._move_overlay_selection(1),
            on_click=self._handle_overlay_picker_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_picker_text_bindings(),
        )
        self._overlay_body_control = ScrollableFormattedTextControl(
            self._render_overlay_formatted_text,
            on_scroll_up=lambda: self._scroll_overlay_body_lines(-1),
            on_scroll_down=lambda: self._scroll_overlay_body_lines(1),
            on_click=self._handle_overlay_body_surface_click,
            focusable=True,
            show_cursor=False,
        )
        self._overlay_body_window = PassiveScrollWindow(
            content=self._overlay_body_control,
            wrap_lines=True,
            always_hide_cursor=True,
            style="class:overlay.body",
        )
        self._permission_overlay_detail_control = ScrollableFormattedTextControl(
            self._render_permission_overlay_detail_formatted_text,
            on_scroll_up=lambda: self._scroll_permission_overlay_detail_lines(-1),
            on_scroll_down=lambda: self._scroll_permission_overlay_detail_lines(1),
            on_click=self._handle_permission_overlay_detail_surface_click,
            focusable=True,
            show_cursor=False,
        )
        self._permission_overlay_detail_window = PassiveScrollWindow(
            content=self._permission_overlay_detail_control,
            height=Dimension(min=1, max=8),
            dont_extend_height=True,
            wrap_lines=True,
            always_hide_cursor=True,
            style="class:overlay.body",
        )
        self._prompt_footer_main_control = ClickableFormattedTextControl(
            self._render_prompt_footer_main_formatted_text,
            on_click=self._handle_footer_main_click,
            focusable=False,
            show_cursor=False,
        )
        self._prompt_footer_pills_control = ClickableFormattedTextControl(
            self._render_prompt_footer_pills_formatted_text,
            on_click=self._handle_footer_pills_click,
            focusable=False,
            show_cursor=False,
        )
        self._permission_overlay_options_control = ScrollableFormattedTextControl(
            self._render_permission_overlay_options_formatted_text,
            on_scroll_up=lambda: self._move_overlay_selection(-1),
            on_scroll_down=lambda: self._move_overlay_selection(1),
            on_click=self._handle_permission_overlay_surface_click,
            focusable=True,
            show_cursor=False,
        )
        self._question_overlay_options_control = FormattedTextControl(
            self._render_question_overlay_options_formatted_text,
            focusable=True,
            show_cursor=False,
        )
        self._prompt_question_panel_control = ScrollableFormattedTextControl(
            self._render_prompt_question_panel_formatted_text,
            on_scroll_up=lambda: self._dispatch_prompt_question_key(UiKeyEvent.UP),
            on_scroll_down=lambda: self._dispatch_prompt_question_key(UiKeyEvent.DOWN),
            on_click=self._handle_prompt_question_panel_surface_click,
            focusable=True,
            key_bindings=self._build_prompt_question_panel_control_bindings(),
            show_cursor=False,
        )
        self._sidebar_control = ScrollableFormattedTextControl(
            self._render_sidebar_surface_formatted_text,
            on_scroll_up=lambda: self._scroll_sidebar_lines(-1),
            on_scroll_down=lambda: self._scroll_sidebar_lines(1),
            on_click=self._handle_sidebar_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_sidebar_control_bindings(),
        )
        self._sidebar_empty_window = PassiveScrollWindow(
            content=self._sidebar_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:sidebar",
        )
        self._sidebar_window = PassiveScrollWindow(
            content=self._sidebar_control,
            wrap_lines=False,
            always_hide_cursor=True,
            right_margins=[ScrollbarMargin(display_arrows=False)],
            style="class:sidebar",
        )
        self._tasks_panel_control = ScrollableFormattedTextControl(
            self._render_tasks_panel_body_formatted_text,
            on_scroll_up=lambda: self._scroll_sidebar_lines(-1),
            on_scroll_down=lambda: self._scroll_sidebar_lines(1),
            on_click=self._handle_tasks_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._tasks_panel_window = Window(
            content=self._tasks_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._config_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_config_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_config_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._config_panel_window = Window(
            content=self._config_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._status_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_status_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_status_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._status_panel_window = Window(
            content=self._status_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._mcp_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_mcp_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_mcp_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._mcp_panel_window = Window(
            content=self._mcp_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._provider_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_provider_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_provider_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._provider_panel_window = Window(
            content=self._provider_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._resume_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_resume_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_resume_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._resume_panel_window = Window(
            content=self._resume_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._rewind_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_rewind_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_rewind_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._rewind_panel_window = Window(
            content=self._rewind_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._teams_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_teams_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_teams_panel_surface_click,
            focusable=True,
            show_cursor=False,
            key_bindings=self._build_prompt_local_config_panel_text_bindings(),
        )
        self._teams_panel_window = Window(
            content=self._teams_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._btw_panel_control = ScrollableFormattedTextControl(
            lambda: self._render_btw_panel_formatted_text(),
            on_scroll_up=lambda: self._scroll_active_prompt_local_panel(-1),
            on_scroll_down=lambda: self._scroll_active_prompt_local_panel(1),
            on_click=self._handle_btw_panel_surface_click,
            focusable=True,
            show_cursor=False,
        )
        self._btw_panel_window = Window(
            content=self._btw_panel_control,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel.composer",
        )
        self._composer = TextArea(
            text="",
            multiline=True,
            prompt="",
            style="class:composer",
            height=Dimension(min=1, max=6),
            history=self._composer_histories[PromptMode.AGENT],
            scrollbar=False,
            wrap_lines=True,
            input_processors=[
                ComposerInlineReferenceProcessor(
                    self._pending_image_id_set,
                    self._pending_pasted_text_id_set,
                    self._composer_team_member_colors,
                )
            ],
        )
        self._composer.window.always_hide_cursor = Condition(lambda: True)
        self._search_field.buffer.on_text_changed += self._handle_search_change
        self._palette_field.buffer.on_text_changed += self._handle_palette_change
        self._composer.buffer.on_text_changed += self._handle_composer_text_change
        self._composer.buffer.on_cursor_position_changed += self._handle_composer_cursor_change
        self._refresh_composer_state()

    async def run(self) -> None:
        await self._backend.start()
        self._refresh_completer()
        await self._refresh_state()
        self._attach_bus_watchers()
        self._application = self._build_application()
        self._poll_task = asyncio.create_task(self._poll_backend())
        self._spinner_animation_task = asyncio.create_task(self._animate_busy_spinner())
        try:
            await self._application.run_async(pre_run=self._pre_run_application)
        finally:
            self._detach_bus_watchers()
            await self._await_btw_tasks_stopped()
            if self._active_turn_task is not None:
                self._active_turn_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._active_turn_task
            if self._submit_task is not None:
                self._submit_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._submit_task
            if self._bus_refresh_task is not None:
                self._bus_refresh_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._bus_refresh_task
            if self._footer_message_task is not None:
                self._footer_message_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._footer_message_task
            if self._prompt_notice_task is not None:
                self._prompt_notice_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._prompt_notice_task
            if self._poll_task is not None:
                self._poll_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._poll_task
            if self._spinner_animation_task is not None:
                self._spinner_animation_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._spinner_animation_task
            if self._scroll_drain_task is not None:
                self._scroll_drain_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._scroll_drain_task
            self._exited_session_id = self._backend_session_id()
            await self._backend.stop()
        await self._run_follow_up_screen()

    @property
    def exited_session_id(self) -> str | None:
        return self._exited_session_id

    def _build_application(self) -> Application[None]:
        application = ReplLayoutFactory.build(self)
        application.timeoutlen = self._ESCAPE_SEQUENCE_TIMEOUT_SECONDS
        application.ttimeoutlen = self._ESCAPE_TERMINAL_TIMEOUT_SECONDS
        return application

    def _pre_run_application(self) -> None:
        if not self._entry_follow_tail_pending:
            return
        self._entry_follow_tail_pending = False
        self._follow_message_surface_tail()

    def _build_key_bindings(self):
        return ReplKeyBindingsFactory.build(self)

    def _attach_bus_watchers(self) -> None:
        if self._bus_unsubs:
            return
        self._bus_unsubs.append(Bus.subscribe(BusEvents.TeamMessageSent, self._on_team_message_sent))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.TeamMessageReceived, self._on_team_message_received))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.PermissionAsked, self._on_permission_asked))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.PermissionReplied, self._on_permission_replied))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.QuestionAsked, self._on_question_asked))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.QuestionReplied, self._on_question_replied))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.QuestionRejected, self._on_question_rejected))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.AgentRuntimeModeChanged, self._on_agent_runtime_mode_changed))

    def _detach_bus_watchers(self) -> None:
        for unsub in self._bus_unsubs:
            try:
                unsub()
            except Exception:
                continue
        self._bus_unsubs.clear()
        if self._bus_refresh_task is not None:
            self._bus_refresh_task.cancel()
            self._bus_refresh_task = None

    def _current_team_identity(self):
        return TeamMessageNoticeFormatter.identity_for_session(self._backend_session_id())

    def _current_overlay_scope_session_id(self) -> str:
        session_id = (self._backend_session_id() or "").strip()
        if not session_id:
            return ""
        foreground_session_id = foreground_session_store.current()
        if foreground_session_id and foreground_session_id != session_id:
            return session_id
        return PermissionScopeResolver.sync_scope_session_id(session_id) or ""

    def _background_refresh_suppressed(self) -> bool:
        if self._resize_redraw_suppressed():
            return True
        return self._scroll_redraw_suppressed() and not self._message_surface_follow_tail

    def _background_refresh_remaining_seconds(self) -> float:
        return max(
            self._resize_redraw_remaining_seconds(),
            (
                self._scroll_redraw_remaining_seconds()
                if not self._message_surface_follow_tail
                else 0.0
            ),
        )

    def _queue_refresh_from_bus(self) -> None:
        task = self._bus_refresh_task
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _refresh_from_bus() -> None:
            try:
                await asyncio.sleep(0)
                while self._background_refresh_suppressed():
                    await asyncio.sleep(
                        max(self._background_refresh_remaining_seconds(), 0.01)
                    )
                await self._refresh_state()
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("[tui] failed to refresh state from bus event")
            finally:
                if self._bus_refresh_task is asyncio.current_task():
                    self._bus_refresh_task = None

        self._bus_refresh_task = loop.create_task(_refresh_from_bus())

    def _queue_refresh_for_scope(self, scope_session_id: str | None) -> None:
        normalized_scope = (scope_session_id or "").strip()
        if not normalized_scope:
            return
        if normalized_scope != self._current_overlay_scope_session_id():
            return
        self._queue_refresh_from_bus()

    def _on_team_message_sent(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, TeamMessageSentPayload):
            return
        notice = TeamMessageNoticeFormatter.format_sent_notice(
            payload,
            identity=self._current_team_identity(),
        )
        if not notice:
            return
        self._set_footer_message(notice, transient=True)
        if not self._background_refresh_suppressed():
            self._invalidate()
        self._queue_refresh_from_bus()

    def _on_team_message_received(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, TeamMessageReceivedPayload):
            return
        notice = TeamMessageNoticeFormatter.format_received_notice(
            payload,
            identity=self._current_team_identity(),
        )
        if not notice:
            return
        self._set_footer_message(notice, transient=True)
        if not self._background_refresh_suppressed():
            self._invalidate()
        self._queue_refresh_from_bus()

    def _on_permission_asked(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, PermissionAskedPayload):
            return
        self._queue_refresh_for_scope(
            PermissionScopeResolver.scope_session_id_from_metadata(
                payload.metadata,
                payload.session_id,
            )
        )

    def _on_permission_replied(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, PermissionRepliedPayload):
            return
        self._queue_refresh_for_scope(
            PermissionScopeResolver.sync_scope_session_id(payload.session_id)
        )

    def _on_question_asked(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, QuestionAskedPayload):
            return
        self._queue_refresh_for_scope(
            PermissionScopeResolver.scope_session_id_from_metadata(
                payload.metadata,
                payload.session_id,
            )
        )

    def _on_question_replied(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, QuestionRepliedPayload):
            return
        self._queue_refresh_for_scope(
            PermissionScopeResolver.sync_scope_session_id(payload.session_id)
        )

    def _on_question_rejected(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, QuestionRejectedPayload):
            return
        self._queue_refresh_for_scope(
            PermissionScopeResolver.sync_scope_session_id(payload.session_id)
        )

    def _on_agent_runtime_mode_changed(self, msg: Any) -> None:
        payload = msg.payload
        if not isinstance(payload, AgentRuntimeModeChangedPayload):
            return
        if self._agent_runtime_mode_change_affects_current_view(payload) and payload.trigger == "plan_approval_response":
            teammate_name = (payload.teammate_name or "").strip()
            if payload.mode == "build":
                message = (
                    f"Plan approved for @{teammate_name}"
                    if teammate_name
                    else "Plan approved"
                )
                self._set_footer_message(message, transient=True)
            elif payload.mode == "plan":
                message = (
                    f"Plan approval rejected for @{teammate_name}"
                    if teammate_name
                    else "Plan approval rejected"
                )
                self._set_footer_message(message, transient=True)
        if self._agent_runtime_mode_change_affects_current_view(payload):
            self._queue_refresh_from_bus()

    def _agent_runtime_mode_change_affects_current_view(
            self,
            payload: AgentRuntimeModeChangedPayload,
    ) -> bool:
        current_session_id = (self._backend_session_id() or "").strip()
        current_identity = self._current_team_identity()
        if (
                current_identity is not None
                and (payload.team_name or "").strip()
                and payload.team_name == current_identity.team_name
        ):
            return True
        return (
            payload.session_id == current_session_id
            or (payload.parent_session_id or "").strip() == current_session_id
        )

    async def _poll_backend(self) -> None:
        while True:
            if self._resize_redraw_suppressed():
                await asyncio.sleep(self._resize_redraw_remaining_seconds())
                continue
            if self._scroll_redraw_suppressed() and not self._message_surface_follow_tail:
                await asyncio.sleep(self._scroll_redraw_remaining_seconds())
                continue
            await self._refresh_state()
            await asyncio.sleep(self._poll_interval_seconds())

    async def _animate_busy_spinner(self) -> None:
        while True:
            if self._prompt_spinner_animation_active() or self._transcript_tool_animation_active():
                if self._resize_redraw_suppressed():
                    await asyncio.sleep(self._SPINNER_ANIMATION_INTERVAL_SECONDS)
                    continue
                if self._scroll_redraw_suppressed():
                    await asyncio.sleep(self._SPINNER_ANIMATION_INTERVAL_SECONDS)
                    continue
                should_invalidate = self._transcript_tool_animation_active()
                if self._prompt_spinner_animation_active():
                    next_frame = self._busy_spinner_frame()
                    if next_frame != self._state.spinner_frame:
                        self._state.spinner_frame = next_frame
                        should_invalidate = True
                if should_invalidate:
                    self._invalidate()
                await asyncio.sleep(self._SPINNER_ANIMATION_INTERVAL_SECONDS)
                continue
            await asyncio.sleep(self._IDLE_POLL_INTERVAL_SECONDS)

    def _prompt_spinner_animation_active(self) -> bool:
        if not self._show_prompt_activity_owner():
            return False
        if self._show_prompt_busy_spinner():
            return True
        return self._show_prompt_worker_wait_spinner()

    def _transcript_tool_animation_active(self) -> bool:
        for block in self._state.message_blocks:
            for line in block.lines:
                for chunk in line.chunks:
                    if chunk.style in {
                        "class:transcript.tool.prefix.running.dynamic",
                        "class:transcript.tool.summary.prefix.running.dynamic",
                    }:
                        return True
        return False

    def _poll_interval_seconds(self) -> float:
        if self._state.busy:
            return self._BUSY_POLL_INTERVAL_SECONDS
        return self._IDLE_POLL_INTERVAL_SECONDS

    def _busy_spinner_frame(self, *, now: float | None = None) -> str:
        started_at = self._prompt_busy_started_at()
        if started_at is None and self._show_prompt_worker_wait_spinner():
            started_at = self._state.worker_wait_started_at
        if started_at is None:
            return self._SPINNER_FRAMES[0]
        current = time.monotonic() if now is None else now
        elapsed = max(current - started_at, 0.0)
        frame_index = int(elapsed / self._SPINNER_FRAME_STEP_SECONDS)
        return self._SPINNER_FRAMES[frame_index % len(self._SPINNER_FRAMES)]

    def _mark_scroll_redraw_suppressed(self) -> None:
        self._scroll_redraw_suppressed_until = (
            time.monotonic() + self._SCROLL_REDRAW_SUPPRESSION_SECONDS
        )

    def _mark_resize_redraw_suppressed(self) -> None:
        self._resize_redraw_suppressed_until = (
            time.monotonic() + self._SCROLL_REDRAW_SUPPRESSION_SECONDS
        )

    def _scroll_redraw_suppressed(self, *, now: float | None = None) -> bool:
        deadline = self._scroll_redraw_suppressed_until
        if deadline is None:
            return False
        current = time.monotonic() if now is None else now
        if current < deadline:
            return True
        self._scroll_redraw_suppressed_until = None
        return False

    def _scroll_redraw_remaining_seconds(self, *, now: float | None = None) -> float:
        deadline = self._scroll_redraw_suppressed_until
        if deadline is None:
            return 0.0
        current = time.monotonic() if now is None else now
        return max(deadline - current, 0.0)

    def _resize_redraw_suppressed(self, *, now: float | None = None) -> bool:
        deadline = self._resize_redraw_suppressed_until
        if deadline is None:
            return False
        current = time.monotonic() if now is None else now
        if current < deadline:
            return True
        self._resize_redraw_suppressed_until = None
        return False

    def _resize_redraw_remaining_seconds(self, *, now: float | None = None) -> float:
        deadline = self._resize_redraw_suppressed_until
        if deadline is None:
            return 0.0
        current = time.monotonic() if now is None else now
        return max(deadline - current, 0.0)

    def _queue_message_surface_scroll_lines(self, delta: int) -> bool:
        return self._queue_scroll_lines(
            delta,
            kind="transcript",
            window=self._message_surface_window,
            track_anchor=True,
        )

    def _queue_sidebar_scroll_lines(self, delta: int) -> bool:
        return self._queue_scroll_lines(
            delta,
            kind="sidebar",
            window=self._sidebar_window,
            track_anchor=False,
        )

    def _queue_scroll_lines(
            self,
            delta: int,
            *,
            kind: Literal["transcript", "sidebar"],
            window: Window,
            track_anchor: bool,
    ) -> bool:
        if delta == 0:
            return False
        changed = False
        pending = (
            self._pending_transcript_scroll_delta
            if kind == "transcript"
            else self._pending_sidebar_scroll_delta
        )
        if pending == 0:
            step = 1 if delta > 0 else -1
            changed = self._scroll_window_lines(window, step, track_anchor=track_anchor)
            if changed:
                delta -= step
            elif abs(delta) == 1:
                return False
        if delta:
            if kind == "transcript":
                self._pending_transcript_scroll_delta += delta
            else:
                self._pending_sidebar_scroll_delta += delta
            self._ensure_scroll_drain_task()
        return changed or bool(delta)

    def _ensure_scroll_drain_task(self) -> None:
        task = self._scroll_drain_task
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _drain() -> None:
            try:
                while True:
                    pending_transcript = self._pending_transcript_scroll_delta
                    pending_sidebar = self._pending_sidebar_scroll_delta
                    if pending_transcript == 0 and pending_sidebar == 0:
                        break
                    if pending_transcript != 0:
                        step = max(
                            -self._SCROLL_DRAIN_STEP_CAP,
                            min(self._SCROLL_DRAIN_STEP_CAP, pending_transcript),
                        )
                        if self._scroll_window_lines(
                            self._message_surface_window,
                            step,
                            track_anchor=True,
                        ):
                            self._pending_transcript_scroll_delta -= step
                        else:
                            self._pending_transcript_scroll_delta = 0
                    if pending_sidebar != 0:
                        step = max(
                            -self._SCROLL_DRAIN_STEP_CAP,
                            min(self._SCROLL_DRAIN_STEP_CAP, pending_sidebar),
                        )
                        if self._scroll_window_lines(
                            self._sidebar_window,
                            step,
                            track_anchor=False,
                        ):
                            self._pending_sidebar_scroll_delta -= step
                        else:
                            self._pending_sidebar_scroll_delta = 0
                    await asyncio.sleep(self._SCROLL_DRAIN_INTERVAL_SECONDS)
            finally:
                if self._scroll_drain_task is asyncio.current_task():
                    self._scroll_drain_task = None

        self._scroll_drain_task = loop.create_task(_drain())

    async def _refresh_state(self) -> None:
        self._sync_sidebar_item_limit()
        width = self._message_surface_width()
        snapshot = await self._backend.snapshot(
            width=width,
            viewed_session_id=self._requested_viewed_session_id(),
        )
        if self._can_skip_idle_snapshot_refresh(snapshot):
            self._last_snapshot = snapshot
            return
        self._apply_snapshot(snapshot)
        self._last_snapshot = snapshot
        self._invalidate()

    def _requested_viewed_session_id(self) -> str | None:
        if not self._state.sidebar.viewer_active:
            return None
        viewed_session_id = self._state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            return viewed_session_id
        item = self._current_viewed_sidebar_item()
        if item is None or item.kind != "agent":
            return None
        session_id = item.session_id.strip()
        return session_id or None

    def _prompt_suggestion_sync_needed(self) -> bool:
        expected = self._build_prompt_suggestion(self._composer.buffer.document)
        current = self._composer.buffer.suggestion
        expected_text = expected.text if expected is not None else ""
        current_text = current.text if current is not None else ""
        return expected_text != current_text

    def _can_skip_idle_snapshot_refresh(self, snapshot: BackendSnapshot) -> bool:
        if self._last_snapshot != snapshot:
            return False
        if (
            self._state.sidebar.viewed_session_id
            != (snapshot.viewed_session_id or "")
        ):
            return False
        if snapshot.pending_permission_count > 0 or snapshot.pending_question_count > 0:
            return False
        if self._state.overlay.visible:
            return False
        if self._state.pending_user_echo.strip():
            return False
        if self._prompt_suggestion_sync_needed():
            return False
        return True

    def _apply_snapshot(self, snapshot: BackendSnapshot) -> None:
        previous_blocks = list(self._state.message_blocks)
        previous_scroll_info = self._message_surface_scroll_info()
        previous_task_count = self._state.task_count
        was_busy = self._state.busy
        optimistic_started_at = self._optimistic_submit_started_at()
        preserve_optimistic_submit = self._should_preserve_optimistic_submit(snapshot)
        should_follow_transcript_tail = (
            previous_scroll_info is None
            or self._message_surface_follow_tail
        )
        self._sync_local_command_feedback_snapshot_scope(snapshot.session_id)
        if (snapshot.session_id or "").strip() != self._prompt_status_sync_session_id:
            self._reset_prompt_status_sync(snapshot.session_id)
        self._sync_prompt_status_from_session_agent(snapshot.last_user_agent)
        mode, status = get_current_prompt_indicator()
        self._state.session_label = snapshot.session_title or snapshot.session_id or "new session"
        self._state.model_label = snapshot.model_label or get_current_model_label()
        self._state.log_path = snapshot.log_path
        self._state.show_message_surface_intro = True
        self._set_busy_state(snapshot.busy, optimistic_started_at=optimistic_started_at)
        self._state.permission_mode = snapshot.permission_mode
        self._state.thinking_enabled = get_thinking_stream_enabled()
        self._state.status_label = snapshot.status_label
        self._state.context_tokens = snapshot.context_tokens
        self._state.suppressed_dialog_label = ""
        self._state.suppressed_dialog_count = 0
        if not self._has_active_transient_footer_message():
            self._clear_footer_message()
        self._state.composer.mode_label = mode.value
        self._state.composer.status_label = status.value
        self._state.transcript = snapshot.transcript
        next_transcript_blocks = list(snapshot.message_blocks)
        if preserve_optimistic_submit and self._optimistic_submitted_block is not None:
            next_transcript_blocks.append(self._optimistic_submitted_block)
        if next_transcript_blocks == self._state.message_blocks:
            next_transcript_blocks = self._state.message_blocks
        self._state.message_blocks = next_transcript_blocks
        if self._snapshot_materialized_pending_user_echo(snapshot):
            self._state.pending_user_echo = ""
        elif not snapshot.busy:
            self._state.pending_user_echo = ""
        self._update_message_surface_unseen_state(
            previous_blocks=previous_blocks,
            next_blocks=self._state.message_blocks,
            previous_scroll_info=previous_scroll_info,
        )
        self._state.sidebar.body = snapshot.tasks
        self._state.sidebar.task_snapshot = snapshot.task_snapshot
        self._state.sidebar.viewed_session_id = (
                snapshot.viewed_session_id or ""
        )
        self._state.session_tasks = list(snapshot.session_tasks)
        self._state.pending_teammate_notices = list(snapshot.pending_teammate_notices)
        self._state.teammate_parent_session_available = snapshot.teammate_parent_session_available
        self._apply_viewed_teammate_mode_display(snapshot)
        self._state.task_count = snapshot.task_count
        self._state.active_agent_count = (
            snapshot.task_snapshot.active_agents if snapshot.task_snapshot is not None else 0
        )
        self._state.local_agent_count = (
            sum(
                1
                for item in snapshot.task_snapshot.agents
                if item.status == "running" and item.agent_type not in {"teammate", "dream"}
            )
            if snapshot.task_snapshot is not None
            else 0
        )
        self._state.active_shell_count = (
            snapshot.task_snapshot.active_shells if snapshot.task_snapshot is not None else 0
        )
        self._sync_prompt_spinner_state(was_busy=was_busy)
        if not self._teammate_pills_active():
            self._state.teammate_tree_mode = "hidden"
            self._state.teammate_tree_index = -1
        wants_task_strip = self._state.sidebar.user_override_visible is True
        self._state.sidebar.visible = wants_task_strip
        task_strip_auto_closed = False
        if (
            previous_task_count > 0
            and self._state.task_count <= 0
            and self._state.sidebar.visible
            and self._state.sidebar.user_override_visible is not True
        ):
            self._state.sidebar.user_override_visible = False
            self._state.sidebar.visible = False
            self._state.sidebar.selected_index = -1
            self._state.sidebar.viewed_index = 0
            self._state.sidebar.viewer_active = False
            self._state.sidebar.viewed_session_id = ""
            task_strip_auto_closed = True
        if self._state.footer_selection == "tasks" and not self._collapsed_task_pill_available():
            self._state.footer_selection = "none"
            self._state.footer_teammate_index = 0
        elif self._state.footer_selection == "tasks" and self._teammate_pills_active():
            self._clamp_footer_teammate_index()
        self._sync_sidebar_selection()
        self._state.sidebar.title = "Tasks"
        self._sync_focus_label()
        if task_strip_auto_closed and not self._state.overlay.visible and not self._state.search.open:
            self._focus_composer()
        if (
            self._state.sidebar.visible
            and self._state.focus_label == "sidebar"
            and not self._state.overlay.visible
            and not self._state.search.open
        ):
            self._focus_sidebar()
        self._sync_prompt_suggestion()
        if snapshot.queued_command_count > 0:
            self._state.composer.queued_commands = self._queued_command_preview()
        else:
            self._state.composer.queued_commands = []
        self._state.composer.queued_command_total = snapshot.queued_command_count
        self._sync_pending_overlay(snapshot)
        self._sync_shell_result_overlay()
        self._recompute_search_counts()
        rendered_transcript, transcript_cursor = render_message_surface_with_cursor(self._state)
        self._state.message_surface_cursor = transcript_cursor
        if should_follow_transcript_tail:
            self._follow_message_surface_tail()

    async def _submit_text(self, payload: UserInput) -> None:
        if await self._handle_prompt_local_command(payload):
            return
        if payload.command.strip():
            self._record_submitted_prompt_history(payload.command, payload.mode)
            self._finalize_prompt_suggestion_submission(payload.command)
        if await self._route_direct_teammate_message(payload):
            return
        if await self._route_plain_prompt_to_viewed_teammate(payload):
            return
        should_queue = False
        try:
            should_queue = await self._backend.should_queue_user_input()
        except AttributeError:
            should_queue = False
        if should_queue:
            queued = await self._backend.enqueue_user_input(payload)
            if queued and payload.images:
                self._clear_pending_images()
            if queued and payload.pasted_texts:
                self._clear_pending_pasted_texts()
            self._state.composer.suggestions = []
            self._state.composer.selected_suggestion_index = 0
            self._invalidate()
            await self._refresh_state()
            if queued:
                self._restore_stashed_prompt_after_submit()
            return
        submitted = False
        submitted_block: TranscriptBlock | None = None
        if payload.mode == PromptMode.AGENT:
            display_text = InlineImageReferenceCodec.strip(payload.command)
            image_labels = [
                TranscriptBlockBuilder.submitted_user_image_label(
                    str(image.get("filename") or ""),
                    index,
                    image_id=int(image.get("id") or 0),
                )
                for index, image in enumerate(payload.images, start=1)
            ]
            submitted_block = TranscriptBlockBuilder.submitted_user_input_block(
                text=display_text,
                image_labels=image_labels,
                width=self._message_surface_width(),
            )
            self._append_local_submitted_block(submitted_block)
            self._arm_optimistic_submit_state(submitted_block)
        else:
            self._clear_optimistic_submit_state()
            display_text = payload.command.strip()
            if display_text:
                bash_lines = TranscriptBlockBuilder._build_user_bash_input_lines([display_text])
                self._append_local_submitted_block(
                    TranscriptBlock(
                        kind="content",
                        lines=tuple(bash_lines),
                        source_role="user",
                        continuation_group="bash",
                        prompt_preview=display_text,
                        action_kind="user",
                    )
                )
        self._clear_footer_message()
        self._state.pending_user_echo = ""
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._prompt_activity_latched_tasks = ()
        self._sync_prompt_spinner_state(was_busy=self._state.busy)
        if payload.images:
            self._clear_pending_images()
        if payload.pasted_texts:
            self._clear_pending_pasted_texts()
        self._invalidate()
        try:
            await self._backend.submit_user_input(payload)
            submitted = True
        except Exception as exc:
            self._clear_optimistic_submit_state()
            self._state.overlay.visible = True
            self._state.overlay.title = "Error"
            self._state.overlay.body = f"{type(exc).__name__}: {exc}"
        finally:
            await self._refresh_state()
            if submitted:
                self._clear_pending_images()
                self._restore_stashed_prompt_after_submit()

    def _append_local_submitted_block(self, submitted_block: TranscriptBlock | None) -> None:
        if submitted_block is None:
            return
        self._state.message_blocks.append(submitted_block)
        if self._message_surface_follow_tail:
            self._follow_message_surface_tail()

    def _sync_local_command_feedback_snapshot_scope(self, session_id: str | None) -> None:
        scope_session_id = (session_id or "").strip()
        if scope_session_id == self._local_command_feedback_session_id:
            return
        self._local_command_feedback_session_id = scope_session_id
        self._clear_prompt_notice()

    def _append_local_command_feedback(
            self,
            command_text: str,
            message: str,
            *,
            error: bool = False,
    ) -> None:
        del command_text
        normalized_message = " ".join(message.split())
        if not normalized_message:
            return
        current_session_id = (self._backend_session_id() or "").strip()
        if current_session_id != self._local_command_feedback_session_id:
            self._local_command_feedback_session_id = current_session_id
        self._set_prompt_notice(normalized_message, error=error, transient=True)

    @staticmethod
    def _truncate_prompt_notice_text(text: str, max_width: int) -> str:
        normalized = " ".join(text.split())
        if not normalized or max_width <= 0:
            return ""
        if get_cwidth(normalized) <= max_width:
            return normalized
        target_width = max(max_width - 1, 1)
        pieces: list[str] = []
        current_width = 0
        for character in normalized:
            character_width = max(get_cwidth(character), 0)
            if current_width + character_width > target_width:
                break
            pieces.append(character)
            current_width += character_width
        clipped = "".join(pieces).rstrip()
        if not clipped:
            return "…"
        return f"{clipped}…"

    def _set_prompt_notice(
            self,
            message: str,
            *,
            error: bool = False,
            transient: bool = False,
            duration: float | None = None,
    ) -> None:
        self._prompt_notice_text = message
        self._prompt_notice_error = error

        existing_task = self._prompt_notice_task
        self._prompt_notice_task = None
        self._prompt_notice_deadline = None
        if existing_task is not None and not existing_task.done():
            existing_task.cancel()

        if not transient or not message:
            return

        delay = (
            self._PROMPT_NOTICE_TRANSIENT_MESSAGE_SECONDS
            if duration is None
            else max(duration, 0.0)
        )
        deadline = time.monotonic() + delay
        self._prompt_notice_deadline = deadline

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _clear_after_delay(
                expected_message: str,
                expected_deadline: float,
        ) -> None:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            if self._prompt_notice_deadline != expected_deadline:
                return
            self._prompt_notice_deadline = None
            self._prompt_notice_task = None
            if self._prompt_notice_text == expected_message:
                self._clear_prompt_notice()
                self._invalidate()

        self._prompt_notice_task = loop.create_task(
            _clear_after_delay(message, deadline)
        )

    def _clear_prompt_notice(self) -> None:
        self._prompt_notice_deadline = None
        task = self._prompt_notice_task
        self._prompt_notice_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._prompt_notice_text = ""
        self._prompt_notice_error = False

    def _active_prompt_notice_text(self, width: int) -> str:
        raw_text = getattr(self, "_prompt_notice_text", "").strip()
        if not raw_text:
            return ""
        max_width = min(self._PROMPT_NOTICE_MAX_WIDTH, max(width - 2, 1))
        return ReplScreen._truncate_prompt_notice_text(raw_text, max_width)

    def _show_prompt_notice(self) -> bool:
        return bool(getattr(self, "_prompt_notice_text", "").strip())

    def _render_prompt_notice_formatted_text(self) -> FormattedText:
        notice_text = self._active_prompt_notice_text(
            max(self._terminal_columns() - (self._BOTTOM_INSET * 2), 8)
        )
        if not notice_text:
            return FormattedText([])
        notice_style = (
            "class:prompt.notice.error"
            if getattr(self, "_prompt_notice_error", False)
            else "class:prompt.notice"
        )
        return FormattedText([(notice_style, notice_text)])

    async def _route_direct_teammate_message(self, payload: UserInput) -> bool:
        if payload.mode != PromptMode.AGENT:
            return False
        if payload.command.strip().startswith("/"):
            return False
        if (
                payload.override_agent is not None
                or payload.switch_session_id
                or payload.resume_background_live_view
        ):
            return False
        current_session_id = (self._backend_session_id() or "").strip()
        if not current_session_id:
            return False
        identity = self._current_team_identity()
        if identity is None:
            return False
        direct_message = ReplScreen._parse_direct_teammate_message(payload.expanded_command())
        if direct_message is None:
            return False
        delivered_to = await self._send_teammate_mailbox_message(
            current_session_id=current_session_id,
            team_name=identity.team_name,
            recipient_name=direct_message.recipient_name,
            text=direct_message.message,
            sender_agent_name="user",
            sender_color=None,
        )
        if not delivered_to:
            return False
        self._clear_optimistic_submit_state()
        self._state.pending_user_echo = ""
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        if payload.images:
            self._clear_pending_images()
        if payload.pasted_texts:
            self._clear_pending_pasted_texts()
        self._set_footer_message(f"Sent to @{delivered_to}", transient=True)
        self._invalidate()
        self._restore_stashed_prompt_after_submit()
        return True

    @staticmethod
    def _parse_direct_teammate_message(text: str) -> DirectTeammateMessage | None:
        normalized = (text or "").strip()
        if not normalized:
            return None
        match = _DIRECT_TEAM_MESSAGE_RE.match(normalized)
        if match is None:
            return None
        recipient_name = (match.group(1) or "").strip()
        message = (match.group(2) or "").strip()
        if not recipient_name or not message:
            return None
        return DirectTeammateMessage(recipient_name=recipient_name, message=message)

    async def _send_teammate_mailbox_message(
            self,
            *,
            current_session_id: str,
            team_name: str,
            recipient_name: str,
            text: str,
            sender_agent_name: str,
            sender_color: str | None,
    ) -> str:
        normalized_team_name = (team_name or "").strip()
        normalized_recipient_name = (recipient_name or "").strip().lstrip("@")
        normalized_sender_name = (sender_agent_name or "").strip()
        if not normalized_team_name or not normalized_recipient_name or not normalized_sender_name:
            return ""
        recipient_info = teammate_manager.get_by_name(
            normalized_team_name,
            normalized_recipient_name,
        )
        if recipient_info is None:
            return ""
        target_session_id = (recipient_info.session_id or "").strip()
        if target_session_id and target_session_id == current_session_id:
            return ""
        canonical_name = recipient_info.agent_name.strip() or normalized_recipient_name
        await InboxStorage.append(
            canonical_name,
            normalized_team_name,
            InboxMessage(
                from_agent=normalized_sender_name,
                text=text,
                color=sender_color,
                summary=self._viewed_teammate_message_summary(text),
            ),
        )
        if recipient_info.is_lead and target_session_id:
            await team_message_dispatcher.push_or_resume(
                target_session_id,
                TeamMessageNotification(
                    sender=normalized_sender_name,
                    team_name=normalized_team_name,
                ),
            )
        elif target_session_id:
            teammate_manager.notify_message(target_session_id)
        return canonical_name

    async def _route_plain_prompt_to_viewed_teammate(self, payload: UserInput) -> bool:
        if payload.mode != PromptMode.AGENT:
            return False
        text = payload.command.strip()
        if not text or text.startswith("/"):
            return False
        if (
                payload.images
                or payload.pasted_texts
                or payload.system_reminders
                or payload.override_agent is not None
                or payload.switch_session_id
                or payload.resume_background_live_view
        ):
            return False
        current_session_id = (self._backend_session_id() or "").strip()
        if not current_session_id:
            return False
        identity = self._current_team_identity()
        if identity is None:
            return False
        item = self._current_viewed_teammate_sidebar_item()
        if item is None or TaskSidebarFormatter._is_synthetic_leader(item):
            return False
        target_session_id = item.session_id.strip()
        if not target_session_id or target_session_id == current_session_id:
            return False
        target = self._prompt_target_from_task_item(item)
        if target is None:
            return False
        recipient_name, _recipient_color = target
        team_name = item.team_name.strip() or identity.team_name.strip()
        delivered_to = await self._send_teammate_mailbox_message(
            current_session_id=current_session_id,
            team_name=team_name,
            recipient_name=recipient_name,
            text=text,
            sender_agent_name="user",
            sender_color=None,
        )
        if not delivered_to:
            return False
        self._clear_optimistic_submit_state()
        self._state.pending_user_echo = ""
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._set_footer_message(f"Sent to @{delivered_to}", transient=True)
        self._invalidate()
        self._restore_stashed_prompt_after_submit()
        return True

    @staticmethod
    def _viewed_teammate_message_summary(text: str) -> str:
        normalized = " ".join(text.split()).strip()
        if not normalized:
            return "Message"
        words = normalized.split()
        if len(words) > 10:
            normalized = " ".join(words[:10])
        return (
            normalized
            if get_cwidth(normalized) <= 60
            else f"{normalized[:57].rstrip()}..."
        )

    def _sync_shell_result_overlay(self) -> None:
        return

    async def _reply_permission(self, reply: Reply, message: str | None = None) -> None:
        request_id = self._state.overlay.request_id.strip()
        if not request_id:
            return
        self._close_overlay(restore_interrupt=False)
        await self._backend.reply_permission(request_id, reply, message=message)
        await self._refresh_state()

    def _permission_dialog_selected_option(self) -> PermissionDialogOption | None:
        dialog = self._state.overlay.permission_dialog
        if dialog is None or not dialog.options:
            return None
        index = max(0, min(self._state.overlay.selected_index, len(dialog.options) - 1))
        return dialog.options[index]

    def _permission_dialog_feedback(self, reply: Reply) -> str | None:
        if reply == "once":
            value = self._state.overlay.permission_once_feedback.strip()
            return value or None
        if reply == "reject":
            value = self._state.overlay.permission_reject_feedback.strip()
            return value or None
        return None

    def _permission_dialog_toggle_input_mode(self) -> bool:
        option = self._permission_dialog_selected_option()
        if option is None or option.amend_target is None:
            return False
        current = self._state.overlay.permission_input_mode
        self._state.overlay.permission_input_mode = (
            None if current == option.amend_target else option.amend_target
        )
        return True

    def _permission_dialog_end_input_mode(self) -> bool:
        if self._state.overlay.kind != "permission":
            return False
        if self._state.overlay.permission_input_mode is None:
            return False
        self._state.overlay.permission_input_mode = None
        return True

    def _permission_dialog_append_text(self, text: str) -> bool:
        if not text:
            return False
        target = self._state.overlay.permission_input_mode
        if target == "once":
            self._state.overlay.permission_once_feedback += text
            return True
        if target == "reject":
            self._state.overlay.permission_reject_feedback += text
            return True
        return False

    def _permission_dialog_backspace(self) -> bool:
        target = self._state.overlay.permission_input_mode
        if target == "once":
            if not self._state.overlay.permission_once_feedback:
                return False
            self._state.overlay.permission_once_feedback = self._state.overlay.permission_once_feedback[:-1]
            return True
        if target == "reject":
            if not self._state.overlay.permission_reject_feedback:
                return False
            self._state.overlay.permission_reject_feedback = self._state.overlay.permission_reject_feedback[:-1]
            return True
        return False

    def _permission_dialog_submit_selected_option(self) -> bool:
        if not self._state.overlay.visible or self._state.overlay.kind != "permission":
            return False
        choice = self._selected_overlay_value()
        if choice not in {"once", "always", "reject"}:
            return False
        reply = cast(Reply, choice)
        self._submit_task = asyncio.create_task(
            self._reply_permission(
                reply,
                message=self._permission_dialog_feedback(reply),
            )
        )
        return True

    async def _reply_question(self, index: int) -> None:
        request_id = self._state.overlay.request_id.strip()
        if not request_id or index < 0:
            return
        label = ""
        if index < len(self._state.overlay.items):
            label = self._state.overlay.items[index].value.strip()
        if not label:
            return
        self._close_overlay(restore_interrupt=False)
        await self._backend.reply_question(request_id, [[label]])
        await self._refresh_state()

    async def _reject_question(self) -> None:
        panel = self._prompt_question_panel
        if panel is not None:
            await self._handle_prompt_question_key(UiKeyEvent.ESCAPE)
            return
        request_id = self._state.overlay.request_id.strip()
        if not request_id:
            return
        self._close_overlay(restore_interrupt=False)
        await self._backend.reject_question(request_id)
        await self._refresh_state()

    def _schedule_reject_interrupt_overlay(self) -> bool:
        if self._state.overlay.kind == "permission":
            self._submit_task = asyncio.create_task(self._reply_permission("reject"))
            return True
        if self._state.overlay.kind == "question":
            self._submit_task = asyncio.create_task(self._reject_question())
            return True
        return False

    def _interrupt_active_turn(self) -> bool:
        if not self._state.busy:
            return False
        return self._backend.cancel_active_turn()

    def _render_overlay_formatted_text(self) -> FormattedText:
        return render_overlay_formatted_text(self._state.overlay)

    def _render_question_overlay_options_formatted_text(self) -> FormattedText:
        return render_question_overlay_options_formatted_text(self._state.overlay)

    def _render_permission_overlay_options_formatted_text(self) -> FormattedText:
        return render_permission_overlay_options_formatted_text(self._state.overlay)

    def _render_question_overlay_body(self) -> str:
        return OverlayChromeFormatter.body_text(self._state.overlay)

    def _render_question_overlay_hint(self) -> str:
        return OverlayChromeFormatter.hint_text(self._state.overlay)

    def _render_prompt_question_panel_formatted_text(self) -> FormattedText:
        panel = self._prompt_question_panel
        if panel is None:
            return FormattedText([])
        content_width = max(self._overlay_width() - 8, 24)
        return panel.render(width=content_width, input_frame=self._question_panel_frame)

    def _prompt_question_panel_shell_height(self) -> int:
        panel = self._prompt_question_panel
        if panel is None:
            return 10
        content_width = max(self._overlay_width() - 8, 24)
        line_count = panel.line_count(width=content_width)
        return max(line_count + 4, 10)

    def _prompt_question_panel_preferred_height(self) -> int:
        return self._prompt_question_panel_shell_height()

    def _arm_optimistic_submit_state(self, submitted_block: TranscriptBlock | None) -> None:
        self._optimistic_submitted_block = submitted_block
        self._optimistic_submit_started_at_monotonic = time.monotonic()
        self._optimistic_submit_deadline = (
            time.monotonic() + ReplScreen._OPTIMISTIC_SUBMIT_GRACE_SECONDS
        )

    def _clear_optimistic_submit_state(self) -> None:
        self._optimistic_submitted_block = None
        self._optimistic_submit_deadline = None
        self._optimistic_submit_started_at_monotonic = None

    def _optimistic_submit_within_grace(self) -> bool:
        deadline = self._optimistic_submit_deadline
        return deadline is not None and time.monotonic() <= deadline

    def _show_optimistic_submit_spinner(self) -> bool:
        return (
            self._optimistic_submitted_block is not None
            and self._optimistic_submit_within_grace()
        )

    def _optimistic_submit_started_at(self) -> float | None:
        if self._optimistic_submitted_block is None:
            return None
        return self._optimistic_submit_started_at_monotonic

    def _should_preserve_optimistic_submit(self, snapshot: BackendSnapshot) -> bool:
        if self._optimistic_submitted_block is None:
            return False
        if self._snapshot_has_progressed_past_optimistic_submit(snapshot):
            self._clear_optimistic_submit_state()
            return False
        if self._snapshot_materialized_optimistic_submit(snapshot):
            return False
        if not self._optimistic_submit_within_grace():
            self._clear_optimistic_submit_state()
            return False
        return True

    def _snapshot_materialized_optimistic_submit(self, snapshot: BackendSnapshot) -> bool:
        optimistic = self._optimistic_submitted_block
        if optimistic is None:
            return False
        last_user_block = self._snapshot_last_user_block(snapshot)
        if last_user_block is None:
            return False
        return self._message_blocks_equivalent(last_user_block, optimistic)

    def _snapshot_materialized_pending_user_echo(self, snapshot: BackendSnapshot) -> bool:
        pending = self._state.pending_user_echo.strip()
        if not pending:
            return False
        last_user_block = self._snapshot_last_user_block(snapshot)
        if last_user_block is None:
            return False
        preview = last_user_block.prompt_preview.strip()
        if preview:
            return preview == pending
        plain = "\n".join(line.plain_text for line in last_user_block.lines).strip()
        if plain.startswith("❯ "):
            plain = plain[2:].strip()
        return plain == pending

    def _snapshot_has_progressed_past_optimistic_submit(self, snapshot: BackendSnapshot) -> bool:
        optimistic = self._optimistic_submitted_block
        if optimistic is None:
            return False
        last_conversation_block = self._snapshot_last_conversation_block(snapshot)
        if last_conversation_block is None:
            return False
        if (
            last_conversation_block.source_role == "user"
            and self._snapshot_materialized_optimistic_submit(snapshot)
        ):
            return False
        return True

    @staticmethod
    def _snapshot_last_conversation_block(snapshot: BackendSnapshot) -> TranscriptBlock | None:
        for block in reversed(snapshot.message_blocks):
            if block.source_role in {"user", "assistant"}:
                return block
        return None

    @staticmethod
    def _snapshot_last_user_block(snapshot: BackendSnapshot) -> TranscriptBlock | None:
        for block in reversed(snapshot.message_blocks):
            if block.source_role == "user":
                return block
        return None

    @staticmethod
    def _message_blocks_equivalent(left: TranscriptBlock, right: TranscriptBlock) -> bool:
        left_preview = left.prompt_preview.strip()
        right_preview = right.prompt_preview.strip()
        if left_preview or right_preview:
            return left_preview == right_preview
        left_lines = tuple(line.plain_text for line in left.lines)
        right_lines = tuple(line.plain_text for line in right.lines)
        return left.source_role == right.source_role and left_lines == right_lines

    def _render_permission_overlay_body(self) -> str:
        return OverlayChromeFormatter.body_text(self._state.overlay)

    def _render_permission_overlay_detail_formatted_text(self) -> FormattedText:
        if self._state.overlay.kind != "permission" or not self._state.overlay.visible:
            return FormattedText([])
        fragments: StyleAndTextTuples = []
        body = self._render_permission_overlay_body().strip()
        if body:
            for index, line in enumerate(body.splitlines()):
                if index > 0:
                    fragments.append(("", "\n"))
                fragments.append(("class:overlay.body", line))
        preview_fragments = list(
            render_permission_overlay_preview_formatted_text(self._state.overlay)
        )
        if preview_fragments:
            if fragments:
                fragments.append(("", "\n\n"))
            fragments.extend(preview_fragments)
        return FormattedText(fragments)

    def _permission_overlay_detail_has_content(self) -> bool:
        return self._formatted_text_line_count(
            self._render_permission_overlay_detail_formatted_text()
        ) > 0

    def _render_permission_overlay_hint(self) -> str:
        return OverlayChromeFormatter.hint_text(self._state.overlay)

    def _reset_prompt_status_sync(self, session_id: str | None) -> None:
        self._prompt_status_sync_session_id = (session_id or "").strip()
        self._session_agent_synced = False
        self._last_session_agent = None
        self._plan_context_active = False
        self._pending_prompt_status = None
        self._pending_status_agent = None
        self._pending_outbound_agent = None
        set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
        self._refresh_composer_state()

    def _sync_prompt_status_from_session_agent(self, agent_name: str | None) -> None:
        mode, status = get_current_prompt_indicator()
        if mode != PromptMode.AGENT:
            return
        normalized_agent = (agent_name or "").strip()
        if not self._session_agent_synced:
            self._last_session_agent = normalized_agent or None
            self._session_agent_synced = True
            self._plan_context_active = normalized_agent == "plan"
            if normalized_agent == "plan":
                set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.PLAN)
            return

        target_status = self._pending_prompt_status
        expected_agent = (self._pending_status_agent or "").strip()
        if target_status is not None:
            if expected_agent and normalized_agent != expected_agent:
                self._last_session_agent = normalized_agent or None
                return
            set_current_prompt_indicator(PromptMode.AGENT, target_status)
            self._pending_prompt_status = None
            self._pending_status_agent = None
            self._last_session_agent = normalized_agent or None
            self._plan_context_active = normalized_agent == "plan"
            return

        previous_agent = self._last_session_agent
        self._last_session_agent = normalized_agent or None
        if previous_agent == self._last_session_agent:
            return
        if previous_agent != "plan" and normalized_agent == "plan":
            self._plan_context_active = True
            if status != PromptStatus.PLAN:
                set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.PLAN)
            return
        if previous_agent == "plan" and normalized_agent != "plan":
            self._plan_context_active = False
            if status == PromptStatus.PLAN:
                set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.ACCEPT_EDITS)

    def _begin_plan_exit_transition(self, next_status: PromptStatus) -> None:
        self._pending_prompt_status = next_status
        self._pending_status_agent = "build"
        self._pending_outbound_agent = "build"
        set_current_prompt_indicator(PromptMode.AGENT, next_status)

    def _cancel_local_plan_status(self, next_status: PromptStatus) -> None:
        self._pending_prompt_status = None
        self._pending_status_agent = None
        self._pending_outbound_agent = None
        set_current_prompt_indicator(PromptMode.AGENT, next_status)

    def _has_pending_plan_exit_transition(self) -> bool:
        return (
            (self._pending_outbound_agent or "").strip() == "build"
            and (self._pending_status_agent or "").strip() == "build"
        )

    def _clear_pending_plan_exit_transition(self) -> None:
        if (self._pending_status_agent or "").strip() == "build":
            self._pending_status_agent = None
        if (self._pending_outbound_agent or "").strip() == "build":
            self._pending_outbound_agent = None

    async def _apply_prompt_status(self, status: PromptStatus) -> None:
        if status == PromptStatus.PLAN:
            return
        session_id = (self._backend.session_id or "").strip()
        if not session_id:
            return
        await Session.set_runtime_permission(
            session_id,
            prompt_status_runtime_permissions(status),
        )

    async def _cycle_prompt_status(self) -> PromptStatus:
        mode, status = get_current_prompt_indicator()
        if mode == PromptMode.SHELL:
            return status
        if status == PromptStatus.PLAN:
            next_status = PromptStatus.DEFAULT
            if self._plan_context_active:
                self._begin_plan_exit_transition(next_status)
            else:
                self._cancel_local_plan_status(next_status)
            self._refresh_composer_state()
            await self._apply_prompt_status(next_status)
            return next_status
        next_status = status.cycle()
        if next_status == PromptStatus.PLAN:
            self._clear_pending_plan_exit_transition()
            self._pending_prompt_status = PromptStatus.PLAN
            self._pending_status_agent = "plan"
            self._pending_outbound_agent = None
        elif self._has_pending_plan_exit_transition():
            self._pending_prompt_status = next_status
            self._pending_status_agent = "build"
        else:
            self._pending_prompt_status = None
            self._pending_status_agent = None
            self._pending_outbound_agent = None
        set_current_prompt_indicator(mode, next_status)
        self._refresh_composer_state()
        await self._apply_prompt_status(next_status)
        return next_status

    def _set_prompt_mode(
        self,
        mode: PromptMode,
        *,
        preserve_history_navigation: bool = False,
    ) -> bool:
        current_mode, status = get_current_prompt_indicator()
        if current_mode == mode:
            self._refresh_composer_state(
                preserve_history_navigation=preserve_history_navigation,
            )
            return False
        set_current_prompt_indicator(mode, status)
        self._refresh_composer_state(
            preserve_history_navigation=preserve_history_navigation,
        )
        return True

    def _enter_shell_mode_from_empty_prompt(self) -> bool:
        if self._composer.buffer.text or self._has_pending_images():
            return False
        self._set_prompt_mode(PromptMode.SHELL)
        return True

    def _reset_prompt_mode_after_submit(self) -> None:
        self._set_prompt_mode(PromptMode.AGENT)

    def _display_input_text(self, *, text: str | None = None, mode: PromptMode | None = None) -> str:
        resolved_text = self._composer.buffer.text if text is None else text
        if mode is None:
            mode, _status = get_current_prompt_indicator()
        return PromptInputModeCodec.prepend_mode_character_to_input(resolved_text, mode)

    def _apply_display_input(
        self,
        display_text: str,
        *,
        preserve_history_navigation: bool,
    ) -> None:
        mode = PromptInputModeCodec.mode_from_input(display_text)
        value = PromptInputModeCodec.value_from_input(display_text)
        self._preserve_history_navigation_state = preserve_history_navigation
        try:
            self._set_prompt_mode(
                mode,
                preserve_history_navigation=preserve_history_navigation,
            )
            self._composer.buffer.set_document(
                Document(text=value, cursor_position=len(value)),
                bypass_readonly=True,
            )
        finally:
            self._preserve_history_navigation_state = False

    def _restore_display_input(
        self,
        *,
        mode: PromptMode,
        text: str,
        cursor_position: int,
        preserve_history_navigation: bool,
    ) -> None:
        self._preserve_history_navigation_state = preserve_history_navigation
        try:
            self._set_prompt_mode(
                mode,
                preserve_history_navigation=preserve_history_navigation,
            )
            self._composer.buffer.set_document(
                Document(text=text, cursor_position=cursor_position),
                bypass_readonly=True,
            )
        finally:
            self._preserve_history_navigation_state = False

    def _composer_cursor_at_start(self) -> bool:
        return self._composer.buffer.cursor_position <= 0

    def _exit_shell_mode_from_cursor_start(self) -> bool:
        mode, _status = get_current_prompt_indicator()
        if mode != PromptMode.SHELL or not self._composer_cursor_at_start():
            return False
        self._set_prompt_mode(PromptMode.AGENT)
        return True

    def _sync_composer_history_navigation_state(
        self,
        *,
        index: int | None,
        pending_text: str | None = None,
        pending_mode: PromptMode | None = None,
    ) -> None:
        for mode in self._composer_history_indexes:
            self._composer_history_indexes[mode] = index
        if pending_text is not None:
            for mode in self._composer_history_pending_text:
                self._composer_history_pending_text[mode] = pending_text
        if pending_mode is not None:
            self._composer_history_pending_mode = pending_mode

    def _focus_question_overlay_option(self, index: int) -> bool:
        if not ReplOverlayController.focus_question_option(self._state.overlay, index):
            return False
        self._refresh_overlay_detail()
        return True

    def _move_overlay_selection(self, step: int) -> bool:
        if not self._state.overlay.visible or not self._state.overlay.items:
            return False
        if (
            self._state.overlay.kind == "permission"
            and self._state.overlay.permission_input_mode is not None
        ):
            return False
        if not ReplOverlayController.move_selection(overlay=self._state.overlay, step=step):
            return False
        if self._state.overlay.kind == "model_picker":
            self._state.overlay.window_start = FixedWindowViewport.next_start(
                total_items=len(self._state.overlay.items),
                focus_index=self._state.overlay.selected_index,
                current_start=self._state.overlay.window_start,
                max_visible=10,
            )
        self._refresh_overlay_detail()
        return True

    def _handle_overlay_picker_surface_click(self, mouse_event: MouseEvent) -> bool:
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if not self._state.overlay.visible:
            return False
        self._focus_overlay_picker()
        return True

    def _handle_permission_overlay_surface_click(self, mouse_event: MouseEvent) -> bool:
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if self._state.overlay.kind != "permission" or not self._state.overlay.visible:
            return False
        self._focus_interrupt_overlay_options()
        return True

    def _handle_overlay_body_surface_click(self, mouse_event: MouseEvent) -> bool:
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if not self._state.overlay.visible:
            return False
        if self._application is not None:
            self._application.layout.focus(self._overlay_body_control)
        self._state.focus_label = "palette"
        self._state.footer_selection = "none"
        return True

    def _handle_permission_overlay_detail_surface_click(self, mouse_event: MouseEvent) -> bool:
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if self._state.overlay.kind != "permission" or not self._state.overlay.visible:
            return False
        if self._application is not None:
            self._application.layout.focus(self._permission_overlay_detail_control)
        self._state.focus_label = "palette"
        self._state.footer_selection = "none"
        return True

    def _handle_prompt_question_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if self._prompt_question_panel is None:
            return False
        self._focus_prompt_question_panel()
        return True

    def _scroll_overlay_body_lines(self, lines: int) -> bool:
        if not self._state.overlay.visible:
            return False
        return self._scroll_window_lines(self._overlay_body_window, lines, track_anchor=False)

    def _scroll_permission_overlay_detail_lines(self, lines: int) -> bool:
        if self._state.overlay.kind != "permission" or not self._state.overlay.visible:
            return False
        return self._scroll_window_lines(
            self._permission_overlay_detail_window,
            lines,
            track_anchor=False,
        )

    def _render_overlay_title(self) -> str:
        return OverlayChromeFormatter.title(
            self._state.overlay,
            queued_count=len(self._state.queued_interrupts),
        )

    def _render_overlay_picker_formatted_text(self) -> FormattedText:
        body_height = self._overlay_picker_body_height()
        return self._render_overlay_picker_formatted_text_for_height(body_height)

    def _render_overlay_picker_formatted_text_for_height(self, body_height: int) -> FormattedText:
        if self._state.overlay.kind == "model_picker":
            return self._render_model_picker_formatted_text_cached(
                width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 24),
                height=max(body_height, 1),
                include_search_box=True,
            )
        if self._state.overlay.kind == "theme_picker":
            return render_theme_picker_panel_formatted_text(
                self._state.overlay,
                width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 24),
                height=max(body_height, 1),
            )
        return render_prompt_local_picker_formatted_text(
            self._state.overlay,
            width=max(self._prompt_local_panel_width(), 24),
            height=max(self._prompt_local_picker_height(), 1),
        )

    def _overlay_picker_body_height(self) -> int:
        return self._prompt_local_picker_body_height()

    def _picker_search_active(self) -> bool:
        if not self._state.overlay.visible:
            return False
        if self._state.overlay.kind == "command_palette":
            return True
        return self._state.overlay.kind == "model_picker" and self._state.overlay.search_active

    def _prompt_local_model_picker_active(self) -> bool:
        return (
            self._state.overlay.visible
            and self._state.overlay.kind == "model_picker"
        )

    def _prompt_local_model_picker_search_active(self) -> bool:
        return self._prompt_local_model_picker_active() and self._state.overlay.search_active

    def _start_prompt_local_model_picker_search(self) -> bool:
        if not self._prompt_local_model_picker_active():
            return False
        self._state.overlay.search_active = True
        return True

    def _prompt_local_model_picker_search_input(self, text: str) -> bool:
        if not text or not self._prompt_local_model_picker_search_active():
            return False
        self._state.overlay.query += text
        self._rebuild_model_picker()
        return True

    def _prompt_local_model_picker_search_backspace(self) -> bool:
        if not self._prompt_local_model_picker_active():
            return False
        if not self._state.overlay.search_active:
            return False
        if self._state.overlay.query:
            self._state.overlay.query = self._state.overlay.query[:-1]
            self._rebuild_model_picker()
            return True
        self._state.overlay.search_active = False
        return True

    def _prompt_local_model_picker_accept_search(self) -> bool:
        if not self._prompt_local_model_picker_search_active():
            return False
        self._state.overlay.search_active = False
        return True

    def _prompt_local_picker_has_results(self) -> bool:
        return bool(
            self._state.overlay.items
            or self._state.overlay.detail_lines
            or self._state.overlay.body.strip()
        )

    def _prompt_local_picker_section_title(self) -> str:
        if self._state.overlay.kind == "model_picker" and not self._picker_search_active():
            return " Models "
        if self._state.overlay.kind == "theme_picker":
            return " Themes "
        if self._picker_search_active():
            return " Results "
        return " Choices "

    def _prompt_local_picker_hint_text(self) -> str:
        if self._state.overlay.kind == "model_picker" and self._picker_search_active():
            return ""
        return OverlayChromeFormatter.hint_text(self._state.overlay)

    def _prompt_local_picker_available_height(self) -> int:
        if self._prompt_floating_picker_active():
            return max(self._terminal_rows() - self._ACTIVE_PANEL_TRANSCRIPT_PEEK, 1)
        return self._prompt_local_panel_available_height()

    def _prompt_local_panel_available_height(self) -> int:
        return max(self._bottom_slot_max_height() - self._task_panel_total_height(), 1)

    def _prompt_local_picker_content_visual_lines(self) -> int:
        if not self._prompt_local_picker_has_results():
            return 0
        if self._state.overlay.kind == "model_picker":
            return self._model_picker_body_line_count_cached(
                width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 24),
                include_search_box=True,
            )
        if self._state.overlay.kind == "theme_picker":
            return theme_picker_body_line_count(
                self._state.overlay,
                width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 24),
            )
        content_width = max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 1)
        visual_lines = self._formatted_text_visual_line_count(
            render_overlay_formatted_text(self._state.overlay),
            width=content_width,
        )
        return max(visual_lines, 1)

    def _model_picker_cache_identity(
        self,
        *,
        width: int,
        include_search_box: bool,
        pinned_top_line_count: int | None,
    ) -> tuple[Any, ...]:
        overlay = self._state.overlay
        return (
            width,
            include_search_box,
            pinned_top_line_count,
            overlay.visible,
            overlay.kind,
            overlay.loading,
            overlay.search_active,
            overlay.query,
            overlay.body,
            overlay.selected_index,
            overlay.window_start,
            tuple(overlay.items),
            TuiThemeCatalog.current_setting(),
        )

    def _render_model_picker_formatted_text_cached(
        self,
        *,
        width: int,
        height: int,
        include_search_box: bool,
        pinned_top_line_count: int | None = None,
    ) -> FormattedText:
        cache_key = self._model_picker_cache_identity(
            width=width,
            include_search_box=include_search_box,
            pinned_top_line_count=pinned_top_line_count,
        ) + (height,)
        if cache_key == self._model_picker_render_cache_key:
            return self._model_picker_render_cache_value
        rendered = render_model_picker_panel_formatted_text(
            self._state.overlay,
            width=width,
            height=height,
            include_search_box=include_search_box,
            pinned_top_line_count=pinned_top_line_count,
        )
        self._model_picker_render_cache_key = cache_key
        self._model_picker_render_cache_value = rendered
        return rendered

    def _model_picker_body_line_count_cached(
        self,
        *,
        width: int,
        include_search_box: bool,
    ) -> int:
        cache_key = self._model_picker_cache_identity(
            width=width,
            include_search_box=include_search_box,
            pinned_top_line_count=None,
        )
        if cache_key == self._model_picker_line_count_cache_key:
            return self._model_picker_line_count_cache_value
        line_count = model_picker_body_line_count(
            self._state.overlay,
            width=width,
            include_search_box=include_search_box,
        )
        self._model_picker_line_count_cache_key = cache_key
        self._model_picker_line_count_cache_value = line_count
        return line_count

    def _picker_layout_state_for_available_height(
        self,
        available_height: int,
    ) -> PromptLocalPickerLayoutState:
        content_visual_lines = self._prompt_local_picker_content_visual_lines()
        if self._state.overlay.kind == "model_picker":
            body_height = min(content_visual_lines, max(available_height - 1, 0))
            return PromptLocalPickerLayoutState(
                show_title=False,
                search_mode="hidden",
                results_mode="hidden",
                show_hint=False,
                body_height=body_height,
            )
        if self._state.overlay.kind == "theme_picker":
            body_height = min(content_visual_lines, max(available_height - 1, 0))
            return PromptLocalPickerLayoutState(
                show_title=False,
                search_mode="hidden",
                results_mode="hidden",
                show_hint=False,
                body_height=body_height,
            )
        if self._state.overlay.kind == "rewind_mode":
            chrome_height = 2 if available_height >= 3 else 0
            show_title = chrome_height == 2
            show_hint = bool(self._prompt_local_picker_hint_text()) and available_height >= 4
            chrome_height += 1 if show_hint else 0
            body_height = min(content_visual_lines, max(available_height - chrome_height, 0))
            return PromptLocalPickerLayoutState(
                show_title=show_title,
                search_mode="hidden",
                results_mode="plain" if body_height > 0 else "hidden",
                show_hint=show_hint,
                body_height=body_height,
            )
        needs_search = self._picker_search_active()
        has_results = self._prompt_local_picker_has_results()
        body_height = 1 if has_results else 0
        remaining_height = available_height - ((1 if needs_search else 0) + body_height)
        show_title = remaining_height > 0
        if show_title:
            remaining_height -= 1

        search_mode: Literal["hidden", "section", "inline"] = "hidden"
        if needs_search:
            search_mode = "inline"
            if remaining_height >= 2:
                search_mode = "section"
                remaining_height -= 2

        results_mode: Literal["hidden", "section", "plain"] = "hidden"
        if has_results:
            results_mode = "plain"
            if remaining_height >= 2:
                results_mode = "section"
                remaining_height -= 2
            content_visual_lines = self._prompt_local_picker_content_visual_lines()
            extra_body_lines = min(remaining_height, max(content_visual_lines - body_height, 0))
            body_height += extra_body_lines
            remaining_height -= extra_body_lines

        show_hint = bool(self._prompt_local_picker_hint_text()) and remaining_height > 0
        return PromptLocalPickerLayoutState(
            show_title=show_title,
            search_mode=search_mode,
            results_mode=results_mode,
            show_hint=show_hint,
            body_height=body_height,
        )

    def _prompt_local_picker_layout_state(self) -> PromptLocalPickerLayoutState:
        return self._picker_layout_state_for_available_height(
            self._prompt_local_picker_available_height()
        )

    def _prompt_local_picker_body_height(self) -> int:
        return self._prompt_local_picker_layout_state().body_height

    def _prompt_local_picker_chrome_height(self) -> int:
        layout_state = self._prompt_local_picker_layout_state()
        return self._prompt_local_picker_chrome_height_for_layout(layout_state)

    def _prompt_local_picker_chrome_height_for_layout(
        self,
        layout_state: PromptLocalPickerLayoutState,
    ) -> int:
        if self._state.overlay.kind == "rewind_mode":
            height = 4 if layout_state.show_title else 0
        elif self._state.overlay.kind in {"model_picker", "theme_picker"}:
            height = 3 if layout_state.show_title else 0
        else:
            height = 2 if layout_state.show_title else 0
        if layout_state.search_mode == "section":
            height += 3
        elif layout_state.search_mode == "inline":
            height += 1
        if layout_state.results_mode == "section":
            height += 2
        if (
            self._state.overlay.kind == "model_picker"
            and layout_state.show_hint
            and layout_state.body_height > 0
        ):
            height += _MODEL_PICKER_HINT_GAP_HEIGHT
        if layout_state.show_hint:
            height += 1
        return height

    def _build_prompt_local_config_panel_text_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("/")
        def _handle_slash(_event) -> None:
            if self._prompt_local_config_panel_search_input("/"):
                self._invalidate()
                return
            if self._prompt_local_config_panel_character("/"):
                self._invalidate()
                return
            if self._start_prompt_local_config_panel_search():
                self._invalidate()

        @kb.add("backspace")
        def _handle_backspace(_event) -> None:
            if self._prompt_local_config_panel_search_backspace():
                self._invalidate()
                return
            if self._prompt_local_config_panel_backspace():
                self._invalidate()

        @kb.add("c-y")
        def _handle_toggle_api_key(_event) -> None:
            if not self._provider_panel_api_key_toggle_available():
                return
            self._provider_panel.toggle_api_key_reveal()
            self._invalidate()

        @kb.add("<any>")
        def _handle_any(event) -> None:
            data = event.data
            if not data or not data.isprintable():
                return
            if self._prompt_local_config_panel_search_input(data):
                self._invalidate()
                return
            if self._prompt_local_config_panel_character(data):
                self._invalidate()

        return kb

    def _build_prompt_local_picker_text_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("/")
        def _handle_slash(_event) -> None:
            if self._prompt_local_model_picker_search_input("/"):
                self._invalidate()
                return
            if self._start_prompt_local_model_picker_search():
                self._invalidate()

        @kb.add("backspace")
        def _handle_backspace(_event) -> None:
            if self._prompt_local_model_picker_search_backspace():
                self._invalidate()

        @kb.add("space")
        def _handle_space(_event) -> None:
            if self._prompt_local_model_picker_search_input(" "):
                self._invalidate()

        @kb.add("<any>")
        def _handle_any(event) -> None:
            data = event.data
            if not data or not data.isprintable() or data.isspace():
                return
            if self._prompt_local_model_picker_search_input(data):
                self._invalidate()

        return kb

    def _build_sidebar_control_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        return kb

    def _build_prompt_question_panel_control_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add(Keys.Any)
        def _question_panel_text_input(event) -> None:
            self._clear_pending_escape()
            panel = self._prompt_question_panel
            if panel is None or not panel.is_editing_selected_input():
                return
            key = None
            data = getattr(event, "data", "")
            if getattr(event, "key_sequence", None):
                with suppress(Exception):
                    key = event.key_sequence[-1].key
            if key in {Keys.Backspace, Keys.ControlH}:
                panel.pop_selected_input_char()
                event.app.invalidate()
                return
            if key == Keys.ControlM:
                if self._dispatch_prompt_question_key(UiKeyEvent.ENTER):
                    event.app.invalidate()
                return
            if key == Keys.Escape:
                if self._dispatch_prompt_question_key(UiKeyEvent.ESCAPE):
                    event.app.invalidate()
                return
            if key in {Keys.Tab, Keys.ControlI}:
                if self._dispatch_prompt_question_key(UiKeyEvent.TAB):
                    event.app.invalidate()
                return
            if data == " ":
                panel.append_selected_input_text(" ")
                event.app.invalidate()
                return
            if data and len(data) == 1 and data.isprintable():
                panel.append_selected_input_text(data)
                event.app.invalidate()

        return kb

    def _notify_config_panel(self, message: str) -> None:
        self._config_panel_toast_text = message
        self._invalidate()

    def _notify_mcp_panel(self, message: str) -> None:
        self._mcp_panel_toast_text = message
        self._invalidate()

    def _notify_provider_panel(self, message: str) -> None:
        del message
        self._invalidate()

    def _notify_resume_panel(self, message: str) -> None:
        self._resume_panel_toast_text = message
        self._invalidate()

    def _notify_rewind_panel(self, message: str) -> None:
        self._rewind_panel_toast_text = message
        self._invalidate()

    def _notify_teams_panel(self, message: str) -> None:
        self._teams_panel_toast_text = message
        self._invalidate()

    def _request_provider_panel_refresh(self) -> None:
        self._invalidate()

    def _apply_saved_config_runtime_preferences(self, settings: ProjectSettings) -> None:
        model_label = ""
        if settings.common.chat.default is not None:
            provider_id = settings.common.chat.default.provider.strip()
            model_id = settings.common.chat.default.model.strip()
            if provider_id and model_id:
                model_label = f"{provider_id}/{model_id}"
        if not model_label:
            try:
                provider_id = model_card_manager.default_provider_for_project(
                    settings.project_root
                )
                model_id = model_card_manager.default_model_for_project(
                    settings.project_root
                )
                model_label = f"{provider_id}/{model_id}"
            except Exception:
                model_label = ""
        set_current_model_label(model_label)
        set_thinking_stream_enabled(bool(settings.common.chat.reasoning.enabled))
        self._refresh_composer_state()
        self._invalidate()

    def _render_config_panel_formatted_text(self) -> FormattedText:
        return self._config_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("config_panel"),
            toast_text=self._config_panel_toast_text,
        )

    def _render_status_panel_formatted_text(self) -> FormattedText:
        return self._status_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("status_panel"),
        )

    def _render_provider_panel_formatted_text(self) -> FormattedText:
        return self._provider_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("provider_panel"),
            toast_text="",
        )

    def _render_resume_panel_formatted_text(self) -> FormattedText:
        return self._resume_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("resume_panel"),
            toast_text=self._resume_panel_toast_text,
        )

    def _render_rewind_panel_formatted_text(self) -> FormattedText:
        return self._rewind_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("rewind_panel"),
            toast_text=self._rewind_panel_toast_text,
        )

    def _render_teams_panel_formatted_text(self) -> FormattedText:
        return self._teams_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("teams_panel"),
            toast_text=self._teams_panel_toast_text,
        )

    def _render_mcp_panel_formatted_text(self) -> FormattedText:
        return self._mcp_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_config_panel_render_height("mcp_panel"),
            toast_text=self._mcp_panel_toast_text,
        )

    def _render_btw_panel_formatted_text(self) -> FormattedText:
        return self._btw_panel.render(
            width=self._prompt_local_panel_width(),
            height=self._prompt_local_panel_height(),
        )

    def _active_prompt_local_config_panel_kind(self) -> str:
        if self._btw_panel.is_open:
            return "btw_panel"
        if self._status_panel.is_open:
            return "status_panel"
        if self._mcp_panel.is_open:
            return "mcp_panel"
        if self._provider_panel.is_open:
            return "provider_panel"
        if self._resume_panel.is_open:
            return "resume_panel"
        if self._rewind_panel.is_open:
            return "rewind_panel"
        if self._tasks_panel_open:
            return "tasks_panel"
        if self._teams_panel.is_open:
            return "teams_panel"
        if self._config_panel.is_open:
            return "config_panel"
        return ""

    def _close_prompt_local_panels(self) -> None:
        if self._btw_panel.is_open:
            self._request_btw_stop()
            self._btw_panel.close()
        self._tasks_panel_open = False
        if self._status_panel.is_open:
            self._status_panel.close()
        if self._config_panel.is_open:
            self._config_panel.close()
            self._config_panel_toast_text = ""
        if self._mcp_panel.is_open:
            self._mcp_panel.close()
            self._mcp_panel_toast_text = ""
        if self._provider_panel.is_open:
            self._provider_panel.close()
            self._provider_panel_toast_text = ""
        if self._resume_panel.is_open:
            self._resume_panel.close()
            self._resume_panel_toast_text = ""
        if self._rewind_panel.is_open:
            self._rewind_panel.close()
            self._rewind_panel_toast_text = ""
        if self._teams_panel.is_open:
            self._teams_panel.close()
            self._teams_panel_toast_text = ""
        self._sync_prompt_local_config_panel_search_field()

    def _open_help_overlay(self) -> None:
        if self._prompt_local_config_panel_active():
            self._close_prompt_local_panels()
            self._force_full_redraw()
        self._state.footer_selection = "none"
        ReplOverlayController.open_help(self._state.overlay)
        self._focus_composer()

    def _render_sidebar_title(self) -> str:
        return " Background tasks "

    def _render_tasks_panel_title(self) -> str:
        if self._sidebar_viewer_active():
            return self._render_sidebar_detail_title()
        return self._render_sidebar_title()

    def _render_sidebar_detail_title(self) -> str:
        item = self._current_viewed_sidebar_item()
        if item is None:
            return " Details "
        if item.kind == "shell":
            return " Shell details "
        if item.agent_type == "dream":
            return " Dream details "
        return " Agent details "

    def _render_sidebar_detail_formatted_text(self) -> FormattedText:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None or not self._task_panel_detail_visible():
            return FormattedText([])
        return TaskSidebarFormatter.render_viewer_detail_formatted_text(
            snapshot,
            viewed_index=self._state.sidebar.viewed_index,
            limit=self._state.sidebar.item_limit,
            width=self._task_panel_detail_width(),
        )

    def _render_task_panel_hint_text(self) -> str:
        if not self._task_panel_visible():
            return ""
        if self._state.sidebar.task_snapshot is None:
            return ""
        item = self._current_sidebar_action_item()
        actions: list[str] = []
        if self._sidebar_viewer_active():
            actions.append("← to go back")
            actions.append("Esc/Enter/Space to close")
        else:
            actions.append("↑/↓ to select")
            if self._sidebar_selected_switches_session():
                actions.append("Enter to return")
            else:
                actions.append("Enter to view")
            actions.append("←/Esc to close")
        if (
                item is not None
                and item.status == "running"
                and not TaskSidebarFormatter._is_synthetic_leader(item)
        ):
            actions.append("x to stop")
        return " · ".join(actions)

    def _render_tasks_panel_hint_text(self) -> str:
        snapshot = self._state.sidebar.task_snapshot
        actions: list[str] = []
        if snapshot is None or TaskPanelFormatter.selection_count(snapshot) <= 0:
            return "←/Esc to close"
        item = self._current_sidebar_action_item()
        if self._sidebar_viewer_active():
            actions.append("←/Esc to exit live view")
            return " · ".join(actions)
        elif self._tasks_panel_preview_active():
            actions.append("Enter to open live view")
            actions.append("←/Esc to go back")
        else:
            actions.append("↑/↓ to select")
            actions.append("Enter to preview")
            actions.append("←/Esc to close")
        if item is not None and item.status == "running" and not TaskSidebarFormatter._is_synthetic_leader(item):
            actions.append("x to stop")
        if any(
            agent.is_running and agent.agent_type not in {"teammate", "dream"}
            for agent in snapshot.agents
        ):
            actions.append("ctrl+x ctrl+k to stop all agents")
        return " · ".join(actions)

    def _current_selected_sidebar_item(self) -> TaskItem | None:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None or self._state.sidebar.selected_index < 0:
            return None
        if self._tasks_panel_open:
            return TaskPanelFormatter.item_for_index(
                snapshot,
                self._state.sidebar.selected_index,
            )
        return TaskSidebarFormatter.item_for_index(
            snapshot,
            index=self._state.sidebar.selected_index,
            limit=self._state.sidebar.item_limit,
        )

    def _current_sidebar_action_item(self) -> TaskItem | None:
        viewed_item = self._current_viewed_sidebar_item()
        if viewed_item is not None:
            return viewed_item
        return self._current_selected_sidebar_item()

    def _tasks_panel_preview_active(self) -> bool:
        return self._tasks_panel_open and self._state.sidebar.tasks_panel_preview_active

    def _current_tasks_panel_detail_item(self) -> TaskItem | None:
        if not self._tasks_panel_open:
            return None
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return None
        if self._sidebar_viewer_active():
            return TaskPanelFormatter.item_for_index(
                snapshot,
                self._state.sidebar.viewed_index,
            )
        if not self._tasks_panel_preview_active():
            return None
        target = self._state.sidebar.selected_index
        if target < 0:
            target = TaskPanelFormatter.clamp_viewed_index(
                snapshot,
                self._state.sidebar.viewed_index,
            )
        return TaskPanelFormatter.item_for_index(snapshot, target)

    async def _stop_current_sidebar_item(self) -> bool:
        item = self._current_sidebar_action_item()
        if (
                item is None
                or item.status != "running"
                or TaskSidebarFormatter._is_synthetic_leader(item)
        ):
            return False
        message = await self._task_actions.stop_item(item)
        await self._refresh_state()
        self._set_footer_message(message, transient=True)
        if self._task_panel_visible() and self._state.focus_label == "sidebar":
            self._focus_sidebar()
        return True

    def _sidebar_empty_hint_text(self) -> str | None:
        if self._state.sidebar.task_snapshot is not None:
            return None
        if self._state.footer_display_mode != "message":
            return None
        hint = self._state.footer_status.strip()
        return hint or None

    def _set_footer_message(
            self,
            message: str,
            *,
            transient: bool = False,
            duration: float | None = None,
    ) -> None:
        self._state.footer_status = message
        self._state.footer_display_mode = "message" if message else "context"

        existing_task = self._footer_message_task
        self._footer_message_task = None
        self._footer_message_deadline = None
        if existing_task is not None and not existing_task.done():
            existing_task.cancel()

        if not transient or not message:
            return

        delay = (
            self._FOOTER_TRANSIENT_MESSAGE_SECONDS
            if duration is None
            else max(duration, 0.0)
        )
        deadline = time.monotonic() + delay
        self._footer_message_deadline = deadline

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _clear_after_delay(
                expected_message: str,
                expected_deadline: float,
        ) -> None:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return
            if self._footer_message_deadline != expected_deadline:
                return
            self._footer_message_deadline = None
            self._footer_message_task = None
            if (
                self._state.footer_display_mode == "message"
                and self._state.footer_status == expected_message
            ):
                self._state.footer_status = ""
                self._state.footer_display_mode = "context"
                self._invalidate()

        self._footer_message_task = loop.create_task(
            _clear_after_delay(message, deadline)
        )

    def _clear_footer_message(self) -> None:
        self._footer_message_deadline = None
        task = self._footer_message_task
        self._footer_message_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._state.footer_status = ""
        self._state.footer_display_mode = "context"

    def _has_active_transient_footer_message(self) -> bool:
        deadline = self._footer_message_deadline
        if deadline is None:
            return False
        if self._state.footer_display_mode != "message":
            self._footer_message_deadline = None
            return False
        if not self._state.footer_status.strip():
            self._footer_message_deadline = None
            return False
        if time.monotonic() >= deadline:
            self._footer_message_deadline = None
            return False
        return True

    def _has_pending_images(self) -> bool:
        return bool(self._state.composer.pending_images)

    def _pending_image_id_set(self) -> set[int]:
        return {
            attachment.id
            for attachment in self._state.composer.pending_images
            if attachment.id > 0
        }

    def _pending_pasted_text_id_set(self) -> set[int]:
        return {
            attachment.id
            for attachment in self._state.composer.pending_pasted_texts
            if attachment.id > 0
        }

    def _clear_pending_images(self) -> None:
        refs = self._inline_image_refs()
        if refs:
            updated = self._composer.buffer.text
            cursor = self._composer.buffer.cursor_position
            for reference in reversed(refs):
                updated, cursor = InlineImageReferenceCodec.remove_reference(
                    updated,
                    reference,
                )
            self._composer.buffer.set_document(
                Document(
                    text=updated,
                    cursor_position=min(cursor, len(updated)),
                ),
                bypass_readonly=True,
            )
        self._state.composer.pending_images.clear()

    def _pasted_text_refs(self, text: str | None = None) -> list[PastedTextReference]:
        content = self._composer.buffer.text if text is None else text
        valid_ids = self._pending_pasted_text_id_set()
        return [
            reference
            for reference in PastedTextReferenceCodec.parse(content)
            if reference.id in valid_ids
        ]

    def _selected_pasted_text_ref(self) -> PastedTextReference | None:
        if self._application is not None and self._application.layout.current_control is not self._composer.control:
            return None
        for reference in self._pasted_text_refs():
            if reference.start == self._composer.buffer.cursor_position:
                return reference
        return None

    def _pasted_text_ref_before_cursor(self) -> PastedTextReference | None:
        if self._application is not None and self._application.layout.current_control is not self._composer.control:
            return None
        for reference in reversed(self._pasted_text_refs()):
            if reference.end == self._composer.buffer.cursor_position:
                return reference
        return None

    def _containing_pasted_text_ref(self) -> PastedTextReference | None:
        for reference in self._pasted_text_refs():
            if reference.start < self._composer.buffer.cursor_position < reference.end:
                return reference
        return None

    def _clear_pending_pasted_texts(self) -> None:
        refs = self._pasted_text_refs()
        if refs:
            updated = self._composer.buffer.text
            for reference in reversed(refs):
                updated = (
                    updated[:reference.start]
                    + updated[reference.end:]
                )
            self._composer.buffer.set_document(
                Document(
                    text=updated,
                    cursor_position=min(self._composer.buffer.cursor_position, len(updated)),
                ),
                bypass_readonly=True,
            )
        self._state.composer.pending_pasted_texts.clear()

    def _prune_unreferenced_pending_pasted_texts(self) -> None:
        referenced = {reference.id for reference in self._pasted_text_refs()}
        if not referenced:
            self._state.composer.pending_pasted_texts.clear()
            return
        self._state.composer.pending_pasted_texts = [
            attachment
            for attachment in self._state.composer.pending_pasted_texts
            if attachment.id in referenced
        ]

    def _attach_pasted_text_reference(self, text: str) -> bool:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
        if not normalized:
            return False
        num_lines = PastedTextReferenceCodec.line_count(normalized)
        max_lines = min(max(self._terminal_rows() - 10, 0), 2)
        if len(normalized) <= ReplScreen._PASTE_THRESHOLD and num_lines <= max_lines:
            return False
        attachment = PendingPastedTextAttachment(
            id=self._next_pending_pasted_text_id,
            content=normalized,
            line_count=num_lines,
        )
        self._next_pending_pasted_text_id += 1
        self._state.composer.pending_pasted_texts.append(attachment)
        self._insert_text_at_buffer_cursor(
            buffer=self._composer.buffer,
            text=self._pasted_text_ref_insert_text(attachment),
        )
        return True

    def _inline_image_refs(self, text: str | None = None) -> list[InlineImageReference]:
        content = self._composer.buffer.text if text is None else text
        valid_ids = self._pending_image_id_set()
        return [
            reference
            for reference in InlineImageReferenceCodec.parse(content)
            if reference.id in valid_ids
        ]

    def _selected_inline_image_ref(self) -> InlineImageReference | None:
        if self._application is not None and self._application.layout.current_control is not self._composer.control:
            return None
        for reference in self._inline_image_refs():
            if reference.start == self._composer.buffer.cursor_position:
                return reference
        return None

    def _inline_image_ref_before_cursor(self) -> InlineImageReference | None:
        if self._application is not None and self._application.layout.current_control is not self._composer.control:
            return None
        for reference in reversed(self._inline_image_refs()):
            if reference.end == self._composer.buffer.cursor_position:
                return reference
        return None

    def _containing_inline_image_ref(self) -> InlineImageReference | None:
        for reference in self._inline_image_refs():
            if reference.start < self._composer.buffer.cursor_position < reference.end:
                return reference
        return None

    def _composer_cursor_at_inline_image_chip(self) -> bool:
        return (
            self._selected_inline_image_ref() is not None
            or self._selected_pasted_text_ref() is not None
        )

    def _inline_image_ref_insert_text(self, image_id: int) -> str:
        ref = InlineImageReferenceCodec.format(image_id)
        before = self._composer.buffer.document.text_before_cursor
        prefix = "" if not before or before[-1].isspace() else " "
        return f"{prefix}{ref}"

    def _pasted_text_ref_insert_text(self, attachment: PendingPastedTextAttachment) -> str:
        ref = PastedTextReferenceCodec.format(attachment.id, attachment.line_count)
        before = self._composer.buffer.document.text_before_cursor
        prefix = "" if not before or before[-1].isspace() else " "
        return f"{prefix}{ref}"

    def _prune_unreferenced_pending_images(self) -> None:
        referenced = {reference.id for reference in self._inline_image_refs()}
        if not referenced:
            if self._state.composer.pending_images:
                self._clear_pending_images()
            return
        self._state.composer.pending_images = [
            attachment
            for attachment in self._state.composer.pending_images
            if attachment.id in referenced
        ]

    def _remove_inline_image_reference(
        self,
        reference: InlineImageReference,
    ) -> bool:
        updated_text, cursor_position = InlineImageReferenceCodec.remove_reference(
            self._composer.buffer.text,
            reference,
        )
        self._composer.buffer.set_document(
            Document(text=updated_text, cursor_position=cursor_position),
            bypass_readonly=True,
        )
        self._state.composer.pending_images = [
            attachment
            for attachment in self._state.composer.pending_images
            if attachment.id != reference.id
        ]
        return True

    def _remove_pasted_text_reference(
        self,
        reference: PastedTextReference,
    ) -> bool:
        updated = (
            self._composer.buffer.text[:reference.start]
            + self._composer.buffer.text[reference.end:]
        )
        self._composer.buffer.set_document(
            Document(text=updated, cursor_position=min(reference.start, len(updated))),
            bypass_readonly=True,
        )
        self._state.composer.pending_pasted_texts = [
            attachment
            for attachment in self._state.composer.pending_pasted_texts
            if attachment.id != reference.id
        ]
        return True

    def _select_previous_inline_image_reference(self) -> bool:
        image_ref = self._inline_image_ref_before_cursor()
        pasted_ref = self._pasted_text_ref_before_cursor()
        reference = image_ref or pasted_ref
        if reference is None:
            return False
        self._composer.buffer.cursor_position = reference.start
        return True

    def _advance_past_selected_inline_image_reference(self) -> bool:
        reference = self._selected_inline_image_ref() or self._selected_pasted_text_ref()
        if reference is None:
            return False
        self._composer.buffer.cursor_position = reference.end
        return True

    def _normalize_inline_image_lazy_space(
        self,
        *,
        previous_text: str,
        previous_cursor: int,
        current_text: str,
        current_cursor: int,
    ) -> tuple[str, int] | None:
        if len(current_text) != len(previous_text) + 1:
            return None
        if current_cursor != previous_cursor + 1:
            return None
        if current_cursor <= 0 or previous_cursor < 0:
            return None
        if current_text[:previous_cursor] != previous_text[:previous_cursor]:
            return None
        if current_text[current_cursor:] != previous_text[previous_cursor:]:
            return None
        inserted_text = current_text[previous_cursor:current_cursor]
        if not inserted_text or inserted_text.isspace():
            return None
        previous_ref = None
        valid_image_ids = self._pending_image_id_set()
        for reference in reversed(InlineImageReferenceCodec.parse(previous_text)):
            if reference.id in valid_image_ids and reference.end == previous_cursor:
                previous_ref = reference
                break
        if previous_ref is None:
            valid_pasted_text_ids = self._pending_pasted_text_id_set()
            for reference in reversed(PastedTextReferenceCodec.parse(previous_text)):
                if reference.id in valid_pasted_text_ids and reference.end == previous_cursor:
                    previous_ref = reference
                    break
        if previous_ref is None:
            return None
        if current_text[current_cursor:].startswith((" ", "\n")):
            return None
        normalized = (
            f"{current_text[:previous_cursor]} "
            f"{inserted_text}"
            f"{current_text[current_cursor:]}"
        )
        return normalized, current_cursor + 1

    def _attach_image_payload(
        self,
        payload: ImagePayload,
        *,
        filename: str | None = None,
    ) -> bool:
        next_image_id = self._next_pending_image_id
        attachment = PendingImageAttachment.from_payload(
            payload,
            fallback_filename=filename or f"pasted-image-{next_image_id}",
        )
        if attachment is None:
            return False
        attachment = PendingImageAttachment(
            id=next_image_id,
            payload_type=attachment.payload_type,
            media_type=attachment.media_type,
            data=attachment.data,
            filename=attachment.filename,
            width=attachment.width,
            height=attachment.height,
        )
        self._next_pending_image_id = next_image_id + 1
        if filename:
            attachment = PendingImageAttachment(
                id=attachment.id,
                payload_type=attachment.payload_type,
                media_type=attachment.media_type,
                data=attachment.data,
                filename=filename,
                width=attachment.width,
                height=attachment.height,
            )
        self._state.composer.pending_images.append(attachment)
        self._insert_text_at_buffer_cursor(
            buffer=self._composer.buffer,
            text=self._inline_image_ref_insert_text(attachment.id),
        )
        return True

    def _attach_clipboard_image(self) -> bool:
        try:
            payload = read_clipboard_image()
        except ClipboardDependencyError as exc:
            self._state.footer_status = str(exc)
            self._state.footer_display_mode = "message"
            return False
        if payload is None:
            return False
        return self._attach_image_payload(payload)

    def _attach_pasted_image_paths(self, text: str) -> bool:
        paths = split_pasted_paths(text)
        if not paths:
            return False
        attachments: list[tuple[ImagePayload, str]] = []
        for path in paths:
            payload = read_image_file(path.as_posix())
            if payload is None:
                return False
            attachments.append((payload, path.name))
        attached = False
        for payload, filename in attachments:
            if self._attach_image_payload(payload, filename=filename):
                attached = True
        return attached

    def _pending_images_user_input_payloads(self) -> list[dict[str, object]]:
        attachments_by_id = {
            attachment.id: attachment
            for attachment in self._state.composer.pending_images
            if attachment.id > 0
        }
        payloads: list[dict[str, object]] = []
        for image_id in InlineImageReferenceCodec.referenced_ids(self._composer.buffer.text):
            attachment = attachments_by_id.get(image_id)
            if attachment is None:
                continue
            payloads.append(attachment.to_user_input_payload())
        return payloads

    def _pending_pasted_text_user_input_payloads(self) -> list[dict[str, object]]:
        attachments_by_id = {
            attachment.id: attachment
            for attachment in self._state.composer.pending_pasted_texts
            if attachment.id > 0
        }
        payloads: list[dict[str, object]] = []
        for text_id in PastedTextReferenceCodec.referenced_ids(self._composer.buffer.text):
            attachment = attachments_by_id.get(text_id)
            if attachment is None:
                continue
            payloads.append(attachment.to_user_input_payload())
        return payloads

    def _render_composer_placeholder(self) -> FormattedText:
        if self._state.overlay.visible and self._state.overlay.kind == "help":
            return FormattedText([])
        if self._prompt_suggestion_visible():
            return FormattedText([])
        if self._composer.buffer.text.strip():
            return FormattedText([])
        if self._state.pending_user_echo.strip():
            return FormattedText([])
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.SHELL:
            return FormattedText([("class:composer.placeholder", "Run a shell command or /command")])
        target_label = self._composer_target_badge_label()
        if target_label:
            target = self._current_prompt_target()
            target_style = "class:composer.placeholder"
            if target is not None:
                _name, color = target
                resolved_color = resolve_teammate_color(color)
                if resolved_color:
                    target_style = f"{target_style} fg:{resolved_color}"
            return FormattedText([
                ("class:composer.placeholder", "Message "),
                (target_style, target_label),
                ("class:composer.placeholder", "..."),
            ])
        if self._state.busy:
            return FormattedText([])
        if self._state.message_blocks or self._state.transcript.strip():
            return FormattedText([])
        return FormattedText([])

    def _should_show_composer_suggestions(self) -> bool:
        return (
            bool(self._state.composer.suggestions)
            and not self._state.overlay.visible
            and self._state.focus_label == "composer"
        )

    def _should_float_composer_suggestions(self) -> bool:
        return self._should_show_composer_suggestions()

    def _composer_overlay_anchor_offset(self) -> int:
        return self._bottom_stack_render_height()

    def _composer_overlay_padding(self) -> int:
        return 1

    def _composer_overlay_left_offset(self) -> int:
        return (
            self._BOTTOM_INSET
            + self._COMPOSER_MODE_WIDTH
            + self._COMPOSER_ROW_GAP
        )

    def _composer_overlay_content_width(self) -> int:
        terminal_columns = self._terminal_columns()
        return max(terminal_columns - (self._BOTTOM_INSET * 2), 18)

    def _composer_overlay_width(self) -> int:
        terminal_columns = self._terminal_columns()
        max_width = max(
            terminal_columns - self._composer_overlay_left_offset() - self._BOTTOM_INSET,
            18,
        )
        content_width = min(
            SuggestionFormatter.overlay_window_width(
                suggestions=self._state.composer.suggestions,
                selected_index=self._state.composer.selected_suggestion_index,
                columns=max(max_width - (self._composer_overlay_padding() * 2), 18),
            ),
            max(max_width - (self._composer_overlay_padding() * 2), 18),
        )
        return min(content_width + (self._composer_overlay_padding() * 2), max_width)

    def _bottom_slot_max_height(self) -> int:
        terminal_rows = self._terminal_rows()
        if self._prompt_bottom_dock_panel_active() or self._task_panel_visible():
            return max(terminal_rows - self._ACTIVE_PANEL_TRANSCRIPT_PEEK, 1)
        return max(terminal_rows // 2, 1)

    def _bottom_slot_render_height(self) -> int:
        return self._composer_suggestions_height() + self._bottom_stack_render_height()

    def _bottom_stack_content_height(self) -> int:
        if self._task_panel_visible():
            return self._task_panel_total_height()
        return (
            self._footer_stack_height()
            + self._task_panel_total_height()
            + self._composer_panel_height()
        )

    def _bottom_stack_render_height(self) -> int:
        available_height = max(
            self._bottom_slot_max_height() - self._composer_suggestions_height(),
            1,
        )
        return min(self._bottom_stack_content_height(), available_height)

    def _prompt_local_picker_active(self) -> bool:
        return (
            self._state.overlay.visible
            and self._state.overlay.kind in {
                "command_palette",
                "model_picker",
                "theme_picker",
                "rewind_mode",
            }
        )

    def _prompt_floating_picker_active(self) -> bool:
        return (
            self._state.overlay.visible
            and self._state.overlay.kind in {"model_picker", "theme_picker"}
        )

    def _prompt_docked_picker_active(self) -> bool:
        return self._prompt_local_picker_active() and not self._prompt_floating_picker_active()

    def _prompt_local_config_panel_active(self) -> bool:
        return bool(self._active_prompt_local_config_panel_kind())

    def _prompt_local_panel_active(self) -> bool:
        return self._prompt_local_picker_active() or self._prompt_local_config_panel_active()

    def _prompt_bottom_dock_panel_active(self) -> bool:
        return self._prompt_docked_picker_active() or self._prompt_local_config_panel_active()

    @staticmethod
    def _prompt_local_config_panel_outer_chrome_height_for_kind(panel_kind: str) -> int:
        if panel_kind in {
            "status_panel",
            "config_panel",
            "provider_panel",
            "resume_panel",
            "rewind_panel",
            "mcp_panel",
            "teams_panel",
        }:
            return 1
        return 0

    def _prompt_local_config_panel_render_height(self, panel_kind: str) -> int:
        total_height = self._prompt_local_panel_height()
        chrome_height = self._prompt_local_config_panel_outer_chrome_height_for_kind(panel_kind)
        return max(total_height - chrome_height, 1)

    def _prompt_local_panel_height(self) -> int:
        active_panel_kind = self._active_prompt_local_config_panel_kind()
        available_height = self._prompt_local_panel_available_height()
        if active_panel_kind == "tasks_panel":
            return self._prompt_local_config_panel_preferred_height(active_panel_kind, available_height)
        panel_chrome_height = self._prompt_local_config_panel_outer_chrome_height_for_kind(active_panel_kind)
        body_available_height = max(available_height - panel_chrome_height, 1)
        if active_panel_kind == "config_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "status_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "provider_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "resume_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "rewind_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "mcp_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "teams_panel":
            body_height = self._prompt_local_config_panel_preferred_height(active_panel_kind, body_available_height)
            return min(body_height + panel_chrome_height, available_height)
        if active_panel_kind == "btw_panel":
            return self._btw_panel.preferred_height(
                width=self._prompt_local_panel_width(),
                max_height=available_height,
            )
        preferred_height = 5 if self._state.overlay.kind == "rewind_mode" else 7
        if self._state.overlay.body.strip():
            preferred_height += min(self._rendered_line_count(self._state.overlay.body), 3)
        if self._state.overlay.items:
            preferred_height += min(len(self._state.overlay.items), 5)
        if self._state.overlay.detail_lines:
            preferred_height += min(len(self._state.overlay.detail_lines), 4)
        hint = OverlayChromeFormatter.hint_text(self._state.overlay)
        if hint:
            preferred_height += 1
        return max(6, min(preferred_height, available_height))

    def _prompt_local_picker_height(self) -> int:
        if not self._prompt_local_picker_active():
            return self._prompt_local_panel_height()
        if self._state.overlay.kind in {"model_picker", "theme_picker"}:
            body_height = self._prompt_local_picker_body_height()
            return max(1, min(body_height + 1, self._prompt_local_picker_available_height()))
        return self._prompt_local_picker_preferred_height(self._prompt_local_picker_available_height())

    def _prompt_local_config_panel_preferred_height(
        self,
        panel_kind: str,
        available_height: int,
    ) -> int:
        width = self._prompt_local_panel_width()
        if panel_kind == "tasks_panel":
            rendered = self._render_tasks_panel_body_formatted_text()
            measured = self._formatted_text_visual_line_count(rendered, width=width)
            # Tasks panel layout adds a divider, title row, title/body gap, and
            # hint row outside the scrollable list body. `FormattedText`
            # line-counting also underestimates this list by about one line in
            # practice, so keep a two-line buffer to ensure a single task row
            # is always visible.
            return max(8, min(measured + 6, available_height))
        elif panel_kind == "config_panel":
            return self._config_panel.preferred_height(
                width=width,
                max_height=available_height,
                toast_text=self._config_panel_toast_text,
            )
        elif panel_kind == "status_panel":
            return self._status_panel.preferred_height(
                width=width,
                max_height=available_height,
            )
        elif panel_kind == "provider_panel":
            return self._provider_panel.preferred_height(
                width=width,
                max_height=available_height,
                toast_text=self._provider_panel_toast_text,
            )
        elif panel_kind == "resume_panel":
            return self._resume_panel.preferred_height(
                width=width,
                max_height=available_height,
                toast_text=self._resume_panel_toast_text,
            )
        elif panel_kind == "rewind_panel":
            return self._rewind_panel.preferred_height(
                width=width,
                max_height=available_height,
                toast_text=self._rewind_panel_toast_text,
            )
        elif panel_kind == "mcp_panel":
            rendered = self._mcp_panel.render(
                width=width,
                height=available_height,
                toast_text=self._mcp_panel_toast_text,
            )
        elif panel_kind == "teams_panel":
            rendered = self._teams_panel.render(
                width=width,
                height=available_height,
                toast_text=self._teams_panel_toast_text,
            )
        else:
            return available_height
        measured = self._formatted_text_visual_line_count(rendered, width=width)
        return max(1, min(measured, available_height))

    def _prompt_local_picker_preferred_height(self, available_height: int) -> int:
        layout_state = self._picker_layout_state_for_available_height(available_height)
        chrome_height = self._prompt_local_picker_chrome_height_for_layout(layout_state)
        measured = layout_state.body_height + chrome_height
        return max(1, min(measured, available_height))

    def _prompt_local_panel_width(self) -> int:
        columns = self._terminal_columns()
        return max(columns - (self._BOTTOM_INSET * 2), 24)

    def _footer_stack_height(self) -> int:
        return 0

    def _prompt_owner_notice_height(self) -> int:
        suppressed_height = 1 if self._render_suppressed_dialog_notice() else 0
        stash_height = 1 if self._render_stash_notice() else 0
        prompt_notice_height = 1 if self._show_prompt_notice() else 0
        return suppressed_height + stash_height + prompt_notice_height

    def _prompt_footer_requested_height(self) -> int:
        if self._state.overlay.visible and self._state.overlay.kind == "help":
            return PromptHelpMenuFormatter.height()
        return prompt_footer_row_count(self._state)

    def _prompt_dock_layout_state(self) -> PromptDockLayoutState:
        available_height = max(
            self._bottom_slot_max_height()
            - self._task_panel_total_height()
            - self._prompt_owner_notice_height(),
            1,
        )
        requested_footer_height = self._prompt_footer_requested_height()
        requested_input_height = max(self._composer_input_height(), 1)
        border_height = 2 if available_height >= 3 else 0
        input_height = 1
        remaining_height = max(available_height - border_height - input_height, 0)
        footer_height = min(requested_footer_height, remaining_height)
        remaining_height -= footer_height
        if self._current_prompt_target() is not None and remaining_height > 1:
            top_gap_height = 2
        else:
            top_gap_height = 1 if remaining_height > 0 else 0
        top_gap_height = min(top_gap_height, max(remaining_height, 0))
        remaining_height -= top_gap_height
        extra_input_height = min(max(requested_input_height - 1, 0), max(remaining_height, 0))
        input_height += extra_input_height
        return PromptDockLayoutState(
            top_gap_height=top_gap_height,
            border_height=border_height,
            input_height=input_height,
            footer_height=footer_height,
        )

    def _prompt_top_gap_height(self) -> int:
        return self._prompt_dock_layout_state().top_gap_height

    def _prompt_frame_border_height(self) -> int:
        return self._prompt_dock_layout_state().border_height

    def _prompt_input_render_height(self) -> int:
        return self._prompt_dock_layout_state().input_height

    def _composer_panel_height(self) -> int:
        if self._prompt_docked_picker_active():
            return self._prompt_local_picker_height() + self._prompt_owner_panel_top_gap_height()
        if self._prompt_local_config_panel_active():
            return self._prompt_local_panel_height() + self._prompt_owner_panel_top_gap_height()
        prompt_layout = self._prompt_dock_layout_state()
        footer_height = self._prompt_footer_height()
        return (
            self._prompt_owner_notice_height()
            + prompt_layout.top_gap_height
            + prompt_layout.border_height
            + prompt_layout.input_height
            + footer_height
        )

    def _prompt_footer_height(self) -> int:
        return self._prompt_dock_layout_state().footer_height

    def _composer_suggestions_height(self) -> int:
        visible_rows = self._composer_suggestion_rows()
        if visible_rows <= 0:
            return 0
        return self._composer_suggestions_gap_height() + visible_rows

    def _composer_suggestions_gap_height(self) -> int:
        if self._composer_suggestion_rows() <= 0:
            return 0
        return 1

    def _composer_suggestion_rows(self) -> int:
        if not self._should_float_composer_suggestions():
            return 0
        available_height = max(
            self._bottom_slot_max_height() - self._bottom_stack_content_height(),
            0,
        )
        if available_height <= 1:
            return 0
        max_rows = max(available_height - 1, 0)
        return min(len(self._state.composer.suggestions), 5, max_rows)

    def _task_panel_visible(self) -> bool:
        if self._state.sidebar.item_limit <= 0:
            return False
        return self._state.sidebar.visible

    def _task_panel_line_count(self) -> int:
        body_height, _detail_height = self._task_panel_section_heights()
        return body_height

    def _task_panel_body_line_count_raw(self) -> int:
        if not self._task_panel_visible():
            return 0
        limit = self._state.sidebar.item_limit
        if limit <= 0:
            return 0
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is not None:
            return max(4, min(
                TaskSidebarFormatter.line_count(
                    snapshot,
                    limit=limit,
                    selected_index=self._state.sidebar.selected_index,
                    viewed_index=self._state.sidebar.viewed_index,
                    viewer_active=self._state.sidebar.viewer_active,
                    focused=self._state.focus_label == "sidebar",
                ),
                min(limit * 2, 10),
            ))
        body = self._state.sidebar.body.rstrip()
        if not body:
            return 3
        return max(4, min(self._rendered_line_count(body), min(limit * 2, 10)))

    def _task_panel_content_height_budget(self) -> int:
        return max(self._bottom_slot_max_height() - 2, 1)

    def _task_panel_hint_line_count(self) -> int:
        if not self._task_panel_visible():
            return 0
        return 1 if self._render_task_panel_hint_text().strip() else 0

    def _task_panel_section_heights(self) -> tuple[int, int]:
        if not self._task_panel_visible():
            return 0, 0

        body_raw = self._task_panel_body_line_count_raw()
        content_budget = max(
            self._task_panel_content_height_budget() - self._task_panel_hint_line_count(),
            1,
        )
        if not self._task_panel_detail_visible():
            minimum_body = 3 if self._state.sidebar.task_snapshot is None else 6
            return min(max(body_raw, minimum_body), content_budget), 0

        detail_chrome_height = 1
        available_content = max(content_budget - detail_chrome_height, 1)
        if available_content <= 4:
            return available_content, 0

        body_raw = max(body_raw, 4)
        detail_raw = max(self._task_panel_detail_line_count_raw(), 1)
        detail_target = min(
            max(detail_raw, min(8, max(available_content - 4, 1))),
            max(available_content - 4, 1),
        )
        body_target = min(
            max(body_raw, min(6, max(available_content - detail_target, 1))),
            max(available_content - detail_target, 1),
        )

        remaining = available_content - body_target - detail_target
        if remaining > 0:
            detail_growth = max(detail_raw - detail_target, 0)
            if detail_growth > 0:
                growth = min(remaining, detail_growth)
                detail_target += growth
                remaining -= growth
            if remaining > 0:
                body_growth = max(body_raw - body_target, 0)
                if body_growth > 0:
                    body_target += min(remaining, body_growth)

        return body_target, detail_target

    def _task_panel_total_height(self) -> int:
        if not self._task_panel_visible():
            return 0
        body_height, detail_height = self._task_panel_section_heights()
        total_height = body_height + 3 + self._task_panel_hint_line_count() + self._task_panel_top_gap_height()
        if detail_height > 0:
            total_height += detail_height + 1
        return total_height

    def _prompt_owner_panel_top_gap_height(self) -> int:
        if self._prompt_docked_picker_active():
            return 1 if self._prompt_local_picker_height() < self._prompt_local_picker_available_height() else 0
        if self._prompt_local_config_panel_active():
            return 1 if self._prompt_local_panel_height() < self._prompt_local_panel_available_height() else 0
        return 0

    def _task_panel_top_gap_height(self) -> int:
        if not self._task_panel_visible():
            return 0
        body_height, detail_height = self._task_panel_section_heights()
        base_height = body_height + 3 + self._task_panel_hint_line_count()
        if detail_height > 0:
            base_height += detail_height + 1
        return 1 if base_height < self._bottom_slot_max_height() else 0

    def _task_panel_detail_visible(self) -> bool:
        return self._task_panel_visible() and self._sidebar_viewer_active()

    def _task_panel_detail_width(self) -> int:
        terminal_columns = self._terminal_columns()
        return TaskSidebarFormatter.content_columns_for_terminal_columns(terminal_columns)

    def _task_panel_detail_line_count(self) -> int:
        _body_height, detail_height = self._task_panel_section_heights()
        return detail_height

    def _task_panel_detail_line_count_raw(self) -> int:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None or not self._task_panel_detail_visible():
            return 0
        return TaskSidebarFormatter.viewer_detail_line_count(
            snapshot,
            viewed_index=self._state.sidebar.viewed_index,
            limit=self._state.sidebar.item_limit,
            width=self._task_panel_detail_width(),
        )

    def _task_panel_detail_total_height(self) -> int:
        detail_height = self._task_panel_detail_line_count()
        if detail_height <= 0:
            return 0
        return detail_height + 1

    def _composer_input_height(self) -> int:
        return max(1, min(self._composer_visual_line_count(), 6))

    def _composer_visual_line_count(self) -> int:
        text = self._composer.buffer.text
        if not text:
            return 1
        width = self._composer_content_width()
        total = 0
        for logical_line in text.split("\n"):
            display_width = max(get_cwidth(logical_line), 0)
            total += max((display_width + width - 1) // width, 1)
        return max(total, 1)

    def _composer_content_width(self) -> int:
        terminal_columns = self._terminal_columns()
        badge_width = 0 if self._prompt_target_in_top_border() else self._composer_target_badge_width()
        return max(
            terminal_columns
            - (self._BOTTOM_INSET * 2)
            - self._COMPOSER_MODE_WIDTH
            - self._COMPOSER_ROW_GAP
            - badge_width,
            8,
        )

    @staticmethod
    def _rendered_line_count(text: str) -> int:
        if not text:
            return 0
        return text.count("\n") + 1

    def _render_mode_indicator(self) -> str:
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.SHELL:
            return f"!{ReplScreen._PROMPT_MODE_SUFFIX}"
        return f"❯{ReplScreen._PROMPT_MODE_SUFFIX}"

    @staticmethod
    def _teammate_prompt_style_for_color(color: str) -> str | None:
        normalized = resolve_teammate_color(color) or resolve_teammate_color("cyan")
        if not normalized:
            return None
        return f"fg:{normalized}"

    def _current_prompt_target(self) -> tuple[str, str] | None:
        session_id = (self._backend_session_id() or "").strip()
        if not session_id:
            return None

        teammate = teammate_manager.get_teammate(session_id)
        if teammate is not None and teammate.agent_name.strip():
            return teammate.agent_name.strip(), resolve_teammate_display_color(session_id=session_id)
        current_identity = self._current_team_identity()
        if current_identity is not None and not current_identity.is_lead:
            current_by_name = teammate_manager.get_by_name(
                current_identity.team_name,
                current_identity.agent_name,
            )
            if current_by_name is not None and current_by_name.agent_name.strip():
                return current_by_name.agent_name.strip(), resolve_teammate_display_color(
                    team_name=current_identity.team_name,
                    agent_name=current_identity.agent_name,
                )
            if current_identity.agent_name.strip():
                return current_identity.agent_name.strip(), resolve_teammate_display_color(
                    team_name=current_identity.team_name,
                    agent_name=current_identity.agent_name,
                )

        viewed_session_id = (
            self._state.sidebar.viewed_session_id.strip()
            if self._state.sidebar.viewer_active
            else ""
        )
        if viewed_session_id and viewed_session_id != session_id:
            viewed_teammate = teammate_manager.get_teammate(viewed_session_id)
            if viewed_teammate is not None and viewed_teammate.agent_name.strip():
                return viewed_teammate.agent_name.strip(), resolve_teammate_display_color(
                    session_id=viewed_session_id,
                )

        viewed_item = self._current_viewed_teammate_sidebar_item()
        if viewed_item is not None and viewed_item.session_id.strip() != session_id:
            target = self._prompt_target_from_task_item(viewed_item)
            if target is not None:
                return target
        return None

    def _current_session_teammate_task_item(self) -> TaskItem | None:
        session_id = (self._backend_session_id() or "").strip()
        if not session_id:
            return None
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return None
        for item in snapshot.agents:
            if item.session_id.strip() == session_id and FooterPillsFormatter._is_teammate_item(item):
                return item
        current_identity = self._current_team_identity()
        if current_identity is None or current_identity.is_lead:
            return None
        for item in snapshot.agents:
            owner_name = item.owner_name.strip().lstrip("@")
            if (
                owner_name == current_identity.agent_name
                and item.team_name.strip() == current_identity.team_name
            ):
                return item
        return None

    def _composer_team_member_colors(self) -> dict[str, str]:
        session_id = (self._backend_session_id() or "").strip()
        if not session_id:
            return {}
        session_info = teammate_manager.get_by_session(session_id)
        if session_info is None:
            return {}
        team_name = session_info.team_name.strip()
        if not team_name:
            return {}
        colors: dict[str, str] = {}
        for teammate in teammate_manager.list_team(team_name):
            if teammate.is_lead:
                continue
            name = teammate.agent_name.strip()
            color = resolve_teammate_color((teammate.color or "").strip())
            if not name or not color:
                continue
            colors[name] = color
        return colors

    @staticmethod
    def _prompt_target_from_task_item(item: TaskItem) -> tuple[str, str] | None:
        session_id = item.session_id.strip()
        if session_id:
            teammate = teammate_manager.get_by_session(session_id)
            if teammate is not None and teammate.agent_name.strip():
                return teammate.agent_name.strip(), resolve_teammate_display_color(session_id=session_id)
        owner_name = item.owner_name.strip().lstrip("@")
        team_name = item.team_name.strip()
        if team_name and owner_name:
            teammate = teammate_manager.get_by_name(team_name, owner_name)
            if teammate is not None and teammate.agent_name.strip():
                return teammate.agent_name.strip(), resolve_teammate_display_color(
                    team_name=team_name,
                    agent_name=owner_name,
                )
        if owner_name:
            return owner_name, resolve_teammate_display_color(
                session_id=session_id,
                team_name=team_name,
                agent_name=owner_name,
            )
        return None

    def _current_prompt_teammate_style(self) -> str | None:
        target = self._current_prompt_target()
        if target is None:
            return None
        _name, color = target
        return ReplScreen._teammate_prompt_style_for_color(color)

    @staticmethod
    def _prompt_target_display_name(name: str) -> str:
        normalized = name.strip().lstrip("@")
        if not normalized:
            return ""
        if get_cwidth(normalized) <= ReplScreen._COMPOSER_TARGET_BADGE_MAX_WIDTH:
            return normalized
        clipped = normalized[: ReplScreen._COMPOSER_TARGET_BADGE_MAX_WIDTH - 3].rstrip()
        return f"{clipped}..."

    def _composer_target_badge_label(self) -> str:
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.SHELL:
            return ""
        target = self._current_prompt_target()
        if target is None:
            return ""
        name, _color = target
        display_name = ReplScreen._prompt_target_display_name(name)
        if not display_name:
            return ""
        return f"@{display_name}"

    @staticmethod
    def _composer_target_badge_text_color(background: str) -> str:
        palette = TuiThemeCatalog.palette()
        normalized = background.strip()
        if not normalized.startswith("#") or len(normalized) != 7:
            return palette.inverse_text
        try:
            red = int(normalized[1:3], 16)
            green = int(normalized[3:5], 16)
            blue = int(normalized[5:7], 16)
        except ValueError:
            return palette.inverse_text
        brightness = (red * 299 + green * 587 + blue * 114) / 1000
        return palette.inverse_text if brightness >= 128 else palette.text

    def _composer_target_badge_style(self) -> str:
        label = self._composer_target_badge_label()
        if not label:
            return ""
        target = self._current_prompt_target()
        if target is None:
            return ""
        _name, color = target
        background = resolve_teammate_color(color) or resolve_teammate_color("cyan")
        text_color = ReplScreen._composer_target_badge_text_color(background)
        return f"bg:{background} fg:{text_color} bold"

    def _prompt_target_in_top_border(self) -> bool:
        mode, _status = get_current_prompt_indicator()
        return mode == PromptMode.AGENT and bool(self._composer_target_badge_label())

    def _render_composer_target_badge_formatted_text(self) -> FormattedText:
        label = self._composer_target_badge_label()
        if not label:
            return FormattedText([])
        return FormattedText([
            (self._composer_target_badge_style(), f" {label} "),
        ])

    def _composer_target_badge_width(self) -> int:
        label = self._composer_target_badge_label()
        if not label:
            return 0
        return get_cwidth(f" {label} ")

    def _render_mode_indicator_formatted_text(self) -> FormattedText:
        mode, _status = get_current_prompt_indicator()
        suffix = ReplScreen._PROMPT_MODE_SUFFIX
        teammate_style = self._current_prompt_teammate_style()
        if self._state.busy:
            if mode == PromptMode.SHELL:
                return FormattedText([("class:prompt.mode.bash.loading", f"!{suffix}")])
            if teammate_style:
                return FormattedText([(f"{teammate_style} dim", f"❯{suffix}")])
            return FormattedText([("class:prompt.mode.loading", f"❯{suffix}")])
        if mode == PromptMode.SHELL:
            return FormattedText([("class:prompt.mode.bash", f"!{suffix}")])
        if teammate_style:
            return FormattedText([(teammate_style, f"❯{suffix}")])
        return FormattedText([("class:prompt.mode", f"❯{suffix}")])

    def _render_prompt_border_formatted_text(
            self,
            position: Literal["top", "bottom"],
    ) -> FormattedText:
        mode, _status = get_current_prompt_indicator()
        width = max(self._terminal_columns() - (self._BOTTOM_INSET * 2), 8)
        teammate_style = self._current_prompt_teammate_style()
        style = "class:prompt.border.bash" if mode == PromptMode.SHELL else teammate_style or "class:prompt.border"
        if position == "top" and self._prompt_target_in_top_border():
            label = self._composer_target_badge_label()
            badge_style = self._composer_target_badge_style()
            badge_width = get_cwidth(f" {label} ")
            trailing_width = 2
            leading_width = max(width - badge_width - trailing_width, 0)
            return FormattedText([
                (style, "─" * leading_width),
                (badge_style, f" {label} "),
                (style, "─" * trailing_width),
            ])
        border = "─" * width
        return FormattedText([(style, border)])

    def _render_session_background_hint(self) -> str:
        if not ReplScreen._SESSION_BACKGROUNDING_ENABLED:
            return ""
        return ""

    async def _handle_prompt_local_command(self, payload: UserInput) -> bool:
        if payload.mode == PromptMode.SHELL:
            return False
        command_text = payload.command.strip()
        if not command_text:
            return False
        command_call = parse_slash_command_call(
            command_text,
            known_command_names=(
                "btw",
                "compact",
                "config",
                "exit",
                "help",
                "mcp",
                "model",
                "new",
                "provider",
                "quit",
                "rename",
                "rewind",
                "resume",
                "task",
                "tasks",
                "theme",
            ),
        )
        if command_call is None:
            return False
        name, arguments = command_call
        command_spec = CommandRegistry.resolve_for_surface(
            name,
            surface="tui",
            cwd=None,
        )
        if command_spec is None and name not in {
            "btw",
            "compact",
            "config",
            "exit",
            "help",
            "mcp",
            "model",
            "new",
            "provider",
            "quit",
            "rename",
            "resume",
            "status",
            "task",
            "tasks",
            "theme",
        }:
            self._record_submitted_prompt_history(command_text, payload.mode)
            self._finalize_prompt_suggestion_submission(command_text)
            if self._composer.buffer.text.strip() == command_text:
                self._composer.buffer.set_document(Document(""), bypass_readonly=True)
            self._append_local_command_feedback(
                command_text,
                f"Unknown command: /{name}",
                error=True,
            )
            self._set_footer_message(f"Unknown command: /{name}", transient=True)
            self._invalidate()
            return True
        self._record_submitted_prompt_history(command_text, payload.mode)
        self._finalize_prompt_suggestion_submission(command_text)
        if self._composer.buffer.text.strip() == command_text:
            self._composer.buffer.set_document(Document(""), bypass_readonly=True)
        if name in {"exit", "quit"}:
            self._request_application_exit()
            return True
        if name == "new":
            row = await Session.create()
            self._request_follow_up_route(ScreenRoute.repl(session_id=row.id))
            return True
        if name == "help":
            self._open_help_overlay()
            return True
        if name == "rename":
            await self._rename_current_session(arguments)
            return True
        if name == "resume":
            await self._open_resume_panel(arguments)
            return True
        if name == "rewind":
            self._open_rewind_panel_from_command(arguments)
            return True
        if name == "model":
            await self._open_model_picker_overlay(arguments)
            return True
        if name == "btw":
            await self._open_btw_panel(arguments)
            return True
        if name == "config":
            self._open_config_panel(arguments)
            return True
        if name == "status":
            await self._open_status_panel(arguments)
            return True
        if name == "mcp":
            await self._open_mcp_panel(arguments)
            return True
        if name == "provider":
            await self._open_provider_panel(arguments)
            return True
        if name in {"task", "tasks"}:
            self._open_tasks_panel(arguments)
            return True
        if name == "theme":
            self._open_theme_picker_overlay(arguments)
            return True
        if name == "compact":
            await self._run_compact_with_feedback(command_text, arguments)
            return True
        return False

    async def _run_compact_with_feedback(self, command_text: str, arguments: str) -> None:
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._state.pending_user_echo = ""
        self._invalidate()
        try:
            error = await self._backend.run_compact(arguments)
        except Exception as exc:
            error = f"Failed to compact: {exc}"
        message = error if error else "Compacted"
        self._append_local_command_feedback(
            command_text,
            message,
            error=bool(error),
        )
        self._set_footer_message(message, transient=True)
        self._refresh_inline_footer_hint()
        self._invalidate()

    def _request_application_exit(self) -> None:
        self._disarm_ctrl_c_exit()
        application = self._application
        if application is not None:
            application.exit()

    def _request_follow_up_route(self, route: ScreenRoute) -> None:
        self._pending_route = route
        application = self._application
        preserve_alternate_screen = getattr(application, "preserve_alternate_screen_on_exit", None)
        if callable(preserve_alternate_screen):
            preserve_alternate_screen(True)
        self._request_application_exit()

    def _prepare_prompt_local_config_panel_open(self) -> None:
        if (
            self._state.overlay.visible
            and self._state.overlay.kind not in {"permission", "question"}
        ):
            self._close_overlay(restore_interrupt=False)
        if self._state.search.open:
            self._close_search(clear_query=True)
        self._state.footer_selection = "none"
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        if self._composer.buffer.complete_state is not None:
            self._composer.buffer.cancel_completion()
        self._close_prompt_local_panels()

    def _request_btw_stop(self) -> None:
        if self._btw_abort is not None:
            self._btw_abort.set()
        if self._btw_task is not None and not self._btw_task.done():
            self._btw_task.cancel()
        if self._btw_animation_task is not None and not self._btw_animation_task.done():
            self._btw_animation_task.cancel()

    async def _await_btw_tasks_stopped(self) -> None:
        self._request_btw_stop()
        if self._btw_task is not None:
            with suppress(asyncio.CancelledError):
                await self._btw_task
            self._btw_task = None
        if self._btw_animation_task is not None:
            with suppress(asyncio.CancelledError):
                await self._btw_animation_task
            self._btw_animation_task = None
        self._btw_abort = None

    async def _animate_btw_panel(self) -> None:
        while self._btw_panel.is_open and self._btw_panel.is_answering:
            self._invalidate()
            await asyncio.sleep(0.125)

    async def _run_btw_request(self, question: str, *, abort: asyncio.Event) -> None:
        try:
            result = await self._backend.run_btw(question, abort=abort)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._btw_panel.finish_error(f"{type(exc).__name__}: {exc}")
        else:
            if result.answer:
                self._btw_panel.finish_answer(result.answer)
            else:
                self._btw_panel.finish_error(result.error or "Failed to get answer.")
        finally:
            if self._btw_abort is abort:
                self._btw_abort = None
            if self._btw_panel.is_open and self._btw_panel.question_text == question:
                self._focus_btw_panel()
            self._invalidate()

    async def _open_btw_panel(self, arguments: str = "") -> None:
        question = arguments.strip()
        if not question:
            self._state.footer_status = "Usage: /btw <question>"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return
        self._prepare_prompt_local_config_panel_open()
        await self._await_btw_tasks_stopped()
        self._btw_panel.open(question)
        self._focus_btw_panel()
        self._invalidate()
        abort = asyncio.Event()
        self._btw_abort = abort
        self._btw_animation_task = asyncio.create_task(self._animate_btw_panel())
        self._btw_task = asyncio.create_task(self._run_btw_request(question, abort=abort))

    def _open_config_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._config_panel_toast_text = ""
        self._config_panel.open()
        self._config_panel.refresh()
        if arguments.strip():
            self._state.footer_status = "/config does not take args; opening config panel"
            self._state.footer_display_mode = "message"
        self._focus_config_panel()
        self._invalidate()

    async def _open_status_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._status_panel.open()
        self._focus_status_panel()
        self._invalidate()
        snapshot = await build_status_panel_snapshot(
            session_id=self._backend.session_id,
            current_directory=os.getcwd(),
            current_model_label=self._state.model_label,
            context_tokens=self._state.context_tokens,
        )
        self._status_panel.set_snapshot(snapshot)
        if arguments.strip():
            self._state.footer_status = "/status args are ignored in TUI; opening status panel"
            self._state.footer_display_mode = "message"
        self._focus_status_panel()
        self._invalidate()

    async def _open_mcp_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._mcp_panel_toast_text = ""
        self._mcp_panel.open()
        self._focus_mcp_panel()
        self._invalidate()
        changed = await self._mcp_panel.refresh()
        if arguments.strip():
            self._state.footer_status = "/mcp args are ignored in TUI; opening MCP panel"
            self._state.footer_display_mode = "message"
        if changed or arguments.strip():
            self._focus_mcp_panel()
            self._invalidate()

    async def _open_provider_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._provider_panel_toast_text = ""
        self._provider_panel.open()
        self._focus_provider_panel()
        self._invalidate()
        changed = await self._provider_panel.refresh()
        if arguments.strip():
            self._state.footer_status = "/provider args are ignored in TUI; opening provider panel"
            self._state.footer_display_mode = "message"
        if changed or arguments.strip():
            self._focus_provider_panel()
            self._invalidate()

    async def _open_resume_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._resume_panel_toast_text = ""
        self._resume_panel.open(arguments.strip())
        self._focus_resume_panel()
        self._invalidate()
        changed = await self._resume_panel.refresh()
        self._focus_resume_panel()
        if changed:
            self._invalidate()

    async def _rename_current_session(self, arguments: str = "") -> None:
        if not arguments.strip():
            self._state.footer_status = "Usage: /rename <name>"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return
        command_label = f"/rename {Session.normalize_name_text(arguments)}"
        try:
            name = await self._backend.rename_current_session(arguments)
        except Exception as exc:
            self._append_local_command_feedback(
                command_label,
                str(exc),
                error=True,
            )
            self._set_footer_message(str(exc), transient=True)
            self._invalidate()
            return
        await self._refresh_state()
        self._append_local_command_feedback(
            command_label,
            f'Set session name to "{name}"',
        )
        self._set_footer_message(f'Set session name to "{name}"', transient=True)
        self._invalidate()

    def _open_tasks_panel(self, arguments: str = "") -> None:
        self._prepare_prompt_local_config_panel_open()
        self._sync_sidebar_item_limit()
        self._tasks_panel_open = True
        self._state.sidebar.user_override_visible = False
        self._state.sidebar.visible = False
        self._state.sidebar.tasks_panel_preview_active = False
        self._state.sidebar.viewer_active = False
        self._state.sidebar.viewed_session_id = ""
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            self._state.sidebar.selected_index = -1
            self._state.sidebar.viewed_index = 0
        else:
            self._state.sidebar.viewed_index = 0
            self._state.sidebar.selected_index = TaskPanelFormatter.clamp_viewed_index(snapshot, 0)
        self._tasks_panel_window.vertical_scroll = 0
        if arguments.strip():
            self._state.footer_status = "/tasks does not take args; opening background tasks"
            self._state.footer_display_mode = "message"
        self._focus_tasks_panel()
        self._invalidate()

    async def _open_model_picker_overlay(self, arguments: str = "") -> None:
        if self._state.overlay.visible and self._state.overlay.kind == "model_picker":
            self._focus_overlay_picker()
            self._invalidate()
            return
        try:
            entries = await self._backend.model_picker_entries()
        except Exception as exc:
            self._show_model_picker_overlay(
                arguments=arguments,
                body=f"Failed to load models: {exc}",
            )
            return
        self._model_picker_entries = entries
        self._model_picker_current_value = ""
        current_model_warning = ""
        try:
            current_model = await self._backend.current_session_model()
            self._model_picker_current_value = (
                f"{current_model.provider_id}/{current_model.model_id}"
            )
        except Exception as exc:
            current_model_warning = str(exc).strip()
        self._show_model_picker_overlay(arguments=arguments)
        self._rebuild_model_picker()
        if current_model_warning and self._model_picker_entries:
            self._state.overlay.body = "Current model unavailable; showing enabled models."
        self._focus_overlay_picker()
        self._invalidate()

    def _show_model_picker_overlay(
        self,
        *,
        arguments: str = "",
        body: str = "",
    ) -> None:
        self._prepare_prompt_local_config_panel_open()
        self._state.overlay.visible = True
        self._state.overlay.kind = "model_picker"
        self._state.overlay.title = "Select model"
        self._state.overlay.loading = False
        self._state.overlay.body = body
        self._state.overlay.search_active = False
        self._state.overlay.query = ""
        self._state.overlay.selected_index = 0
        self._state.overlay.window_start = 0
        self._state.overlay.items = []
        self._state.overlay.detail_lines = []
        self._state.footer_selection = "none"
        self._state.footer_hint = ""
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._palette_field.buffer.set_document(Document(""), bypass_readonly=True)
        if arguments.strip():
            self._state.footer_status = "/model does not take args; opening selector"
            self._state.footer_display_mode = "message"
        self._focus_overlay_picker()
        self._invalidate()

    def _open_theme_picker_overlay(self, arguments: str = "") -> None:
        if self._state.overlay.visible and self._state.overlay.kind == "theme_picker":
            self._focus_overlay_picker()
            self._invalidate()
            return
        self._prepare_prompt_local_config_panel_open()
        self._state.overlay.visible = True
        self._state.overlay.kind = "theme_picker"
        self._state.overlay.title = "Theme"
        self._state.overlay.body = "Choose the text style that looks best with your terminal."
        self._state.overlay.search_active = False
        self._state.overlay.query = ""
        self._state.overlay.selected_index = 0
        self._state.overlay.window_start = 0
        current_setting = TuiThemeCatalog.current_setting()
        self._state.overlay.items = [
            OverlayItem(
                label=option.label,
                value=option.value,
                description=option.description,
                symbol="●" if option.value == current_setting else "",
            )
            for option in TuiThemeCatalog.picker_options(current_setting)
        ]
        self._state.overlay.detail_lines = []
        self._state.footer_selection = "none"
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._palette_field.buffer.set_document(Document(""), bypass_readonly=True)
        for index, item in enumerate(self._state.overlay.items):
            if item.symbol:
                self._state.overlay.selected_index = index
                break
        if arguments.strip():
            self._state.footer_status = "/theme does not take args; opening theme picker"
            self._state.footer_display_mode = "message"
        self._focus_overlay_picker()
        self._invalidate()

    def _schedule_model_picker_overlay_open(self, arguments: str = "") -> bool:
        if (
            self._state.overlay.visible
            and self._state.overlay.kind == "model_picker"
        ):
            self._close_overlay()
            self._invalidate()
            return False
        if self._pending_prompt_local_overlay_kind == "model_picker":
            return False
        self._state.footer_hint = ""

        async def _open() -> None:
            try:
                await self._open_model_picker_overlay(arguments)
            finally:
                if self._pending_prompt_local_overlay_kind == "model_picker":
                    self._pending_prompt_local_overlay_kind = ""

        self._pending_prompt_local_overlay_kind = "model_picker"
        self._submit_task = asyncio.create_task(_open())
        return True

    def _rebuild_model_picker(self) -> None:
        query = self._state.overlay.query.strip().lower()
        previous_value = self._selected_overlay_value() or self._model_picker_current_value
        items = [
            item
            for item in self._model_picker_items()
            if not query or query in f"{item.label} {item.preview}".lower()
        ]
        self._state.overlay.items = items
        if not items:
            self._state.overlay.selected_index = 0
            self._state.overlay.window_start = 0
            self._state.overlay.detail_lines = []
            self._state.overlay.body = (
                "No enabled models available."
                if not self._model_picker_entries
                else "No matching models."
            )
            return
        self._state.overlay.body = ""
        for index, item in enumerate(items):
            if item.value == previous_value:
                self._state.overlay.selected_index = index
                break
        else:
            self._state.overlay.selected_index = 0
        self._state.overlay.window_start = FixedWindowViewport.next_start(
            total_items=len(items),
            focus_index=self._state.overlay.selected_index,
            current_start=self._state.overlay.window_start,
            max_visible=10,
        )
        self._refresh_overlay_detail()

    def _model_picker_items(self) -> list[OverlayItem]:
        return [
            OverlayItem(
                label=entry.value,
                value=entry.value,
                preview=entry.description,
                symbol="✓" if entry.value == self._model_picker_current_value else "",
            )
            for entry in self._model_picker_entries
        ]

    async def _apply_model_picker_selection(self) -> bool:
        selected_value = self._selected_overlay_value()
        if not selected_value or "/" not in selected_value:
            return False
        provider_id, model_id = selected_value.split("/", 1)
        try:
            await self._backend.set_session_model(
                MessageModel(provider_id=provider_id, model_id=model_id)
            )
        except Exception as exc:
            self._append_local_command_feedback(
                "/model",
                f"Failed to switch model: {exc}",
                error=True,
            )
            self._set_footer_message(f"Failed to switch model: {exc}")
            self._invalidate()
            return False
        self._state.model_label = selected_value
        self._close_overlay()
        self._append_local_command_feedback(
            "/model",
            f"Model set to {selected_value}",
        )
        self._set_footer_message(
            f"Model set to {selected_value}",
            transient=True,
        )
        self._invalidate()
        return True

    async def _apply_theme_picker_selection(self) -> bool:
        selected_value = self._selected_overlay_value()
        if not selected_value:
            return False
        theme = cast(ThemeSetting, selected_value)
        try:
            SettingsStore.set_theme_setting(theme)
        except Exception as exc:
            self._append_local_command_feedback(
                "/theme",
                f"Failed to switch theme: {exc}",
                error=True,
            )
            self._set_footer_message(f"Failed to switch theme: {exc}")
            self._invalidate()
            return False
        self._close_overlay()
        self._append_local_command_feedback(
            "/theme",
            f"Theme set to {theme}",
        )
        self._set_footer_message(
            f"Theme set to {theme}",
            transient=True,
        )
        self._apply_application_theme(theme)
        self._invalidate()
        return True

    def _open_rewind_panel_from_command(self, arguments: str = "") -> None:
        if arguments.strip():
            self._state.footer_status = "/rewind args are ignored in TUI; opening rewind panel"
            self._state.footer_display_mode = "message"
        self._schedule_rewind_panel_open(toggle_if_open=False)

    def _schedule_rewind_panel_open(self, *, toggle_if_open: bool = True) -> bool:
        if self._state.busy:
            self._state.footer_status = "Wait for the current turn to finish before rewinding"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return False
        if self._rewind_panel.is_open:
            if toggle_if_open:
                self._dismiss_rewind_panel()
            else:
                self._focus_rewind_panel()
                self._invalidate()
            return False
        if self._pending_prompt_local_overlay_kind == "rewind_panel":
            if not toggle_if_open:
                self._focus_rewind_panel()
                self._invalidate()
            return False
        if not (self._backend.session_id or "").strip():
            self._state.footer_status = "No active session to rewind"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return False
        if self._prompt_local_config_panel_active():
            self._close_prompt_local_panels()
        self._rewind_pending_choice = None
        self._rewind_panel.open()
        self._rewind_panel.set_loading()
        self._focus_rewind_panel()
        self._invalidate()

        async def _open() -> None:
            try:
                await self._open_rewind_panel()
            finally:
                if self._pending_prompt_local_overlay_kind == "rewind_panel":
                    self._pending_prompt_local_overlay_kind = ""

        self._pending_prompt_local_overlay_kind = "rewind_panel"
        self._submit_task = asyncio.create_task(_open())
        return True

    async def _open_rewind_panel(self) -> None:
        session_id = self._rewind_target_session_id()
        if not session_id:
            self._state.footer_status = "No active session to rewind"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return
        if not self._rewind_panel.is_open:
            if self._prompt_local_config_panel_active():
                self._close_prompt_local_panels()
            self._rewind_panel.open()
            self._rewind_panel.set_loading()
            self._focus_rewind_panel()
            self._invalidate()
        try:
            choices, current_message_id = await list_rewind_choices(
                session_id,
                hydrate_summaries=False,
            )
        except Exception as exc:
            self._rewind_panel.set_message(f"Failed to load rewind points: {exc}")
            self._focus_rewind_panel()
            self._invalidate()
            return
        self._rewind_choices = choices
        self._rewind_current_message_id = current_message_id
        if not any(not item.current for item in choices):
            self._rewind_panel.set_message("Nothing to rewind to yet.")
            self._focus_rewind_panel()
            self._invalidate()
            return
        selector_items = self._rewind_panel_items()
        self._rewind_panel.set_items(
            selector_items,
            selected_index=max(len(selector_items) - 1, 0),
        )
        self._focus_rewind_panel()
        self._invalidate()

    def _rewind_panel_items(self) -> list[OverlayItem]:
        items: list[OverlayItem] = []
        for choice in self._rewind_choices:
            label = "(current)" if choice.current else (choice.preview.strip() or "Current session state")
            description = (
                ""
                if choice.current or not choice.summary_available
                else self._rewind_choice_diff_summary(choice)
            )
            items.append(
                OverlayItem(
                    label=label,
                    value=self._rewind_choice_value(choice),
                    description=description,
                    preview=self._rewind_choice_preview(choice),
                    symbol="",
                )
            )
        return items

    @staticmethod
    def _rewind_choice_value(choice: RewindChoice) -> str:
        return "__current__" if choice.current or choice.message_id is None else choice.message_id

    @staticmethod
    def _rewind_choice_diff_summary(choice: RewindChoice) -> str:
        if choice.current:
            return "Current session state"
        if not choice.diffs:
            return "No code changes"
        first = choice.diffs[0]
        name = os.path.basename(first.file) or first.file
        summary = f"{name} +{first.additions} -{first.deletions}"
        if len(choice.diffs) == 1:
            return summary
        return f"{summary}  ·  +{len(choice.diffs) - 1} more"

    @staticmethod
    def _rewind_choice_preview(choice: RewindChoice) -> str:
        lines = [choice.preview.strip() or "Current session state"]
        if choice.current:
            return "\n".join(lines)
        if choice.summary_available:
            lines.append(ReplScreen._rewind_choice_diff_summary(choice))
        if choice.summary_available and choice.diffs:
            names = [os.path.basename(item.file) or item.file for item in choice.diffs[:3]]
            suffix = " …" if len(choice.diffs) > 3 else ""
            lines.append(f"Files: {', '.join(names)}{suffix}")
        return "\n".join(lines)

    def _selected_rewind_choice(self) -> RewindChoice | None:
        selected_value = (
            self._rewind_panel.current_value
            if self._rewind_panel.is_open
            else self._selected_overlay_value()
        )
        if not selected_value:
            return None
        for choice in self._rewind_choices:
            if self._rewind_choice_value(choice) == selected_value:
                return choice
        return None

    @staticmethod
    def _rewind_mode_body(choice: RewindChoice) -> str:
        body_lines = [
            "Confirm you want to restore to the point before you sent this message:",
            "",
            f"  {choice.preview.strip() or '(no text content)'}",
        ]
        body_lines.extend([
            "",
            "The conversation will be forked.",
        ])
        if choice.summary_available and choice.diffs:
            filenames = ", ".join(
                (os.path.basename(item.file) or item.file)
                for item in choice.diffs[:2]
            )
            suffix = " …" if len(choice.diffs) > 2 else ""
            body_lines.append(
                f"Recorded changes: +{choice.additions} -{choice.deletions} in {filenames}{suffix}"
            )
        elif choice.summary_available:
            body_lines.append("No recorded code changes for this rewind point.")
        body_lines.extend([
            "",
            "Rewinding does not affect files edited manually or via bash.",
        ])
        return "\n".join(body_lines)

    def _open_rewind_mode_overlay(self, choice: RewindChoice) -> None:
        if self._rewind_panel.is_open:
            self._rewind_panel.close()
            self._rewind_panel_toast_text = ""
        self._rewind_pending_choice = choice
        self._state.overlay.visible = True
        self._state.overlay.kind = "rewind_mode"
        self._state.overlay.title = "Rewind"
        self._state.overlay.body = self._rewind_mode_body(choice)
        self._state.overlay.items = [
            OverlayItem(
                label="Restore code and conversation",
                value="both",
                symbol="1.",
                preview=self._rewind_choice_preview(choice),
            ),
            OverlayItem(
                label="Restore conversation",
                value="conversation",
                symbol="2.",
                preview=self._rewind_choice_preview(choice),
            ),
            OverlayItem(
                label="Never mind",
                value="cancel",
                symbol="3.",
                preview=self._rewind_choice_preview(choice),
            ),
        ]
        self._state.overlay.selected_index = 0
        self._refresh_overlay_detail()
        self._focus_overlay_picker()
        self._invalidate()

    async def _apply_rewind_selection(self, request: RewindRequest) -> bool:
        session_id = self._rewind_target_session_id()
        if not session_id:
            self._state.footer_status = "No active session to rewind"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return False
        foreground_session_id = (self._backend.session_id or "").strip()
        rewinding_foreground_session = bool(
            foreground_session_id and session_id == foreground_session_id
        )
        if self._rewind_panel.is_open:
            self._rewind_panel.close()
            self._rewind_panel_toast_text = ""
        restored_text = (
            self._state.overlay.original_text
            if request.choice.current
            else request.choice.input_text
        )
        try:
            await apply_rewind_request(session_id, request)
            self._clear_pending_images()
            self._close_overlay()
            self._focus_composer()
            if rewinding_foreground_session:
                self._set_composer_text(restored_text, preserve_history_navigation=False)
            await self._refresh_state()
        except Exception as exc:
            self._state.footer_status = f"Rewind failed: {exc}"
            self._state.footer_display_mode = "message"
            self._invalidate()
            return False
        if rewinding_foreground_session:
            if request.choice.current:
                self._state.footer_status = "Returned to the current session state"
            elif request.mode == "both":
                self._state.footer_status = "Restored code and conversation"
            else:
                self._state.footer_status = "Restored conversation"
        else:
            if request.choice.current:
                self._state.footer_status = "Returned viewed session to the current state"
            elif request.mode == "both":
                self._state.footer_status = "Restored viewed session code and conversation"
            else:
                self._state.footer_status = "Restored viewed session conversation"
        self._state.footer_display_mode = "message"
        self._invalidate()
        return True

    async def _save_config_panel(self) -> bool:
        if not self._config_panel.is_open:
            return False
        message = self._config_panel.save(close_after_save=False)
        self._config_panel_toast_text = message
        if isinstance(self._backend, TuiBackendAdapter):
            await self._backend.sync_runtime_preferences()
        self._refresh_composer_state()
        await self._refresh_state()
        self._set_footer_message(message, transient=True)
        self._focus_config_panel()
        self._invalidate()
        return True

    async def _save_provider_panel(self) -> bool:
        if not self._provider_panel.is_open:
            return False
        await self._provider_panel.save()
        if isinstance(self._backend, TuiBackendAdapter):
            await self._backend.sync_runtime_preferences()
        self._refresh_composer_state()
        await self._refresh_state()
        self._focus_provider_panel()
        self._invalidate()
        return True

    def _dismiss_mcp_panel(self) -> bool:
        if not self._mcp_panel.is_open:
            return False
        if self._mcp_panel.clear_search():
            self._sync_prompt_local_config_panel_search_field()
            if not self._mcp_panel.is_search_active:
                self._focus_mcp_panel()
            self._invalidate()
            return True
        if self._mcp_panel.in_detail:
            self._mcp_panel.go_back()
            self._focus_mcp_panel()
            self._invalidate()
            return True
        self._mcp_panel.close()
        self._mcp_panel_toast_text = ""
        self._sync_prompt_local_config_panel_search_field()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_btw_panel(self) -> bool:
        if not self._btw_panel.is_open:
            return False
        self._request_btw_stop()
        self._btw_panel.close()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_status_panel(self) -> bool:
        if not self._status_panel.is_open:
            return False
        self._status_panel.close()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_config_panel(self) -> bool:
        if not self._config_panel.is_open:
            return False
        if self._config_panel.clear_search():
            self._sync_prompt_local_config_panel_search_field()
            if not self._config_panel.is_search_active:
                self._focus_config_panel()
            self._invalidate()
            return True
        if self._config_panel.in_detail:
            self._config_panel.go_back()
            self._focus_config_panel()
            self._invalidate()
            return True
        self._config_panel.close()
        self._config_panel_toast_text = ""
        self._sync_prompt_local_config_panel_search_field()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_provider_panel(self) -> bool:
        if not self._provider_panel.is_open:
            return False
        if self._provider_panel.clear_search():
            self._sync_prompt_local_config_panel_search_field()
            if not self._provider_panel.is_search_active:
                self._focus_provider_panel()
            self._invalidate()
            return True
        if self._provider_panel.in_detail:
            self._provider_panel.go_back()
            self._focus_provider_panel()
            self._invalidate()
            return True
        self._provider_panel.close()
        self._provider_panel_toast_text = ""
        self._sync_prompt_local_config_panel_search_field()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_resume_panel(self) -> bool:
        if not self._resume_panel.is_open:
            return False
        if self._resume_panel.clear_search():
            self._sync_prompt_local_config_panel_search_field()
            if not self._resume_panel.is_search_active:
                self._focus_resume_panel()
            self._invalidate()
            return True
        self._resume_panel.close()
        self._resume_panel_toast_text = ""
        self._sync_prompt_local_config_panel_search_field()
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_rewind_panel(self) -> bool:
        if not self._rewind_panel.is_open:
            return False
        self._rewind_panel.close()
        self._rewind_panel_toast_text = ""
        self._focus_composer()
        self._invalidate()
        return True

    def _dismiss_tasks_panel(self) -> bool:
        if not self._tasks_panel_open:
            return False
        self._tasks_panel_open = False
        self._state.sidebar.tasks_panel_preview_active = False
        self._state.sidebar.viewer_active = False
        self._state.sidebar.viewed_session_id = ""
        self._focus_composer()
        self._invalidate()
        return True

    def _go_back_tasks_panel(self) -> bool:
        if not self._tasks_panel_open:
            return False
        if not self._clear_sidebar_selection():
            return False
        self._tasks_panel_window.vertical_scroll = 0
        self._focus_tasks_panel()
        self._invalidate()
        return True

    def _dismiss_teams_panel(self) -> bool:
        if not self._teams_panel.is_open:
            return False
        if self._teams_panel.in_detail:
            self._teams_panel.go_back()
            self._focus_teams_panel()
            self._invalidate()
            return True
        self._teams_panel.close()
        self._teams_panel_toast_text = ""
        self._focus_composer()
        self._invalidate()
        return True

    def _prompt_local_config_panel_interaction_active(self) -> bool:
        active_panel_kind = self._active_prompt_local_config_panel_kind()
        application = self._application
        current_control = application.layout.current_control if application is not None else None
        focused_control = None
        if active_panel_kind == "btw_panel":
            focused_control = self._btw_panel_control
        elif active_panel_kind == "status_panel":
            focused_control = self._status_panel_control
        elif active_panel_kind == "mcp_panel":
            focused_control = self._mcp_panel_control
        elif active_panel_kind == "provider_panel":
            focused_control = self._provider_panel_control
        elif active_panel_kind == "resume_panel":
            focused_control = self._resume_panel_control
        elif active_panel_kind == "rewind_panel":
            focused_control = self._rewind_panel_control
        elif active_panel_kind == "tasks_panel":
            focused_control = self._tasks_panel_control
        elif active_panel_kind == "teams_panel":
            focused_control = self._teams_panel_control
        elif active_panel_kind == "config_panel":
            focused_control = self._config_panel_control
        prompt_local_search_control = (
            active_panel_kind in {"mcp_panel", "provider_panel", "resume_panel", "config_panel"}
            and current_control is self._search_field.control
        )
        prompt_local_search_focus = (
            active_panel_kind in {"mcp_panel", "provider_panel", "resume_panel", "config_panel"}
            and self._state.focus_label == "search"
        )
        return (
            self._prompt_local_config_panel_active()
            and not self._state.overlay.visible
            and (
                self._state.focus_label == active_panel_kind
                or (
                    active_panel_kind != ""
                    and focused_control is not None
                    and current_control is focused_control
                )
                or prompt_local_search_control
                or prompt_local_search_focus
            )
        )

    def _scroll_active_prompt_local_panel(self, delta: int) -> bool:
        return self._prompt_local_config_panel_move(delta)

    def _scroll_open_prompt_local_panel(self, delta: int) -> bool:
        if not self._prompt_local_config_panel_active() or self._state.overlay.visible:
            return False
        if self._btw_panel.is_open:
            return self._btw_panel.move(
                delta,
                width=self._prompt_local_panel_width(),
                height=self._prompt_local_panel_height(),
            )
        if self._status_panel.is_open:
            self._status_panel.move(delta)
            return True
        if self._mcp_panel.is_open:
            self._mcp_panel.move(delta)
            return True
        if self._provider_panel.is_open:
            self._provider_panel.move(delta)
            return True
        if self._resume_panel.is_open:
            self._resume_panel.move(delta)
            return True
        if self._rewind_panel.is_open:
            self._rewind_panel.move(delta)
            return True
        if self._teams_panel.is_open:
            self._teams_panel.move(delta)
            return True
        if self._config_panel.is_open:
            self._config_panel.move(delta)
            return True
        return False

    @staticmethod
    def _window_bounds(window: Window | None) -> _WindowBounds | None:
        if window is None:
            return None
        render_info = window.render_info
        if render_info is None:
            return None
        try:
            left = int(render_info._x_offset)
            top = int(render_info._y_offset)
            width = max(int(render_info.window_width), 0)
            height = max(int(render_info.window_height), 0)
        except Exception:
            return None
        if width <= 0 or height <= 0:
            return None
        return ReplScreen._WindowBounds(
            left=left,
            top=top,
            width=width,
            height=height,
        )

    @staticmethod
    def _window_contains_point(window: Window | None, *, x: int, y: int) -> bool:
        bounds = ReplScreen._window_bounds(window)
        if bounds is None:
            return False
        return (
            bounds.left <= x < bounds.left + bounds.width
            and bounds.top <= y < bounds.top + bounds.height
        )

    def _active_prompt_local_panel_window(self) -> Window | None:
        if self._btw_panel.is_open:
            return self._btw_panel_window
        if self._status_panel.is_open:
            return self._status_panel_window
        if self._mcp_panel.is_open:
            return self._mcp_panel_window
        if self._provider_panel.is_open:
            return self._provider_panel_window
        if self._resume_panel.is_open:
            return self._resume_panel_window
        if self._rewind_panel.is_open:
            return self._rewind_panel_window
        if self._tasks_panel_open:
            return self._tasks_panel_window
        if self._teams_panel.is_open:
            return self._teams_panel_window
        if self._config_panel.is_open:
            return self._config_panel_window
        return None

    def _visible_sidebar_window(self) -> Window | None:
        if not self._task_panel_visible():
            return None
        if self._state.sidebar.task_snapshot is None:
            return self._sidebar_empty_window
        return self._sidebar_window

    def _route_mouse_wheel_by_position(self, *, x: int, y: int, delta: int) -> bool:
        if (
            self._prompt_local_config_panel_active()
            and self._window_contains_point(self._active_prompt_local_panel_window(), x=x, y=y)
        ):
            return self._scroll_open_prompt_local_panel(delta)
        if (
            self._state.overlay.visible
            and self._state.overlay.kind == "permission"
            and self._window_contains_point(self._permission_overlay_detail_window, x=x, y=y)
        ):
            return self._scroll_permission_overlay_detail_lines(delta)
        if self._window_contains_point(self._message_surface_window, x=x, y=y):
            return self._queue_message_surface_scroll_lines(delta)
        if self._window_contains_point(self._visible_sidebar_window(), x=x, y=y):
            return self._queue_sidebar_scroll_lines(delta)
        if self._prompt_question_panel is not None:
            return self._dispatch_prompt_question_key(
                UiKeyEvent.DOWN if delta > 0 else UiKeyEvent.UP
            )
        if self._state.overlay.visible:
            if self._state.overlay.kind in {
                "command_palette",
                "model_picker",
                "theme_picker",
                "rewind_mode",
                "permission",
            }:
                return self._move_overlay_selection(delta)
            return self._scroll_overlay_body_lines(delta)
        return False

    def _prompt_local_config_panel_searchable(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open or self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            return self._mcp_panel.is_searchable
        if self._provider_panel.is_open:
            return self._provider_panel.is_searchable
        if self._resume_panel.is_open:
            return self._resume_panel.is_searchable
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            return self._config_panel.is_searchable
        return False

    def _prompt_local_config_panel_search_active(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open or self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            return self._mcp_panel.is_search_active
        if self._provider_panel.is_open:
            return self._provider_panel.is_search_active
        if self._resume_panel.is_open:
            return self._resume_panel.is_search_active
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            return self._config_panel.is_search_active
        return False

    def _prompt_local_config_panel_search_query(self) -> str:
        if not self._prompt_local_config_panel_interaction_active():
            return ""
        if self._btw_panel.is_open or self._status_panel.is_open or self._rewind_panel.is_open:
            return ""
        if self._mcp_panel.is_open:
            return self._mcp_panel.search_query
        if self._provider_panel.is_open:
            return self._provider_panel.search_query
        if self._resume_panel.is_open:
            return self._resume_panel.search_query
        if self._config_panel.is_open:
            return self._config_panel.search_query
        return ""

    def _set_prompt_local_config_panel_search_query(self, query: str) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open or self._status_panel.is_open or self._rewind_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            self._mcp_panel.set_search_query(query)
            return True
        if self._provider_panel.is_open:
            self._provider_panel.set_search_query(query)
            return True
        if self._resume_panel.is_open:
            self._resume_panel.set_search_query(query)
            return True
        if self._config_panel.is_open:
            self._config_panel.set_search_query(query)
            return True
        return False

    def _set_search_field_text(self, text: str) -> None:
        self._suppress_search_field_change = True
        try:
            self._search_field.buffer.set_document(
                Document(text=text, cursor_position=len(text)),
                bypass_readonly=True,
            )
        finally:
            self._suppress_search_field_change = False

    def _sync_prompt_local_config_panel_search_field(self, *, focus: bool = False) -> None:
        text = self._prompt_local_config_panel_search_query() if self._prompt_local_config_panel_search_active() else ""
        if self._search_field.text != text:
            self._set_search_field_text(text)
        if focus and self._prompt_local_config_panel_search_active():
            self._focus_control_when_available(
                self._search_field,
                focus_label="search",
            )

    def _prompt_local_config_panel_text_input_active(self) -> bool:
        return self._prompt_local_config_panel_interaction_active() and (
            self._provider_panel.current_text_input() is not None
            or self._config_panel.view == "language"
        )

    def _provider_panel_api_key_toggle_available(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        return self._provider_panel.is_provider_edit_open or self._provider_panel.is_custom_provider_open

    def _start_prompt_local_config_panel_search(self) -> bool:
        if not self._prompt_local_config_panel_searchable():
            return False
        if self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            self._mcp_panel.start_search()
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._provider_panel.is_open:
            self._provider_panel.start_search()
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._resume_panel.is_open:
            self._resume_panel.start_search()
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            self._config_panel.start_search()
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        return False

    def _prompt_local_config_panel_search_input(self, text: str) -> bool:
        if not self._prompt_local_config_panel_search_active():
            return False
        if self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            self._mcp_panel.search_input(text)
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._provider_panel.is_open:
            self._provider_panel.search_input(text)
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._resume_panel.is_open:
            self._resume_panel.search_input(text)
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            self._config_panel.search_input(text)
            self._sync_prompt_local_config_panel_search_field(focus=True)
            return True
        return False

    def _prompt_local_config_panel_search_backspace(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._prompt_local_config_panel_search_active():
            if self._status_panel.is_open:
                return False
            if self._mcp_panel.is_open:
                self._mcp_panel.search_backspace()
                if self._mcp_panel.is_search_active:
                    self._sync_prompt_local_config_panel_search_field(focus=True)
                else:
                    self._sync_prompt_local_config_panel_search_field()
                    self._focus_mcp_panel()
                return True
            if self._provider_panel.is_open:
                self._provider_panel.search_backspace()
                if self._provider_panel.is_search_active:
                    self._sync_prompt_local_config_panel_search_field(focus=True)
                else:
                    self._sync_prompt_local_config_panel_search_field()
                    self._focus_provider_panel()
                return True
            if self._resume_panel.is_open:
                self._resume_panel.search_backspace()
                if self._resume_panel.is_search_active:
                    self._sync_prompt_local_config_panel_search_field(focus=True)
                else:
                    self._sync_prompt_local_config_panel_search_field()
                    self._focus_resume_panel()
                return True
            if self._config_panel.is_open:
                self._config_panel.search_backspace()
                if self._config_panel.is_search_active:
                    self._sync_prompt_local_config_panel_search_field(focus=True)
                else:
                    self._sync_prompt_local_config_panel_search_field()
                    self._focus_config_panel()
                return True
            return False
        if self._mcp_panel.is_open:
            handled = self._mcp_panel.resume_search_backspace()
            if handled:
                self._sync_prompt_local_config_panel_search_field(focus=True)
            return handled
        if self._status_panel.is_open:
            return False
        if self._provider_panel.is_open:
            handled = self._provider_panel.resume_search_backspace()
            if handled:
                self._sync_prompt_local_config_panel_search_field(focus=True)
            return handled
        if self._resume_panel.is_open:
            handled = self._resume_panel.resume_search_backspace()
            if handled:
                self._sync_prompt_local_config_panel_search_field(focus=True)
            return handled
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            handled = self._config_panel.resume_search_backspace()
            if handled:
                self._sync_prompt_local_config_panel_search_field(focus=True)
            return handled
        return False

    def _prompt_local_config_panel_accept_search(self) -> bool:
        if not self._prompt_local_config_panel_search_active():
            return False
        if self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            self._mcp_panel.accept_search_selection()
            self._sync_prompt_local_config_panel_search_field()
            return True
        if self._provider_panel.is_open:
            self._provider_panel.accept_search_selection()
            self._sync_prompt_local_config_panel_search_field()
            return True
        if self._resume_panel.is_open:
            self._resume_panel.accept_search_selection()
            self._sync_prompt_local_config_panel_search_field()
            return True
        if self._rewind_panel.is_open:
            return False
        if self._config_panel.is_open:
            self._config_panel.accept_search_selection()
            self._sync_prompt_local_config_panel_search_field()
            return True
        return False

    def _prompt_local_config_panel_move(self, delta: int) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open:
            return self._btw_panel.move(
                delta,
                width=self._prompt_local_panel_width(),
                height=self._prompt_local_panel_height(),
            )
        if self._mcp_panel.is_open:
            self._mcp_panel.move(delta)
            return True
        if self._provider_panel.is_open:
            self._provider_panel.move(delta)
            return True
        if self._resume_panel.is_open:
            self._resume_panel.move(delta)
            return True
        if self._rewind_panel.is_open:
            self._rewind_panel.move(delta)
            return True
        if self._tasks_panel_open:
            if self._tasks_panel_preview_active() or self._sidebar_viewer_active():
                return False
            return self._move_sidebar_selection(delta)
        if self._config_panel.is_open:
            self._config_panel.move(delta)
            return True
        return False

    def _prompt_local_config_panel_space(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open:
            if not self._btw_panel.is_answered:
                return False
            return self._dismiss_btw_panel()
        if self._status_panel.is_open:
            return False
        if self._provider_panel.is_open:
            if self._provider_panel.is_provider_edit_open:
                self._provider_panel.provider_edit_space()
                return True
            if self._provider_panel.is_custom_provider_open:
                self._provider_panel.custom_provider_space()
                return True
            if self._provider_panel.is_custom_model_open:
                self._provider_panel.custom_model_space()
                return True
        if self._tasks_panel_open and (
            self._sidebar_viewer_active() or self._tasks_panel_preview_active()
        ):
            return self._go_back_tasks_panel()
        if self._config_panel.is_open and self._config_panel.view == "list":
            self._config_panel.activate()
            return True
        return False

    def _prompt_local_config_panel_backspace(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open or self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            if self._mcp_panel.in_detail:
                self._mcp_panel.go_back()
                self._focus_mcp_panel()
                return True
            return False
        if self._provider_panel.is_open:
            if self._provider_panel.current_text_input() is not None:
                if self._provider_panel.is_provider_edit_open:
                    self._provider_panel.provider_edit_backspace()
                elif self._provider_panel.is_custom_provider_open:
                    self._provider_panel.custom_provider_backspace()
                elif self._provider_panel.is_custom_model_open:
                    self._provider_panel.custom_model_backspace()
                return True
            if self._provider_panel.in_detail:
                self._provider_panel.go_back()
                self._focus_provider_panel()
                return True
            return False
        if self._resume_panel.is_open:
            return False
        if self._teams_panel.is_open:
            if self._teams_panel.in_detail:
                self._teams_panel.go_back()
                self._focus_teams_panel()
                return True
            return False
        if self._tasks_panel_open:
            if self._sidebar_viewer_active() or self._tasks_panel_preview_active():
                return self._go_back_tasks_panel()
            return False
        if self._config_panel.is_open and self._config_panel.view == "language":
            self._config_panel.language_backspace()
            return True
        return False

    def _prompt_local_config_panel_character(self, text: str) -> bool:
        if not text or not self._prompt_local_config_panel_interaction_active():
            return False
        if self._status_panel.is_open:
            return False
        if self._teams_panel.is_open:
            lowered = text.lower()
            item = self._teams_panel.current_item()
            if text == "H" and not self._teams_panel.in_detail:
                async def _toggle_all_hidden_from_teams_panel() -> None:
                    message = await self._toggle_all_teams_panel_items_hidden()
                    self._notify_teams_panel(message)

                self._submit_task = asyncio.create_task(_toggle_all_hidden_from_teams_panel())
                return True
            if lowered == "h" and item is not None:
                if item.is_lead:
                    return False
                return_to_list = self._teams_panel.in_detail
                if return_to_list:
                    self._teams_panel.go_back()

                async def _toggle_hidden_from_teams_panel() -> None:
                    message = await self._toggle_teams_panel_item_hidden(item)
                    self._notify_teams_panel(message)

                self._submit_task = asyncio.create_task(_toggle_hidden_from_teams_panel())
                return True
            if lowered == "k" and item is not None:
                if item.is_lead:
                    return False
                return_to_list = self._teams_panel.in_detail
                if return_to_list:
                    self._teams_panel.go_back()

                async def _kill_from_teams_panel() -> None:
                    message = await self._kill_teammate_now(item)
                    self._notify_teams_panel(message)

                self._submit_task = asyncio.create_task(_kill_from_teams_panel())
                return True
            if lowered == "s" and item is not None:
                if item.is_lead:
                    return False
                return_to_list = self._teams_panel.in_detail
                if return_to_list:
                    self._teams_panel.go_back()

                async def _shutdown_from_teams_panel() -> None:
                    message = await self._request_teammate_shutdown(item)
                    self._notify_teams_panel(message)

                self._submit_task = asyncio.create_task(_shutdown_from_teams_panel())
                return True
            if lowered == "p" and self._teams_panel.in_detail:
                return self._teams_panel.toggle_prompt_expanded()
            if lowered == "p" and not self._teams_panel.in_detail:
                async def _prune_idle_from_teams_panel() -> None:
                    message = await self._prune_idle_teams_panel_items()
                    self._notify_teams_panel(message)

                self._submit_task = asyncio.create_task(_prune_idle_from_teams_panel())
                return True
            return False
        if self._provider_panel.is_open and self._provider_panel.current_text_input() is not None:
            if self._provider_panel.is_provider_edit_open:
                self._provider_panel.provider_edit_input(text)
                return True
            if self._provider_panel.is_custom_provider_open:
                self._provider_panel.custom_provider_input(text)
                return True
            if self._provider_panel.is_custom_model_open:
                self._provider_panel.custom_model_input(text)
                return True
        if self._config_panel.is_open and self._config_panel.view == "language":
            self._config_panel.language_input(text)
            return True
        return False

    def _prompt_local_config_panel_paste(self, text: str) -> bool:
        if not text or not self._prompt_local_config_panel_interaction_active():
            return False
        if self._status_panel.is_open:
            return False
        if self._provider_panel.is_open and self._provider_panel.current_text_input() is not None:
            if self._provider_panel.is_provider_edit_open:
                self._provider_panel.provider_edit_paste(text)
                return True
            if self._provider_panel.is_custom_provider_open:
                self._provider_panel.custom_provider_paste(text)
                return True
            if self._provider_panel.is_custom_model_open:
                self._provider_panel.custom_model_paste(text)
                return True
        if self._config_panel.is_open and self._config_panel.view == "language":
            for character in text.replace("\r\n", "\n").replace("\r", "\n"):
                if character == "\n":
                    continue
                self._config_panel.language_input(character)
            return True
        return False

    def _prompt_local_config_panel_tab(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open or self._status_panel.is_open:
            return False
        if self._provider_panel.is_open:
            if self._provider_panel.current_text_input() is None:
                self._provider_panel.move(1)
                return True
            return False
        if self._resume_panel.is_open:
            return False
        if self._config_panel.is_open and self._config_panel.view == "list":
            self._config_panel.activate()
            return True
        return False

    async def _activate_prompt_local_config_panel(self) -> bool:
        if not self._prompt_local_config_panel_interaction_active():
            return False
        if self._btw_panel.is_open:
            if not self._btw_panel.is_answered:
                return False
            self._dismiss_btw_panel()
            return True
        if self._status_panel.is_open:
            return False
        if self._mcp_panel.is_open:
            await self._mcp_panel.activate_selected()
            self._focus_mcp_panel()
            self._invalidate()
            return True
        if self._provider_panel.is_open:
            await self._provider_panel.activate_selected()
            self._focus_provider_panel()
            self._invalidate()
            return True
        if self._resume_panel.is_open:
            selected_session_id = self._resume_panel.selected_session_id
            if not selected_session_id:
                return False
            self._request_follow_up_route(ScreenRoute.repl(session_id=selected_session_id))
            return True
        if self._rewind_panel.is_open:
            selected_rewind_choice = self._selected_rewind_choice()
            if selected_rewind_choice is None:
                return False
            if selected_rewind_choice.current:
                await self._apply_rewind_selection(
                    RewindRequest(choice=selected_rewind_choice, mode=None)
                )
                return True
            self._open_rewind_mode_overlay(selected_rewind_choice)
            return True
        if self._teams_panel.is_open:
            if self._teams_panel.in_detail:
                action = self._teams_panel.activate_selected()
                if action is not None:
                    self._teams_panel.close()
                    self._teams_panel_toast_text = ""
                    await self._run_teams_panel_action(action)
                    return True
                return False
            action = self._teams_panel.activate_selected()
            if action is not None:
                self._teams_panel.close()
                self._teams_panel_toast_text = ""
                await self._run_teams_panel_action(action)
                return True
            self._focus_teams_panel()
            self._invalidate()
            return True
        if self._tasks_panel_open:
            if self._activate_sidebar_selection():
                self._focus_tasks_panel()
                self._invalidate()
                return True
            return False
        if not self._config_panel.is_open:
            return False
        if self._config_panel.view == "model":
            self._config_panel.model_confirm()
        elif self._config_panel.view == "language":
            self._config_panel.language_confirm()
        else:
            self._config_panel.activate()
        self._focus_config_panel()
        self._invalidate()
        return True

    def _render_stash_notice(self) -> str:
        if not self._state.composer.stashed_text:
            return ""
        return "  › Stashed (auto-restores after submit)"

    def _can_history_backward(self) -> bool:
        if not self._composer_has_focus():
            return False
        if self._state.sidebar.visible and self._state.focus_label == "sidebar":
            return False
        if self._state.composer.suggestions:
            return False
        if self._composer.buffer.complete_state is not None:
            return False
        document = self._composer.buffer.document
        return document.cursor_position_row == 0

    def _can_history_forward(self) -> bool:
        if not self._composer_has_focus():
            return False
        if self._state.sidebar.visible and self._state.focus_label == "sidebar":
            return False
        if self._state.composer.suggestions:
            return False
        if self._composer.buffer.complete_state is not None:
            return False
        document = self._composer.buffer.document
        return document.cursor_position_row >= document.line_count - 1

    def _composer_history_backward(self) -> bool:
        if not self._can_history_backward():
            return False
        if self._recall_editable_queued_commands():
            return True
        entries = self._active_prompt_history_entries()
        if not entries:
            return False
        mode = self._active_prompt_mode
        before_mode = mode
        before = self._composer.buffer.text
        current_index = self._composer_history_indexes[mode]
        if current_index is None:
            self._sync_composer_history_navigation_state(
                index=None,
                pending_text=before,
                pending_mode=mode,
            )
            next_index = len(entries) - 1
        else:
            next_index = max(current_index - 1, 0)
            if next_index == current_index:
                return False
        self._sync_composer_history_navigation_state(index=next_index)
        self._apply_display_input(
            entries[next_index],
            preserve_history_navigation=True,
        )
        changed = (
            self._composer.buffer.text != before
            or get_current_prompt_indicator()[0] != before_mode
        )
        if changed:
            self._refresh_inline_footer_hint()
        return changed

    def _recall_editable_queued_commands(self) -> bool:
        try:
            recall = self._backend.pop_editable_queued_user_inputs(
                current_text=self._composer.buffer.text,
                current_cursor_offset=self._composer.buffer.cursor_position,
            )
        except AttributeError:
            return False
        if recall is None:
            return False

        self._set_prompt_mode(PromptMode.AGENT)
        self._composer.buffer.set_document(
            Document(
                text=recall.text,
                cursor_position=max(0, min(recall.cursor_offset, len(recall.text))),
            ),
            bypass_readonly=True,
        )
        if recall.images:
            self._state.composer.pending_images.extend(recall.images)
            self._next_pending_image_id = max(
                self._next_pending_image_id,
                max((image.id for image in self._state.composer.pending_images), default=0) + 1,
            )
        if recall.pasted_texts:
            self._state.composer.pending_pasted_texts.extend(recall.pasted_texts)
            self._next_pending_pasted_text_id = max(
                self._next_pending_pasted_text_id,
                max((text.id for text in self._state.composer.pending_pasted_texts), default=0) + 1,
            )
        self._state.composer.queued_commands = self._queued_command_preview()
        try:
            self._state.composer.queued_command_total = self._backend.queued_command_count()
        except AttributeError:
            self._state.composer.queued_command_total = len(self._state.composer.queued_commands)
        self._refresh_inline_footer_hint()
        return True

    def _composer_history_forward(self) -> bool:
        if not self._can_history_forward():
            return False
        mode = self._active_prompt_mode
        before_mode = mode
        current_index = self._composer_history_indexes[mode]
        if current_index is None:
            return False
        before = self._composer.buffer.text
        entries = self._active_prompt_history_entries()
        if current_index >= len(entries) - 1:
            self._sync_composer_history_navigation_state(index=None)
            self._restore_display_input(
                mode=self._composer_history_pending_mode,
                text=self._composer_history_pending_text[mode],
                cursor_position=len(self._composer_history_pending_text[mode]),
                preserve_history_navigation=True,
            )
        else:
            next_index = current_index + 1
            self._sync_composer_history_navigation_state(index=next_index)
            self._apply_display_input(
                entries[next_index],
                preserve_history_navigation=True,
            )
        changed = (
            self._composer.buffer.text != before
            or get_current_prompt_indicator()[0] != before_mode
        )
        if changed:
            self._refresh_inline_footer_hint()
        return changed

    def _render_queue_title(self) -> str:
        total = self._state.composer.queued_command_total
        if total > 0:
            return f" Queued  ·  {total} "
        return " Queued "

    def _render_suppressed_dialog_notice(self) -> str:
        label = self._state.suppressed_dialog_label.strip()
        if not label:
            return ""
        return f"  {label}"

    def _pending_echo_materialized_in_transcript(self) -> bool:
        normalized_pending = self._state.pending_user_echo.strip()
        if not normalized_pending:
            return False
        for block in reversed(self._state.message_blocks):
            if block.source_role != "user":
                continue
            prompt_preview = block.prompt_preview.strip()
            if prompt_preview:
                return prompt_preview == normalized_pending
            plain_text = "\n".join(line.plain_text for line in block.lines).strip()
            if plain_text.startswith("❯ "):
                plain_text = plain_text[2:].strip()
            return plain_text == normalized_pending
        return False

    def _show_prompt_pending_echo(self) -> bool:
        return (
            self._state.pending_user_echo.strip() != ""
            and not self._pending_echo_materialized_in_transcript()
        )

    def _set_busy_state(
            self,
            busy: bool,
            *,
            optimistic_started_at: float | None = None,
    ) -> None:
        if busy and not self._state.busy:
            resolved_started_at = optimistic_started_at
            if resolved_started_at is None:
                resolved_started_at = self._optimistic_submit_started_at()
            self._state.busy_started_at = (
                resolved_started_at
                if resolved_started_at is not None
                else time.monotonic()
            )
        elif not busy:
            self._state.busy_started_at = None
            if not self._show_optimistic_submit_spinner():
                self._prompt_activity_latched_tasks = ()
        self._state.busy = busy

    def _show_prompt_busy_spinner(self) -> bool:
        return self._prompt_busy_state().visible

    def _show_prompt_busy_followups(self) -> bool:
        return self._prompt_busy_state().followups_visible

    def _foregrounded_active_teammate_prompt_item(self) -> TaskItem | None:
        if not self._state.sidebar.viewer_active:
            return None
        item = self._current_viewed_teammate_sidebar_item()
        if item is None or item.status != "running":
            return None
        if TaskSidebarFormatter._is_synthetic_leader(item):
            return None
        if TeammateTreeFormatter._teammate_is_idle(item):
            return None
        return item

    def _prompt_busy_started_at(self) -> float | None:
        return self._prompt_busy_state().started_at

    def _show_prompt_worker_wait_spinner(self) -> bool:
        if self._state.busy or self._state.sidebar.viewer_active:
            return False
        item = self._current_session_teammate_task_item()
        if item is None or not item.passive_wait_message.strip():
            return False
        return item.passive_wait_kind == "permission"

    def _show_prompt_queued_commands(self) -> bool:
        viewed_item = self._current_viewed_sidebar_item()
        return (
            not (viewed_item is not None and viewed_item.kind == "agent")
            and bool(self._state.composer.queued_commands)
        )

    def _show_prompt_activity_owner(self) -> bool:
        if self._prompt_local_panel_active():
            return False
        if self._task_panel_visible():
            return False
        return (
            TeammateTreeFormatter.visible(self._state)
            or
            bool(self._render_prompt_worker_wait_formatted_text())
            or
            self._show_prompt_pending_echo()
            or self._show_prompt_busy_spinner()
            or self._show_prompt_queued_commands()
        )

    def _prompt_activity_height(self) -> int:
        if not self._show_prompt_activity_owner():
            return 0
        return self._formatted_text_visual_line_count(
            self._render_prompt_activity_formatted_text(),
            width=self._prompt_activity_content_width(),
        )

    def _render_prompt_pending_echo_formatted_text(self) -> FormattedText:
        if not self._show_prompt_pending_echo():
            return FormattedText([])
        fragments: list[tuple[str, str]] = []
        for index, line in enumerate(self._state.pending_user_echo.strip().splitlines() or [""]):
            if index > 0:
                fragments.append(("", "\n"))
            fragments.append(("class:transcript.gutter", " "))
            prefix = "❯ " if index == 0 else "  "
            fragments.append(("class:queued.user.prefix", prefix))
            fragments.append(("class:queued.user.text", line))
        return FormattedText(fragments)

    def _render_prompt_busy_spinner_formatted_text(self) -> FormattedText:
        busy_state = self._prompt_busy_state()
        if not busy_state.visible:
            return FormattedText([])
        message = busy_state.message
        interrupt_target = busy_state.interrupt_target
        detail = BusyTranscriptFormatter._detail(self._state, message=message)
        current = time.monotonic()
        elapsed = BusySpinnerAnimationFormatter.elapsed_text(
            busy_state.started_at,
            now=current,
        )
        fragments: list[tuple[str, str] | tuple[str, str, Any]] = [
            ("class:transcript.gutter", " "),
            ("class:transcript.spinner.prefix", f"{self._state.spinner_frame} "),
        ]
        fragments.extend(
            BusySpinnerAnimationFormatter.message_fragments(
                message,
                started_at=busy_state.started_at,
                now=current,
            )
        )
        if interrupt_target is not None:
            name, style = interrupt_target
            fragments.append(("class:transcript.spinner.meta", " (esc to interrupt "))
            fragments.append((style, name))
            fragments.append(("class:transcript.spinner.meta", ")"))
        else:
            suffix_parts = [detail.strip()] if detail.strip() else []
            suffix_parts.append(elapsed)
            if self._state.thinking_enabled:
                suffix_parts.append("thinking")
            fragments.append(("class:transcript.spinner.meta", " ("))
            fragments.append(("class:transcript.spinner.detail", " · ".join(suffix_parts)))
            fragments.append(("class:transcript.spinner.meta", ")"))
        task_lines = self._prompt_busy_task_lines()
        if task_lines:
            fragments.append(("", "\n"))
            fragments.extend(list(task_lines))
        else:
            tip = busy_state.tip
            if not tip:
                return FormattedText(fragments)
            fragments.append(("", "\n"))
            fragments.append(("class:transcript.gutter", " "))
            fragments.append(("class:transcript.spinner.meta", "  ⎿  Tip: "))
            fragments.append(("class:transcript.spinner.detail", tip))
        return FormattedText(fragments)

    def _prompt_busy_message(self) -> str:
        return self._prompt_busy_state().message

    def _prompt_busy_interrupt_target(self) -> tuple[str, str] | None:
        return self._prompt_busy_state().interrupt_target

    def _compute_prompt_busy_interrupt_target(self) -> tuple[str, str] | None:
        if not self._state.sidebar.viewer_active:
            return None
        if not self._state.busy and self._foregrounded_active_teammate_prompt_item() is None:
            return None
        target = self._current_prompt_target()
        if target is None:
            return None
        name, color = target
        normalized_name = name.strip().lstrip("@")
        if not normalized_name:
            return None
        style = self._teammate_prompt_style_for_color(color) or "class:transcript.spinner.detail"
        return normalized_name, style

    def _prompt_busy_task_lines(self) -> FormattedText:
        busy_state = self._prompt_busy_state()
        if not busy_state.visible or not busy_state.followups_visible:
            return FormattedText([])
        display_tasks = list(busy_state.task_items)
        if not SpinnerTaskFormatter.has_visible_tasks(display_tasks):
            return FormattedText([])
        message = busy_state.message
        return SpinnerTaskFormatter.render_formatted_text(
            display_tasks,
            width=max(self._prompt_activity_content_width() - 3, 12),
            align_prefix_width=SpinnerTaskFormatter.task_prefix_width(message),
        )

    def _prompt_busy_tip_text(self) -> str:
        return self._prompt_busy_state().tip

    def _prompt_busy_display_tasks(self) -> list[SessionTaskPreviewItem]:
        return list(self._prompt_busy_state().task_items)

    def _prompt_busy_state(self) -> _PromptBusyState:
        viewed_teammate = self._foregrounded_active_teammate_prompt_item()
        if viewed_teammate is not None:
            started_at = time.monotonic() - max(float(viewed_teammate.duration), 0.0)
            recent_activity = (viewed_teammate.recent_activity or "").strip()
            message = BusyTranscriptFormatter._ensure_ellipsis(
                recent_activity or spinner_verb_for_started_at(started_at)
            )
            followups_visible = self._state.busy or self._show_optimistic_submit_spinner()
            task_items = self._prompt_busy_display_task_items() if followups_visible else ()
            return _PromptBusyState(
                visible=True,
                followups_visible=followups_visible,
                started_at=started_at,
                message=message,
                interrupt_target=self._compute_prompt_busy_interrupt_target(),
                task_items=task_items,
                tip="" if task_items or not followups_visible else ReplScreen._PROMPT_BUSY_TIP,
            )
        if not (self._state.busy or self._show_optimistic_submit_spinner()):
            self._prompt_activity_latched_tasks = ()
            return _PromptBusyState()
        started_at = self._state.busy_started_at
        if started_at is None:
            started_at = self._optimistic_submit_started_at()
        message = BusyTranscriptFormatter._ensure_ellipsis(
            spinner_verb_for_started_at(started_at)
        )
        task_items = self._prompt_busy_display_task_items()
        return _PromptBusyState(
            visible=True,
            followups_visible=True,
            started_at=started_at,
            message=message,
            interrupt_target=self._compute_prompt_busy_interrupt_target(),
            task_items=task_items,
            tip="" if task_items else ReplScreen._PROMPT_BUSY_TIP,
        )

    def _prompt_busy_display_task_items(self) -> tuple[SessionTaskPreviewItem, ...]:
        session_items = self._prompt_busy_session_task_items()
        if session_items:
            self._prompt_activity_latched_tasks = session_items
            return session_items
        if self._prompt_activity_latched_tasks and (
            self._state.busy or self._show_optimistic_submit_spinner()
        ):
            return self._prompt_activity_latched_tasks
        return ()

    def _prompt_busy_session_task_items(self) -> tuple[SessionTaskPreviewItem, ...]:
        items: list[SessionTaskPreviewItem] = []
        for item in self._state.session_tasks:
            if BusyTranscriptFormatter.task_subject(item):
                items.append(item)
        items.sort(
            key=lambda item: TaskPreviewStatusFormatter.sort_key(
                task_id=item.id,
                status=item.status,
                blocked_by=item.blocked_by,
            )
        )
        return tuple(items)

    def _render_prompt_queued_commands_formatted_text(self) -> FormattedText:
        if not self._show_prompt_queued_commands():
            return FormattedText([])
        base = render_queued_commands(
            self._state.composer.queued_commands,
            fill_to_width=max(self._prompt_activity_content_width() - 1, 1),
        )
        if not base:
            return base
        indented: list[tuple[str, str] | tuple[str, str, Any]] = []
        at_line_start = True
        for style, text, *rest in base:
            if at_line_start and text != "\n":
                indented.append(("class:transcript.gutter", " "))
                at_line_start = False
            indented.append(cast(tuple[str, str] | tuple[str, str, Any], (style, text, *rest)))
            if "\n" in text:
                at_line_start = text.endswith("\n")
        return FormattedText(indented)

    @staticmethod
    def _formatted_text_line_count(value: FormattedText) -> int:
        plain = "".join(text for _style, text, *_rest in value)
        if not plain:
            return 0
        return plain.count("\n") + 1

    @staticmethod
    def _formatted_text_visual_line_count(value: FormattedText, *, width: int) -> int:
        if width <= 0:
            return 0
        plain = "".join(text for _style, text, *_rest in value)
        if not plain:
            return 0
        total = 0
        for line in plain.split("\n"):
            display_width = max(get_cwidth(line), 0)
            total += max((display_width + width - 1) // width, 1)
        return total

    def _render_message_surface_formatted_text(self) -> FormattedText:
        self._note_terminal_resize()
        cache_key = self._message_surface_render_cache_key()
        if cache_key == self._message_surface_cache_key:
            return self._message_surface_cache_value
        rendered = render_message_surface_formatted_text(
            replace(
                self._state,
                message_surface_width=self._message_surface_width(),
            )
        )
        self._message_surface_cache_key = cache_key
        self._message_surface_cache_value = rendered
        return rendered

    def _render_message_surface_header_formatted_text(self) -> FormattedText:
        return FormattedText([])

    def _transcript_header_height(self) -> int:
        return 0

    def _prompt_logo_header_visible(self) -> bool:
        if not self._state.show_message_surface_intro:
            return False
        if not self._state.sidebar.viewer_active:
            return True
        item = self._current_viewed_teammate_sidebar_item()
        if item is None:
            return False
        return not TaskSidebarFormatter._is_synthetic_leader(item)

    def _render_message_surface_logo_formatted_text(self) -> FormattedText:
        if not self._prompt_logo_header_visible():
            return FormattedText([])
        self._note_terminal_resize()
        width = self._message_surface_width()
        cache_key = (
            width,
            self._state.show_message_surface_intro,
            self._state.sidebar.viewer_active,
            self._state.title,
            self._state.model_label,
            self._state.log_path,
            TuiThemeCatalog.current_setting(),
        )
        if cache_key == self._message_surface_logo_cache_key:
            return self._message_surface_logo_cache_value
        render_state = replace(
            self._state,
            message_surface_width=width,
        )
        rendered = render_prompt_logo_formatted_text(render_state)
        self._message_surface_logo_cache_key = cache_key
        self._message_surface_logo_cache_value = rendered
        return rendered

    def _note_terminal_resize(self) -> None:
        size = shutil.get_terminal_size((120, 40))
        current = (size.columns, size.lines)
        if self._last_terminal_size is None:
            self._last_terminal_size = current
            return
        if current != self._last_terminal_size:
            self._handle_terminal_resize(*current)

    def _handle_terminal_resize(self, columns: int, rows: int) -> None:
        current = (columns, rows)
        if self._last_terminal_size == current:
            return
        self._last_terminal_size = current
        self._mark_resize_redraw_suppressed()
        self._message_surface_cache_key = None
        self._message_surface_logo_cache_key = None
        self._message_surface_body_cache_key = None
        self._prompt_activity_cache_key = None
        self._teammate_tree_cache_key = None
        self._footer_main_cache_key = None
        self._footer_pills_cache_key = None
        self._footer_row_left_cache.clear()
        self._footer_row_right_cache.clear()
        self._sidebar_surface_cache_key = None

    def _terminal_size(self) -> tuple[int, int]:
        actual = shutil.get_terminal_size((120, 40))
        current = (actual.columns, actual.lines)
        if getattr(self, "_application", None) is None:
            self._last_terminal_size = current
            return current
        size = self._last_terminal_size
        if size is not None:
            return size
        return current

    def _terminal_columns(self) -> int:
        columns, _lines = self._terminal_size()
        return columns

    def _terminal_rows(self) -> int:
        _columns, lines = self._terminal_size()
        return lines

    def _prompt_logo_header_height(self) -> int:
        if not self._prompt_logo_header_visible():
            return 0
        height = self._formatted_text_visual_line_count(
            self._render_message_surface_logo_formatted_text(),
            width=max(self._message_surface_width(), 1),
        )
        terminal_rows = self._terminal_rows()
        if terminal_rows <= height + 3:
            return 0
        return height

    def _render_message_surface_body_formatted_text(self) -> FormattedText:
        cache_key = self._message_surface_body_render_cache_key()
        if cache_key == self._message_surface_body_cache_key:
            return self._message_surface_body_cache_value
        render_state = replace(
            self._state,
            show_message_surface_intro=False,
        )
        rendered = render_message_surface_formatted_text(render_state)
        self._message_surface_body_cache_key = cache_key
        self._message_surface_body_cache_value = rendered
        return rendered

    def _message_surface_render_cache_key(self) -> tuple[Any, ...]:
        return (
            self._message_surface_body_render_cache_key(),
            self._state.show_message_surface_intro,
            self._message_surface_width(),
        )

    def _message_surface_logo_cache_identity_key(self) -> tuple[Any, ...]:
        return (
            self._message_surface_width(),
            self._state.show_message_surface_intro,
            self._state.sidebar.viewer_active,
            self._state.title,
            self._state.model_label,
            self._state.log_path,
            TuiThemeCatalog.current_setting(),
        )

    def _message_surface_body_render_cache_key(self) -> tuple[Any, ...]:
        sidebar = self._state.sidebar
        return (
            id(self._state.message_blocks),
            len(self._state.message_blocks),
            self._transcript_dynamic_render_epoch(),
            self._state.transcript,
            self._state.title,
            self._state.model_label,
            self._state.log_path,
            self._state.search.query,
            self._state.search.current_index,
            self._state.message_surface_unseen_anchor_message_id,
            self._state.message_surface_unseen_block_index,
            self._state.message_surface_unseen_message_count,
            sidebar.viewer_active,
            sidebar.viewed_session_id,
            sidebar.viewed_index,
            sidebar.item_limit,
            id(sidebar.task_snapshot),
            TuiThemeCatalog.current_setting(),
        )

    def _transcript_dynamic_render_epoch(self) -> int | None:
        if not self._transcript_tool_animation_active():
            return None
        return int(time.monotonic() / 0.6)

    def _render_prompt_activity_formatted_text(self) -> FormattedText:
        if not self._show_prompt_activity_owner():
            return FormattedText([])
        cache_key = self._prompt_activity_render_cache_key()
        if cache_key is not None and cache_key == self._prompt_activity_cache_key:
            return self._prompt_activity_cache_value
        sections: list[tuple[str, FormattedText]] = []
        pending = self._render_prompt_pending_echo_formatted_text()
        if pending:
            sections.append(("pending", pending))
        busy = self._render_prompt_busy_spinner_formatted_text()
        if busy:
            sections.append(("busy", busy))
        worker_wait = self._render_prompt_worker_wait_formatted_text()
        if worker_wait:
            sections.append(("worker_wait", worker_wait))
        teammate_tree = self._render_prompt_teammate_tree_formatted_text()
        if teammate_tree:
            sections.append(("teammate_tree", teammate_tree))
        queued = self._render_prompt_queued_commands_formatted_text()
        if queued:
            sections.append(("queued", queued))
        if not sections:
            return FormattedText([])

        fragments: list[tuple[str, str] | tuple[str, str, Any]] = [("", "\n")]
        for index, (section_kind, section) in enumerate(sections):
            fragments.extend(list(section))
            if index < len(sections) - 1:
                fragments.append(("", "\n"))
            next_kind = sections[index + 1][0] if index + 1 < len(sections) else ""
            if next_kind == "teammate_tree" and section_kind != "teammate_tree":
                fragments.append(("", "\n"))
        rendered = FormattedText(fragments)
        if cache_key is not None:
            self._prompt_activity_cache_key = cache_key
            self._prompt_activity_cache_value = rendered
        return rendered

    def _prompt_activity_render_cache_key(self) -> tuple[Any, ...] | None:
        if self._show_prompt_busy_spinner() or self._show_prompt_worker_wait_spinner():
            self._prompt_activity_cache_key = None
            return None
        sidebar = self._state.sidebar
        return (
            self._terminal_columns(),
            self._state.busy,
            self._state.pending_user_echo,
            self._state.context_tokens,
            self._state.status_label,
            self._state.footer_selection,
            self._state.show_teammate_message_preview,
            self._state.teammate_tree_mode,
            self._state.teammate_tree_index,
            sidebar.viewer_active,
            sidebar.viewed_session_id,
            sidebar.viewed_index,
            sidebar.item_limit,
            id(sidebar.task_snapshot),
            tuple(
                (
                    item.id,
                    item.subject,
                    item.active_form,
                    item.status,
                    item.owner,
                    item.blocked_by,
                )
                for item in self._state.session_tasks
            ),
            tuple(
                (
                    preview.kind,
                    preview.label,
                    preview.status,
                )
                for preview in self._state.composer.queued_commands
            ),
            tuple(sorted(self._state.teammate_idle_started_at.items())),
            tuple(sorted(self._state.teammate_completion_verbs.items())),
            tuple(sorted(self._state.teammate_spinner_verbs.items())),
            TuiThemeCatalog.current_setting(),
        )

    def _render_prompt_worker_wait_formatted_text(self) -> FormattedText:
        if self._state.busy or self._state.sidebar.viewer_active:
            return FormattedText([])
        item = self._current_session_teammate_task_item()
        if item is None:
            return FormattedText([])
        message = item.passive_wait_message.strip()
        if not message:
            return FormattedText([])
        headline, detail = self._split_passive_wait_message(message)
        identity = self._current_team_identity()
        agent_name = (
            (identity.agent_name if identity is not None and not identity.is_lead else "").strip()
            or item.owner_name.strip().lstrip("@")
        )
        team_name = (
            (identity.team_name if identity is not None else "").strip()
            or item.team_name.strip()
        )
        agent_style = self._prompt_worker_wait_agent_style(item)
        is_permission_wait = (
            item.passive_wait_kind == "permission"
            or headline.casefold().startswith("waiting for team lead approval")
        )
        tool_name = item.passive_wait_tool_name.strip()
        action_text = item.passive_wait_action_text.strip()
        if detail:
            if is_permission_wait and not tool_name:
                tool_name = detail
            elif not action_text:
                action_text = detail
        spinner_prefix = self._prompt_worker_wait_prefix(item)
        rows: list[list[tuple[str, str]]] = [[
            ("class:transcript.worker_wait.headline", f"{spinner_prefix} "),
            ("class:transcript.worker_wait.headline", headline),
        ]]
        if agent_name:
            rows.append([])
            rows.append([
                (agent_style, "● "),
                (agent_style, f"@{agent_name}"),
            ])
        if tool_name:
            rows.append([
                ("class:transcript.worker_wait.label", "Tool: "),
                ("class:transcript.worker_wait.value", tool_name),
            ])
        if action_text:
            rows.append([
                ("class:transcript.worker_wait.label", "Action: "),
                ("class:transcript.worker_wait.value", action_text),
            ])
        if team_name:
            rows.append([])
            rows.append([
                (
                    "class:transcript.worker_wait.meta",
                    f'Permission request sent to team "{team_name}" leader',
                ),
            ])
        content_width = max(
            (
                sum(get_cwidth(text) for _style, text in row)
                for row in rows
            ),
            default=0,
        )
        inner_width = max(
            min(
                max(content_width + 2, 28),
                max(self._prompt_activity_content_width() - 2, 28),
            ),
            28,
        )
        fragments: list[tuple[str, str]] = [
            ("class:transcript.gutter", " "),
            ("class:transcript.worker_wait.border", f"╭{'─' * inner_width}╮"),
        ]
        for row in rows:
            fragments.append(("", "\n"))
            fragments.append(("class:transcript.gutter", " "))
            fragments.extend(
                self._prompt_worker_wait_box_row(
                    left_fragments=row,
                    inner_width=inner_width,
                )
            )
        fragments.append(("", "\n"))
        fragments.append(("class:transcript.gutter", " "))
        fragments.append(("class:transcript.worker_wait.border", f"╰{'─' * inner_width}╯"))
        return FormattedText(fragments)

    def _prompt_worker_wait_agent_style(self, item: TaskItem) -> str:
        target = self._prompt_target_from_task_item(item)
        if target is None:
            return "class:transcript.worker_wait.value"
        _name, color = target
        style = ReplScreen._teammate_prompt_style_for_color(color)
        return style or "class:transcript.worker_wait.value"

    def _prompt_worker_wait_prefix(self, item: TaskItem) -> str:
        if item.passive_wait_kind != "permission":
            return "✻"
        frame = self._state.spinner_frame.strip()
        if not frame or frame == "·":
            return "✻"
        return frame

    @staticmethod
    def _prompt_worker_wait_box_row(
            *,
            left_fragments: list[tuple[str, str]],
            inner_width: int,
    ) -> list[tuple[str, str]]:
        content_width = sum(get_cwidth(text) for _style, text in left_fragments)
        padding = max(inner_width - content_width, 0)
        return [
            ("class:transcript.worker_wait.border", "│"),
            ("class:transcript.worker_wait.value", " "),
            *left_fragments,
            ("class:transcript.worker_wait.value", " " * padding),
            ("class:transcript.worker_wait.border", "│"),
        ]

    @staticmethod
    def _split_passive_wait_message(message: str) -> tuple[str, str]:
        parts = [part.strip() for part in message.split("·")]
        parts = [part for part in parts if part]
        if not parts:
            return "", ""
        headline = parts[0]
        detail = " · ".join(parts[1:])
        return headline, detail

    def _sync_prompt_spinner_state(self, *, was_busy: bool) -> None:
        if self._state.busy:
            self._state.worker_wait_started_at = None
            if not was_busy:
                self._state.spinner_frame = self._SPINNER_FRAMES[0]
            return
        if self._show_prompt_busy_spinner():
            self._state.worker_wait_started_at = None
            if self._state.spinner_frame == "·":
                self._state.spinner_frame = self._SPINNER_FRAMES[0]
            return
        if self._show_prompt_worker_wait_spinner():
            if self._state.worker_wait_started_at is None:
                self._state.worker_wait_started_at = time.monotonic()
                self._state.spinner_frame = self._SPINNER_FRAMES[0]
            return
        self._state.worker_wait_started_at = None
        self._state.spinner_frame = "·"

    def _render_prompt_teammate_tree_formatted_text(self) -> FormattedText:
        render_state = self._state
        if not TeammateTreeFormatter.visible(render_state):
            return FormattedText([])
        width = max(self._prompt_activity_content_width() - 1, 12)
        cache_key = self._teammate_tree_render_cache_key(width)
        if cache_key is not None and cache_key == self._teammate_tree_cache_key:
            return self._teammate_tree_cache_value
        rendered = TeammateTreeFormatter.render_formatted_text(
            render_state,
            width=width,
        )
        if cache_key is not None:
            self._teammate_tree_cache_key = cache_key
            self._teammate_tree_cache_value = rendered
        return rendered

    def _teammate_tree_render_cache_key(self, width: int) -> tuple[Any, ...]:
        snapshot = self._state.sidebar.task_snapshot
        agents = () if snapshot is None else tuple(
            (
                item.key,
                item.status,
                item.session_id,
                item.owner_name,
                item.team_name,
                item.agent_type,
                item.recent_activity,
                item.tool_use_count,
                item.token_count,
                item.passive_wait_message,
                item.passive_wait_kind,
                item.passive_wait_tool_name,
                item.passive_wait_action_text,
            )
            for item in snapshot.agents
        )
        return (
            width,
            self._state.busy,
            self._state.status_label,
            self._state.context_tokens,
            self._state.show_teammate_message_preview,
            self._state.teammate_tree_mode,
            self._state.teammate_tree_index,
            self._state.sidebar.viewer_active,
            self._state.sidebar.viewed_index,
            self._state.sidebar.viewed_session_id,
            agents,
        )

    def _toggle_teammate_message_preview(self) -> bool:
        self._state.show_teammate_message_preview = not self._state.show_teammate_message_preview
        self._teammate_tree_cache_key = None
        return True

    def _teammate_tree_entry_count(self) -> int:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return 0
        teammate_items = [
            item for item in snapshot.agents
            if item.status == "running" and FooterPillsFormatter._is_teammate_item(item)
        ]
        if not teammate_items:
            return 0
        return len(teammate_items) + 2

    def _teammate_tree_available(self) -> bool:
        return self._teammate_tree_entry_count() > 0

    def _expand_teammate_tree(self) -> bool:
        if not self._teammate_pills_active() or not self._teammate_tree_available():
            return False
        self._state.teammate_tree_mode = "expanded"
        self._state.teammate_tree_index = self._teammate_tree_seed_index()
        self._state.footer_selection = "none"
        self._sync_composer_cursor_visibility()
        return True

    def _clear_teammate_tree(self) -> bool:
        if self._state.teammate_tree_mode == "hidden":
            return False
        self._state.teammate_tree_mode = "hidden"
        self._state.teammate_tree_index = -1
        self._sync_composer_cursor_visibility()
        return True

    def _exit_teammate_tree_selection(self) -> bool:
        if self._state.teammate_tree_mode != "selecting":
            return False
        self._state.teammate_tree_mode = "expanded"
        self._state.teammate_tree_index = -1
        self._sync_composer_cursor_visibility()
        return True

    def _move_teammate_tree_selection(self, step: int) -> bool:
        if step == 0:
            return False
        entry_count = self._teammate_tree_entry_count()
        if entry_count <= 0:
            return False
        if self._state.teammate_tree_mode == "hidden":
            self._state.teammate_tree_mode = "selecting"
            self._state.teammate_tree_index = self._teammate_tree_seed_index()
            return True
        if self._state.teammate_tree_mode == "expanded":
            self._state.teammate_tree_mode = "selecting"
            self._state.teammate_tree_index = self._teammate_tree_seed_index()
            return True
        min_index = -1
        max_index = entry_count - 2
        current = max(min(self._state.teammate_tree_index, max_index), min_index)
        if step > 0:
            next_index = min_index if current >= max_index else current + 1
        else:
            next_index = max_index if current <= min_index else current - 1
        self._state.teammate_tree_index = next_index
        return True

    def _teammate_tree_seed_session_id(self) -> str:
        viewed_session_id = (self._state.sidebar.viewed_session_id or "").strip()
        if viewed_session_id:
            return viewed_session_id
        current_session_id = (getattr(self._backend, "session_id", "") or "").strip()
        if current_session_id:
            return current_session_id
        return ""

    def _teammate_tree_seed_index(self) -> int:
        session_id = self._teammate_tree_seed_session_id()
        teammates = self._teammate_tree_items()
        if session_id:
            for index, item in enumerate(teammates):
                if item.session_id.strip() == session_id:
                    return index
        viewed_item = self._current_selected_teammate_sidebar_item()
        viewed_owner = (
            viewed_item.owner_name.strip().lstrip("@")
            if viewed_item is not None
            else ""
        )
        if not viewed_owner and self._state.sidebar.viewer_active:
            viewed_session_id = (self._state.sidebar.viewed_session_id or "").strip()
            if viewed_session_id:
                teammate = teammate_manager.get_teammate(viewed_session_id)
                if teammate is not None:
                    viewed_owner = teammate.agent_name.strip().lstrip("@")
        if viewed_owner:
            for index, item in enumerate(teammates):
                if item.owner_name.strip().lstrip("@") == viewed_owner:
                    return index
        return -1

    def _teammate_tree_selecting(self) -> bool:
        return self._state.teammate_tree_mode == "selecting"

    def _footer_expanded_view(self) -> Literal["none", "tasks", "teammates"]:
        if self._teammate_tree_available() and self._state.teammate_tree_mode != "hidden":
            return "teammates"
        if self._state.sidebar.visible:
            return "tasks"
        return "none"

    async def _confirm_teammate_tree_selection(self) -> bool:
        if not self._teammate_tree_selecting():
            return False
        teammates = self._teammate_tree_items()
        if not teammates and self._state.teammate_tree_index >= 0:
            return self._clear_teammate_tree()
        index = self._state.teammate_tree_index
        if index >= len(teammates):
            return self._clear_teammate_tree()
        if index < 0:
            target = self._teammate_parent_session_id() or (self._backend.session_id or "").strip()
            self._clear_teammate_tree()
            if not target:
                return False
            current_session_id = (self._backend.session_id or "").strip()
            if target == current_session_id:
                return self._clear_inline_viewer() or True
            return self._view_session_inline(target)
        item = teammates[index]
        if not item.session_id.strip():
            return False
        self._clear_teammate_tree()
        return self._view_session_inline(item.session_id.strip())

    def _teammate_tree_items(self) -> list[TaskItem]:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return []
        teammates = [
            item for item in snapshot.agents
            if item.status == "running" and FooterPillsFormatter._is_teammate_item(item)
        ]
        return sorted(
            teammates,
            key=lambda item: (
                (item.owner_name.strip() or item.team_name.strip() or item.id).casefold(),
                item.id,
            ),
        )

    def _selected_teammate_tree_item(self) -> TaskItem | None:
        if not self._teammate_tree_selecting():
            return None
        index = self._state.teammate_tree_index
        if index < 0:
            return None
        teammates = self._teammate_tree_items()
        if index >= len(teammates):
            return None
        return teammates[index]

    async def _foreground_selected_teammate_tree_item(self) -> bool:
        item = self._selected_teammate_tree_item()
        if item is None or not item.session_id.strip():
            return False
        self._clear_teammate_tree()
        return self._view_session_inline(item.session_id.strip())

    async def _kill_selected_teammate_tree_item(self) -> bool:
        item = self._selected_teammate_tree_item()
        if item is None or item.status != "running":
            return False
        await self._kill_teammate_now(item)
        await self._refresh_state()
        return True

    def _prompt_activity_content_width(self) -> int:
        render_info = self._message_surface_window.render_info
        if render_info is not None:
            try:
                return max(int(render_info.window_width), 1)
            except Exception:
                pass
        return max(self._message_surface_width(), 1)

    def _render_message_surface_jump_notice(self) -> str:
        if self._state.overlay.visible or self._state.search.open:
            return ""
        if self._message_surface_follow_tail:
            return ""
        scroll_info = self._sync_message_surface_scroll_state()
        if scroll_info is None or scroll_info.at_bottom:
            return ""
        return TranscriptChromeFormatter.jump_notice_text(
            self._effective_unseen_message_count()
        )

    def _render_message_surface_jump_notice_formatted_text(self) -> FormattedText:
        return TranscriptChromeFormatter.jump_notice_formatted_text(
            self._render_message_surface_jump_notice(),
            self._handle_jump_notice_click,
            max_text_width=self._jump_notice_text_width(),
        )

    def _sticky_prompt_preview(self) -> str:
        return TranscriptChromeFormatter.sticky_prompt_preview(
            blocks=displayed_message_blocks(self._state),
            pending_user_echo=self._state.pending_user_echo,
            anchor_index=self._state.message_surface_unseen_block_index,
        )

    def _sticky_prompt_content_width(self) -> int:
        terminal_columns = self._terminal_columns()
        return max(terminal_columns - 3, 1)

    def _jump_notice_text_width(self) -> int:
        terminal_columns = self._terminal_columns()
        return max(terminal_columns - 4, 1)

    def _handle_sticky_prompt_click(self, mouse_event: MouseEvent) -> None:
        if not self._fullscreen_capability.mouse_clicks_enabled:
            return
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return
        self._state.message_surface_sticky_prompt_mode = "clicked"
        self._focus_composer()
        if not self._scroll_message_surface_to_sticky_prompt():
            self._follow_message_surface_tail()
        self._invalidate()

    def _handle_jump_notice_click(self, mouse_event: MouseEvent) -> None:
        if not self._fullscreen_capability.mouse_clicks_enabled:
            return
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return
        self._focus_composer()
        self._follow_message_surface_tail()
        self._invalidate()

    def _handle_message_surface_click(self, mouse_event: MouseEvent) -> bool:
        if not self._fullscreen_capability.mouse_clicks_enabled:
            return False
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        self._focus_composer()
        return True

    def _handle_sidebar_surface_click(self, mouse_event: MouseEvent) -> bool:
        if not self._fullscreen_capability.mouse_clicks_enabled:
            return False
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if not self._state.sidebar.visible:
            return False
        self._focus_sidebar()
        return True

    def _handle_prompt_local_panel_surface_click(
            self,
            panel_kind: str,
            mouse_event: MouseEvent,
    ) -> bool:
        if not self._fullscreen_capability.mouse_clicks_enabled:
            return False
        if mouse_event.event_type != MouseEventType.MOUSE_UP:
            return False
        if self._active_prompt_local_config_panel_kind() != panel_kind:
            return False
        if panel_kind == "config_panel":
            self._focus_config_panel()
        elif panel_kind == "status_panel":
            self._focus_status_panel()
        elif panel_kind == "mcp_panel":
            self._focus_mcp_panel()
        elif panel_kind == "provider_panel":
            self._focus_provider_panel()
        elif panel_kind == "resume_panel":
            self._focus_resume_panel()
        elif panel_kind == "rewind_panel":
            self._focus_rewind_panel()
        elif panel_kind == "tasks_panel":
            self._focus_tasks_panel()
        elif panel_kind == "teams_panel":
            self._focus_teams_panel()
        elif panel_kind == "btw_panel":
            self._focus_btw_panel()
        else:
            return False
        return True

    def _handle_config_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("config_panel", mouse_event)

    def _handle_status_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("status_panel", mouse_event)

    def _handle_mcp_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("mcp_panel", mouse_event)

    def _handle_provider_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("provider_panel", mouse_event)

    def _handle_resume_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("resume_panel", mouse_event)

    def _handle_rewind_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("rewind_panel", mouse_event)

    def _handle_tasks_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("tasks_panel", mouse_event)

    def _handle_teams_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("teams_panel", mouse_event)

    def _handle_btw_panel_surface_click(self, mouse_event: MouseEvent) -> bool:
        return self._handle_prompt_local_panel_surface_click("btw_panel", mouse_event)

    def _scroll_message_surface_to_sticky_prompt(self) -> bool:
        target_line = self._sticky_prompt_target_scroll_line()
        if target_line is None:
            return False
        self._message_surface_window.vertical_scroll = max(target_line, 0)
        self._message_surface_follow_tail = False
        self._sync_message_surface_scroll_state()
        return True

    def _sticky_prompt_target_scroll_line(self) -> int | None:
        if self._state.pending_user_echo.strip():
            return None
        target_index = self._sticky_prompt_target_block_index()
        if target_index is None:
            return None
        return TranscriptChromeFormatter.scroll_target_for_block_index(
            displayed_message_blocks(self._state),
            target_index,
        )

    def _sticky_prompt_target_actual_line(self) -> int | None:
        if self._state.pending_user_echo.strip():
            return None
        target_index = self._sticky_prompt_target_block_index()
        if target_index is None:
            return None
        return TranscriptChromeFormatter.scroll_line_for_block_index(
            displayed_message_blocks(self._state),
            target_index,
        )

    def _sticky_prompt_target_visible(self, scroll_info: _ScrollInfo) -> bool:
        target_line = self._sticky_prompt_target_actual_line()
        if target_line is None:
            return False
        top_line = max(
            scroll_info.start_line - 1 - ReplScreen._STICKY_PROMPT_VISIBILITY_HEADROOM,
            0,
        )
        bottom_line = max(scroll_info.end_line - 1, 0)
        return top_line <= target_line <= bottom_line

    def _sticky_prompt_target_block_index(self) -> int | None:
        return TranscriptChromeFormatter.sticky_prompt_target_block_index(
            blocks=displayed_message_blocks(self._state),
            anchor_index=self._state.message_surface_unseen_block_index,
        )

    def _queued_command_row_width(self) -> int:
        columns = self._terminal_columns()
        return max(columns - 4, 24)

    def _queued_command_panel_height(self) -> int:
        if not self._state.composer.queued_commands:
            return 0
        return min(len(self._state.composer.queued_commands), 4)

    def _handle_search_change(self, _buffer: object) -> None:
        if self._suppress_search_field_change:
            return
        if self._prompt_local_config_panel_search_active():
            if self._set_prompt_local_config_panel_search_query(self._search_field.text):
                self._invalidate()
            return
        self._state.composer.suggestions = []
        self._state.composer.selected_suggestion_index = 0
        self._state.search.query = self._search_field.text
        self._recompute_search_counts()
        self._invalidate()

    def _handle_palette_change(self, _buffer: object) -> None:
        if self._state.overlay.kind not in {"command_palette", "model_picker"}:
            return
        self._state.overlay.query = self._palette_field.text
        if self._state.overlay.kind == "command_palette":
            self._rebuild_command_palette()
        else:
            self._rebuild_model_picker()
        self._invalidate()

    def _handle_composer_text_change(self, _buffer: object) -> None:
        self._clear_pending_escape()
        if not self._suppress_composer_text_normalization:
            normalized = self._normalize_inline_image_lazy_space(
                previous_text=self._last_composer_text,
                previous_cursor=self._last_composer_cursor,
                current_text=self._composer.buffer.text,
                current_cursor=self._composer.buffer.cursor_position,
            )
            if normalized is not None:
                text, cursor = normalized
                self._suppress_composer_text_normalization = True
                try:
                    self._composer.buffer.set_document(
                        Document(text=text, cursor_position=cursor),
                        bypass_readonly=True,
                    )
                finally:
                    self._suppress_composer_text_normalization = False
                self._last_composer_text = self._composer.buffer.text
                self._last_composer_cursor = self._composer.buffer.cursor_position
                return
        self._prune_unreferenced_pending_images()
        self._prune_unreferenced_pending_pasted_texts()
        if self._composer.buffer.text.strip():
            self._state.prompt_input_active_until = (
                time.monotonic() + ReplScreen._PROMPT_SUPPRESSION_SECONDS
            )
        else:
            self._state.prompt_input_active_until = None
        if self._state.footer_selection != "none" and not self._state.sidebar.visible:
            self._state.footer_selection = "none"
        if not self._preserve_history_navigation_state:
            self._reset_composer_history_navigation()
        self._sync_composer_suggestions()
        self._sync_prompt_suggestion()
        self._refresh_inline_footer_hint()
        self._last_composer_text = self._composer.buffer.text
        self._last_composer_cursor = self._composer.buffer.cursor_position
        self._invalidate()

    def _handle_composer_cursor_change(self, _buffer: object) -> None:
        self._clear_pending_escape()
        containing = self._containing_inline_image_ref() or self._containing_pasted_text_ref()
        if containing is not None:
            midpoint = (containing.start + containing.end) / 2
            self._composer.buffer.cursor_position = (
                containing.start
                if self._composer.buffer.cursor_position < midpoint
                else containing.end
            )
        self._last_composer_text = self._composer.buffer.text
        self._last_composer_cursor = self._composer.buffer.cursor_position
        self._refresh_inline_footer_hint()
        self._invalidate()

    def _recompute_search_counts(self) -> None:
        query = (self._state.search.query or "").strip()
        if not query:
            self._state.search.match_count = 0
            self._state.search.current_index = 0
            return
        count = render_message_surface_search_text(self._state).lower().count(query.lower())
        self._state.search.match_count = count
        if count <= 0:
            self._state.search.current_index = 0
            return
        if self._state.search.current_index <= 0:
            self._state.search.current_index = 1
            return
        self._state.search.current_index = min(self._state.search.current_index, count)

    def _close_overlay(self, *, restore_interrupt: bool = True) -> None:
        closed_kind = self._state.overlay.kind
        ReplOverlayController.close(self._state.overlay)
        self._model_picker_entries = []
        self._model_picker_current_value = ""
        if closed_kind == "theme_picker":
            self._apply_application_theme(TuiThemeCatalog.current_setting())
        if closed_kind == "rewind_mode":
            self._rewind_pending_choice = None
            self._rewind_choices = []
            self._rewind_current_message_id = None
        if restore_interrupt:
            ReplOverlayController.restore_active_interrupt_overlay(
                state=self._state,
                composer=self._composer,
                backend=self._backend,
                overlay_width=self._overlay_width(),
            )
        if (
            closed_kind in {
                "help",
                "command_palette",
                "model_picker",
                "theme_picker",
                "rewind_mode",
                "permission",
                "question",
                "shell_result",
            }
            and not self._state.overlay.visible
        ):
            if self._state.sidebar.visible and self._state.focus_label == "sidebar":
                self._focus_sidebar()
            else:
                self._focus_composer()
        if closed_kind == "model_picker":
            self._refresh_inline_footer_hint()
        if closed_kind in {"command_palette", "model_picker", "theme_picker", "rewind_mode"}:
            self._invalidate()
        self._sync_composer_suggestions()
        self._sync_prompt_suggestion()

    def _refresh_composer_state(self, *, preserve_history_navigation: bool = False) -> None:
        mode, status = get_current_prompt_indicator()
        if mode != self._active_prompt_mode:
            self._active_prompt_mode = mode
            if not preserve_history_navigation:
                self._reset_composer_history_navigation()
        self._state.composer.mode_label = mode.value
        self._state.composer.status_label = status.value
        self._refresh_completer()
        self._sync_composer_suggestions()
        self._sync_prompt_suggestion()
        self._refresh_inline_footer_hint()

    def _hydrate_prompt_histories(self, entries: list[str]) -> None:
        for entry in entries:
            self._composer_histories[PromptMode.AGENT].append_string(entry)

    def _record_submitted_prompt_history(self, text: str, mode: PromptMode) -> None:
        normalized = text.strip()
        if not normalized:
            return
        display_text = self._display_input_text(text=normalized, mode=mode)
        self._composer_histories[PromptMode.AGENT].append_string(display_text)
        self._prompt_history_store.append_entry(display_text)
        self._reset_composer_history_navigation()

    def _composer_has_focus(self) -> bool:
        if self._application is not None:
            return self._application.layout.current_control is self._composer.control
        return self._state.focus_label == "composer"

    def _active_prompt_history_entries(self) -> list[str]:
        return list(self._composer_histories[PromptMode.AGENT].get_strings())

    def _reset_composer_history_navigation(self) -> None:
        self._sync_composer_history_navigation_state(
            index=None,
            pending_text="",
            pending_mode=self._active_prompt_mode,
        )

    def _set_composer_text(self, text: str, *, preserve_history_navigation: bool) -> None:
        self._preserve_history_navigation_state = preserve_history_navigation
        try:
            self._composer.buffer.set_document(
                Document(text=text, cursor_position=len(text)),
                bypass_readonly=True,
            )
        finally:
            self._preserve_history_navigation_state = False

    def _refresh_inline_footer_hint(self) -> None:
        ReplComposerController.refresh_footer_hint(state=self._state, composer=self._composer)

    @staticmethod
    def _is_root_slash_context(text_before_cursor: str) -> bool:
        return ReplComposerController.is_root_slash_context(text_before_cursor)

    def _arm_pending_escape(self) -> None:
        self._pending_escape_at = time.monotonic()

    def _schedule_pending_escape_invalidate(self) -> None:
        pending_at = self._pending_escape_at
        if pending_at is None:
            return
        task = self._pending_escape_invalidate_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

        async def _invalidate_later(expected_at: float) -> None:
            try:
                await asyncio.sleep(0.18)
            except asyncio.CancelledError:
                return
            if self._pending_escape_at != expected_at:
                return
            self._pending_escape_invalidate_task = None
            self._invalidate()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._pending_escape_invalidate_task = None
            return
        self._pending_escape_invalidate_task = loop.create_task(_invalidate_later(pending_at))

    def _clear_pending_escape(self) -> None:
        self._pending_escape_at = None
        task = self._pending_escape_invalidate_task
        self._pending_escape_invalidate_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._disarm_ctrl_c_exit()

    def _arm_kill_agents_confirmation(self) -> None:
        started_at = time.monotonic()
        self._pending_kill_agents_at = started_at
        self._state.footer_status = ReplScreen._KILL_AGENTS_CONFIRM_MESSAGE
        self._state.footer_display_mode = "message"
        task = self._kill_agents_confirm_task
        if task is not None and not task.done():
            task.cancel()

        async def _clear_confirmation(expected_at: float) -> None:
            try:
                await asyncio.sleep(ReplScreen._KILL_AGENTS_CONFIRM_WINDOW_SECONDS)
            except asyncio.CancelledError:
                return
            if self._pending_kill_agents_at != expected_at:
                return
            self._pending_kill_agents_at = None
            self._kill_agents_confirm_task = None
            if (
                self._state.footer_display_mode == "message"
                and self._state.footer_status == ReplScreen._KILL_AGENTS_CONFIRM_MESSAGE
            ):
                self._state.footer_status = ""
                self._state.footer_display_mode = "context"
                self._invalidate()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._kill_agents_confirm_task = None
            return
        self._kill_agents_confirm_task = loop.create_task(_clear_confirmation(started_at))

    def _clear_pending_kill_agents(self) -> None:
        self._pending_kill_agents_at = None
        task = self._kill_agents_confirm_task
        self._kill_agents_confirm_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        if (
            self._state.footer_display_mode == "message"
            and self._state.footer_status == ReplScreen._KILL_AGENTS_CONFIRM_MESSAGE
        ):
            self._state.footer_status = ""
            self._state.footer_display_mode = "context"

    def _consume_pending_kill_agents(self) -> bool:
        pending_at = self._pending_kill_agents_at
        if pending_at is None:
            return False
        self._clear_pending_kill_agents()
        return (time.monotonic() - pending_at) <= ReplScreen._KILL_AGENTS_CONFIRM_WINDOW_SECONDS

    def _consume_pending_escape(self) -> bool:
        pending_at = self._pending_escape_at
        self._clear_pending_escape()
        if pending_at is None:
            return False
        return (time.monotonic() - pending_at) <= 0.35

    def _arm_ctrl_c_exit(self) -> None:
        self._ctrl_c_exit_armed_until = (
            time.monotonic() + ReplScreen._EXIT_DOUBLE_PRESS_WINDOW_SECONDS
        )

    def _disarm_ctrl_c_exit(self) -> None:
        self._ctrl_c_exit_armed_until = None

    def _is_ctrl_c_exit_armed(self) -> bool:
        armed_until = self._ctrl_c_exit_armed_until
        if armed_until is None:
            return False
        if time.monotonic() > armed_until:
            self._disarm_ctrl_c_exit()
            return False
        return True

    def _handle_exit_request(self, event) -> None:
        self._pending_escape_at = None
        if self._state.overlay.visible:
            self._disarm_ctrl_c_exit()
            if self._schedule_reject_interrupt_overlay():
                event.app.invalidate()
                return
            self._close_overlay()
            event.app.invalidate()
            return
        if self._interrupt_active_turn():
            self._disarm_ctrl_c_exit()
            event.app.invalidate()
            return
        if self._is_ctrl_c_exit_armed():
            self._disarm_ctrl_c_exit()
            event.app.exit()
            return
        self._arm_ctrl_c_exit()
        self._set_footer_message(
            "Press Ctrl-C again to exit",
            transient=True,
            duration=ReplScreen._FOOTER_TRANSIENT_MESSAGE_SECONDS,
        )
        event.app.invalidate()

    def _has_clearable_prompt_input(self, buffer: Buffer) -> bool:
        return bool(buffer.text or self._has_pending_images())

    def _has_rewindable_history(self) -> bool:
        if self._rewind_target_session_id() is None:
            return False
        if self._state.busy:
            return False
        return True

    def _rewind_target_session_id(self) -> str | None:
        viewed_session_id = self._requested_viewed_session_id()
        if viewed_session_id:
            return viewed_session_id
        session_id = self._backend.session_id
        if session_id is None or isinstance(session_id, str):
            return session_id
        return str(session_id)

    def _backend_session_id(self) -> str | None:
        session_id = getattr(self._backend, "session_id", None)
        if session_id is None or isinstance(session_id, str):
            return session_id
        return str(session_id)

    def _current_prompt_suggestion(self) -> PromptSuggestionState | None:
        if not init_prompt_suggestion_enabled():
            return None
        session_id = self._backend_session_id()
        if session_id is None:
            return None
        mode, _status = get_current_prompt_indicator()
        if mode != PromptMode.AGENT:
            return None
        try:
            return get_prompt_suggestion(session_id)
        except LookupError:
            return None

    def _build_prompt_suggestion(self, document: Document) -> Suggestion | None:
        if self._state.busy or self._state.pending_user_echo.strip():
            return None
        if self._state.sidebar.viewer_active:
            return None
        if self._state.overlay.visible or self._prompt_local_panel_active():
            return None
        if document.text_after_cursor or "\n" in document.text or document.text:
            return None
        suggestion_state = self._current_prompt_suggestion()
        if suggestion_state is None:
            return None
        suggestion_text = str(suggestion_state.text or "").strip()
        if not suggestion_text or suggestion_state.accepted_at > 0:
            return None
        return Suggestion(suggestion_text)

    def _sync_prompt_suggestion(self) -> None:
        suggestion = self._build_prompt_suggestion(self._composer.buffer.document)
        self._composer.buffer.suggestion = suggestion
        if suggestion is None:
            return
        suggestion_state = self._current_prompt_suggestion()
        session_id = self._backend_session_id()
        if (
            suggestion_state is not None
            and session_id is not None
            and suggestion_state.shown_at <= 0
        ):
            mark_prompt_suggestion_shown(session_id)

    def _prompt_suggestion_visible(self) -> bool:
        suggestion = self._composer.buffer.suggestion
        return suggestion is not None and bool(suggestion.text)

    def _accept_prompt_suggestion(self) -> bool:
        suggestion = self._composer.buffer.suggestion
        if suggestion is None or not suggestion.text:
            return False
        if not self._composer.buffer.document.is_cursor_at_the_end:
            return False
        session_id = self._backend_session_id()
        if session_id is not None:
            mark_prompt_suggestion_accepted(session_id)
        self._composer.buffer.insert_text(suggestion.text)
        self._sync_prompt_suggestion()
        return True

    def _finalize_prompt_suggestion_submission(self, command: str) -> None:
        session_id = self._backend_session_id()
        if session_id is None:
            return
        try:
            suggestion_state = get_prompt_suggestion(session_id)
        except LookupError:
            return
        suggestion_text = "" if suggestion_state is None else str(suggestion_state.text or "").strip()
        if suggestion_text and command.strip() == suggestion_text:
            mark_prompt_suggestion_accepted(session_id)
        clear_prompt_suggestion(session_id)

    def _apply_single_ctrl_c_action(self, buffer: Buffer) -> None:
        self._clear_pending_escape()
        if self._has_clearable_prompt_input(buffer):
            buffer.set_document(Document(""), bypass_readonly=True)
            self._sync_composer_suggestions()
            self._clear_pending_images()
            self._clear_pending_pasted_texts()
            self._refresh_inline_footer_hint()
            self._state.footer_status = "Input cleared"
            self._state.footer_display_mode = "message"
            self._disarm_ctrl_c_exit()

    async def _stop_all_background_agents(self) -> str:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return "No background agents running"
        agents = tuple(
            item
            for item in snapshot.agents
            if item.status == "running" and item.agent_type not in {"teammate", "dream"}
        )
        if not agents:
            return "No background agents running"
        return await self._task_actions.stop_all_agents(agents)

    def _paste_clipboard_into_composer(self, *, buffer: Buffer, clipboard_data: ClipboardData) -> bool:
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.AGENT and self._attach_clipboard_image():
            return True
        pasted_text = clipboard_data.text.replace("\r\n", "\n").replace("\r", "\n")
        return self._insert_pasted_text_into_composer(buffer=buffer, text=pasted_text)

    def _insert_pasted_text_into_composer(self, *, buffer: Buffer, text: str) -> bool:
        normalized_text = text.replace("\t", "    ")
        current_mode, _status = get_current_prompt_indicator()
        if (
            current_mode == PromptMode.AGENT
            and not buffer.text
            and PromptInputModeCodec.mode_from_input(normalized_text) == PromptMode.SHELL
        ):
            command_text = PromptInputModeCodec.value_from_input(normalized_text)
            self._set_prompt_mode(PromptMode.SHELL)
            self._insert_text_at_buffer_cursor(buffer=buffer, text=command_text)
            return True
        if current_mode == PromptMode.AGENT and self._attach_pasted_text_reference(normalized_text):
            return True
        self._insert_text_at_buffer_cursor(buffer=buffer, text=normalized_text)
        return True

    @staticmethod
    def _insert_text_at_buffer_cursor(*, buffer: Buffer, text: str) -> None:
        document = buffer.document
        updated_text = (
            f"{document.text_before_cursor}{text}{document.text_after_cursor}"
        )
        cursor_position = document.cursor_position + len(text)
        buffer.set_document(
            Document(text=updated_text, cursor_position=cursor_position),
            bypass_readonly=True,
        )

    def _handle_composer_bracketed_paste(self, *, buffer: Buffer, text: str) -> bool:
        mode, _status = get_current_prompt_indicator()
        pasted_text = text.replace("\r\n", "\n").replace("\r", "\n")
        if mode == PromptMode.AGENT and self._attach_pasted_image_paths(pasted_text):
            return True
        return self._insert_pasted_text_into_composer(buffer=buffer, text=pasted_text)

    def _can_submit_current_input(self, text: str) -> bool:
        mode, _status = get_current_prompt_indicator()
        if text.strip():
            return True
        return mode == PromptMode.AGENT and self._has_pending_images()

    def _build_submit_user_input(self, command: str) -> UserInput:
        mode, status = get_current_prompt_indicator()
        resolved_mode = mode
        resolved_command = command
        display_mode = PromptInputModeCodec.mode_from_input(command)
        if display_mode == PromptMode.SHELL:
            resolved_mode = PromptMode.SHELL
            resolved_command = PromptInputModeCodec.value_from_input(command)
        images = self._pending_images_user_input_payloads() if resolved_mode == PromptMode.AGENT else []
        pasted_texts = (
            self._pending_pasted_text_user_input_payloads()
            if resolved_mode == PromptMode.AGENT
            else []
        )
        override_agent = self._pending_outbound_agent if resolved_mode == PromptMode.AGENT else None
        if resolved_mode == PromptMode.AGENT:
            self._pending_outbound_agent = None
        return UserInput(
            mode=resolved_mode,
            command=resolved_command,
            status=status,
            override_agent=override_agent,
            images=images,
            pasted_texts=pasted_texts,
        )

    def _selected_overlay_value(self) -> str | None:
        return ReplOverlayController.selected_value(self._state.overlay)

    def _queued_command_preview(self) -> list[QueuedCommandPreview]:
        return self._backend.queued_command_preview()

    def _refresh_completer(self) -> None:
        ReplComposerController.refresh_completer(backend=self._backend, composer=self._composer)

    def _sync_composer_suggestions(self) -> None:
        ReplComposerController.sync_suggestions(state=self._state, composer=self._composer)

    def _completion_suggestion_kind(self, *, label: str, text_before_cursor: str) -> str:
        return ReplComposerController.completion_suggestion_kind(
            label=label,
            text_before_cursor=text_before_cursor,
        )

    def _composer_completion_active(self) -> bool:
        if self._state.composer.suggestions:
            return True
        return ReplComposerController.composer_completion_active(
            application=self._application,
            composer=self._composer,
        )

    def _exact_root_slash_match(self) -> bool:
        return ReplComposerController.exact_root_slash_match(composer=self._composer)

    def _move_composer_completion(self, step: int) -> bool:
        moved = ReplComposerController.move_composer_completion(
            state=self._state,
            composer=self._composer,
            step=step,
        )
        if not moved:
            return False
        self._refresh_inline_footer_hint()
        return True

    def _begin_composer_completion_navigation(self, step: int) -> bool:
        moved = ReplComposerController.begin_composer_completion_navigation(
            state=self._state,
            composer=self._composer,
            step=step,
        )
        if not moved:
            return False
        self._refresh_inline_footer_hint()
        return True

    def _accept_composer_completion(self) -> bool:
        return ReplComposerController.accept_composer_completion(
            state=self._state,
            composer=self._composer,
        )

    @staticmethod
    def _resolve_mention_path(path: str):
        return ReplComposerController.resolve_mention_path(path)

    def _refresh_overlay_detail(self) -> None:
        if self._state.overlay.kind == "theme_picker":
            self._state.overlay.detail_lines = []
            self._apply_theme_picker_preview()
            return
        if self._state.overlay.kind in {"model_picker", "rewind_mode"}:
            self._state.overlay.detail_lines = []
            return
        ReplOverlayController.refresh_detail(
            overlay=self._state.overlay,
            backend=self._backend,
            overlay_width=self._overlay_width(),
        )

    def _rebuild_command_palette(self) -> None:
        ReplOverlayController.rebuild_command_palette(
            overlay=self._state.overlay,
            backend=self._backend,
        )
        self._refresh_overlay_detail()

    def _sync_pending_overlay(self, snapshot: BackendSnapshot) -> None:
        ReplOverlayController.sync_pending_overlay(
            state=self._state,
            composer=self._composer,
            snapshot=snapshot,
            backend=self._backend,
            overlay_width=self._overlay_width(),
        )
        self._sync_prompt_question_panel(snapshot)
        if self._state.overlay.visible and self._state.overlay.kind == "permission":
            self._focus_interrupt_overlay_options()

    def _sync_prompt_question_panel(self, snapshot: BackendSnapshot) -> None:
        question_payloads = snapshot.pending_questions
        if not question_payloads and snapshot.pending_question is not None:
            question_payloads = [snapshot.pending_question]
        payload = question_payloads[0] if question_payloads else None
        if payload is None or self._state.suppressed_dialog_count > 0:
            if self._prompt_question_panel is not None:
                self._prompt_question_panel = None
                if self._application is not None and self._application.layout.current_control is self._prompt_question_panel_control:
                    self._focus_composer()
            if self._state.overlay.kind == "question":
                ReplOverlayController.close_interrupt_overlay(self._state)
            return
        if self._prompt_question_panel is None or self._prompt_question_panel.call_id != payload.id:
            self._prompt_question_panel = PromptQuestionPanel(payload)
        if self._state.overlay.kind == "question":
            ReplOverlayController.close_interrupt_overlay(self._state)
        self._focus_prompt_question_panel()

    async def _handle_prompt_question_key(self, event: UiKeyEvent | str) -> None:
        panel = self._prompt_question_panel
        if panel is None:
            return
        still_active = panel.handle_key(event)
        if not still_active:
            await asyncio.sleep(0)
            await self._refresh_state()
            return
        self._invalidate()

    def _dispatch_prompt_question_key(self, event: UiKeyEvent | str) -> bool:
        panel = self._prompt_question_panel
        if panel is None:
            return False
        still_active = panel.handle_key(event)
        if not still_active:
            async def _refresh_after_question() -> None:
                await asyncio.sleep(0)
                await self._refresh_state()

            self._submit_task = asyncio.create_task(_refresh_after_question())
        else:
            self._focus_prompt_question_panel()
        return True

    def _focus_interrupt_overlay_options(self) -> None:
        control = None
        if self._state.overlay.kind == "permission":
            control = self._permission_overlay_options_control
        if control is None:
            return
        if self._application is not None:
            self._application.layout.focus(control)
        self._state.focus_label = "palette"
        self._state.footer_selection = "none"

    async def _run_follow_up_screen(self) -> None:
        route = self._pending_route
        self._pending_route = None
        if route is None:
            return
        if route.name == "repl":
            repl = ReplScreen(session_id=route.session_id, load_history=True)
            await repl.run()
            self._exited_session_id = repl.exited_session_id
            return
        if route.name == "doctor":
            from we0_agent.tui.screens.doctor import DoctorScreen
            await DoctorScreen().run()
            repl = ReplScreen(session_id=self._backend.session_id, load_history=True)
            await repl.run()
            self._exited_session_id = repl.exited_session_id
            return
        if route.name == "resume":
            from we0_agent.tui.screens.resume import ResumeConversationScreen
            picker = ResumeConversationScreen(session_id=route.session_id)
            await picker.run()
            if picker.selected_session_id is not None:
                self._exited_session_id = picker.exited_session_id or picker.selected_session_id
            else:
                repl = ReplScreen(session_id=self._backend.session_id, load_history=True)
                await repl.run()
                self._exited_session_id = repl.exited_session_id

    def _set_text_area(
            self,
            area: TextArea,
            text: str,
            *,
            cursor_position: int = 0,
    ) -> None:
        area.buffer.set_document(
            Document(text=text, cursor_position=max(0, min(cursor_position, len(text)))),
            bypass_readonly=True,
        )

    def _invalidate(self) -> None:
        if self._application is not None:
            if self._resize_redraw_suppressed():
                self._application.invalidate()
                return
            self._sync_focus_label()
            self._sync_composer_cursor_visibility()
            self._application.invalidate()

    def _invalidate_fast(self) -> None:
        if self._application is not None:
            self._application.invalidate()

    def _force_full_redraw(self) -> None:
        if self._application is not None:
            if self._resize_redraw_suppressed():
                self._application.invalidate()
                return
            self._sync_focus_label()
            self._sync_composer_cursor_visibility()
            try:
                self._application.renderer.clear()
            except AttributeError:
                pass
            self._application.invalidate()

    def _message_surface_width(self) -> int:
        columns = self._terminal_columns()
        return max(columns - 4, 1)

    def _overlay_width(self) -> int:
        columns = self._terminal_columns()
        return max(columns - 20, 40)

    def _sync_focus_label(self) -> None:
        ReplSurfaceController.sync_focus_label(
            application=self._application,
            state=self._state,
            composer=self._composer,
            footer_control=self._prompt_footer_main_control,
            search_field=self._search_field,
            palette_field=self._palette_field,
            sidebar_control=self._sidebar_control,
            status_panel_control=self._status_panel_control,
            config_panel_control=self._config_panel_control,
            mcp_panel_control=self._mcp_panel_control,
            provider_panel_control=self._provider_panel_control,
            resume_panel_control=self._resume_panel_control,
            rewind_panel_control=self._rewind_panel_control,
            teams_panel_control=self._teams_panel_control,
            btw_panel_control=self._btw_panel_control,
        )

    def _ime_cursor_anchor_active(self) -> bool:
        application = self._application
        if application is None:
            return False
        try:
            current_control = application.layout.current_control
        except Exception:
            return False
        return current_control in {
            self._palette_field.control,
            self._search_field.control,
        }

    def _toggle_sidebar(self) -> None:
        if self._teammate_pills_active():
            tree_available = self._teammate_tree_available()
            expanded_view = self._footer_expanded_view()
            if expanded_view == "none":
                ReplSurfaceController.toggle_sidebar(
                    application=self._application,
                    state=self._state,
                    sidebar_control=self._sidebar_control,
                    composer=self._composer,
                )
                if self._state.sidebar.visible:
                    self._focus_sidebar()
                return
            if expanded_view == "tasks":
                self._state.sidebar.user_override_visible = False
                self._state.sidebar.visible = False
                self._state.sidebar.selected_index = -1
                self._state.footer_selection = "none"
                if tree_available:
                    self._expand_teammate_tree()
                self._focus_composer()
                return
            if expanded_view == "teammates":
                if self._clear_teammate_tree():
                    self._state.sidebar.user_override_visible = False
                    self._state.sidebar.visible = False
                    self._focus_composer()
                return
        ReplSurfaceController.toggle_sidebar(
            application=self._application,
            state=self._state,
            sidebar_control=self._sidebar_control,
            composer=self._composer,
        )
        if self._state.sidebar.visible:
            self._focus_sidebar()

    def _focus_composer(self) -> None:
        ReplSurfaceController.focus_composer(
            application=self._application,
            state=self._state,
            composer=self._composer,
        )
        self._sync_prompt_suggestion()
        self._sync_composer_cursor_visibility()

    def _focus_search(self) -> None:
        self._focus_composer()

    def _close_search(self, *, clear_query: bool) -> None:
        ReplSurfaceController.close_search(
            application=self._application,
            state=self._state,
            search_field=self._search_field,
            composer=self._composer,
            clear_query=clear_query,
            restore_previous=False,
        )

    def _focus_palette(self) -> None:
        ReplSurfaceController.focus_palette(
            application=self._application,
            state=self._state,
            palette_field=self._palette_field,
        )

    def _focus_control_when_available(
            self,
            control: Any,
            *,
            focus_label: SurfaceName,
    ) -> None:
        application = self._application
        if application is not None:
            try:
                application.layout.focus(control)
            except ValueError:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None
                if loop is not None:
                    loop.call_soon(self._retry_focus_control, control)
        self._state.focus_label = focus_label
        self._state.footer_selection = "none"

    def _retry_focus_control(self, control: Any) -> None:
        application = self._application
        if application is None:
            return
        try:
            application.layout.focus(control)
        except ValueError:
            return
        application.invalidate()

    def _focus_overlay_picker(self) -> None:
        self._focus_control_when_available(
            self._overlay_picker_control,
            focus_label="palette",
        )

    def _apply_application_theme(self, setting: ThemeSetting) -> None:
        if self._application is not None:
            self._application.style = ReplStyleFactory.build(setting)

    def _apply_theme_picker_preview(self) -> None:
        if self._state.overlay.kind != "theme_picker" or not self._state.overlay.items:
            return
        selected_value = self._selected_overlay_value()
        if not selected_value:
            return
        self._apply_application_theme(cast(ThemeSetting, selected_value))

    def _focus_prompt_question_panel(self) -> None:
        self._focus_control_when_available(
            self._prompt_question_panel_control,
            focus_label="palette",
        )

    def _focus_status_panel(self) -> None:
        self._focus_control_when_available(
            self._status_panel_control,
            focus_label="status_panel",
        )

    def _focus_config_panel(self) -> None:
        self._focus_control_when_available(
            self._config_panel_control,
            focus_label="config_panel",
        )

    def _focus_mcp_panel(self) -> None:
        self._focus_control_when_available(
            self._mcp_panel_control,
            focus_label="mcp_panel",
        )

    def _focus_provider_panel(self) -> None:
        self._focus_control_when_available(
            self._provider_panel_control,
            focus_label="provider_panel",
        )

    def _focus_resume_panel(self) -> None:
        self._focus_control_when_available(
            self._resume_panel_control,
            focus_label="resume_panel",
        )

    def _focus_rewind_panel(self) -> None:
        self._focus_control_when_available(
            self._rewind_panel_control,
            focus_label="rewind_panel",
        )

    def _focus_teams_panel(self) -> None:
        self._focus_control_when_available(
            self._teams_panel_control,
            focus_label="teams_panel",
        )

    def _focus_tasks_panel(self) -> None:
        self._focus_control_when_available(
            self._tasks_panel_control,
            focus_label="tasks_panel",
        )
        snapshot = self._state.sidebar.task_snapshot
        if (
            snapshot is not None
            and not self._state.sidebar.viewer_active
            and self._state.sidebar.selected_index < 0
        ):
            self._state.sidebar.selected_index = TaskPanelFormatter.clamp_viewed_index(snapshot, 0)

    def _focus_btw_panel(self) -> None:
        self._focus_control_when_available(
            self._btw_panel_control,
            focus_label="btw_panel",
        )

    def _focus_sidebar(self) -> None:
        snapshot = self._state.sidebar.task_snapshot
        if (
            snapshot is not None
            and not self._state.sidebar.viewer_active
            and self._state.sidebar.selected_index < 0
        ):
            self._state.sidebar.selected_index = TaskSidebarFormatter.clamp_viewed_index(
                snapshot,
                viewed_index=0,
                limit=self._state.sidebar.item_limit,
            )
        ReplSurfaceController.focus_sidebar(
            application=self._application,
            state=self._state,
            sidebar_control=self._sidebar_control,
        )
        self._sync_composer_cursor_visibility()

    def _collapsed_task_pill_available(self) -> bool:
        return (
            (self._state.task_count > 0 or self._teammate_pills_active())
            and not self._state.sidebar.visible
        )

    def _teammate_pills_active(self) -> bool:
        return FooterPillsFormatter._teammate_pills_active(self._state)

    def _footer_teammate_entries(self) -> list[_FooterTeammateEntry]:
        if not self._teammate_pills_active():
            return []
        entries: list[ReplScreen._FooterTeammateEntry] = []
        current_session_id = (self._backend.session_id or "").strip()
        main_session_id = self._footer_main_session_id()
        if main_session_id:
            entries.append(ReplScreen._FooterTeammateEntry(label="@main", session_id=main_session_id))

        seen_session_ids = {main_session_id} if main_session_id else set()
        viewed_item = self._current_viewed_teammate_sidebar_item()
        if viewed_item is not None:
            viewed_session_id = viewed_item.session_id.strip()
            viewed_owner_name = (viewed_item.owner_name.strip() or viewed_item.team_name.strip()).lstrip("@")
            if (
                viewed_session_id
                and viewed_owner_name
                and viewed_session_id != current_session_id
                and viewed_session_id not in seen_session_ids
                and not teammate_manager.is_hidden_session(viewed_session_id)
            ):
                entries.append(
                    ReplScreen._FooterTeammateEntry(
                        label=f"@{viewed_owner_name}",
                        session_id=viewed_session_id,
                    )
                )
                seen_session_ids.add(viewed_session_id)
        if self._state.sidebar.task_snapshot is not None:
            teammate_items = sorted(
                (
                    item
                    for item in self._state.sidebar.task_snapshot.agents
                    if item.status == "running"
                    and FooterPillsFormatter._is_teammate_item(item)
                ),
                key=lambda item: (
                    (item.owner_name.strip() or item.team_name.strip() or item.id.strip()).lstrip("@").casefold(),
                    item.id,
                ),
            )
            for item in teammate_items:
                session_id = item.session_id.strip()
                owner_name = item.owner_name.strip().lstrip("@")
                if (
                    not session_id
                    or not owner_name
                    or session_id == current_session_id
                    or session_id in seen_session_ids
                    or teammate_manager.is_hidden_session(session_id)
                ):
                    continue
                entries.append(
                    ReplScreen._FooterTeammateEntry(
                        label=f"@{owner_name}",
                        session_id=session_id,
                    )
                )
                seen_session_ids.add(session_id)

        for notice in self._state.pending_teammate_notices:
            session_id = notice.session_id.strip()
            sender = notice.sender.strip().lstrip("@")
            if (
                not session_id
                or not sender
                or session_id == current_session_id
                or session_id in seen_session_ids
                or teammate_manager.is_hidden_session(session_id)
            ):
                continue
            suffix = f" +{notice.count}" if notice.count > 1 else ""
            entries.append(
                ReplScreen._FooterTeammateEntry(
                    label=f"@{sender}{suffix}",
                    session_id=session_id,
                )
            )
            seen_session_ids.add(session_id)
        return entries

    def _footer_main_session_id(self) -> str:
        current_session_id = (self._backend.session_id or "").strip()
        parent_session_id = self._teammate_parent_session_id()
        return parent_session_id or current_session_id

    def _footer_pill_session_id(self, entry_key: str) -> str:
        key = entry_key.strip()
        if key == "main":
            return self._footer_main_session_id()
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is not None:
            for item in snapshot.items:
                if item.key == key:
                    return item.session_id.strip()
        if key.startswith("pending:"):
            sender = key.split(":", 1)[-1].strip().lstrip("@")
            for notice in self._state.pending_teammate_notices:
                if notice.sender.strip().lstrip("@") == sender:
                    return notice.session_id.strip()
        return ""

    def _clamp_footer_teammate_index(self) -> None:
        entries = self._footer_teammate_entries()
        if not entries:
            self._state.footer_teammate_index = 0
            return
        self._state.footer_teammate_index = max(
            0,
            min(self._state.footer_teammate_index, len(entries) - 1),
        )

    def _seed_footer_teammate_index(self) -> None:
        entries = self._footer_teammate_entries()
        if not entries:
            self._state.footer_teammate_index = 0
            return
        viewed_item = self._current_viewed_teammate_sidebar_item()
        preferred_session_id = viewed_item.session_id.strip() if viewed_item is not None else ""
        if preferred_session_id:
            for index, entry in enumerate(entries):
                if entry.session_id == preferred_session_id:
                    self._state.footer_teammate_index = index
                    return
        self._clamp_footer_teammate_index()

    def _set_footer_teammate_index_for_session(self, session_id: str) -> None:
        target_session_id = session_id.strip()
        entries = self._footer_teammate_entries()
        if not target_session_id or not entries:
            self._clamp_footer_teammate_index()
            return
        for index, entry in enumerate(entries):
            if entry.session_id == target_session_id:
                self._state.footer_teammate_index = index
                return
        self._clamp_footer_teammate_index()

    def _move_footer_teammate_index(self, step: int) -> bool:
        entries = self._footer_teammate_entries()
        if len(entries) <= 1 or step == 0:
            return False
        current = max(0, min(self._state.footer_teammate_index, len(entries) - 1))
        self._state.footer_teammate_index = (current + step) % len(entries)
        self._sync_composer_cursor_visibility()
        return True

    async def _open_collapsed_task_pill_async(self) -> bool:
        if self._state.footer_selection != "tasks" or not self._collapsed_task_pill_available():
            return False
        if self._teammate_pills_active():
            entries = self._footer_teammate_entries()
            if not entries:
                return False
            self._clamp_footer_teammate_index()
            entry = entries[self._state.footer_teammate_index]
            current_session_id = (self._backend.session_id or "").strip()
            if not entry.session_id:
                return False
            if entry.session_id == current_session_id:
                return self._clear_inline_viewer()
            return self._view_session_inline(entry.session_id)
        self._open_tasks_panel()
        return self._tasks_panel_open

    def _open_collapsed_task_pill(self) -> bool:
        if self._state.footer_selection != "tasks" or not self._collapsed_task_pill_available():
            return False
        if not self._teammate_pills_active():
            self._open_tasks_panel()
            return self._tasks_panel_open
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        async def _open_footer_task() -> None:
            await self._open_collapsed_task_pill_async()

        self._submit_task = loop.create_task(_open_footer_task())
        return True

    def _select_collapsed_task_pill(self) -> bool:
        if not self._collapsed_task_pill_available():
            return False
        if self._state.footer_selection == "tasks":
            return False
        self._state.footer_selection = "tasks"
        self._seed_footer_teammate_index()
        self._focus_footer_tasks()
        self._sync_composer_cursor_visibility()
        return True

    def _select_first_footer_item(self) -> bool:
        if self._collapsed_task_pill_available():
            return self._select_collapsed_task_pill()
        return False

    def _clear_footer_selection(self) -> bool:
        if self._state.footer_selection == "none":
            return False
        self._state.footer_selection = "none"
        self._sync_composer_cursor_visibility()
        return True

    def _footer_next_selection(self) -> bool:
        if self._state.sidebar.visible:
            return False
        if self._state.footer_selection == "none":
            return self._select_first_footer_item()
        if self._state.footer_selection == "tasks" and self._teammate_pills_active():
            return self._move_footer_teammate_index(1)
        return False

    def _footer_previous_selection(self) -> bool:
        if self._state.sidebar.visible:
            return False
        if self._state.footer_selection == "tasks":
            if self._teammate_pills_active():
                entries = self._footer_teammate_entries()
                if len(entries) > 1:
                    return self._move_footer_teammate_index(-1)
            return self._clear_footer_selection()
        return False

    def _composer_should_show_cursor(self) -> bool:
        if self._task_panel_visible():
            return False
        if self._composer_cursor_at_inline_image_chip():
            return False
        if (
                self._state.busy
                and not self._composer.buffer.text
                and not self._state.composer.pending_images
                and not self._state.composer.pending_pasted_texts
        ):
            return False
        if self._state.footer_selection != "none":
            return False
        if self._application is not None and self._application.layout.current_control is not self._composer.control:
            return False
        return True

    def _sync_composer_cursor_visibility(self) -> None:
        return None

    def _focus_footer_tasks(self) -> None:
        self._state.focus_label = "composer"

    def _handle_footer_pills_click(self) -> bool:
        if not self._teammate_pills_active():
            return False
        if self._state.footer_selection != "tasks":
            if not self._select_collapsed_task_pill():
                return False
        return self._open_collapsed_task_pill()

    def _render_prompt_footer_pills_formatted_text(self) -> FormattedText:
        if not self._teammate_pills_active():
            return FormattedText([])
        cache_key = self._prompt_footer_pills_cache_key_value()
        if cache_key == self._footer_pills_cache_key:
            return self._footer_pills_cache_value
        entries = FooterPillsFormatter._pill_entries(self._state)
        if not entries:
            return FormattedText([])
        visible_entries, show_left_arrow, show_right_arrow = FooterPillsFormatter._visible_entries(
            self._state,
            entries,
        )
        fragments: list[tuple[str, str, Any] | tuple[str, str]] = []
        if show_left_arrow:
            fragments.append(("class:footer.hint", "← "))
        for index, (key, pill) in enumerate(visible_entries):
            if index > 0:
                fragments.append(("class:prompt.footer", " "))
            absolute_index = next(
                (i for i, (entry_key, _entry_pill) in enumerate(entries) if entry_key == key),
                0,
            )
            mouse_handler = self._footer_pill_mouse_handler(
                absolute_index,
                session_id=self._footer_pill_session_id(key),
            )
            for style, text in pill:
                fragments.append((style, text, mouse_handler))
        if show_right_arrow:
            fragments.append(("class:footer.hint", " →"))
        if len(entries) > 1:
            fragments.append(("class:footer.hint", " · "))
            fragments.append(("class:footer.hint", FooterPillsFormatter._EXPAND_HINT))
        rendered = FormattedText(fragments)
        self._footer_pills_cache_key = cache_key
        self._footer_pills_cache_value = rendered
        return rendered

    def _render_prompt_footer_main_formatted_text(self) -> FormattedText:
        row_index = max(self._prompt_footer_height() - 1, 0)
        cache_key = self._prompt_footer_row_left_cache_key(row_index)
        if cache_key == self._footer_main_cache_key:
            return self._footer_main_cache_value
        rendered = render_prompt_footer_row_left(self._state, row_index)
        self._footer_main_cache_key = cache_key
        self._footer_main_cache_value = rendered
        return rendered

    def _render_prompt_footer_row_left_formatted_text(self, row_index: int) -> FormattedText:
        cache_key = self._prompt_footer_row_left_cache_key(row_index)
        cached = self._footer_row_left_cache.get(cache_key)
        if cached is not None:
            return cached
        rendered = render_prompt_footer_row_left(self._state, row_index)
        self._footer_row_left_cache[cache_key] = rendered
        if len(self._footer_row_left_cache) > 8:
            self._footer_row_left_cache.pop(next(iter(self._footer_row_left_cache)))
        return rendered

    def _render_prompt_footer_row_right_formatted_text(self, row_index: int) -> FormattedText:
        cache_key = self._prompt_footer_row_right_cache_key(row_index)
        cached = self._footer_row_right_cache.get(cache_key)
        if cached is not None:
            return cached
        rendered = render_prompt_footer_row_right(self._state, row_index)
        self._footer_row_right_cache[cache_key] = rendered
        if len(self._footer_row_right_cache) > 8:
            self._footer_row_right_cache.pop(next(iter(self._footer_row_right_cache)))
        return rendered

    def _prompt_footer_pills_cache_key_value(self) -> tuple[Any, ...]:
        entries = FooterPillsFormatter._pill_entries(self._state)
        normalized_entries = tuple(
            (
                key,
                tuple(tuple(fragment) for fragment in pill),
            )
            for key, pill in entries
        )
        return (
            normalized_entries,
            self._state.footer_selection,
            self._state.footer_teammate_index,
            self._state.sidebar.viewer_active,
            self._state.sidebar.viewed_session_id,
        )

    def _prompt_footer_row_left_cache_key(self, row_index: int) -> tuple[Any, ...]:
        row = PromptFooterFormatter.prompt_row(self._state, row_index)
        reserved_width = 0 if not row.right_fragments else prompt_footer_row_right_width(self._state, row_index)
        return (row_index, row.kind, row.left_fragments, reserved_width)

    def _prompt_footer_row_right_cache_key(self, row_index: int) -> tuple[Any, ...]:
        row = PromptFooterFormatter.prompt_row(self._state, row_index)
        return (row_index, row.kind, row.right_fragments)

    def _render_sidebar_surface_formatted_text(self) -> FormattedText:
        cache_key = self._sidebar_surface_render_cache_key()
        if cache_key == self._sidebar_surface_cache_key:
            return self._sidebar_surface_cache_value
        rendered = render_sidebar_formatted_text(
            self._state.sidebar,
            focused=self._state.focus_label in {"sidebar", "tasks_panel"},
            limit=self._state.sidebar.item_limit,
            empty_hint_override=self._sidebar_empty_hint_text(),
        )
        self._sidebar_surface_cache_key = cache_key
        self._sidebar_surface_cache_value = rendered
        return rendered

    def _render_tasks_panel_body_formatted_text(self) -> FormattedText:
        snapshot = self._state.sidebar.task_snapshot
        if (
            snapshot is None
            or TaskPanelFormatter.selection_count(snapshot) <= 0
        ):
            return FormattedText([("class:sidebar.empty", "No tasks currently running")])
        item = self._current_tasks_panel_detail_item()
        if item is not None:
            return TaskPanelFormatter.render_detail_formatted_text_for_mode(
                item,
                width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 16),
                live_view=self._sidebar_viewer_active(),
            )
        return TaskPanelFormatter.render_list_formatted_text(
            snapshot,
            selected_index=TaskPanelFormatter.clamp_selected_index(
                snapshot,
                self._state.sidebar.selected_index if self._state.focus_label == "tasks_panel" else -1,
            ),
            width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 16),
        )

    def _render_tasks_panel_list_formatted_text(self, snapshot: TaskSnapshot) -> FormattedText:
        return TaskPanelFormatter.render_list_formatted_text(
            snapshot,
            selected_index=TaskPanelFormatter.clamp_selected_index(
                snapshot,
                self._state.sidebar.selected_index if self._state.focus_label == "tasks_panel" else -1,
            ),
            width=max(self._prompt_local_panel_width() - (self._BOTTOM_INSET * 2), 16),
        )

    def _sidebar_surface_render_cache_key(self) -> tuple[Any, ...]:
        sidebar = self._state.sidebar
        return (
            self._terminal_columns(),
            self._terminal_rows(),
            sidebar.visible,
            sidebar.body,
            sidebar.item_limit,
            sidebar.selected_index,
            sidebar.viewed_index,
            sidebar.viewer_active,
            sidebar.viewed_session_id,
            self._state.focus_label == "sidebar",
            self._state.focus_label == "tasks_panel",
            self._sidebar_empty_hint_text(),
            id(sidebar.task_snapshot),
            TuiThemeCatalog.current_setting(),
        )

    def _footer_pill_mouse_handler(self, absolute_index: int, *, session_id: str = ""):
        def _handle(mouse_event: MouseEvent):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return None
            self._state.footer_selection = "tasks"
            if session_id.strip():
                self._set_footer_teammate_index_for_session(session_id)
            else:
                self._state.footer_teammate_index = absolute_index
            opened = self._open_collapsed_task_pill()
            if opened:
                self._invalidate()
            return None

        return _handle

    def _handle_footer_main_click(self) -> bool:
        if self._collapsed_task_pill_available():
            if self._state.footer_selection != "tasks":
                if not self._select_collapsed_task_pill():
                    return False
            return self._open_collapsed_task_pill()
        return False

    def _toggle_composer_stash(self) -> bool:
        current_text = self._composer.buffer.text
        if current_text.strip():
            self._state.composer.stashed_text = current_text
            self._composer.buffer.set_document(Document(""), bypass_readonly=True)
            self._refresh_inline_footer_hint()
            self._set_footer_message("Prompt stashed", transient=True)
            return True
        stashed_text = self._state.composer.stashed_text
        if not stashed_text:
            return False
        self._composer.buffer.set_document(
            Document(text=stashed_text, cursor_position=len(stashed_text)),
            bypass_readonly=True,
        )
        self._state.composer.stashed_text = ""
        self._refresh_inline_footer_hint()
        self._set_footer_message("Prompt restored", transient=True)
        return True

    async def _toggle_thinking_mode(self) -> None:
        enabled = not get_thinking_stream_enabled()
        set_thinking_stream_enabled(enabled, persist=True)
        self._state.thinking_enabled = enabled
        message = f"think {'on' if enabled else 'off'}"
        self._append_local_command_feedback("Ctrl-T", message)
        self._set_footer_message(message, transient=True)
        self._invalidate()

    def _restore_stashed_prompt_after_submit(self) -> bool:
        stashed_text = self._state.composer.stashed_text
        if not stashed_text:
            return False
        if self._composer.buffer.text.strip():
            return False
        self._composer.buffer.set_document(
            Document(text=stashed_text, cursor_position=len(stashed_text)),
            bypass_readonly=True,
        )
        self._state.composer.stashed_text = ""
        self._refresh_inline_footer_hint()
        self._sync_composer_suggestions()
        return True

    def _undo_composer_edit(self) -> bool:
        before = self._composer.buffer.text
        self._composer.buffer.undo()
        changed = self._composer.buffer.text != before
        if not changed:
            return False
        self._refresh_inline_footer_hint()
        self._sync_composer_suggestions()
        self._set_footer_message("Undo", transient=True)
        return True

    def _insert_prompt_newline(self) -> bool:
        buffer = self._composer.buffer
        document = buffer.document
        cursor_position = document.cursor_position
        updated_text = f"{document.text[:cursor_position]}\n{document.text[cursor_position:]}"
        buffer.save_to_undo_stack()
        buffer.set_document(
            Document(text=updated_text, cursor_position=cursor_position + 1),
            bypass_readonly=True,
        )
        self._refresh_inline_footer_hint()
        self._sync_composer_suggestions()
        return True


    def _scroll_message_surface_lines(self, lines: int) -> bool:
        return self._scroll_window_lines(self._message_surface_window, lines, track_anchor=True)

    def _scroll_sidebar_lines(self, lines: int) -> bool:
        if self._move_sidebar_selection(lines):
            return True
        window = self._tasks_panel_window if self._tasks_panel_open else self._sidebar_window
        return self._scroll_window_lines(window, lines, track_anchor=False)

    def _scroll_message_surface_page(self, direction: int) -> bool:
        return self._scroll_window_page(self._message_surface_window, direction, track_anchor=True)

    def _scroll_sidebar_page(self, direction: int) -> bool:
        window = self._tasks_panel_window if self._tasks_panel_open else self._sidebar_window
        return self._scroll_window_page(window, direction, track_anchor=False)

    def _scroll_message_surface_half_page(self, direction: int) -> bool:
        return self._scroll_window_half_page(self._message_surface_window, direction, track_anchor=True)

    def _scroll_sidebar_half_page(self, direction: int) -> bool:
        window = self._tasks_panel_window if self._tasks_panel_open else self._sidebar_window
        return self._scroll_window_half_page(window, direction, track_anchor=False)

    def _scroll_message_surface_to_top(self) -> bool:
        return self._scroll_window_to_top(self._message_surface_window, track_anchor=True)

    def _scroll_message_surface_to_bottom(self) -> bool:
        return self._scroll_window_to_bottom(self._message_surface_window, track_anchor=True)

    def _scroll_sidebar_to_top(self) -> bool:
        if self._state.sidebar.task_snapshot is not None:
            return self._select_sidebar_row(0)
        window = self._tasks_panel_window if self._tasks_panel_open else self._sidebar_window
        return self._scroll_window_to_top(window, track_anchor=False)

    def _scroll_sidebar_to_bottom(self) -> bool:
        if self._state.sidebar.task_snapshot is not None:
            count = self._sidebar_selection_count()
            if count > 0:
                return self._select_sidebar_row(count - 1)
        window = self._tasks_panel_window if self._tasks_panel_open else self._sidebar_window
        return self._scroll_window_to_bottom(window, track_anchor=False)

    def _message_surface_scroll_suffix(self) -> str:
        scroll_info = self._sync_message_surface_scroll_state()
        if scroll_info is None:
            return ""
        return f"  lines {scroll_info.start_line}-{scroll_info.end_line}/{scroll_info.total_lines}"

    def _message_surface_scroll_info(self) -> _ScrollInfo | None:
        return self._window_scroll_info(self._message_surface_window)

    def _sidebar_scroll_info(self) -> _ScrollInfo | None:
        return self._window_scroll_info(self._sidebar_window)

    def _sidebar_selection_count(self) -> int:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return 0
        if self._tasks_panel_open:
            return TaskPanelFormatter.selection_count(snapshot)
        return TaskSidebarFormatter.selection_count(snapshot, limit=self._state.sidebar.item_limit)

    def _sync_sidebar_item_limit(self) -> None:
        self._state.sidebar.item_limit = self._task_panel_item_limit()

    def _task_panel_item_limit(self) -> int:
        terminal_rows = self._terminal_rows()
        return TaskSidebarFormatter.default_limit(terminal_rows=terminal_rows)

    def _sidebar_viewer_active(self) -> bool:
        if not self._state.sidebar.viewer_active:
            return False
        return self._current_viewed_sidebar_item() is not None

    def _current_viewed_sidebar_item(self) -> TaskItem | None:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None or not self._state.sidebar.viewer_active:
            return None
        if self._tasks_panel_open:
            return TaskPanelFormatter.item_for_index(
                snapshot,
                self._state.sidebar.viewed_index,
            )
        viewed_session_id = self._state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            for item in snapshot.items:
                if item.session_id.strip() == viewed_session_id:
                    if TaskSidebarFormatter._is_hidden_teammate_item(item):
                        return None
                    return item
        item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=self._state.sidebar.viewed_index,
            limit=self._state.sidebar.item_limit,
        )
        if item is not None and TaskSidebarFormatter._is_hidden_teammate_item(item):
            return None
        return item

    def _current_viewed_teammate_sidebar_item(self) -> TaskItem | None:
        item = self._current_viewed_sidebar_item()
        if item is None or item.kind != "agent":
            return None
        if (
                not TaskSidebarFormatter._is_synthetic_leader(item)
                and not FooterPillsFormatter._is_teammate_item(item)
        ):
            return None
        current_session_id = (self._backend.session_id or "").strip()
        item_session_id = item.session_id.strip()
        if item_session_id and item_session_id == current_session_id:
            return None
        return item

    def _apply_viewed_teammate_mode_display(self, snapshot: BackendSnapshot) -> None:
        viewed_session_id = self._state.sidebar.viewed_session_id.strip()
        if not self._state.sidebar.viewer_active or not viewed_session_id:
            return
        override = self._viewed_teammate_mode_overrides.get(viewed_session_id, "").strip()
        actual = (snapshot.viewed_team_mode or "").strip()
        if override and actual and override == actual:
            self._viewed_teammate_mode_overrides.pop(viewed_session_id, None)
            override = ""
        mode_name = override or actual
        if not mode_name:
            return
        self._state.composer.status_label = ReplScreen._composer_status_label_for_team_mode(mode_name)
        self._state.permission_mode = ReplScreen._permission_mode_for_team_mode(mode_name)

    @staticmethod
    def _composer_status_label_for_team_mode(mode_name: str) -> str:
        normalized = (mode_name or "").strip()
        if normalized == "plan":
            return "plan"
        if normalized == "acceptEdits":
            return "accept_edits"
        return "default"

    @staticmethod
    def _permission_mode_for_team_mode(mode_name: str) -> PermissionModeLabel:
        normalized = (mode_name or "").strip()
        if normalized == "bypassPermissions":
            return "bypass"
        return "ask"

    def _current_selected_teammate_sidebar_item(self) -> TaskItem | None:
        item = self._current_selected_sidebar_item()
        if item is None or item.kind != "agent":
            return None
        if not item.session_id.strip():
            return None
        if not TaskSidebarFormatter._is_synthetic_leader(item):
            return None
        current_session_id = (self._backend.session_id or "").strip()
        if item.session_id.strip() == current_session_id:
            return None
        return item

    def _sidebar_selected_switches_session(self) -> bool:
        return self._current_selected_teammate_sidebar_item() is not None

    async def _switch_to_session(self, session_id: str) -> bool:
        target_session_id = (session_id or "").strip()
        if not target_session_id:
            return False
        switched = await self._backend.submit_user_input(
            UserInput(
                mode=PromptMode.AGENT,
                command="",
                switch_session_id=target_session_id,
            )
        )
        if not switched:
            return False
        self._state.footer_selection = "none"
        self._state.footer_teammate_index = 0
        self._state.sidebar.visible = False
        self._state.sidebar.user_override_visible = False
        self._state.sidebar.selected_index = -1
        self._state.sidebar.viewed_index = 0
        self._state.sidebar.viewer_active = False
        self._viewed_teammate_mode_overrides.clear()
        self._state.sidebar.viewed_session_id = ""
        await self._refresh_state()
        self._focus_composer()
        return True

    async def _switch_to_selected_teammate_session(self) -> bool:
        item = self._current_selected_teammate_sidebar_item()
        if item is None:
            return False
        return await self._switch_to_session(item.session_id.strip())

    def _teammate_parent_session_id(self) -> str:
        current_session_id = (self._backend.session_id or "").strip()
        if not current_session_id:
            return ""
        teammate = teammate_manager.get_teammate(current_session_id)
        if teammate is None:
            return ""
        lead_session_id = (teammate.lead_session_id or "").strip()
        if not lead_session_id or lead_session_id == current_session_id:
            return ""
        return lead_session_id

    def _teammate_escape_return_available(self) -> bool:
        if self._state.busy:
            return False
        if self._composer.buffer.text.strip():
            return False
        if self._state.composer.pending_images or self._state.composer.pending_pasted_texts:
            return False
        return bool(self._teammate_parent_session_id())

    async def _switch_to_teammate_parent_session(self) -> bool:
        target_session_id = self._teammate_parent_session_id()
        if not target_session_id:
            return False
        return await self._switch_to_session(target_session_id)

    def _view_session_inline(self, session_id: str) -> bool:
        target_session_id = (session_id or "").strip()
        if not target_session_id:
            return False
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is not None:
            ordered_items = TaskSidebarFormatter._ordered_items(
                snapshot,
                limit=self._state.sidebar.item_limit,
            )
            for index, item in enumerate(ordered_items):
                if item.kind != "agent" or item.session_id.strip() != target_session_id:
                    continue
                self._state.sidebar.viewed_index = index
                break
        self._state.sidebar.viewer_active = True
        self._state.sidebar.viewed_session_id = target_session_id
        self._state.sidebar.selected_index = -1
        self._sync_sidebar_footer_selection()
        self._focus_composer()
        self._invalidate()
        return True

    def _clear_inline_viewer(self) -> bool:
        if not self._state.sidebar.viewer_active and not self._state.sidebar.viewed_session_id.strip():
            return False
        if self._state.sidebar.visible and self._state.sidebar.task_snapshot is not None:
            self._state.sidebar.selected_index = TaskSidebarFormatter.clamp_viewed_index(
                self._state.sidebar.task_snapshot,
                viewed_index=self._state.sidebar.viewed_index,
                limit=self._state.sidebar.item_limit,
            )
        self._state.sidebar.viewer_active = False
        self._viewed_teammate_mode_overrides.clear()
        self._state.sidebar.viewed_session_id = ""
        self._sync_sidebar_footer_selection()
        if not self._state.sidebar.visible:
            self._focus_composer()
        self._invalidate()
        return True

    async def _run_teams_panel_action(self, action: TeamsPanelAction) -> None:
        item = action.item
        if action.kind == "view":
            if item.is_lead:
                target_session_id = item.session_id.strip()
                current_session_id = (self._backend.session_id or "").strip()
                if target_session_id and target_session_id != current_session_id:
                    await self._switch_to_session(target_session_id)
                else:
                    self._clear_inline_viewer()
                return
            self._view_session_inline(item.session_id)
            return
        if action.kind == "mode":
            await self._cycle_teams_panel_mode()
            return
        if action.kind == "shutdown":
            message = await self._request_teammate_shutdown(item)
            self._set_footer_message(message, transient=True)
            return
        if action.kind == "kill":
            message = await self._kill_teammate_now(item)
            self._set_footer_message(message, transient=True)
            return

    async def _request_teammate_shutdown(self, item) -> str:
        session_id = item.session_id.strip()
        team_name = item.team_name.strip()
        agent_name = item.agent_name.strip()
        if not session_id or not team_name or not agent_name:
            return "Teammate shutdown request is unavailable"
        request_id = uuid4().hex
        payload = {
            "type": "shutdown_request",
            "request_id": request_id,
            "reason": "Graceful shutdown requested by team lead",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await InboxStorage.append(
            agent_name,
            team_name,
            InboxMessage(
                from_agent="team-lead",
                text=json.dumps(payload, ensure_ascii=False),
                color=None,
            ),
        )
        teammate_manager.notify_message(session_id)
        return f"Shutdown requested for @{agent_name}"

    async def _kill_teammate_now(self, item) -> str:
        session_id = item.session_id.strip()
        team_name = item.team_name.strip()
        agent_name = item.agent_name.strip()
        if not session_id:
            return "Teammate is unavailable"
        cancelled = await get_agent_manager().cancel(session_id)
        released_tasks = await self._unassign_teammate_tasks(
            team_name=team_name,
            agent_name=agent_name,
            session_id=session_id,
        )
        base = (
            f"Killed @{agent_name or session_id}"
            if cancelled
            else f"Teammate @{agent_name or session_id} is already stopped"
        )
        if not released_tasks:
            return base
        noun = "task" if len(released_tasks) == 1 else "tasks"
        preview = ", ".join(released_tasks[:3])
        if len(released_tasks) > 3:
            preview = f"{preview}, …"
        return f"{base} · unassigned {len(released_tasks)} {noun}: {preview}"

    async def _unassign_teammate_tasks(
            self,
            *,
            team_name: str,
            agent_name: str,
            session_id: str,
    ) -> tuple[str, ...]:
        normalized_team_name = team_name.strip()
        owner_candidates = {
            candidate.strip()
            for candidate in (agent_name, session_id)
            if candidate and candidate.strip()
        }
        if not normalized_team_name or not owner_candidates:
            return ()
        tasks = await TaskSession.list_all(normalized_team_name)
        released: list[str] = []
        for task in tasks:
            owner = (task.owner or "").strip()
            if task.status == "completed" or owner not in owner_candidates:
                continue
            result = await TaskSession.update(
                TaskUpdateInput(
                    list_id=normalized_team_name,
                    task_id=task.id,
                    owner="",
                    status="pending",
                )
            )
            if result.success:
                released.append(f'#{task.id} "{task.subject}"')
        return tuple(released)

    async def _prune_idle_teams_panel_items(self) -> str:
        idle_items = tuple(
            item
            for item in self._teams_panel.visible_items()
            if (item.status or "").strip() == "idle"
        )
        if not idle_items:
            return "No idle teammates to prune"
        pruned = 0
        for item in idle_items:
            message = await self._kill_teammate_now(item)
            if message.startswith("Killed "):
                pruned += 1
        await self._teams_panel.refresh(team_name=self._teams_panel.team_name)
        noun = "teammate" if pruned == 1 else "teammates"
        if pruned > 0:
            return f"Pruned {pruned} idle {noun}"
        return "Idle teammates were already stopped"

    async def _toggle_teams_panel_item_hidden(self, item) -> str:
        team_name = item.team_name.strip()
        agent_name = item.agent_name.strip()
        session_id = item.session_id.strip()
        if not team_name or not agent_name or not session_id:
            return "Teammate hide/show is unavailable"
        hidden = not bool(item.hidden)
        teammate_manager.set_hidden(session_id, hidden)
        self._teams_panel.set_hidden_override(session_id, hidden)
        await TeamRuntimeStore.set_teammate_hidden(team_name, agent_name, hidden)
        await self._refresh_state()
        return f"{'Hid' if hidden else 'Showed'} @{agent_name}"

    async def _toggle_all_teams_panel_items_hidden(self) -> str:
        items = self._teams_panel.visible_items()
        if not items:
            return "No teammates available"
        target_hidden = any(not item.hidden for item in items)
        updated = 0
        for item in items:
            team_name = item.team_name.strip()
            agent_name = item.agent_name.strip()
            session_id = item.session_id.strip()
            if not team_name or not agent_name or not session_id:
                continue
            teammate_manager.set_hidden(session_id, target_hidden)
            self._teams_panel.set_hidden_override(session_id, target_hidden)
            await TeamRuntimeStore.set_teammate_hidden(team_name, agent_name, target_hidden)
            updated += 1
        await self._refresh_state()
        if updated <= 0:
            return "No teammates available"
        noun = "teammate" if updated == 1 else "teammates"
        return f"{'Hid' if target_hidden else 'Showed'} {updated} {noun}"

    @staticmethod
    def _next_team_mode(current: str) -> str:
        normalized = (current or "").strip()
        if normalized == "acceptEdits":
            return "plan"
        if normalized == "plan":
            return "bypassPermissions"
        if normalized == "bypassPermissions":
            return "default"
        return "acceptEdits"

    async def _cycle_teams_panel_mode(self) -> bool:
        if not self._teams_panel.is_open:
            return False
        if self._teams_panel.in_detail:
            item = self._teams_panel.current_item()
            if item is None:
                return False
            next_mode = ReplScreen._next_team_mode(self._teams_panel.current_mode())
            message = await self._send_teammate_mode_request(item=item, mode=next_mode)
            self._teams_panel.set_mode_override(item.session_id, next_mode)
            self._notify_teams_panel(message)
            return True
        items = self._teams_panel.visible_items()
        if not items:
            return False
        current_modes = {item.mode or "default" for item in items}
        next_mode = "default" if len(current_modes) > 1 else ReplScreen._next_team_mode(next(iter(current_modes)))
        for item in items:
            await self._send_teammate_mode_request(item=item, mode=next_mode)
            self._teams_panel.set_mode_override(item.session_id, next_mode)
        noun = "teammate" if len(items) == 1 else "teammates"
        self._notify_teams_panel(f"Switched {len(items)} {noun} to {_team_mode_label(next_mode)}")
        return True

    async def _send_teammate_mode_request(self, *, item, mode: str) -> str:
        session_id = item.session_id.strip()
        team_name = item.team_name.strip()
        agent_name = item.agent_name.strip()
        if not session_id or not team_name or not agent_name:
            return "Teammate mode change is unavailable"
        payload = {
            "type": "mode_set_request",
            "mode": mode,
            "from": "team-lead",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await InboxStorage.append(
            agent_name,
            team_name,
            InboxMessage(
                from_agent="team-lead",
                text=json.dumps(payload, ensure_ascii=False),
                color=None,
            ),
        )
        teammate_manager.notify_message(session_id)
        return f"Switched @{agent_name} to {_team_mode_label(mode)}"

    def _sync_sidebar_selection(self) -> None:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            self._state.sidebar.selected_index = -1
            self._state.sidebar.viewed_index = 0
            self._state.sidebar.tasks_panel_preview_active = False
            self._state.sidebar.viewer_active = False
            self._state.sidebar.viewed_session_id = ""
            if self._state.task_count <= 0:
                self._state.footer_selection = "none"
            return
        if self._tasks_panel_open:
            self._state.sidebar.selected_index = TaskPanelFormatter.clamp_selected_index(
                snapshot,
                self._state.sidebar.selected_index,
            )
            self._state.sidebar.viewed_index = TaskPanelFormatter.clamp_viewed_index(
                snapshot,
                self._state.sidebar.viewed_index,
            )
        else:
            self._state.sidebar.selected_index = TaskSidebarFormatter.clamp_selected_index(
                snapshot,
                selected_index=self._state.sidebar.selected_index,
                limit=self._state.sidebar.item_limit,
            )
            self._state.sidebar.viewed_index = TaskSidebarFormatter.clamp_viewed_index(
                snapshot,
                viewed_index=self._state.sidebar.viewed_index,
                limit=self._state.sidebar.item_limit,
            )
        if self._sidebar_selection_count() <= 0:
            self._state.sidebar.tasks_panel_preview_active = False
            self._state.sidebar.viewer_active = False
            self._state.sidebar.viewed_session_id = ""
        elif self._state.sidebar.viewer_active and self._current_viewed_sidebar_item() is None:
            self._state.sidebar.viewer_active = False
            self._state.sidebar.viewed_session_id = ""
        elif (
            self._tasks_panel_open
            and self._state.sidebar.tasks_panel_preview_active
            and self._state.sidebar.selected_index < 0
        ):
            self._state.sidebar.selected_index = TaskPanelFormatter.clamp_viewed_index(
                snapshot,
                self._state.sidebar.viewed_index,
            )
        if not self._state.sidebar.visible:
            return
        self._sync_sidebar_footer_selection()

    def _current_sidebar_label(self) -> str:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return ""
        if self._state.sidebar.selected_index >= 0:
            if self._tasks_panel_open:
                return TaskPanelFormatter.label_for_index(
                    snapshot,
                    self._state.sidebar.selected_index,
                )
            return TaskSidebarFormatter.label_for_index(
                snapshot,
                index=self._state.sidebar.selected_index,
                limit=self._state.sidebar.item_limit,
            )
        if not self._sidebar_viewer_active():
            return ""
        viewed_item = self._current_viewed_sidebar_item()
        if viewed_item is None:
            return ""
        return TaskSidebarFormatter.item_title(viewed_item)

    def _move_sidebar_selection(self, delta: int) -> bool:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None or delta == 0:
            return False
        count = (
            TaskPanelFormatter.selection_count(snapshot)
            if self._tasks_panel_open
            else TaskSidebarFormatter.selection_count(snapshot, limit=self._state.sidebar.item_limit)
        )
        if count <= 0:
            return False
        current = (
            TaskPanelFormatter.clamp_selected_index(snapshot, self._state.sidebar.selected_index)
            if self._tasks_panel_open
            else TaskSidebarFormatter.clamp_selected_index(
                snapshot,
                selected_index=self._state.sidebar.selected_index,
                limit=self._state.sidebar.item_limit,
            )
        )
        target = max(-1, min(current + delta, count - 1))
        if target == current:
            return False
        self._state.sidebar.selected_index = target
        self._sync_sidebar_footer_selection()
        return True

    def _select_sidebar_row(self, index: int) -> bool:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return False
        target = (
            TaskPanelFormatter.clamp_viewed_index(snapshot, index)
            if self._tasks_panel_open
            else TaskSidebarFormatter.clamp_viewed_index(
                snapshot,
                viewed_index=index,
                limit=self._state.sidebar.item_limit,
            )
        )
        if target == self._state.sidebar.selected_index:
            self._sync_sidebar_footer_selection()
            return False
        self._state.sidebar.selected_index = target
        self._sync_sidebar_footer_selection()
        return True

    def _activate_sidebar_selection(self) -> bool:
        snapshot = self._state.sidebar.task_snapshot
        if snapshot is None:
            return False
        count = (
            TaskPanelFormatter.selection_count(snapshot)
            if self._tasks_panel_open
            else TaskSidebarFormatter.selection_count(snapshot, limit=self._state.sidebar.item_limit)
        )
        if count <= 0:
            return False
        if self._state.sidebar.selected_index < 0:
            target = (
                TaskPanelFormatter.clamp_viewed_index(snapshot, self._state.sidebar.viewed_index)
                if self._tasks_panel_open
                else TaskSidebarFormatter.clamp_viewed_index(
                    snapshot,
                    viewed_index=self._state.sidebar.viewed_index,
                    limit=self._state.sidebar.item_limit,
                )
            )
            if target == self._state.sidebar.selected_index:
                return False
            self._state.sidebar.selected_index = target
            self._sync_sidebar_footer_selection()
            return True
        if self._tasks_panel_open:
            target = TaskPanelFormatter.clamp_viewed_index(
                snapshot,
                self._state.sidebar.selected_index,
            )
            if not self._tasks_panel_preview_active():
                self._state.sidebar.selected_index = target
                self._state.sidebar.viewed_index = target
                self._state.sidebar.tasks_panel_preview_active = True
                self._state.sidebar.viewer_active = False
                self._state.sidebar.viewed_session_id = ""
                self._sync_sidebar_footer_selection()
                return True
            if self._sidebar_viewer_active() and target == self._state.sidebar.viewed_index:
                return False
            self._state.sidebar.viewed_index = target
            self._state.sidebar.tasks_panel_preview_active = True
            self._state.sidebar.viewer_active = True
            viewed_item = TaskPanelFormatter.item_for_index(snapshot, target)
            self._state.sidebar.viewed_session_id = (
                viewed_item.session_id.strip() if viewed_item is not None else ""
            )
            self._sync_sidebar_footer_selection()
            return True
        target = (
            TaskPanelFormatter.clamp_viewed_index(snapshot, self._state.sidebar.selected_index)
            if self._tasks_panel_open
            else TaskSidebarFormatter.clamp_viewed_index(
                snapshot,
                viewed_index=self._state.sidebar.selected_index,
                limit=self._state.sidebar.item_limit,
            )
        )
        if target == self._state.sidebar.viewed_index and self._sidebar_viewer_active():
            return False
        self._state.sidebar.viewed_index = target
        self._state.sidebar.viewer_active = True
        viewed_item = (
            TaskPanelFormatter.item_for_index(snapshot, target)
            if self._tasks_panel_open
            else TaskSidebarFormatter.viewed_item_for_index(
                snapshot,
                index=target,
                limit=self._state.sidebar.item_limit,
            )
        )
        self._state.sidebar.viewed_session_id = (
            viewed_item.session_id.strip() if viewed_item is not None else ""
        )
        self._state.sidebar.selected_index = -1
        self._sync_sidebar_footer_selection()
        return True

    def _clear_sidebar_selection(self) -> bool:
        if self._tasks_panel_open:
            snapshot = self._state.sidebar.task_snapshot
            if self._sidebar_viewer_active():
                if snapshot is None:
                    self._state.sidebar.selected_index = -1
                else:
                    self._state.sidebar.selected_index = TaskPanelFormatter.clamp_viewed_index(
                        snapshot,
                        self._state.sidebar.viewed_index,
                    )
                self._state.sidebar.tasks_panel_preview_active = True
                self._state.sidebar.viewer_active = False
                self._state.sidebar.viewed_session_id = ""
                self._sync_sidebar_footer_selection()
                return True
            if self._tasks_panel_preview_active():
                self._state.sidebar.tasks_panel_preview_active = False
                self._sync_sidebar_footer_selection()
                return True
            self._sync_sidebar_footer_selection()
            return False
        if self._sidebar_viewer_active():
            if self._state.sidebar.task_snapshot is None:
                self._state.sidebar.selected_index = -1
            elif self._tasks_panel_open:
                self._state.sidebar.selected_index = TaskPanelFormatter.clamp_viewed_index(
                    self._state.sidebar.task_snapshot,
                    self._state.sidebar.viewed_index,
                )
            else:
                self._state.sidebar.selected_index = TaskSidebarFormatter.clamp_viewed_index(
                    self._state.sidebar.task_snapshot,
                    viewed_index=self._state.sidebar.viewed_index,
                    limit=self._state.sidebar.item_limit,
                )
            self._state.sidebar.viewer_active = False
            self._state.sidebar.viewed_session_id = ""
            self._sync_sidebar_footer_selection()
            return True
        self._sync_sidebar_footer_selection()
        return False

    def _sync_sidebar_footer_selection(self) -> None:
        if self._state.focus_label != "sidebar" or not self._state.sidebar.visible:
            self._state.footer_selection = "none"
            return
        if self._sidebar_selection_count() <= 0:
            self._state.footer_selection = "none"
            return
        self._state.footer_selection = (
            "tasks"
            if self._state.sidebar.selected_index < 0 and not self._sidebar_viewer_active()
            else "none"
        )

    def _window_scroll_info(self, window: Window) -> _ScrollInfo | None:
        render_info = window.render_info
        if render_info is None:
            return None
        try:
            height = max(int(render_info.window_height), 1)
            total = max(int(render_info.content_height), 0)
            start = int(render_info.first_visible_line()) + 1
            end = int(render_info.last_visible_line()) + 1
            at_bottom = bool(render_info.bottom_visible)
        except Exception:
            return None
        if total <= 0:
            return None
        return ReplScreen._ScrollInfo(
            start_line=start,
            end_line=min(end, total),
            total_lines=total,
            window_height=height,
            at_bottom=at_bottom,
        )

    def _sync_message_surface_scroll_state(self) -> _ScrollInfo | None:
        scroll_info = self._message_surface_scroll_info()
        if scroll_info is None:
            return None
        if scroll_info.at_bottom:
            self._state.message_surface_scroll_anchor_total_lines = None
            self._state.message_surface_new_line_count = 0
            self._state.message_surface_unseen_block_index = None
            self._state.message_surface_unseen_anchor_message_id = ""
            self._state.message_surface_unseen_message_count = 0
            self._state.message_surface_sticky_prompt_mode = "default"
            return scroll_info
        anchor = self._state.message_surface_scroll_anchor_total_lines
        if anchor is None or scroll_info.total_lines < anchor:
            self._state.message_surface_scroll_anchor_total_lines = scroll_info.total_lines
            self._state.message_surface_new_line_count = 0
            if (
                self._state.message_surface_sticky_prompt_mode == "clicked"
                and not self._sticky_prompt_target_visible(scroll_info)
            ):
                self._state.message_surface_sticky_prompt_mode = "default"
            return scroll_info
        self._state.message_surface_new_line_count = max(scroll_info.total_lines - anchor, 0)
        if (
            self._state.message_surface_sticky_prompt_mode == "clicked"
            and not self._sticky_prompt_target_visible(scroll_info)
        ):
            self._state.message_surface_sticky_prompt_mode = "default"
        return scroll_info

    def _scroll_window_lines(self, window: Window, lines: int, *, track_anchor: bool) -> bool:
        scroll_info = self._window_scroll_info(window)
        if scroll_info is None:
            return False
        changed = False
        at_bottom = scroll_info.at_bottom
        if window.wrap_lines():
            render_info = window.render_info
            if render_info is None:
                return False
            metrics = PassiveScrollWindow.wrapped_scroll_metrics(
                window,
                ui_content=render_info.ui_content,
                width=max(int(render_info.window_width), 1),
                height=max(int(render_info.window_height), 1),
            )
            next_offset = max(
                0,
                min(metrics.visual_offset + lines, metrics.max_visual_offset),
            )
            next_scroll, next_scroll_2 = PassiveScrollWindow._wrapped_position_for_visual_offset(
                metrics.line_heights,
                visual_offset=next_offset,
                prefix_heights=metrics.prefix_heights,
            )
            changed = (
                next_scroll != window.vertical_scroll
                or next_scroll_2 != window.vertical_scroll_2
            )
            window.vertical_scroll = next_scroll
            window.vertical_scroll_2 = next_scroll_2
            at_bottom = next_offset >= metrics.max_visual_offset
        else:
            max_scroll = max(scroll_info.total_lines - scroll_info.window_height, 0)
            next_scroll = max(0, min(window.vertical_scroll + lines, max_scroll))
            changed = next_scroll != window.vertical_scroll
            window.vertical_scroll = next_scroll
        if changed and track_anchor:
            self._message_surface_follow_tail = at_bottom
            self._sync_message_surface_scroll_state()
        if changed:
            self._mark_scroll_redraw_suppressed()
            self._invalidate_fast()
        return changed

    def _scroll_window_page(self, window: Window, direction: int, *, track_anchor: bool) -> bool:
        scroll_info = self._window_scroll_info(window)
        page_size = max((scroll_info.window_height - 1) if scroll_info is not None else 10, 1)
        return self._scroll_window_lines(window, page_size * direction, track_anchor=track_anchor)

    def _scroll_window_half_page(self, window: Window, direction: int, *, track_anchor: bool) -> bool:
        scroll_info = self._window_scroll_info(window)
        step = max(((scroll_info.window_height // 2) if scroll_info is not None else 5), 1)
        return self._scroll_window_lines(window, step * direction, track_anchor=track_anchor)

    def _scroll_window_to_top(self, window: Window, *, track_anchor: bool) -> bool:
        changed = window.vertical_scroll != 0 or window.vertical_scroll_2 != 0
        window.vertical_scroll = 0
        window.vertical_scroll_2 = 0
        if changed and track_anchor:
            self._message_surface_follow_tail = False
            self._sync_message_surface_scroll_state()
        if changed:
            self._mark_scroll_redraw_suppressed()
            self._invalidate_fast()
        return changed

    def _scroll_window_to_bottom(self, window: Window, *, track_anchor: bool) -> bool:
        scroll_info = self._window_scroll_info(window)
        if scroll_info is None:
            return False
        if window.wrap_lines():
            render_info = window.render_info
            if render_info is None:
                return False
            metrics = PassiveScrollWindow.wrapped_scroll_metrics(
                window,
                ui_content=render_info.ui_content,
                width=max(int(render_info.window_width), 1),
                height=max(int(render_info.window_height), 1),
            )
            next_scroll, next_scroll_2 = PassiveScrollWindow._wrapped_position_for_visual_offset(
                metrics.line_heights,
                visual_offset=metrics.max_visual_offset,
                prefix_heights=metrics.prefix_heights,
            )
            changed = (
                window.vertical_scroll != next_scroll
                or window.vertical_scroll_2 != next_scroll_2
            )
            window.vertical_scroll = next_scroll
            window.vertical_scroll_2 = next_scroll_2
        else:
            max_scroll = max(scroll_info.total_lines - scroll_info.window_height, 0)
            changed = window.vertical_scroll != max_scroll
            window.vertical_scroll = max_scroll
        if changed and track_anchor:
            self._message_surface_follow_tail = True
            self._sync_message_surface_scroll_state()
        if changed:
            self._mark_scroll_redraw_suppressed()
            self._invalidate_fast()
        return changed

    def _follow_message_surface_tail(self) -> None:
        self._message_surface_window.vertical_scroll = 10 ** 9
        self._message_surface_window.vertical_scroll_2 = 0
        self._message_surface_follow_tail = True
        self._pending_transcript_scroll_delta = 0
        self._state.message_surface_scroll_anchor_total_lines = None
        self._state.message_surface_new_line_count = 0
        self._state.message_surface_unseen_block_index = None
        self._state.message_surface_unseen_anchor_message_id = ""
        self._state.message_surface_unseen_message_count = 0
        self._state.message_surface_sticky_prompt_mode = "default"

    def _update_message_surface_unseen_state(
            self,
            *,
            previous_blocks: list[TranscriptBlock],
            next_blocks: list[TranscriptBlock],
            previous_scroll_info: _ScrollInfo | None,
    ) -> None:
        if previous_scroll_info is None or previous_scroll_info.at_bottom:
            self._state.message_surface_unseen_block_index = None
            self._state.message_surface_unseen_anchor_message_id = ""
            self._state.message_surface_unseen_message_count = 0
            return
        anchor_index = self._state.message_surface_unseen_block_index
        if anchor_index is None:
            anchor_index = len(previous_blocks)
        anchor_index = min(anchor_index, len(next_blocks))
        anchor_message_id = self._state.message_surface_unseen_anchor_message_id
        if not anchor_message_id:
            anchor_message_id = self._first_unseen_assistant_message_id(
                next_blocks,
                anchor_index=anchor_index,
            )
        self._state.message_surface_unseen_block_index = anchor_index
        self._state.message_surface_unseen_anchor_message_id = anchor_message_id
        self._state.message_surface_unseen_message_count = self._count_unseen_message_surface_messages(
            next_blocks,
            anchor_message_id=anchor_message_id,
            anchor_index=anchor_index,
        )

    @staticmethod
    def _count_unseen_message_surface_messages(
            blocks: list[TranscriptBlock],
            *,
            anchor_message_id: str,
            anchor_index: int,
    ) -> int:
        unseen_blocks = blocks[anchor_index:]
        if anchor_message_id:
            for index, block in enumerate(blocks):
                if block.source_message_id == anchor_message_id:
                    unseen_blocks = blocks[index:]
                    break
        message_ids = {
            block.source_message_id
            for block in unseen_blocks
            if (
                block.source_role == "assistant"
                and block.source_message_id
                and block.counts_as_unseen_message
            )
        }
        if message_ids:
            return len(message_ids)
        return 1 if unseen_blocks else 0

    @staticmethod
    def _first_unseen_assistant_message_id(
            blocks: list[TranscriptBlock],
            *,
            anchor_index: int,
    ) -> str:
        for block in blocks[anchor_index:]:
            if block.source_role == "assistant" and block.source_message_id:
                return block.source_message_id
        return ""

    def _effective_unseen_message_count(self) -> int:
        if self._state.message_surface_unseen_message_count > 0:
            return self._state.message_surface_unseen_message_count
        if self._has_unseen_message_surface_content():
            return 1
        return 0

    def _has_unseen_message_surface_content(self) -> bool:
        anchor_message_id = self._state.message_surface_unseen_anchor_message_id.strip()
        if anchor_message_id:
            return any(
                block.source_message_id == anchor_message_id
                for block in self._state.message_blocks
            )
        anchor_index = self._state.message_surface_unseen_block_index
        return anchor_index is not None and anchor_index < len(self._state.message_blocks)
