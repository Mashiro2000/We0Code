from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Callable, Literal

from prompt_toolkit.application import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.layout import Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import AnyContainer, ConditionalContainer, DynamicContainer, WindowAlign
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.styles import Style

from we0_agent.common.settings.ui_theme import ThemeSetting
from we0_agent.tui.components.chrome import (
    HistorySearchFormatter,
    PromptHelpMenuFormatter,
    PromptFooterFormatter,
    prompt_footer_row_count,
    prompt_footer_row_has_right_section,
    prompt_footer_row_right_width,
    render_prompt_footer_row_left,
    render_prompt_footer_row_right,
)
from we0_agent.tui.components.message_actions import render_message_actions_bar
from we0_agent.tui.components.pane import PaneChrome
from we0_agent.tui.components.suggestions import render_suggestions
from we0_agent.tui.fullscreen import SmoothResizeApplication
from we0_agent.tui.theme import TuiThemeCatalog

if TYPE_CHECKING:
    from we0_agent.tui.screens.repl import ReplScreen


class ReplLayoutFactory:
    _ROOT_MODAL_TRANSCRIPT_PEEK = 2

    @staticmethod
    def _panel_top_gap(style: str) -> Window:
        return Window(
            height=1,
            char=" ",
            dont_extend_height=True,
            style=style,
        )

    @staticmethod
    def _title_body_gap(style: str) -> Window:
        return Window(
            height=1,
            char=" ",
            dont_extend_height=True,
            style=style,
        )

    @staticmethod
    def build(screen: ReplScreen) -> Application[None]:
        top_flex_region = ReplLayoutFactory._build_top_flex_region(screen)
        filter_modal = ReplLayoutFactory._build_root_modal(
            lambda: ReplLayoutFactory._build_root_filter_modal_content(screen),
            max_height=ReplLayoutFactory._root_modal_max_height(),
            filter=Condition(
                lambda: screen._state.overlay.visible
                and screen._state.screen_mode == "transcript"
                and screen._state.overlay.kind in {"command_palette", "model_picker"}
            ),
        )
        theme_modal = ReplLayoutFactory._build_root_modal(
            lambda: ReplLayoutFactory._build_root_theme_modal_content(screen),
            max_height=ReplLayoutFactory._root_modal_max_height(),
            filter=Condition(lambda: ReplLayoutFactory._show_root_theme_modal(screen)),
        )
        generic_modal = ReplLayoutFactory._build_root_modal(
            lambda: HSplit(
                [
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:overlay.title",
                    ),
                    ReplLayoutFactory._title_body_gap("class:overlay.modal"),
                    PaneChrome.section(
                        title=" Details ",
                        body=screen._overlay_body_window,
                    ),
                ],
                style="class:overlay.modal",
            ),
            max_height=ReplLayoutFactory._root_modal_max_height(),
            filter=Condition(lambda: ReplLayoutFactory._show_root_generic_modal(screen)),
        )
        permission_modal = ReplLayoutFactory._build_root_modal(
            lambda: HSplit(
                [
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:overlay.title",
                    ),
                    Window(
                        content=FormattedTextControl(
                            screen._render_permission_overlay_top_divider_formatted_text
                        ),
                        height=1,
                        dont_extend_height=True,
                        style="class:overlay.modal",
                    ),
                    ConditionalContainer(
                        screen._permission_overlay_detail_window,
                        filter=Condition(screen._permission_overlay_detail_has_content),
                    ),
                    ConditionalContainer(
                        Window(
                            height=1,
                            char=" ",
                            dont_extend_height=True,
                            style="class:overlay.modal",
                        ),
                        filter=Condition(screen._permission_overlay_detail_has_content),
                    ),
                    Window(
                        content=screen._permission_overlay_options_control,
                        wrap_lines=True,
                        always_hide_cursor=True,
                        style="class:overlay",
                    ),
                    Window(
                        height=1,
                        char=" ",
                        dont_extend_height=True,
                        style="class:overlay.modal",
                    ),
                    Window(
                        content=FormattedTextControl(screen._render_permission_overlay_hint),
                        height=1,
                        dont_extend_height=True,
                        style="class:overlay.hint",
                    ),
                ],
                style="class:overlay.modal",
            ),
            max_height=ReplLayoutFactory._root_modal_max_height(),
            top_divider=screen._render_permission_overlay_hidden_top_divider_formatted_text,
            top_divider_style="class:overlay.modal",
            filter=Condition(
                lambda: screen._state.overlay.visible and screen._state.overlay.kind == "permission"
            ),
        )
        question_modal = ReplLayoutFactory._build_root_modal(
            lambda: HSplit(
                [
                    Window(
                        content=screen._prompt_question_panel_control,
                        wrap_lines=False,
                        always_hide_cursor=True,
                        style="class:overlay",
                    ),
                ],
                style="class:overlay.modal",
            ),
            max_height=ReplLayoutFactory._root_modal_max_height(),
            preferred_height=screen._prompt_question_panel_preferred_height,
            filter=Condition(lambda: screen._prompt_question_panel is not None),
        )
        fullscreen_shell = ReplLayoutFactory._build_fullscreen_shell(
            screen=screen,
            top_flex_region=top_flex_region,
        )
        root = FloatContainer(
            content=fullscreen_shell,
            floats=ReplLayoutFactory._build_root_modal_floats(
                filter_modal=filter_modal,
                theme_modal=theme_modal,
                generic_modal=generic_modal,
                permission_modal=permission_modal,
                question_modal=question_modal,
            ),
        )
        return SmoothResizeApplication(
            layout=Layout(
                root,
                focused_element=ReplLayoutFactory._focused_element(screen),
            ),
            key_bindings=screen._build_key_bindings(),
            full_screen=True,
            mouse_support=screen._fullscreen_capability.mouse_tracking_enabled,
            min_redraw_interval=screen._fullscreen_capability.min_redraw_interval,
            style=ReplStyleFactory.build(),
            output=screen._application_output,
            on_resize=screen._handle_terminal_resize,
        )

    @staticmethod
    def _focused_element(screen: ReplScreen):
        if screen._config_panel.is_open:
            return screen._config_panel_control
        if screen._mcp_panel.is_open:
            return screen._mcp_panel_control
        if screen._provider_panel.is_open:
            return screen._provider_panel_control
        if screen._resume_panel.is_open:
            return screen._resume_panel_control
        if screen._rewind_panel.is_open:
            return screen._rewind_panel_control
        if screen._state.overlay.visible and screen._state.overlay.kind in {"model_picker", "theme_picker"}:
            if screen._picker_search_active():
                return screen._palette_field
            return screen._overlay_picker_control
        if screen._state.overlay.visible and screen._state.overlay.kind == "rewind_mode":
            return screen._overlay_picker_control
        if (
            screen._state.overlay.visible
            and screen._state.overlay.kind in {"history_search", "command_palette"}
        ):
            return screen._palette_field
        if screen._state.overlay.visible and screen._state.overlay.kind == "permission":
            return screen._permission_overlay_options_control
        if screen._prompt_question_panel is not None:
            return screen._prompt_question_panel_control
        if screen._state.overlay.visible and screen._state.overlay.kind == "shell_result":
            return screen._transcript_window
        if screen._state.overlay.visible and screen._state.overlay.kind == "help":
            return screen._transcript_window
        if screen._message_actions_active():
            return screen._transcript_window
        if screen._state.screen_mode == "transcript":
            if screen._state.search.open:
                return screen._search_field
            return screen._transcript_window
        if screen._state.composer.external_editor_active:
            return screen._transcript_window
        if screen._task_panel_visible():
            return screen._sidebar_control
        return screen._composer

    @staticmethod
    def _build_top_flex_region(screen: ReplScreen) -> FloatContainer:
        return FloatContainer(
            content=HSplit(
                [
                    DynamicContainer(lambda: screen._transcript_header_window),
                    screen._transcript_window,
                    screen._prompt_activity_window,
                ],
                style="class:panel.transcript",
            ),
            floats=[
                Float(
                    content=ReplLayoutFactory._build_transcript_jump_notice(screen),
                    left=0,
                    right=0,
                    bottom=0,
                ),
            ],
        )

    @staticmethod
    def _build_transcript_header_owner(screen: ReplScreen):
        return screen._transcript_header_window

    @staticmethod
    def _build_transcript_jump_notice(screen: ReplScreen) -> ConditionalContainer:
        return ConditionalContainer(
            Window(
                content=FormattedTextControl(screen._render_transcript_jump_notice_formatted_text),
                height=1,
                dont_extend_height=True,
                align=WindowAlign.CENTER,
                style="class:transcript.jump",
            ),
            filter=Condition(lambda: bool(screen._render_transcript_jump_notice())),
        )

    @staticmethod
    def _build_prompt_activity_owner(screen: ReplScreen):
        return screen._prompt_activity_window

    @staticmethod
    def _build_root_modal_floats(
        *,
        filter_modal: ConditionalContainer,
        theme_modal: ConditionalContainer,
        generic_modal: ConditionalContainer,
        permission_modal: ConditionalContainer,
        question_modal: ConditionalContainer,
    ) -> list[Float]:
        return [
            ReplLayoutFactory._modal_sheet_float(filter_modal),
            ReplLayoutFactory._modal_sheet_float(theme_modal),
            ReplLayoutFactory._modal_sheet_float(generic_modal),
            ReplLayoutFactory._modal_sheet_float(permission_modal),
            ReplLayoutFactory._modal_sheet_float(question_modal),
        ]

    @staticmethod
    def _modal_sheet_float(content: ConditionalContainer) -> Float:
        return Float(
            content=content,
            left=0,
            right=0,
            bottom=0,
            z_index=10,
        )

    @staticmethod
    def _build_prompt_shell(
        *,
        screen: ReplScreen,
        top_flex_region: FloatContainer,
    ) -> FloatContainer:
        bottom_slot = ReplLayoutFactory._build_prompt_mode_bottom_slot(screen=screen)
        return FloatContainer(
            content=HSplit(
                [
                    top_flex_region,
                    bottom_slot,
                ]
            ),
            floats=[],
        )

    @staticmethod
    def _build_fullscreen_shell(
        *,
        screen: ReplScreen,
        top_flex_region: FloatContainer,
    ) -> FloatContainer:
        return FloatContainer(
            content=HSplit(
                [
                    top_flex_region,
                    DynamicContainer(
                        lambda: ReplLayoutFactory._build_active_bottom_slot(screen)
                    ),
                ]
            ),
            floats=[],
        )

    @staticmethod
    def _build_active_bottom_slot(screen: ReplScreen):
        if screen._state.screen_mode == "transcript":
            return ReplLayoutFactory._build_transcript_mode_bottom_slot(screen)
        return ReplLayoutFactory._build_prompt_mode_bottom_slot(screen=screen)

    @staticmethod
    def _build_transcript_shell(
        *,
        screen: ReplScreen,
        top_flex_region: FloatContainer,
    ) -> FloatContainer:
        return FloatContainer(
            content=HSplit(
                [
                    top_flex_region,
                    ReplLayoutFactory._build_transcript_mode_bottom_slot(screen),
                ]
            ),
            floats=[],
        )

    @staticmethod
    def _build_prompt_mode_bottom_slot(
        *,
        screen: ReplScreen,
    ) -> FloatContainer:
        return FloatContainer(
            content=HSplit(
                [
                    Window(
                        height=lambda: screen._composer_suggestions_height(),
                        dont_extend_height=True,
                        char=" ",
                        style="class:panel.composer",
                    ),
                    DynamicContainer(
                        lambda: ReplLayoutFactory._build_prompt_mode_bottom_stack(
                            screen=screen,
                            slot_height=max(screen._bottom_stack_render_height(), 1),
                        )
                    ),
                ],
                height=lambda: max(screen._bottom_slot_render_height(), 1),
                style="class:panel.sidebar",
            ),
            floats=[
                Float(
                    content=ReplLayoutFactory._build_prompt_mode_overlay_portal(screen),
                    left=0,
                    right=0,
                    bottom=screen._composer_overlay_anchor_offset(),
                    z_index=5,
                ),
            ],
        )

    @staticmethod
    def _build_prompt_mode_overlay_portal(screen: ReplScreen) -> ConditionalContainer:
        return ReplLayoutFactory._build_composer_suggestions_overlay(screen)

    @staticmethod
    def _build_transcript_mode_bottom_slot(screen: ReplScreen) -> HSplit:
        if screen._task_panel_visible():
            panel_height = max(screen._task_panel_total_height(), 1)
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.sidebar"),
                        filter=Condition(lambda: screen._task_panel_top_gap_height() > 0),
                    ),
                    ReplLayoutFactory._build_task_panel(screen),
                ],
                height=Dimension(
                    min=panel_height,
                    max=panel_height,
                    preferred=panel_height,
                ),
                style="class:panel.sidebar",
            )
        if screen._state.search.open:
            return HSplit(
                [
                    PaneChrome.padded(
                        VSplit(
                            [
                                Window(
                                    content=FormattedTextControl(lambda: "/"),
                                    width=2,
                                    dont_extend_width=True,
                                    style="class:search.inline_label.transcript",
                                ),
                                screen._search_field,
                                Window(
                                    content=FormattedTextControl(screen._render_transcript_search_status),
                                    width=12,
                                    dont_extend_width=True,
                                    align=WindowAlign.RIGHT,
                                    style="class:search.meta.transcript",
                                ),
                            ],
                            padding=1,
                            style="class:search.inline.transcript",
                        ),
                        padding=screen._BOTTOM_INSET,
                        style="class:panel.transcript",
                    ),
                ],
                height=Dimension(min=1, max=1, preferred=1),
                style="class:panel.transcript",
            )
        return HSplit(
            [
                PaneChrome.padded(
                    VSplit(
                        [
                            Window(
                                content=FormattedTextControl(screen._render_transcript_mode_footer),
                                height=1,
                                dont_extend_height=True,
                                style="class:transcript.footer",
                            ),
                            Window(
                                content=FormattedTextControl(
                                    screen._render_transcript_mode_footer_right
                                ),
                                height=1,
                                width=24,
                                dont_extend_height=True,
                                dont_extend_width=True,
                                align=WindowAlign.RIGHT,
                                style="class:transcript.footer.meta",
                            ),
                        ],
                    ),
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.transcript",
                ),
            ],
            height=Dimension(min=1, max=1, preferred=1),
            style="class:panel.transcript",
        )

    @staticmethod
    def _build_prompt_mode_bottom_stack(
        *,
        screen: ReplScreen,
        slot_height: int,
    ) -> HSplit:
        if screen._task_panel_visible():
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.sidebar"),
                        filter=Condition(lambda: screen._task_panel_top_gap_height() > 0),
                    ),
                    ReplLayoutFactory._build_task_panel(screen),
                ],
                height=Dimension(
                    min=slot_height,
                    max=slot_height,
                    preferred=slot_height,
                ),
                style="class:panel.sidebar",
            )
        return HSplit(
            [
                ReplLayoutFactory._build_task_panel(screen),
                ReplLayoutFactory._build_prompt_input_owner(screen),
                ReplLayoutFactory._build_session_background_hint(screen),
            ],
            height=Dimension(
                min=slot_height,
                max=slot_height,
                preferred=slot_height,
            ),
            style="class:panel.sidebar",
        )

    @staticmethod
    def _build_prompt_input_owner(screen: ReplScreen) -> HSplit:
        return HSplit(
            [
                DynamicContainer(
                    lambda: ReplLayoutFactory._build_prompt_input_owner_content(screen)
                )
            ],
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_input_owner_content(screen: ReplScreen) -> HSplit:
        if screen._message_actions_active():
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.composer"),
                        filter=Condition(lambda: screen._prompt_owner_panel_top_gap_height() > 0),
                    ),
                    PaneChrome.padded(
                        ReplLayoutFactory._build_top_border_prompt_owner(
                            screen,
                            Window(
                                content=FormattedTextControl(
                                    lambda: render_message_actions_bar(
                                        screen._message_actions_current_block(),
                                        expanded=screen._state.message_actions_expanded,
                                    )
                                ),
                                height=1,
                                dont_extend_height=True,
                                style="class:message_actions",
                            ),
                        ),
                        padding=screen._BOTTOM_INSET,
                        style="class:panel.composer",
                    ),
                ],
                style="class:panel.composer",
            )
        if screen._prompt_local_config_panel_active():
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.composer"),
                        filter=Condition(lambda: screen._prompt_owner_panel_top_gap_height() > 0),
                    ),
                    ReplLayoutFactory._build_prompt_local_config_panel(screen),
                ],
                style="class:panel.composer",
            )
        if screen._prompt_local_picker_active():
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.composer"),
                        filter=Condition(lambda: screen._prompt_owner_panel_top_gap_height() > 0),
                    ),
                    ReplLayoutFactory._build_prompt_local_picker_overlay(screen),
                ],
                style="class:panel.composer",
            )
        if screen._state.composer.external_editor_active:
            return HSplit(
                [
                    ConditionalContainer(
                        ReplLayoutFactory._panel_top_gap("class:panel.composer"),
                        filter=Condition(lambda: screen._prompt_owner_panel_top_gap_height() > 0),
                    ),
                    PaneChrome.padded(
                        ReplLayoutFactory._build_prompt_frame(
                            screen,
                            Window(
                                content=FormattedTextControl(
                                    screen._render_external_editor_notice
                                ),
                                height=1,
                                dont_extend_height=True,
                                align=WindowAlign.CENTER,
                                style="class:prompt.external_editor",
                            ),
                        ),
                        padding=screen._BOTTOM_INSET,
                        style="class:panel.composer",
                    ),
                ],
                style="class:panel.composer",
            )
        suppressed_notice = ConditionalContainer(
            Window(
                content=FormattedTextControl(screen._render_suppressed_dialog_notice),
                height=1,
                dont_extend_height=True,
                style="class:suppressed-dialog",
            ),
            filter=Condition(lambda: bool(screen._render_suppressed_dialog_notice())),
        )
        stash_notice = ConditionalContainer(
            Window(
                content=FormattedTextControl(screen._render_stash_notice),
                height=1,
                dont_extend_height=True,
                style="class:prompt.notice",
            ),
            filter=Condition(lambda: bool(screen._render_stash_notice())),
        )
        composer_row = VSplit(
            [
                Window(
                    content=FormattedTextControl(screen._render_mode_indicator_formatted_text),
                    width=screen._COMPOSER_MODE_WIDTH,
                    dont_extend_width=True,
                    style="class:prompt.frame",
                ),
                FloatContainer(
                    content=screen._composer,
                    floats=[
                        Float(
                            content=ConditionalContainer(
                                Window(
                                    content=FormattedTextControl(
                                        screen._render_composer_placeholder
                                    ),
                                    height=1,
                                    dont_extend_height=True,
                                    style="class:composer.placeholder",
                                ),
                                filter=Condition(
                                    lambda: bool(screen._render_composer_placeholder())
                                ),
                            ),
                            top=0,
                            left=0,
                            right=0,
                        )
                    ],
                ),
                ConditionalContainer(
                    Window(
                        content=FormattedTextControl(
                            screen._render_composer_target_badge_formatted_text
                        ),
                        width=lambda: screen._composer_target_badge_width(),
                        dont_extend_width=True,
                        align=WindowAlign.RIGHT,
                        style="class:prompt.frame",
                    ),
                    filter=Condition(
                        lambda: bool(screen._composer_target_badge_label())
                        and not screen._prompt_target_in_top_border()
                    ),
                ),
            ],
            padding=screen._COMPOSER_ROW_GAP,
            style="class:prompt.frame",
        )
        composer_body = HSplit(
            [composer_row],
            height=Dimension(
                min=screen._prompt_input_render_height(),
                max=screen._prompt_input_render_height(),
                preferred=screen._prompt_input_render_height(),
            ),
            style="class:prompt.frame",
        )
        prompt_stack = HSplit(
            [
                ReplLayoutFactory._build_prompt_top_gap(screen),
                suppressed_notice,
                stash_notice,
                ReplLayoutFactory._build_prompt_frame(screen, composer_body),
            ],
            style="class:panel.composer",
        )
        prompt_dock = HSplit(
            [
                prompt_stack,
                DynamicContainer(
                    lambda: ReplLayoutFactory._build_prompt_footer_row(screen)
                ),
            ],
            style="class:panel.composer",
        )
        return HSplit(
            [
                PaneChrome.padded(
                    prompt_dock,
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.composer",
                ),
            ],
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_top_gap(screen: ReplScreen) -> Window:
        height = screen._prompt_top_gap_height()
        if height <= 0:
            return Window(
                height=Dimension(min=0, max=0, preferred=0),
                dont_extend_height=True,
                style="class:panel.composer",
            )
        return Window(
            height=height,
            char=" ",
            dont_extend_height=True,
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_local_config_panel(screen: ReplScreen) -> HSplit:
        if screen._tasks_panel_open:
            return HSplit(
                [
                    Window(
                        height=1,
                        char="─",
                        dont_extend_height=True,
                        style="class:sidebar.divider",
                    ),
                    Window(
                        content=FormattedTextControl(screen._render_tasks_panel_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:subheader.sidebar",
                    ),
                    ReplLayoutFactory._title_body_gap("class:panel.composer"),
                    PaneChrome.padded(
                        HSplit(
                            [
                                screen._tasks_panel_window,
                                Window(
                                    height=Dimension(weight=1),
                                    char=" ",
                                    style="class:panel.composer",
                                ),
                                Window(
                                    content=FormattedTextControl(screen._render_tasks_panel_hint_text),
                                    height=1,
                                    dont_extend_height=True,
                                    style="class:sidebar.hint",
                                ),
                            ],
                            style="class:panel.composer",
                        ),
                        padding=screen._BOTTOM_INSET,
                        style="class:panel.composer",
                    ),
                ],
                height=Dimension(
                    min=max(screen._prompt_local_panel_height(), 1),
                    max=max(screen._prompt_local_panel_height(), 1),
                    preferred=max(screen._prompt_local_panel_height(), 1),
                ),
                style="class:panel.composer",
            )
        if screen._btw_panel.is_open:
            panel_window = screen._btw_panel_window
        elif screen._provider_panel.is_open:
            panel_window = screen._provider_panel_window
        elif screen._resume_panel.is_open:
            panel_window = screen._resume_panel_window
        elif screen._rewind_panel.is_open:
            panel_window = screen._rewind_panel_window
        elif screen._mcp_panel.is_open:
            panel_window = screen._mcp_panel_window
        elif screen._teams_panel.is_open:
            panel_window = screen._teams_panel_window
        else:
            panel_window = screen._config_panel_window
        return HSplit(
            [
                PaneChrome.padded(
                    panel_window,
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.composer",
                ),
            ],
            height=Dimension(
                min=max(screen._prompt_local_panel_height(), 1),
                max=max(screen._prompt_local_panel_height(), 1),
                preferred=max(screen._prompt_local_panel_height(), 1),
            ),
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_local_picker_overlay(screen: ReplScreen) -> HSplit:
        if screen._state.overlay.kind == "theme_picker":
            return ReplLayoutFactory._build_prompt_local_theme_overlay(screen)
        if screen._state.overlay.kind == "rewind_mode":
            return ReplLayoutFactory._build_prompt_local_rewind_overlay(screen)
        return HSplit(
            [
                PaneChrome.padded(
                    DynamicContainer(
                        lambda: ReplLayoutFactory._build_prompt_local_picker_overlay_content(
                            screen
                        )
                    ),
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.composer",
                ),
            ],
            height=Dimension(
                min=max(screen._prompt_local_picker_height(), 1),
                max=max(screen._prompt_local_picker_height(), 1),
                preferred=max(screen._prompt_local_picker_height(), 1),
            ),
            style="class:panel.composer",
        )

    @staticmethod
    def _prompt_local_picker_title_style(screen: ReplScreen) -> str:
        if screen._state.overlay.kind == "model_picker":
            return "class:prompt.local_picker.title.model"
        if screen._state.overlay.kind == "rewind_mode":
            return "class:prompt.local_picker.title.rewind"
        return "class:prompt.local_picker.title"

    @staticmethod
    def _prompt_picker_overlay_title_style(screen: ReplScreen) -> str:
        if screen._state.overlay.kind == "command_palette":
            return "class:overlay.title.picker"
        return "class:overlay.title"

    @staticmethod
    def _root_picker_modal_title_style(screen: ReplScreen) -> str:
        if screen._state.overlay.kind == "model_picker":
            return "class:overlay.title.model"
        return "class:overlay.title.picker"

    @staticmethod
    def _build_root_filter_modal_content(screen: ReplScreen) -> HSplit:
        layout_state = screen._root_modal_picker_layout_state()
        children: list[AnyContainer] = []
        if layout_state.show_title:
            children.append(
                Window(
                    content=FormattedTextControl(screen._render_overlay_title),
                    height=1,
                    dont_extend_height=True,
                    style=ReplLayoutFactory._root_picker_modal_title_style(screen),
                )
            )
            children.append(
                ReplLayoutFactory._title_body_gap("class:overlay.modal")
            )
        search_owner = ReplLayoutFactory._build_root_picker_search_owner(screen)
        if search_owner is not None:
            children.append(search_owner)
        results_owner = ReplLayoutFactory._build_root_picker_results_owner(screen)
        if results_owner is not None:
            children.append(results_owner)
        if layout_state.show_hint:
            if screen._state.overlay.kind == "model_picker" and results_owner is not None:
                children.append(
                    Window(
                        height=1,
                        dont_extend_height=True,
                        style="class:overlay.modal",
                    )
                )
            children.append(
                Window(
                    content=FormattedTextControl(screen._prompt_local_picker_hint_text),
                    height=1,
                    dont_extend_height=True,
                    style="class:overlay.hint",
                )
            )
        if not children:
            children.append(
                Window(
                    height=Dimension(min=0, max=0, preferred=0),
                    dont_extend_height=True,
                    style="class:overlay.modal",
                )
            )
        return HSplit(children, style="class:overlay.modal")

    @staticmethod
    def _build_root_picker_search_owner(screen: ReplScreen):
        layout_state = screen._root_modal_picker_layout_state()
        if layout_state.search_mode == "hidden":
            return None
        if layout_state.search_mode == "section":
            return PaneChrome.section(
                title=" Search ",
                body=screen._palette_field,
            )
        return VSplit(
            [
                Window(
                    content=FormattedTextControl(lambda: "/"),
                    width=2,
                    dont_extend_width=True,
                    style="class:overlay.body",
                ),
                screen._palette_field,
            ],
            padding=1,
            style="class:overlay.body",
        )

    @staticmethod
    def _build_root_picker_results_owner(screen: ReplScreen):
        if not screen._prompt_local_picker_has_results():
            return None
        layout_state = screen._root_modal_picker_layout_state()
        body = Window(
            content=screen._overlay_picker_control,
            height=Dimension(
                min=max(layout_state.body_height, 1),
                max=max(layout_state.body_height, 1),
                preferred=max(layout_state.body_height, 1),
            ),
            dont_extend_height=True,
            align=WindowAlign.LEFT,
            wrap_lines=True,
            style="class:overlay.body",
        )
        if layout_state.results_mode == "section":
            return PaneChrome.section(
                title=lambda: screen._prompt_local_picker_section_title(),
                body=body,
                padding=0,
            )
        return body

    @staticmethod
    def _build_root_theme_modal_content(screen: ReplScreen) -> HSplit:
        layout_state = screen._root_modal_picker_layout_state()
        children: list[AnyContainer] = []
        if layout_state.show_title:
            children.extend(
                [
                    Window(
                        height=1,
                        char="─",
                        dont_extend_height=True,
                        style="class:theme.picker.divider",
                    ),
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:theme.picker.title",
                    ),
                    ReplLayoutFactory._title_body_gap("class:overlay.modal"),
                ]
            )
        children.append(
            Window(
                content=screen._overlay_picker_control,
                height=Dimension(
                    min=max(layout_state.body_height, 1),
                    max=max(layout_state.body_height, 1),
                    preferred=max(layout_state.body_height, 1),
                ),
                dont_extend_height=True,
                align=WindowAlign.LEFT,
                wrap_lines=True,
                style="class:prompt.local_picker.body",
            )
        )
        return HSplit(children, style="class:overlay.modal")

    @staticmethod
    def _build_prompt_local_theme_overlay(screen: ReplScreen) -> HSplit:
        layout_state = screen._prompt_local_picker_layout_state()
        children: list[AnyContainer] = []
        if layout_state.show_title:
            children.extend(
                [
                    Window(
                        height=1,
                        char="─",
                        dont_extend_height=True,
                        style="class:theme.picker.divider",
                    ),
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:theme.picker.title",
                    ),
                    ReplLayoutFactory._title_body_gap("class:prompt.local_picker.body"),
                ]
            )
        if layout_state.body_height > 0:
            children.append(
                Window(
                    content=screen._overlay_picker_control,
                    height=Dimension(
                        min=layout_state.body_height,
                        max=layout_state.body_height,
                        preferred=layout_state.body_height,
                    ),
                    dont_extend_height=True,
                    align=WindowAlign.LEFT,
                    wrap_lines=True,
                    style="class:prompt.local_picker.body",
                )
            )
        owner = HSplit(children, style="class:prompt.local_picker.body")
        return HSplit(
            [
                PaneChrome.padded(
                    owner,
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.composer",
                ),
            ],
            height=Dimension(
                min=max(screen._prompt_local_picker_height(), 1),
                max=max(screen._prompt_local_picker_height(), 1),
                preferred=max(screen._prompt_local_picker_height(), 1),
            ),
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_local_rewind_overlay(screen: ReplScreen) -> HSplit:
        layout_state = screen._prompt_local_picker_layout_state()
        children: list[AnyContainer] = []
        if layout_state.show_title:
            children.extend(
                [
                    Window(
                        height=1,
                        char="─",
                        dont_extend_height=True,
                        style="class:composer.divider",
                    ),
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style=ReplLayoutFactory._prompt_local_picker_title_style(screen),
                    ),
                    ReplLayoutFactory._title_body_gap("class:prompt.local_picker.body"),
                ]
            )
        children.append(
            DynamicContainer(
                lambda: ReplLayoutFactory._build_prompt_local_rewind_overlay_content(screen)
            )
        )
        owner = HSplit(children, style="class:prompt.local_picker.body")
        return HSplit(
            [
                PaneChrome.padded(
                    owner,
                    padding=screen._BOTTOM_INSET,
                    style="class:panel.composer",
                ),
            ],
            height=Dimension(
                min=max(screen._prompt_local_picker_height(), 1),
                max=max(screen._prompt_local_picker_height(), 1),
                preferred=max(screen._prompt_local_picker_height(), 1),
            ),
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_local_rewind_overlay_content(screen: ReplScreen) -> HSplit:
        layout_state = screen._prompt_local_picker_layout_state()
        children: list[AnyContainer] = []
        if layout_state.body_height > 0:
            children.append(
                Window(
                    content=screen._overlay_picker_control,
                    height=Dimension(
                        min=layout_state.body_height,
                        max=layout_state.body_height,
                        preferred=layout_state.body_height,
                    ),
                    dont_extend_height=True,
                    align=WindowAlign.LEFT,
                    wrap_lines=True,
                    style="class:prompt.local_picker.body",
                )
            )
        if layout_state.show_hint:
            children.append(
                Window(
                    content=FormattedTextControl(screen._prompt_local_picker_hint_text),
                    height=1,
                    dont_extend_height=True,
                    style="class:prompt.local_picker.hint",
                )
            )
        return HSplit(children, style="class:prompt.local_picker.body")

    @staticmethod
    def _build_prompt_local_picker_overlay_content(screen: ReplScreen) -> HSplit:
        layout_state = screen._prompt_local_picker_layout_state()
        if screen._state.overlay.kind == "model_picker":
            children = []
            if layout_state.show_title:
                children.append(
                    Window(
                        height=1,
                        char="─",
                        dont_extend_height=True,
                        style="class:composer.divider",
                    )
                )
                children.append(
                    Window(
                        content=FormattedTextControl(screen._render_overlay_title),
                        height=1,
                        dont_extend_height=True,
                        style=ReplLayoutFactory._prompt_local_picker_title_style(screen),
                    )
                )
                children.append(
                    ReplLayoutFactory._title_body_gap("class:panel.composer")
                )
            if layout_state.body_height > 0:
                children.append(
                    Window(
                        content=screen._overlay_picker_control,
                        height=Dimension(
                            min=layout_state.body_height,
                            max=layout_state.body_height,
                            preferred=layout_state.body_height,
                        ),
                        dont_extend_height=True,
                        align=WindowAlign.LEFT,
                        wrap_lines=True,
                        style="class:prompt.local_picker.body",
                    )
                )
            search_owner = ReplLayoutFactory._build_prompt_local_picker_search_owner(screen)
            if search_owner is not None:
                children.insert(
                    0 if not layout_state.show_title else 3,
                    search_owner,
                )
            if layout_state.show_hint:
                if layout_state.body_height > 0:
                    children.append(
                        Window(
                            height=1,
                            dont_extend_height=True,
                            style="class:panel.composer",
                        )
                    )
                children.append(
                    Window(
                        content=FormattedTextControl(screen._prompt_local_picker_hint_text),
                        height=1,
                        dont_extend_height=True,
                        style="class:prompt.local_picker.hint",
                    )
                )
            return HSplit(
                children,
                height=Dimension(
                    min=max(screen._prompt_local_picker_height(), 1),
                    max=max(screen._prompt_local_picker_height(), 1),
                    preferred=max(screen._prompt_local_picker_height(), 1),
                ),
                style="class:panel.composer",
            )
        children = []
        if layout_state.show_title:
            children.append(
                Window(
                    content=FormattedTextControl(screen._render_overlay_title),
                    height=1,
                    dont_extend_height=True,
                    style=ReplLayoutFactory._prompt_picker_overlay_title_style(screen),
                )
            )
            children.append(
                ReplLayoutFactory._title_body_gap("class:panel.composer")
            )
        search_owner = ReplLayoutFactory._build_prompt_local_picker_search_owner(screen)
        if search_owner is not None:
            children.append(search_owner)
        results_owner = ReplLayoutFactory._build_prompt_local_picker_results_owner(screen)
        if results_owner is not None:
            children.append(results_owner)
        if layout_state.show_hint:
            children.append(
                Window(
                    content=FormattedTextControl(screen._prompt_local_picker_hint_text),
                    height=1,
                    dont_extend_height=True,
                    style="class:overlay.hint",
                )
            )
        if not children:
            children.append(
                Window(
                    height=Dimension(min=0, max=0, preferred=0),
                    dont_extend_height=True,
                    style="class:panel.composer",
                )
            )
        return HSplit(
            children,
            height=Dimension(
                min=max(screen._prompt_local_picker_height(), 1),
                max=max(screen._prompt_local_picker_height(), 1),
                preferred=max(screen._prompt_local_picker_height(), 1),
            ),
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_local_picker_search_owner(screen: ReplScreen):
        layout_state = screen._prompt_local_picker_layout_state()
        if layout_state.search_mode == "hidden":
            return None
        if layout_state.search_mode == "section":
            return PaneChrome.section(
                title=" Search ",
                body=screen._palette_field,
            )
        return VSplit(
            [
                Window(
                    content=FormattedTextControl(lambda: "/"),
                    width=2,
                    dont_extend_width=True,
                    style="class:overlay.body",
                ),
                screen._palette_field,
            ],
            padding=1,
            style="class:overlay.body",
        )

    @staticmethod
    def _build_prompt_local_picker_results_owner(screen: ReplScreen):
        if not screen._prompt_local_picker_has_results():
            return None
        layout_state = screen._prompt_local_picker_layout_state()
        body = Window(
            content=screen._overlay_picker_control,
            height=Dimension(
                min=max(layout_state.body_height, 1),
                max=max(layout_state.body_height, 1),
                preferred=max(layout_state.body_height, 1),
            ),
            dont_extend_height=True,
            align=WindowAlign.LEFT,
            wrap_lines=True,
            style="class:overlay.body",
        )
        if layout_state.results_mode == "section":
            return PaneChrome.section(
                title=lambda: screen._prompt_local_picker_section_title(),
                body=body,
                padding=0,
            )
        return body

    @staticmethod
    def _build_prompt_frame(screen: ReplScreen, body) -> HSplit:
        if screen._prompt_frame_border_height() <= 0:
            return HSplit([body], style="class:prompt.frame")
        return HSplit(
            [
                ReplLayoutFactory._build_prompt_border_row(screen, position="top"),
                body,
                ReplLayoutFactory._build_prompt_border_row(screen, position="bottom"),
            ],
            style="class:prompt.frame",
        )

    @staticmethod
    def _build_top_border_prompt_owner(screen: ReplScreen, body) -> HSplit:
        return HSplit(
            [
                ReplLayoutFactory._build_prompt_border_row(screen, position="top"),
                body,
            ],
            style="class:prompt.frame",
        )

    @staticmethod
    def _build_prompt_border_row(
            screen: ReplScreen,
            *,
            position: Literal["top", "bottom"],
    ) -> Window:
        return Window(
            content=FormattedTextControl(
                lambda position=position: screen._render_prompt_border_formatted_text(position)
            ),
            height=1,
            dont_extend_height=True,
            wrap_lines=False,
            style="class:prompt.frame",
        )

    @staticmethod
    def _build_prompt_footer_row(screen: ReplScreen):
        footer_height = screen._prompt_footer_height()
        if footer_height <= 0:
            return Window(
                height=Dimension(min=0, max=0, preferred=0),
                dont_extend_height=True,
                style="class:panel.composer",
            )
        if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
            return VSplit(
                [
                    Window(
                        content=FormattedTextControl(
                            lambda: HistorySearchFormatter.label(screen._state)
                        ),
                        dont_extend_width=True,
                        style="class:search.inline_label",
                    ),
                    screen._palette_field,
                ],
                padding=1,
                style="class:search.inline",
            )
        if screen._state.overlay.visible and screen._state.overlay.kind == "help":
            return ReplLayoutFactory._build_prompt_help_menu(screen)
        footer_rows = [
            ReplLayoutFactory._build_prompt_footer_data_row(screen, row_index)
            for row_index in range(footer_height)
        ]
        if len(footer_rows) == 1:
            return footer_rows[0]
        return HSplit(footer_rows, style="class:panel.composer")

    @staticmethod
    def _build_prompt_footer_data_row(screen: ReplScreen, row_index: int) -> VSplit:
        footer_height = screen._prompt_footer_height()
        row = PromptFooterFormatter.prompt_row(screen._state, row_index)
        left_control = (
            screen._prompt_footer_pills_control
            if row.kind == "pills"
            else
            screen._prompt_footer_main_control
            if row_index == max(footer_height - 1, 0)
            else FormattedTextControl(
                lambda row_index=row_index: screen._render_prompt_footer_row_left_formatted_text(row_index)
            )
        )
        return VSplit(
            [
                Window(
                    content=left_control,
                    height=1,
                    dont_extend_height=True,
                    style="class:prompt.footer",
                ),
                ConditionalContainer(
                    Window(
                        content=FormattedTextControl(
                            lambda row_index=row_index: screen._render_prompt_footer_row_right_formatted_text(row_index)
                        ),
                        height=1,
                        width=prompt_footer_row_right_width(screen._state, row_index),
                        dont_extend_height=True,
                        dont_extend_width=True,
                        align=WindowAlign.RIGHT,
                        style="class:prompt.footer.meta",
                    ),
                    filter=Condition(
                        lambda row_index=row_index: prompt_footer_row_has_right_section(screen._state, row_index)
                    ),
                ),
            ],
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_help_menu(screen: ReplScreen) -> HSplit:
        height = screen._prompt_footer_height()
        if height <= 0:
            return HSplit(
                [],
                height=Dimension(min=0, max=0, preferred=0),
                style="class:panel.composer",
            )
        first_width, second_width = PromptHelpMenuFormatter.fixed_column_widths()
        first_column, second_column, third_column = PromptHelpMenuFormatter.columns()
        return HSplit(
            [
                VSplit(
                    [
                        ReplLayoutFactory._build_prompt_help_menu_column(
                            lines=first_column,
                            width=first_width,
                            height=height,
                        ),
                        ReplLayoutFactory._build_prompt_help_menu_column(
                            lines=second_column,
                            width=second_width,
                            height=height,
                        ),
                        ReplLayoutFactory._build_prompt_help_menu_column(
                            lines=third_column,
                            width=None,
                            height=height,
                        ),
                    ],
                    padding=2,
                    style="class:panel.composer",
                )
            ],
            height=Dimension(min=height, max=height, preferred=height),
            style="class:panel.composer",
        )

    @staticmethod
    def _build_prompt_help_menu_column(
        *,
        lines: tuple[str, ...],
        width: int | None,
        height: int,
    ) -> HSplit:
        rows: list[Window] = []
        for index in range(height):
            line = lines[index] if index < len(lines) else ""
            rows.append(
                Window(
                    content=FormattedTextControl(
                        lambda line=line, width=width: PromptHelpMenuFormatter.line_fragments(
                            line,
                            width=width,
                        )
                    ),
                    height=1,
                    dont_extend_height=True,
                    width=width,
                    dont_extend_width=width is not None,
                    wrap_lines=False,
                    style="class:prompt.footer",
                )
            )
        return HSplit(rows, width=width, style="class:panel.composer")

    @staticmethod
    def _build_task_panel(screen: ReplScreen) -> ConditionalContainer:
        return ConditionalContainer(
            DynamicContainer(lambda: ReplLayoutFactory._build_task_panel_body(screen)),
            filter=Condition(lambda: screen._task_panel_visible()),
        )

    @staticmethod
    def _build_task_panel_body(screen: ReplScreen) -> HSplit:
        body_height = max(screen._task_panel_line_count(), 1)
        sidebar_body_window: Window
        if screen._state.sidebar.task_snapshot is None:
            sidebar_body_window = screen._sidebar_empty_window
        else:
            sidebar_body_window = screen._sidebar_window
        detail_section: list[Window] = []
        if screen._task_panel_detail_visible():
            detail_height = max(screen._task_panel_detail_line_count(), 1)
            detail_section = [
                Window(
                    content=FormattedTextControl(screen._render_sidebar_detail_title),
                    height=1,
                    dont_extend_height=True,
                    style="class:subheader.sidebar",
                ),
                Window(
                    content=FormattedTextControl(screen._render_sidebar_detail_formatted_text),
                    height=Dimension(
                        min=detail_height,
                        max=detail_height,
                        preferred=detail_height,
                    ),
                    dont_extend_height=True,
                    wrap_lines=False,
                    always_hide_cursor=True,
                    style="class:sidebar",
                ),
            ]
        hint_row = Window(
            content=FormattedTextControl(screen._render_task_panel_hint_text),
            height=1,
            dont_extend_height=True,
            style="class:sidebar.hint",
        )
        panel_height = max(screen._task_panel_total_height(), body_height + 2)
        return HSplit(
            [
                Window(
                    height=1,
                    char="─",
                    dont_extend_height=True,
                    style="class:sidebar.divider",
                ),
                    Window(
                        content=FormattedTextControl(screen._render_tasks_panel_title),
                        height=1,
                        dont_extend_height=True,
                        style="class:subheader.sidebar",
                    ),
                ReplLayoutFactory._title_body_gap("class:panel.sidebar"),
                PaneChrome.padded(
                    HSplit(
                        [sidebar_body_window, *detail_section, hint_row],
                        style="class:panel.sidebar",
                    ),
                    padding=max(screen._BOTTOM_INSET - 1, 1),
                    style="class:panel.sidebar",
                )
            ],
            height=Dimension(
                min=panel_height,
                max=panel_height,
                preferred=panel_height,
            ),
            style="class:panel.sidebar",
        )

    @staticmethod
    def _build_session_background_hint(screen: ReplScreen) -> ConditionalContainer:
        return ConditionalContainer(
            PaneChrome.padded(
                Window(
                    content=FormattedTextControl(screen._render_session_background_hint),
                    height=1,
                    dont_extend_height=True,
                    style="class:prompt.notice",
                ),
                padding=screen._BOTTOM_INSET,
                style="class:panel.composer",
            ),
            filter=Condition(lambda: bool(screen._render_session_background_hint())),
        )

    @staticmethod
    def _build_composer_suggestions_overlay(screen: ReplScreen) -> ConditionalContainer:
        return ConditionalContainer(
            DynamicContainer(
                lambda: HSplit(
                    [
                        Window(
                            height=Dimension(
                                min=screen._composer_suggestions_gap_height(),
                                max=screen._composer_suggestions_gap_height(),
                                preferred=screen._composer_suggestions_gap_height(),
                            ),
                            dont_extend_height=True,
                            char=" ",
                            style="class:suggestion.overlay",
                        ),
                        PaneChrome.padded(
                            Window(
                                content=FormattedTextControl(
                                    lambda: render_suggestions(
                                        screen._state,
                                        columns=screen._composer_overlay_content_width(),
                                    )
                                ),
                                height=Dimension(
                                    min=max(screen._composer_suggestion_rows(), 1),
                                    max=max(screen._composer_suggestion_rows(), 1),
                                    preferred=max(screen._composer_suggestion_rows(), 1),
                                ),
                                dont_extend_height=True,
                                wrap_lines=False,
                                style="class:suggestion.overlay",
                            ),
                            padding=screen._BOTTOM_INSET,
                            style="class:suggestion.overlay",
                        ),
                    ],
                    height=Dimension(
                        min=screen._composer_suggestions_height(),
                        max=screen._composer_suggestions_height(),
                        preferred=screen._composer_suggestions_height(),
                    ),
                    style="class:suggestion.overlay",
                )
            ),
            filter=Condition(lambda: screen._should_float_composer_suggestions()),
        )

    @staticmethod
    def _build_root_modal(
        body: Callable[[], AnyContainer],
        *,
        max_height: int | Callable[[], int],
        preferred_height: int | Callable[[], int] | None = None,
        width: int | Callable[[], int] | None = None,
        top_divider: Callable[[], str | FormattedText | list[tuple[str, str]]] | None = None,
        top_divider_style: str = "class:overlay.divider",
        filter: Condition,
    ) -> ConditionalContainer:
        def _resolve_int(value: int | Callable[[], int] | None) -> int | None:
            if value is None:
                return None
            if isinstance(value, int):
                return value
            return value()

        return ConditionalContainer(
            DynamicContainer(
                lambda: PaneChrome.modal_shell(
                    body(),
                    max_height=_resolve_int(max_height),
                    preferred_height=_resolve_int(preferred_height),
                    width=_resolve_int(width),
                    top_divider=top_divider,
                    top_divider_style=top_divider_style,
                )
            ),
            filter=filter,
        )

    @staticmethod
    def _root_modal_max_height() -> int:
        terminal_rows = shutil.get_terminal_size((120, 40)).lines
        return max(terminal_rows - ReplLayoutFactory._ROOT_MODAL_TRANSCRIPT_PEEK, 3)

    def _show_root_generic_modal(screen: ReplScreen) -> bool:
        if not screen._state.overlay.visible:
            return False
        if screen._state.overlay.kind == "history_search":
            return False
        if screen._state.overlay.kind == "help":
            return screen._state.screen_mode == "transcript"
        return screen._state.overlay.kind not in {
            "command_palette",
            "config_panel",
            "model_picker",
            "permission",
            "provider_panel",
            "question",
            "rewind_mode",
            "theme_picker",
        }

    @staticmethod
    def _show_root_theme_modal(screen: ReplScreen) -> bool:
        return (
            screen._state.overlay.visible
            and screen._state.screen_mode == "transcript"
            and screen._state.overlay.kind == "theme_picker"
        )


class ReplStyleFactory:
    @staticmethod
    def build(theme_setting: ThemeSetting | None = None) -> Style:
        resolved_theme = TuiThemeCatalog.resolve(theme_setting or TuiThemeCatalog.current_setting())
        palette = TuiThemeCatalog.palette(resolved_theme)
        text = palette.text
        inverse_text = palette.inverse_text
        inactive = palette.inactive
        subtle = palette.subtle
        permission = palette.permission
        auto_accept = palette.auto_accept
        plan_mode = palette.plan_mode
        ide = palette.ide
        remember = palette.remember
        background = palette.background
        suggestion = palette.suggestion
        success = palette.success
        error = palette.error
        warning = palette.warning
        merged = palette.merged
        claude = palette.claude
        claude_shimmer = palette.claude_shimmer
        prompt_border = palette.prompt_border
        bash_border = palette.bash_border
        structured_diff = palette.structured_diff
        memory_background_color = palette.memory_background_color
        team_lead = palette.team_lead
        surface_bg = palette.surface_bg
        transcript_bg = palette.transcript_bg
        user_message_background = palette.user_message_background
        content_text_color = palette.content_text_color
        user_message_text_color = palette.user_message_text_color
        selection_bg = palette.selection_bg
        message_actions_background = palette.message_actions_background
        bash_message_background_color = palette.bash_message_background_color
        is_light_theme = resolved_theme in {"light", "light-daltonized", "light-ansi"}
        search_match_fg = text if is_light_theme else surface_bg
        dark_tool_muted = "fg:default" if not is_light_theme else "fg:default"
        dark_tool_subtle = "fg:default" if not is_light_theme else "fg:default"
        prompt_mode_loading = "fg:default dim"
        prompt_mode_style = "fg:default"

        def _structured_diff_style(background: str | None, *, dimmed: bool = False) -> str:
            parts = [f"fg:{structured_diff.foreground}"]
            if background:
                parts.append(f"bg:{background}")
            if dimmed:
                parts.append("dim")
            return " ".join(parts)

        # Direct semantic style table aligned to the CC-style theme owner.
        style_rules = {
            'btw.answer': f"{text}",
            'btw.divider': f"{suggestion}",
            'btw.error': f"{error}",
            'btw.hint': f"{subtle}",
            'btw.spinner': f"{warning}",
            'btw.title.command': f"{warning} bold",
            'btw.title.question': f"{text}",
            'composer': "fg:default",
            'composer.divider': f"{suggestion}",
            'composer.header': "fg:default",
            'composer.image_ref': "fg:default",
            'composer.image_ref.selected': f"bg:{text} {inverse_text} bold",
            'composer.pasted_ref': "fg:default",
            'composer.pasted_ref.selected': f"bg:{text} {inverse_text} bold",
            'composer.placeholder': f"{subtle} dim italic",
            'composer.row': "fg:default",
            'composer.slash_command': f"{suggestion}",
            'composer.visual_cursor': f"bg:{palette.cursor_block_bg} {palette.cursor_block_fg}",
            'footer': f"{subtle}",
            'footer.badge.agent': f"{text}",
            'footer.badge.agent.more': f"{inactive}",
            'footer.badge.agent.selected': f"bg:{text} {inverse_text} bold",
            'footer.badge.agent.viewed': f"{suggestion} bold",
            'footer.badge.agent.viewed.main': f"{text} bold",
            'footer.badge.agent.viewed.teammate': f"{suggestion} bold",
            'footer.badge.agent.viewed.idle': f"{inactive} bold",
            'footer.badge.bridge': f"{suggestion} bold",
            'footer.badge.dialog': f"{warning}",
            'footer.badge.mode': f"{text}",
            'footer.badge.queue': f"{suggestion}",
            'footer.badge.remote': f"{suggestion} bold",
            'footer.badge.search': f"{text} bold",
            'footer.badge.status': f"{text}",
            'footer.badge.tasks': f"{background}",
            'footer.badge.tasks.selected': f"bg:{background} {inverse_text}",
            'footer.badge.teams': f"{background}",
            'footer.badge.teams.selected': f"bg:{background} {inverse_text}",
            'footer.badge.think': f"{suggestion}",
            'footer.badge.tmux': f"{success} bold",
            'footer.feature.bridge': f"{warning}",
            'footer.feature.bridge.error': f"{error}",
            'footer.feature.bridge.success': f"{success}",
            'footer.feature.bridge.warning': f"{warning}",
            'footer.feature.pr': f"{suggestion}",
            'footer.feature.pr.error': f"{error}",
            'footer.feature.pr.merged': f"{merged}",
            'footer.feature.pr.success': f"{success}",
            'footer.feature.pr.warning': f"{warning}",
            'footer.feature.remote': f"{ide}",
            'footer.feature.selection': f"{text}",
            'footer.feature.selection.ide': f"{ide}",
            'footer.feature.voice': f"{success}",
            'footer.hint': f"{inactive}",
            'footer.message': f"{text}",
            'footer.meta': f"{inactive}",
            'footer.metric': f"{subtle}",
            'footer.mode': f"{text} bold",
            'footer.mode.accept_edits': f"{auto_accept} bold",
            'footer.mode.allow_once': f"{auto_accept} bold",
            'footer.mode.bash': f"{bash_border}",
            'footer.mode.bypass': f"{error} bold",
            'footer.mode.plan': f"{plan_mode} bold",
            'footer.mode.reject': f"{error} bold",
            'footer.separator': f"{subtle}",
            'footer.state': f"{inactive}",
            'footer.status': f"{suggestion}",
            'footer.task.cancelled': f"{warning}",
            'footer.task.completed': f"{inactive}",
            'footer.task.detail': f"{subtle}",
            'footer.task.detail.selected': f"bg:{text} {inverse_text}",
            'footer.task.detail.viewed': f"{inactive}",
            'footer.task.failed': f"{error}",
            'footer.task.owner': f"{inactive}",
            'footer.task.owner.selected': f"bg:{text} {inverse_text}",
            'footer.task.owner.viewed': f"{suggestion}",
            'footer.task.prefix': f"{inactive} bold",
            'footer.task.prefix.selected': f"bg:{text} {inverse_text} bold",
            'footer.task.prefix.viewed': f"{suggestion} bold",
            'footer.task.running': f"{text}",
            'footer.task.title': f"{text}",
            'footer.task.title.selected': f"bg:{text} {inverse_text} bold",
            'footer.task.title.viewed': f"{text} bold",
            'footer.text': f"{text}",
            'gutter': "",
            'header': f"{text}",
            'header.brand': f"{text} bold",
            'header.focus': f"{suggestion}",
            'header.meta': f"{inactive}",
            'header.status': f"{warning} bold",
            'image.strip': f"{inactive} dim",
            'image.strip.hint': f"{subtle}",
            'image.strip.selected': f"bg:{text} {inverse_text} bold reverse",
            'message_actions': f"{text}",
            'message_actions.key': f"{text} bold",
            'message_actions.separator': f"{subtle}",
            'message_actions.text': f"{text}",
            'overlay': f"{text}",
            'overlay.body': f"{text}",
            'overlay.divider': f"{permission}",
            'overlay.hint': f"{inactive}",
            'overlay.item.label': f"{text}",
            'overlay.item.meta': f"{inactive}",
            'overlay.item.prefix': f"{subtle}",
            'overlay.item.selected.label': f"{suggestion} bold",
            'overlay.item.selected.meta': f"{suggestion}",
            'overlay.item.selected.prefix': f"{suggestion} bold",
            'overlay.modal': f"{text}",
            'overlay.pane': f"{text}",
            'overlay.pane_divider': f"{permission}",
            'overlay.pane_title': f"{permission} bold",
            'overlay.permission.cursor': f"{inverse_text}",
            'overlay.permission.description': f"{inactive}",
            'overlay.permission.input': f"{text}",
            'overlay.permission.key': f"{inactive}",
            'overlay.permission.label': f"{text}",
            'overlay.permission.number': f"{inactive}",
            'overlay.permission.placeholder': f"{inactive}",
            'overlay.permission.pointer': f"{subtle}",
            'overlay.permission.selected.cursor': f"{inverse_text}",
            'overlay.permission.selected.description': f"{text}",
            'overlay.permission.selected.input': f"{text} bold",
            'overlay.permission.selected.key': f"{suggestion} bold",
            'overlay.permission.selected.label': f"{text} bold",
            'overlay.permission.selected.number': f"{suggestion} bold",
            'overlay.permission.selected.placeholder': f"{inactive}",
            'overlay.permission.selected.pointer': f"{success} bold",
            'overlay.preview': f"{text}",
            'overlay.question.description': f"{inactive}",
            'overlay.question.label': f"{text}",
            'overlay.question.number': f"{inactive}",
            'overlay.question.pointer': f"{subtle}",
            'overlay.question.selected.description': f"{text}",
            'overlay.question.selected.label': f"{text} bold",
            'overlay.question.selected.number': f"{suggestion} bold",
            'overlay.question.selected.pointer': f"{success} bold",
            'overlay.section': f"{permission} bold",
            'overlay.title': f"{permission} bold",
            'overlay.title.model': f"{remember} bold",
            'overlay.title.picker': f"{permission} bold",
            'panel': f"{text}",
            'panel.composer': "fg:default",
            'panel.search': f"{text}",
            'panel.sidebar': f"{text}",
            'panel.tasks': f"{text}",
            'panel.transcript': f"{text}",
            'prompt.border': f"{prompt_border}",
            'prompt.border.bash': f"{bash_border}",
            'prompt.external_editor': f"{inactive} italic",
            'prompt.footer': f"{inactive}",
            'prompt.footer.meta': f"{inactive}",
            'prompt.frame': "fg:default",
            'prompt.local_picker.body': f"{text}",
            'prompt.local_picker.hint': f"{inactive}",
            'prompt.local_picker.title': f"{text}",
            'prompt.local_picker.title.model': f"{remember} bold",
            'prompt.local_picker.title.rewind': f"{suggestion} bold",
            'prompt.mode': prompt_mode_style,
            'prompt.mode.bash': f"{bash_border}",
            'prompt.mode.bash.loading': f"{bash_border} dim",
            'prompt.mode.loading': prompt_mode_loading,
            'prompt.notice': f"{inactive} italic",
            'queued': f"{text}",
            'queued.inline': f"bg:{user_message_background} {suggestion}",
            'queued.notification.prefix': f"bg:{surface_bg} {inactive} bold",
            'queued.notification.prefix.cancelled': f"bg:{surface_bg} {warning} bold",
            'queued.notification.prefix.completed': f"bg:{surface_bg} {success} bold",
            'queued.notification.prefix.failed': f"bg:{surface_bg} {error} bold",
            'queued.notification.text': f"bg:{surface_bg} {text}",
            'queued.notification.text.cancelled': f"bg:{surface_bg} {text}",
            'queued.notification.text.completed': f"bg:{surface_bg} {text}",
            'queued.notification.text.failed': f"bg:{surface_bg} {text}",
            'queued.shell.prefix': f"bg:{bash_message_background_color} {bash_border}",
            'queued.shell.text': f"bg:{bash_message_background_color} {text}",
            'queued.summary.prefix': f"bg:{surface_bg} {subtle} bold",
            'queued.summary.text': f"bg:{surface_bg} {inactive}",
            'queued.user.prefix': f"bg:{user_message_background} {user_message_text_color}",
            'queued.user.text': f"bg:{user_message_background} {user_message_text_color}",
            'rewind.body': f"{text}",
            'rewind.item.label': f"{text}",
            'rewind.item.diff.added': f"{palette.diff_added} bold",
            'rewind.item.diff.removed': f"{palette.diff_removed} bold",
            'rewind.item.meta': f"{inactive}",
            'rewind.item.prefix': f"{subtle}",
            'rewind.item.selected.label': f"{suggestion} bold",
            'rewind.item.selected.meta': f"{suggestion}",
            'rewind.item.selected.prefix': f"{suggestion} bold",
            'search': f"{text}",
            'search-input': f"{text}",
            'search.inline': f"{text}",
            'search.inline.transcript': f"{text}",
            'search.inline_label': f"{suggestion}",
            'search.inline_label.transcript': f"{suggestion}",
            'search.label': f"{suggestion} bold",
            'search.meta': f"{inactive}",
            'search.meta.transcript': f"{inactive}",
            'search.query': f"{text}",
            'sidebar': f"{inactive}",
            'sidebar.divider': f"{background}",
            'sidebar.empty': f"{subtle}",
            'sidebar.hint': f"{subtle} italic",
            'sidebar.item.detail': f"{subtle}",
            'sidebar.item.detail.cancelled': f"{warning}",
            'sidebar.item.detail.completed': f"{subtle}",
            'sidebar.item.detail.failed': f"{error}",
            'sidebar.item.detail.running': f"{inactive}",
            'sidebar.item.detail.selected': f"bg:{text} {inverse_text}",
            'sidebar.item.detail.viewed': f"{suggestion}",
            'sidebar.item.icon': f"{subtle} bold",
            'sidebar.item.icon.cancelled': f"{warning} bold",
            'sidebar.item.icon.completed': f"{success} bold",
            'sidebar.item.icon.failed': f"{error} bold",
            'sidebar.item.icon.running': f"{text} bold",
            'sidebar.item.icon.selected': f"bg:{text} {inverse_text} bold",
            'sidebar.item.icon.viewed': f"{suggestion} bold",
            'sidebar.item.marker': f"{subtle} bold",
            'sidebar.item.marker.viewed': f"{text} bold",
            'sidebar.item.meta': f"{subtle}",
            'sidebar.item.meta.cancelled': f"{warning}",
            'sidebar.item.meta.completed': f"{subtle}",
            'sidebar.item.meta.failed': f"{error}",
            'sidebar.item.meta.running': f"{inactive}",
            'sidebar.item.meta.selected': f"bg:{text} {inverse_text}",
            'sidebar.item.meta.viewed': f"{suggestion}",
            'sidebar.item.meta_prefix': f"{subtle}",
            'sidebar.item.meta_prefix.cancelled': f"{warning}",
            'sidebar.item.meta_prefix.completed': f"{subtle}",
            'sidebar.item.meta_prefix.failed': f"{error}",
            'sidebar.item.meta_prefix.selected': f"bg:{text} {inverse_text}",
            'sidebar.item.meta_prefix.viewed': f"{subtle}",
            'sidebar.item.status': f"{inactive}",
            'sidebar.item.status.cancelled': f"{warning} bold",
            'sidebar.item.status.completed': f"{success} bold",
            'sidebar.item.status.failed': f"{error} bold",
            'sidebar.item.status.running': f"{text} bold",
            'sidebar.item.title': f"{text}",
            'sidebar.item.title.cancelled': f"{warning}",
            'sidebar.item.title.completed': f"{inactive}",
            'sidebar.item.title.failed': f"{error}",
            'sidebar.item.title.running': f"{text} bold",
            'sidebar.item.title.selected': f"bg:{text} {inverse_text} bold",
            'sidebar.item.title.viewed': f"{text} bold",
            'sidebar.main.marker': f"{subtle} bold",
            'sidebar.main.marker.viewed': f"{text} bold",
            'sidebar.main.meta': f"{subtle}",
            'sidebar.main.meta.selected': f"bg:{text} {inverse_text}",
            'sidebar.main.meta.viewed': f"{text}",
            'sidebar.main.meta_prefix': f"{subtle}",
            'sidebar.main.title': f"{text} bold",
            'sidebar.main.title.selected': f"bg:{text} {inverse_text} bold",
            'sidebar.main.title.viewed': f"{text} bold",
            'sidebar.more': f"{inactive}",
            'sidebar.row.prefix': f"{subtle}",
            'sidebar.row.prefix.selected': f"bg:{text} {inverse_text}",
            'sidebar.row.prefix.viewed': f"{suggestion}",
            'sidebar.section': f"{inactive} bold",
            'selected': f"bg:{selection_bg}",
            'sidebar.summary': f"{inactive}",
            'sidebar.text': f"{text}",
            'sidebar.viewer.box.border': f"{suggestion}",
            'sidebar.viewer.box.meta': f"{inactive} italic",
            'sidebar.viewer.box.text': f"{text}",
            'subheader': f"{text}",
            'subheader.sidebar': f"{background} bold",
            'subheader.transcript': f"{text}",
            'suggestion': f"{inactive}",
            'suggestion.label': f"{inactive}",
            'suggestion.meta': f"{subtle}",
            'suggestion.overlay': f"{text}",
            'suggestion.prefix': f"{subtle}",
            'suggestion.selected.label': f"{suggestion}",
            'suggestion.selected.meta': f"{suggestion}",
            'suggestion.selected.prefix': f"{suggestion}",
            'suppressed-dialog': f"{inactive} italic",
            'theme.picker.divider': f"{permission}",
            'theme.picker.title': f"{permission} bold",
            'transcript': f"{text}",
            'transcript.assistant.error': f"{error} bold",
            'transcript.assistant.error_detail': f"{error}",
            'transcript.assistant.meta': f"{inactive}",
            'transcript.assistant.meta_line': f"{inactive} italic",
            'transcript.assistant.prefix': "fg:default",
            'transcript.assistant.text': "fg:default",
            'transcript.bash_input.prefix': f"bg:{bash_message_background_color} {bash_border}",
            'transcript.bash_input.text': f"bg:{bash_message_background_color} {text}",
            'transcript.divider': f"{inactive} bold",
            'transcript.output.prefix': f"{subtle}",
            'transcript.output.text': f"{inactive}",
            'transcript.empty': f"{subtle}",
            'transcript.empty.border': f"{prompt_border}",
            'transcript.empty.brand': "fg:default bold",
            'transcript.empty.logo': f"{palette.clawd_body} bold",
            'transcript.empty.logo.body': "fg:default",
            'transcript.empty.logo.fill': "fg:default",
            'transcript.empty.meta': f"{inactive}",
            'transcript.empty.version': f"{inactive}",
            'transcript.footer': f"{inactive}",
            'transcript.footer.meta': f"{subtle}",
            'transcript.gutter': f"{transcript_bg}",
            'transcript.image.prefix': f"{subtle}",
            'transcript.image.text': f"{inactive}",
            'transcript.jump': "fg:default",
            'transcript.jump_pill': f"bg:{user_message_background} fg:default dim",
            'transcript.memory.hash': f"bg:{memory_background_color} {remember}",
            'transcript.memory.response.prefix': f"{subtle}",
            'transcript.memory.response.text': f"{inactive}",
            'transcript.memory.text': f"bg:{memory_background_color} {text}",
            'transcript.message_actions.expanded': f"bg:{palette.user_message_background_hover}",
            'transcript.message_actions.selected': f"bg:{message_actions_background}",
            'transcript.notice': f"{inactive} italic",
            'transcript.notification.detail': f"{text}",
            'transcript.notification.meta': f"{inactive}",
            'transcript.notification.prefix': f"{inactive} bold",
            'transcript.notification.prefix.cancelled': f"{warning} bold",
            'transcript.notification.prefix.completed': f"{success} bold",
            'transcript.notification.prefix.failed': f"{error} bold",
            'transcript.notification.text': f"{text}",
            'transcript.notification.text.cancelled': f"{warning}",
            'transcript.notification.text.completed': f"{text}",
            'transcript.notification.text.failed': f"{error}",
            'transcript.pending.meta': f"{success}",
            'transcript.pending.prefix': f"{success} bold",
            'transcript.pending.text': f"{text}",
            'transcript.raw': f"{text}",
            'transcript.reasoning.prefix': f"{claude}",
            'transcript.reasoning.text': f"{warning} italic",
            'transcript.search_match': f"bg:{warning} {surface_bg}",
            'transcript.spinner.detail': f"{inactive}",
            'transcript.spinner.meta': f"{subtle}",
            'transcript.spinner.prefix': f"{palette.claude_blue_for_system_spinner} bold",
            'transcript.spinner.task.completed': f"{suggestion}",
            'transcript.spinner.task.indent': f"{subtle}",
            'transcript.spinner.task.meta': f"{inactive}",
            'transcript.spinner.task.pending': f"{text}",
            'transcript.spinner.task.running': f"{palette.claude_blue_for_system_spinner} bold",
            'transcript.spinner.task.warning': f"{warning}",
            'transcript.spinner.text': f"{palette.claude_blue_for_system_spinner}",
            'transcript.spinner.text.shimmer': f"{palette.claude_blue_shimmer_for_system_spinner} bold",
            'transcript.sticky_prompt': f"{inactive}",
            'transcript.sticky_prompt.pointer': f"{suggestion} bold",
            'transcript.sticky_prompt.text': f"italic {text}",
            'transcript.system': f"{subtle} italic",
            'transcript.team.body.prefix': f"{subtle}",
            'transcript.team.body.text': f"{text}",
            'transcript.team.header': f"{success} bold",
            'transcript.team.label': f"{text}",
            'transcript.team.leader': f"{team_lead} bold",
            'transcript.team.owner': f"{success} bold",
            'transcript.team.reply.prefix': f"{suggestion}",
            'transcript.team.reply.text': f"{text}",
            'transcript.team.selected': f"{suggestion} bold",
            'transcript.team.summary': f"{inactive}",
            'transcript.worker_wait.border': f"{warning}",
            'transcript.worker_wait.headline': f"{warning} bold",
            'transcript.worker_wait.label': f"{inactive}",
            'transcript.worker_wait.meta': f"{inactive}",
            'transcript.worker_wait.value': f"{text}",
            'transcript.tool.body': "fg:default",
            'transcript.tool.body.prefix': f"{subtle}",
            'transcript.tool.branch': f"{subtle}",
            'transcript.tool.count': f"{suggestion} bold",
            'transcript.tool.count.running': "fg:default bold",
            'transcript.tool.error': f"{error} bold",
            'transcript.tool.header': "fg:default bold",
            'transcript.tool.header.detail': "fg:default",
            'transcript.tool.header.error': f"{error}",
            'transcript.tool.hint': f"{inactive} italic",
            'transcript.tool.hint.prefix': f"{subtle}",
            'transcript.tool.meta': f"{inactive}",
            'transcript.tool.prefix.completed': f"{success} bold",
            'transcript.tool.prefix.error': f"{error} bold",
            'transcript.tool.prefix.running': "fg:default bold",
            'transcript.tool.preview.cyan': f"{suggestion} bold",
            'transcript.tool.preview.green': " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_added_fg}",
                    f"bg:{palette.tool_diff_added_bg}" if palette.tool_diff_added_bg else "",
                ] if part
            ),
            'transcript.tool.preview.green.word': " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_added_word_fg}",
                    f"bg:{palette.tool_diff_added_word_bg}" if palette.tool_diff_added_word_bg else "",
                ] if part
            ),
            'transcript.tool.preview.green.decoration': " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_added_decoration_fg}",
                    f"bg:{palette.tool_diff_added_bg}" if palette.tool_diff_added_bg else "",
                ] if part
            ),
            'transcript.tool.preview.muted': dark_tool_muted,
            'transcript.tool.preview.red': _structured_diff_style(
                palette.tool_diff_removed_bg,
                dimmed=palette.tool_diff_removed_dimmed,
            ).replace(f"fg:{structured_diff.foreground}", f"fg:{palette.tool_diff_removed_fg}") if palette.tool_diff_removed_bg else " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_removed_fg}",
                    "dim" if palette.tool_diff_removed_dimmed else "",
                ] if part
            ),
            'transcript.tool.preview.red.word': _structured_diff_style(
                palette.tool_diff_removed_word_bg,
                dimmed=palette.tool_diff_removed_dimmed,
            ).replace(f"fg:{structured_diff.foreground}", f"fg:{palette.tool_diff_removed_word_fg}") if palette.tool_diff_removed_word_bg else " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_removed_word_fg}",
                    "dim" if palette.tool_diff_removed_dimmed else "",
                ] if part
            ),
            'transcript.tool.preview.red.decoration': " ".join(
                part for part in [
                    f"fg:{palette.tool_diff_removed_decoration_fg}",
                    f"bg:{palette.tool_diff_removed_bg}" if palette.tool_diff_removed_bg else "",
                ] if part
            ),
            'transcript.tool.preview.subtle': dark_tool_subtle,
            'transcript.tool.status.completed': f"{success}",
            'transcript.tool.status.error': f"{error} bold",
            'transcript.tool.status.running': "fg:default bold",
            'transcript.tool.summary.prefix': f"{inactive} bold",
            'transcript.tool.summary.prefix.running': "fg:default bold",
            'transcript.tool.summary.prefix.running.dynamic': "fg:default bold",
            'transcript.tool.summary.text': "fg:default",
            'transcript.tool.summary.text.running': "fg:default",
            'transcript.tool.prefix.running.dynamic': "fg:default bold",
            'transcript.user.meta': f"bg:{user_message_background} {subtle}",
            'transcript.user.prefix': f"bg:{user_message_background} {user_message_text_color}",
            'transcript.user.text': f"bg:{user_message_background} {user_message_text_color}",
        }
        return Style.from_dict(style_rules)
