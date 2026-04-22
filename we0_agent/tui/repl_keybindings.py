from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TYPE_CHECKING, cast

from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding.bindings import mouse as prompt_toolkit_mouse_bindings
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_bindings import KeyBindingsBase
from prompt_toolkit.keys import Keys
from prompt_toolkit.mouse_events import MouseEvent
from prompt_toolkit.renderer import HeightIsUnknownError
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES

from we0_agent.common.domain.entities.permission import Reply
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.clipboard import read_clipboard_text
from we0_agent.tui.keyboard import KeyEvent as UiKeyEvent
from we0_agent.tui.screen_route import ScreenRoute
from we0_agent.tui.repl_controllers import ReplComposerController, ReplOverlayController
from we0_agent.tui.components.sidebar import TaskSidebarFormatter
from we0_agent.tui.prompt import (
    PromptMode,
    PromptStatus,
    UserInput,
    get_current_prompt_indicator,
    set_current_prompt_indicator,
)
from we0_agent.tui.slash import RewindMode, RewindRequest

if TYPE_CHECKING:
    from we0_agent.tui.screens.repl import ReplScreen


class _PromptEnterSequencePatcher:
    @staticmethod
    def install() -> None:
        for sequence in (
            "\x1b[27;2;13~",  # xterm modifyOtherKeys Shift+Enter
            "\x1b[13;2u",     # CSI-u Shift+Enter
            "\x1b[27;3;13~",  # xterm modifyOtherKeys Alt/Option+Enter
            "\x1b[13;3u",     # CSI-u Alt/Option+Enter
            "\x1b[27;4;13~",  # Shift+Alt+Enter
            "\x1b[13;4u",     # CSI-u Shift+Alt+Enter
        ):
            ANSI_SEQUENCES[sequence] = (Keys.Escape, Keys.ControlM)
        for sequence in (
            "\x1b[27;6;79~",   # xterm modifyOtherKeys Ctrl+Shift+O
            "\x1b[27;6;111~",  # xterm modifyOtherKeys Ctrl+Shift+o
            "\x1b[79;6u",      # CSI-u Ctrl+Shift+O
            "\x1b[111;6u",     # CSI-u Ctrl+Shift+o
        ):
            ANSI_SEQUENCES[sequence] = (Keys.F24,)


_PromptEnterSequencePatcher.install()


class ReplKeyBindingsFactory:
    @staticmethod
    def _sidebar_running_item_available(screen: ReplScreen) -> bool:
        item = screen._current_sidebar_action_item()
        return item is not None and item.status == "running"

    @staticmethod
    def _collapsed_task_footer_active(screen: ReplScreen) -> bool:
        return (
            screen._state.screen_mode == "prompt"
            and screen._state.footer_selection == "tasks"
            and not screen._state.sidebar.visible
            and screen._collapsed_task_pill_available()
        )

    @staticmethod
    def _collapsed_footer_active(screen: ReplScreen) -> bool:
        return (
            screen._state.screen_mode == "prompt"
            and screen._state.footer_selection == "tasks"
            and not screen._state.sidebar.visible
            and screen._collapsed_task_pill_available()
        )

    @staticmethod
    def _ctrl_x_line_selector_active(screen: ReplScreen) -> bool:
        application = screen._application
        if application is None:
            return False
        if screen._state.screen_mode != "prompt":
            return False
        if screen._state.overlay.visible or screen._prompt_local_panel_active():
            return False
        if screen._message_actions_active():
            return False
        if application.layout.current_control is not screen._composer.control:
            return False
        return get_current_prompt_indicator()[0] == PromptMode.AGENT

    @staticmethod
    def _permission_input_active(screen: ReplScreen) -> bool:
        return (
            screen._state.overlay.visible
            and screen._state.overlay.kind == "permission"
            and screen._state.overlay.permission_input_mode is not None
        )

    @staticmethod
    def _mouse_wheel_delta(packet: str) -> int | None:
        if not packet.startswith("\x1b["):
            return None
        if len(packet) >= 4 and packet[2] == "M":
            button = ord(packet[3])
            masked = button & 0x43
            if masked == 0x40:
                return -1
            if masked == 0x41:
                return 1
            return None
        payload = packet[2:]
        if not payload.startswith("<") or len(payload) < 2:
            return None
        try:
            mouse_event = int(payload[1:-1].split(";", 1)[0])
        except Exception:
            return None
        masked = mouse_event & 0x43
        if masked == 0x40:
            return -1
        if masked == 0x41:
            return 1
        return None

    @staticmethod
    def _parse_vt100_mouse_event(
            packet: str,
            *,
            rows_above_layout: int,
    ) -> MouseEvent | None:
        if not packet.startswith("\x1b["):
            return None
        if len(packet) >= 4 and packet[2] == "M":
            mouse_event, x, y = map(ord, packet[3:])
            if mouse_event not in prompt_toolkit_mouse_bindings.typical_mouse_events:
                return None
            mouse_button, mouse_event_type, mouse_modifiers = (
                prompt_toolkit_mouse_bindings.typical_mouse_events[mouse_event]
            )
            if x >= 0xDC00:
                x -= 0xDC00
            if y >= 0xDC00:
                y -= 0xDC00
            x -= 32
            y -= 32
        else:
            payload = packet[2:]
            sgr = payload[:1] == "<"
            if sgr:
                payload = payload[1:]
            try:
                mouse_event, x, y = map(int, payload[:-1].split(";"))
            except Exception:
                return None
            marker = payload[-1]
            if sgr:
                mapping = prompt_toolkit_mouse_bindings.xterm_sgr_mouse_events
                if (mouse_event, marker) not in mapping:
                    return None
                mouse_button, mouse_event_type, mouse_modifiers = mapping[mouse_event, marker]
            else:
                mouse_button, mouse_event_type, mouse_modifiers = (
                    prompt_toolkit_mouse_bindings.urxvt_mouse_events.get(
                        mouse_event,
                        (
                            prompt_toolkit_mouse_bindings.UNKNOWN_BUTTON,
                            prompt_toolkit_mouse_bindings.MOUSE_MOVE,
                            prompt_toolkit_mouse_bindings.UNKNOWN_MODIFIER,
                        ),
                    )
                )

        x -= 1
        y -= 1
        y -= rows_above_layout
        if x < 0 or y < 0:
            return None
        return MouseEvent(
            position=Point(x=x, y=y),
            event_type=mouse_event_type,
            button=mouse_button,
            modifiers=mouse_modifiers,
        )

    @staticmethod
    def _dispatch_vt100_mouse_event(event) -> bool:
        app = getattr(event, "app", None)
        if app is None:
            return False
        renderer = getattr(app, "renderer", None)
        if renderer is None or not getattr(renderer, "height_is_known", False):
            return False
        try:
            rows_above_layout = renderer.rows_above_layout
        except HeightIsUnknownError:
            return False
        mouse_event = ReplKeyBindingsFactory._parse_vt100_mouse_event(
            event.data,
            rows_above_layout=rows_above_layout,
        )
        if mouse_event is None:
            return False
        mouse_handlers = getattr(getattr(renderer, "mouse_handlers", None), "mouse_handlers", None)
        if mouse_handlers is None:
            return False
        try:
            handler = mouse_handlers[mouse_event.position.y][mouse_event.position.x]
        except Exception:
            handler = None
        if handler is None:
            return False
        result = handler(mouse_event)
        if result is NotImplemented:
            return False
        app.invalidate()
        return True

    @staticmethod
    def build(screen: ReplScreen) -> KeyBindingsBase:
        kb = KeyBindings()

        @kb.add("c-c")
        def _exit(event) -> None:
            if screen._message_actions_active():
                screen._clear_pending_escape()
                if screen._clear_message_actions():
                    event.app.invalidate()
                return
            if screen._prompt_question_panel is not None:
                screen._clear_pending_escape()
                if screen._dispatch_prompt_question_key(UiKeyEvent.ESCAPE):
                    event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
                screen._clear_pending_escape()
                screen._cancel_history_search_selection()
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._search_field.control:
                screen._clear_pending_escape()
                screen._close_search(clear_query=True)
                event.app.invalidate()
                return
            if screen._prompt_local_config_panel_interaction_active():
                screen._clear_pending_escape()
                if (
                    screen._dismiss_btw_panel()
                    or screen._dismiss_provider_panel()
                    or screen._dismiss_resume_panel()
                    or screen._dismiss_rewind_panel()
                    or screen._dismiss_tasks_panel()
                    or screen._dismiss_teams_panel()
                    or screen._dismiss_mcp_panel()
                    or screen._dismiss_config_panel()
                ):
                    event.app.invalidate()
                return
            if ReplKeyBindingsFactory._transcript_exit_active(screen):
                screen._clear_pending_escape()
                screen._exit_transcript_mode()
                event.app.invalidate()
                return
            if (
                screen._state.screen_mode == "prompt"
                and event.app.layout.current_control is screen._composer.control
                and screen._has_clearable_prompt_input(screen._composer.buffer)
            ):
                screen._apply_single_ctrl_c_action(screen._composer.buffer)
                event.app.invalidate()
                return
            screen._handle_exit_request(event)

        @kb.add(
            "c-t",
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _toggle_sidebar(event) -> None:
            screen._clear_pending_escape()
            screen._toggle_sidebar()
            event.app.invalidate()

        @kb.add("c-o")
        def _toggle_transcript_focus(event) -> None:
            screen._clear_pending_escape()
            if screen._state.screen_mode == "transcript":
                screen._exit_transcript_mode()
            else:
                screen._enter_transcript_mode()
            event.app.invalidate()

        @kb.add("f24")
        def _toggle_teammate_preview(event) -> None:
            screen._clear_pending_escape()
            if screen._toggle_teammate_message_preview():
                event.app.invalidate()

        @kb.add(
            "c-p",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._ctrl_p_active(screen)),
        )
        def _ctrl_p_previous(event) -> None:
            if ReplKeyBindingsFactory._overlay_selection_active(screen):
                screen._clear_pending_escape()
                if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=-1):
                    screen._refresh_overlay_detail()
                    event.app.invalidate()
                return
            if ReplKeyBindingsFactory._transcript_surface_active(screen):
                screen._clear_pending_escape()
                screen._scroll_transcript_lines(-1)
                return
            if ReplKeyBindingsFactory._sidebar_surface_active(screen):
                screen._clear_pending_escape()
                screen._scroll_sidebar_lines(-1)
                return
            if (
                ReplKeyBindingsFactory._collapsed_footer_active(screen)
            ):
                screen._clear_pending_escape()
                if screen._clear_footer_selection():
                    event.app.invalidate()
                return

        @kb.add("escape", "p", eager=True)
        def _model_picker_hotkey(event) -> None:
            screen._clear_pending_escape()
            screen._schedule_model_picker_overlay_open()
            event.app.invalidate()

        @kb.add("c-x", "c-k")
        def _kill_agents(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if screen._consume_pending_kill_agents():
                async def _confirm_kill_agents() -> None:
                    message = await screen._stop_all_background_agents()
                    await screen._refresh_state()
                    screen._state.footer_status = message
                    screen._state.footer_display_mode = "message"
                    screen._invalidate()

                screen._submit_task = asyncio.create_task(_confirm_kill_agents())
                event.app.invalidate()
                return
            screen._arm_kill_agents_confirmation()
            event.app.invalidate()

        @kb.add(
            "c-x",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._ctrl_x_line_selector_active(screen)),
        )
        def _activate_file_line_selector(event) -> None:
            screen._clear_pending_escape()
            message = ReplComposerController.activate_file_line_selector(composer=screen._composer)
            if message is not None:
                screen._set_footer_message(message, transient=True)
            else:
                screen._refresh_inline_footer_hint()
            event.app.invalidate()

        @kb.add(
            "escape",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._escape_immediate_active(screen)),
        )
        def _escape_immediate(event) -> None:
            ReplKeyBindingsFactory._handle_escape(screen, event)

        @kb.add(
            "c-f",
            filter=Condition(lambda: ReplKeyBindingsFactory._ctrl_f_active(screen)),
        )
        def _open_search(event) -> None:
            if ReplKeyBindingsFactory._transcript_surface_active(screen):
                screen._clear_pending_escape()
                screen._scroll_transcript_page(1)
                return
            if ReplKeyBindingsFactory._sidebar_surface_active(screen):
                screen._clear_pending_escape()
                screen._scroll_sidebar_page(1)
                return

        @kb.add(Keys.ScrollUp)
        def _mouse_scroll_up(event) -> None:
            if ReplKeyBindingsFactory._btw_panel_active(screen):
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(-1):
                    event.app.invalidate()
                return
            if screen._prompt_local_config_panel_interaction_active():
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(-1):
                    event.app.invalidate()
                return
            if screen._prompt_question_panel is not None and event.app.layout.current_control is screen._prompt_question_panel_control:
                screen._clear_pending_escape()
                if screen._dispatch_prompt_question_key(UiKeyEvent.UP):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control in {
                    screen._overlay_picker_control,
                    screen._permission_overlay_options_control,
                }
            ):
                screen._clear_pending_escape()
                if screen._move_overlay_selection(-1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._permission_overlay_detail_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_permission_overlay_detail_lines(-1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._overlay_body_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_overlay_body_lines(-1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and screen._state.overlay.kind == "history_search"
                and event.app.layout.current_control is screen._palette_field.control
            ):
                screen._clear_pending_escape()
                if screen._move_history_search_selection(-1):
                    event.app.invalidate()
                return
            if screen._state.overlay.visible:
                return
            screen._clear_pending_escape()
            if ReplKeyBindingsFactory._sidebar_surface_active(screen):
                if screen._queue_sidebar_scroll_lines(-1):
                    event.app.invalidate()
                return
            if screen._queue_transcript_scroll_lines(-1):
                event.app.invalidate()

        @kb.add(Keys.ScrollDown)
        def _mouse_scroll_down(event) -> None:
            if ReplKeyBindingsFactory._btw_panel_active(screen):
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(1):
                    event.app.invalidate()
                return
            if screen._prompt_local_config_panel_interaction_active():
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(1):
                    event.app.invalidate()
                return
            if screen._prompt_question_panel is not None and event.app.layout.current_control is screen._prompt_question_panel_control:
                screen._clear_pending_escape()
                if screen._dispatch_prompt_question_key(UiKeyEvent.DOWN):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control in {
                    screen._overlay_picker_control,
                    screen._permission_overlay_options_control,
                }
            ):
                screen._clear_pending_escape()
                if screen._move_overlay_selection(1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._permission_overlay_detail_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_permission_overlay_detail_lines(1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._overlay_body_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_overlay_body_lines(1):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and screen._state.overlay.kind == "history_search"
                and event.app.layout.current_control is screen._palette_field.control
            ):
                screen._clear_pending_escape()
                if screen._move_history_search_selection(1):
                    event.app.invalidate()
                return
            if screen._state.overlay.visible:
                return
            screen._clear_pending_escape()
            if ReplKeyBindingsFactory._sidebar_surface_active(screen):
                if screen._queue_sidebar_scroll_lines(1):
                    event.app.invalidate()
                return
            if screen._queue_transcript_scroll_lines(1):
                event.app.invalidate()

        @kb.add(Keys.Vt100MouseEvent, eager=True)
        def _mouse_scroll_packet(event) -> None:
            delta = ReplKeyBindingsFactory._mouse_wheel_delta(event.data)
            if delta is not None:
                try:
                    rows_above_layout = event.app.renderer.rows_above_layout
                except (AttributeError, HeightIsUnknownError):
                    rows_above_layout = 0
                mouse_event = ReplKeyBindingsFactory._parse_vt100_mouse_event(
                    event.data,
                    rows_above_layout=rows_above_layout,
                )
                if (
                    mouse_event is not None
                    and screen._route_mouse_wheel_by_position(
                        x=mouse_event.position.x,
                        y=mouse_event.position.y,
                        delta=delta,
                    )
                ):
                    event.app.invalidate()
                    return
            if ReplKeyBindingsFactory._dispatch_vt100_mouse_event(event):
                return
            if delta is None:
                return
            if ReplKeyBindingsFactory._btw_panel_active(screen):
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(delta):
                    event.app.invalidate()
                return
            if screen._prompt_local_config_panel_interaction_active():
                screen._clear_pending_escape()
                if screen._scroll_active_prompt_local_panel(delta):
                    event.app.invalidate()
                return
            if screen._prompt_question_panel is not None and event.app.layout.current_control is screen._prompt_question_panel_control:
                screen._clear_pending_escape()
                if screen._dispatch_prompt_question_key(UiKeyEvent.DOWN if delta > 0 else UiKeyEvent.UP):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control in {
                    screen._overlay_picker_control,
                    screen._permission_overlay_options_control,
                }
            ):
                screen._clear_pending_escape()
                if screen._move_overlay_selection(delta):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._permission_overlay_detail_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_permission_overlay_detail_lines(delta):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and event.app.layout.current_control is screen._overlay_body_control
            ):
                screen._clear_pending_escape()
                if screen._scroll_overlay_body_lines(delta):
                    event.app.invalidate()
                return
            if (
                screen._state.overlay.visible
                and screen._state.overlay.kind == "history_search"
                and event.app.layout.current_control is screen._palette_field.control
            ):
                screen._clear_pending_escape()
                if screen._move_history_search_selection(delta):
                    event.app.invalidate()
                return
            if screen._state.overlay.visible:
                return
            screen._clear_pending_escape()
            if ReplKeyBindingsFactory._sidebar_surface_active(screen):
                if screen._queue_sidebar_scroll_lines(delta):
                    event.app.invalidate()
                return
            if screen._queue_transcript_scroll_lines(delta):
                event.app.invalidate()

        @kb.add(
            "c-b",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)
                or ReplKeyBindingsFactory._sidebar_surface_active(screen)
            ),
        )
        def _full_page_up(event) -> None:
            screen._clear_pending_escape()
            if ReplKeyBindingsFactory._transcript_surface_active(screen):
                screen._scroll_transcript_page(-1)
                return
            screen._scroll_sidebar_page(-1)

        @kb.add("c-r")
        def _open_history_search(event) -> None:
            if screen._prompt_local_config_panel_interaction_active():
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
                screen._clear_pending_escape()
                if screen._move_history_search_selection(1):
                    event.app.invalidate()
                return
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            screen._open_history_search_overlay()
            event.app.invalidate()

        @kb.add("f1")
        def _open_help(event) -> None:
            if screen._prompt_local_config_panel_interaction_active():
                return
            screen._clear_pending_escape()
            screen._open_help_overlay()
            event.app.invalidate()

        @kb.add("c-l")
        def _redraw(event) -> None:
            screen._clear_pending_escape()
            screen._invalidate()
            event.app.invalidate()

        @kb.add("c-s")
        def _stash_prompt(event) -> None:
            if ReplKeyBindingsFactory._config_panel_active(screen):
                screen._clear_pending_escape()
                async def _save_config_panel() -> None:
                    await screen._save_config_panel()

                screen._submit_task = asyncio.create_task(_save_config_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._provider_panel_active(screen):
                screen._clear_pending_escape()
                async def _save_provider_panel() -> None:
                    await screen._save_provider_panel()

                screen._submit_task = asyncio.create_task(_save_provider_panel())
                event.app.invalidate()
                return
            if screen._state.screen_mode != "prompt":
                return
            if event.app.layout.current_control is not screen._composer.control:
                return
            screen._clear_pending_escape()
            if screen._toggle_composer_stash():
                event.app.invalidate()

        @kb.add("c-_")
        def _undo_prompt(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            if event.app.layout.current_control is not screen._composer.control:
                return
            screen._clear_pending_escape()
            if screen._undo_composer_edit():
                event.app.invalidate()

        @kb.add("c-g")
        def _external_editor(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            if event.app.layout.current_control is not screen._composer.control:
                return
            screen._clear_pending_escape()
            async def _run_editor() -> None:
                await screen._edit_composer_in_external_editor()

            screen._submit_task = asyncio.create_task(_run_editor())
            event.app.invalidate()

        @kb.add("c-x", "c-e")
        def _external_editor_chord(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            if event.app.layout.current_control is not screen._composer.control:
                return
            screen._clear_pending_escape()
            async def _run_editor() -> None:
                await screen._edit_composer_in_external_editor()

            screen._submit_task = asyncio.create_task(_run_editor())
            event.app.invalidate()

        @kb.add(
            "/",
            filter=Condition(lambda: not ReplKeyBindingsFactory._secondary_input_focused(screen)),
        )
        def _slash_or_search(event) -> None:
            if screen._state.overlay.visible and screen._state.overlay.kind == "model_picker":
                screen._clear_pending_escape()
                if screen._prompt_local_model_picker_active():
                    screen._start_prompt_local_model_picker_search()
                    screen._focus_overlay_picker()
                else:
                    screen._state.overlay.search_active = True
                    screen._focus_palette()
                event.app.invalidate()
                return
            if screen._state.screen_mode == "transcript":
                screen._clear_pending_escape()
                screen._focus_search()
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._composer.control:
                screen._clear_pending_escape()
                event.current_buffer.insert_text("/")
                return
            screen._clear_pending_escape()
            screen._focus_search()
            event.app.invalidate()

        @kb.add(
            "?",
            filter=Condition(lambda: not ReplKeyBindingsFactory._secondary_input_focused(screen)),
        )
        def _question_or_help(event) -> None:
            if screen._state.screen_mode == "transcript":
                screen._clear_pending_escape()
                screen._open_help_overlay()
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._composer.control and event.current_buffer.text:
                screen._clear_pending_escape()
                event.current_buffer.insert_text("?")
                return
            screen._clear_pending_escape()
            screen._open_help_overlay()
            event.app.invalidate()

        @kb.add(
            "backspace",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._state.overlay.visible
                and screen._state.overlay.kind == "help"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
            ),
        )
        @kb.add(
            "delete",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._state.overlay.visible
                and screen._state.overlay.kind == "help"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
            ),
        )
        def _close_prompt_help_owner(event) -> None:
            screen._clear_pending_escape()
            screen._close_overlay()
            event.app.invalidate()

        @kb.add("escape")
        def _escape(event) -> None:
            ReplKeyBindingsFactory._handle_escape(screen, event)

        @kb.add(
            "backspace",
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._palette_field.control
                and screen._state.overlay.kind == "history_search"
                and screen._state.overlay.visible
                and not screen._palette_field.buffer.text
            ),
        )
        def _history_search_backspace_cancel(event) -> None:
            screen._clear_pending_escape()
            screen._cancel_history_search_selection()
            event.app.invalidate()

        @kb.add(
            "backspace",
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._palette_field.control
                and screen._state.overlay.kind == "model_picker"
                and screen._state.overlay.visible
                and not screen._palette_field.buffer.text
            ),
        )
        def _model_picker_backspace_exit_search(event) -> None:
            screen._clear_pending_escape()
            screen._state.overlay.search_active = False
            screen._focus_overlay_picker()
            event.app.invalidate()

        @kb.add(
            "c-j",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
            ),
        )
        def _ignore_ctrl_j(event) -> None:
            screen._clear_pending_escape()
            event.app.invalidate()

        @kb.add(
            "escape",
            "c-m",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _insert_newline_from_modified_enter(event) -> None:
            screen._clear_pending_escape()
            if screen._insert_prompt_newline():
                event.app.invalidate()

        @kb.add("tab")
        def _composer_tab(event) -> None:
            if screen._prompt_question_panel is not None:
                screen._clear_pending_escape()
                if screen._dispatch_prompt_question_key(UiKeyEvent.TAB):
                    event.app.invalidate()
                return
            if ReplKeyBindingsFactory._config_panel_active(screen):
                screen._clear_pending_escape()
                if screen._config_panel.is_search_active:
                    screen._config_panel.accept_search_selection()
                elif screen._config_panel.view == "list":
                    screen._config_panel.activate()
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._provider_panel_active(screen):
                screen._clear_pending_escape()
                if screen._provider_panel.is_search_active:
                    screen._provider_panel.accept_search_selection()
                elif not (
                    screen._provider_panel.is_provider_edit_open
                    or screen._provider_panel.is_custom_provider_open
                ):
                    screen._provider_panel.move(1)
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
                screen._clear_pending_escape()
                screen._accept_history_search_selection()
                event.app.invalidate()
                return
            if screen._state.screen_mode != "prompt":
                return
            if event.app.layout.current_control is not screen._composer.control:
                return
            screen._clear_pending_escape()
            if screen._state.composer.suggestions:
                if screen._accept_composer_completion():
                    screen._sync_composer_suggestions()
                    screen._refresh_inline_footer_hint()
                    event.app.invalidate()
                    return
            if screen._begin_composer_completion_navigation(1):
                event.app.invalidate()
                return
            screen._sync_composer_suggestions()

        @kb.add(
            "right",
            eager=True,
            filter=Condition(lambda: screen._can_accept_prompt_suggestion()),
        )
        def _accept_prompt_suggestion(event) -> None:
            screen._clear_pending_escape()
            if screen._accept_prompt_suggestion():
                screen._refresh_inline_footer_hint()
                event.app.invalidate()

        @kb.add(
            "right",
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and not screen._state.sidebar.visible
                and (
                    ReplKeyBindingsFactory._collapsed_footer_active(screen)
                    or screen._collapsed_task_pill_available()
                )
            ),
        )
        def _footer_next(event) -> None:
            screen._clear_pending_escape()
            if screen._footer_next_selection():
                event.app.invalidate()

        @kb.add(
            "left",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._collapsed_footer_active(screen)
            ),
        )
        def _footer_previous(event) -> None:
            screen._clear_pending_escape()
            if screen._footer_previous_selection():
                event.app.invalidate()

        @kb.add("s-up")
        def _message_actions_shift_up(event) -> None:
            screen._clear_pending_escape()
            if screen._message_actions_active():
                if screen._move_message_actions_user(-1):
                    event.app.invalidate()
                return
            if (
                screen._state.screen_mode == "prompt"
                and screen._teammate_tree_available()
            ):
                if screen._move_teammate_tree_selection(-1):
                    event.app.invalidate()
                return
            if screen._enter_message_actions():
                event.app.invalidate()

        @kb.add("s-down")
        def _message_actions_shift_down(event) -> None:
            screen._clear_pending_escape()
            if screen._message_actions_active():
                if screen._move_message_actions_user(1):
                    event.app.invalidate()
                return
            if (
                screen._state.screen_mode == "prompt"
                and screen._teammate_tree_available()
            ):
                if screen._move_teammate_tree_selection(1):
                    event.app.invalidate()
                    return
            if (
                screen._state.screen_mode == "prompt"
                and ReplKeyBindingsFactory._collapsed_task_footer_active(screen)
            ):
                if screen._open_collapsed_task_pill():
                    event.app.invalidate()
                return

        @kb.add(
            "down",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_down(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions(1):
                event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_up(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions(-1):
                event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_j(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions(1):
                event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_k(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions(-1):
                event.app.invalidate()

        @kb.add(
            "c-home",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_top(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=True):
                event.app.invalidate()

        @kb.add(
            "home",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_home(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=True):
                event.app.invalidate()

        @kb.add(
            "escape",
            "up",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_meta_up(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=True):
                event.app.invalidate()

        @kb.add(
            "c-end",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_bottom(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=False):
                event.app.invalidate()

        @kb.add(
            "end",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_end(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=False):
                event.app.invalidate()

        @kb.add(
            "escape",
            "down",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_meta_down(event) -> None:
            screen._clear_pending_escape()
            if screen._move_message_actions_edge(to_top=False):
                event.app.invalidate()

        @kb.add(
            "pageup",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_page_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_page(-1)

        @kb.add(
            "pagedown",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_page_down(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_page(1)

        @kb.add(
            "c-u",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_half_page_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_half_page(-1)

        @kb.add(
            "home",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_home(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_top()

        @kb.add(
            "c-home",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_ctrl_home(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_top()

        @kb.add(
            "end",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_end(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_bottom()

        @kb.add(
            "c-end",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_ctrl_end(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_bottom()

        @kb.add(
            "g",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_g(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_top()

        @kb.add(
            "G",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_G(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_to_bottom()

        @kb.add(
            "[",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_dump(event) -> None:
            screen._clear_pending_escape()
            async def _dump() -> None:
                await screen._dump_transcript_to_scrollback()

            screen._submit_task = asyncio.create_task(_dump())
            event.app.invalidate()

        @kb.add(
            "v",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_open_editor(event) -> None:
            screen._clear_pending_escape()
            async def _open() -> None:
                await screen._open_transcript_in_external_editor()

            screen._submit_task = asyncio.create_task(_open())
            event.app.invalidate()

        @kb.add(
            "q",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_exit_active(screen)),
        )
        def _transcript_q(event) -> None:
            screen._clear_pending_escape()
            screen._exit_transcript_mode()
            event.app.invalidate()

        @kb.add(
            "pageup",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_page_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_page(-1)

        @kb.add(
            "pagedown",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_page_down(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_page(1)

        @kb.add(
            "c-u",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_half_page_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_half_page(-1)

        @kb.add(
            "home",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_home(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_to_top()

        @kb.add(
            "c-home",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_ctrl_home(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_to_top()

        @kb.add(
            "end",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_end(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_to_bottom()

        @kb.add(
            "c-end",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_ctrl_end(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_to_bottom()

        @kb.add("s-tab")
        def _cycle_mode(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if ReplKeyBindingsFactory._teams_panel_active(screen):
                async def _cycle_teams_mode() -> None:
                    await screen._cycle_teams_panel_mode()

                screen._submit_task = asyncio.create_task(_cycle_teams_mode())
                event.app.invalidate()
                return

            async def _cycle_prompt_status() -> None:
                await screen._cycle_prompt_status()

            screen._submit_task = asyncio.create_task(_cycle_prompt_status())
            event.app.invalidate()

        @kb.add(
            "!",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and not screen._composer.buffer.text
                and not screen._has_pending_images()
            ),
        )
        def _enter_shell_mode_from_bang(event) -> None:
            screen._clear_pending_escape()
            if screen._enter_shell_mode_from_empty_prompt():
                event.app.invalidate()

        @kb.add(
            "left",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and (
                    screen._inline_image_ref_before_cursor() is not None
                    or screen._pasted_text_ref_before_cursor() is not None
                )
            ),
        )
        def _select_previous_inline_image_ref(event) -> None:
            screen._clear_pending_escape()
            if screen._select_previous_inline_image_reference():
                event.app.invalidate()

        @kb.add(
            "right",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and (
                    screen._selected_inline_image_ref() is not None
                    or screen._selected_pasted_text_ref() is not None
                )
            ),
        )
        def _advance_past_inline_image_ref(event) -> None:
            screen._clear_pending_escape()
            if screen._advance_past_selected_inline_image_reference():
                event.app.invalidate()

        @kb.add(
            "delete",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and (
                    screen._selected_inline_image_ref() is not None
                    or screen._selected_pasted_text_ref() is not None
                )
            ),
        )
        def _delete_selected_inline_image_ref(event) -> None:
            screen._clear_pending_escape()
            image_ref = screen._selected_inline_image_ref()
            pasted_ref = screen._selected_pasted_text_ref()
            removed = (
                image_ref is not None
                and screen._remove_inline_image_reference(image_ref)
            ) or (
                pasted_ref is not None
                and screen._remove_pasted_text_reference(pasted_ref)
            )
            if removed:
                event.app.invalidate()

        @kb.add(
            "backspace",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and (
                    screen._selected_inline_image_ref() is not None
                    or screen._inline_image_ref_before_cursor() is not None
                    or screen._selected_pasted_text_ref() is not None
                    or screen._pasted_text_ref_before_cursor() is not None
                )
            ),
        )
        @kb.add(
            "c-h",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and (
                    screen._selected_inline_image_ref() is not None
                    or screen._inline_image_ref_before_cursor() is not None
                    or screen._selected_pasted_text_ref() is not None
                    or screen._pasted_text_ref_before_cursor() is not None
                )
            ),
        )
        def _backspace_inline_image_ref(event) -> None:
            screen._clear_pending_escape()
            image_ref = screen._selected_inline_image_ref() or screen._inline_image_ref_before_cursor()
            pasted_ref = screen._selected_pasted_text_ref() or screen._pasted_text_ref_before_cursor()
            removed = (
                image_ref is not None
                and screen._remove_inline_image_reference(image_ref)
            ) or (
                pasted_ref is not None
                and screen._remove_pasted_text_reference(pasted_ref)
            )
            if removed:
                event.app.invalidate()

        @kb.add(
            "backspace",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and screen._composer_cursor_at_start()
                and get_current_prompt_indicator()[0] == PromptMode.SHELL
            ),
        )
        @kb.add(
            "delete",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and screen._composer_cursor_at_start()
                and get_current_prompt_indicator()[0] == PromptMode.SHELL
            ),
        )
        @kb.add(
            "c-u",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
                and screen._composer_cursor_at_start()
                and get_current_prompt_indicator()[0] == PromptMode.SHELL
            ),
        )
        def _exit_shell_mode_at_cursor_start(event) -> None:
            screen._clear_pending_escape()
            if screen._exit_shell_mode_from_cursor_start():
                event.app.invalidate()

        @kb.add(
            "c-n",
            filter=Condition(lambda: ReplKeyBindingsFactory._overlay_selection_active(screen)),
        )
        def _overlay_ctrl_n(event) -> None:
            screen._clear_pending_escape()
            if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=1):
                screen._refresh_overlay_detail()
                event.app.invalidate()

        @kb.add(
            "down",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                or ReplKeyBindingsFactory._overlay_selection_active(screen)
            ),
        )
        def _overlay_down(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_question_panel is not None:
                if screen._dispatch_prompt_question_key(UiKeyEvent.DOWN):
                    event.app.invalidate()
                return
            if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=1):
                screen._refresh_overlay_detail()
                event.app.invalidate()

        @kb.add(
            "up",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                or ReplKeyBindingsFactory._overlay_selection_active(screen)
            ),
        )
        def _overlay_up(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_question_panel is not None:
                if screen._dispatch_prompt_question_key(UiKeyEvent.UP):
                    event.app.invalidate()
                return
            if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=-1):
                screen._refresh_overlay_detail()
                event.app.invalidate()

        @kb.add(
            "j",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                or ReplKeyBindingsFactory._overlay_selection_active(screen)
            ),
        )
        def _overlay_j(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_question_panel is not None:
                if screen._dispatch_prompt_question_key(UiKeyEvent.DOWN):
                    event.app.invalidate()
                return
            if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=1):
                screen._refresh_overlay_detail()
                event.app.invalidate()

        @kb.add(
            "k",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                or ReplKeyBindingsFactory._overlay_selection_active(screen)
            ),
        )
        def _overlay_k(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_question_panel is not None:
                if screen._dispatch_prompt_question_key(UiKeyEvent.UP):
                    event.app.invalidate()
                return
            if ReplOverlayController.move_selection(overlay=screen._state.overlay, step=-1):
                screen._refresh_overlay_detail()
                event.app.invalidate()

        @kb.add(
            "left",
            eager=True,
            filter=Condition(lambda: screen._prompt_question_panel is not None),
        )
        def _question_panel_left(event) -> None:
            screen._clear_pending_escape()
            if screen._dispatch_prompt_question_key(UiKeyEvent.LEFT):
                event.app.invalidate()

        @kb.add(
            "right",
            eager=True,
            filter=Condition(lambda: screen._prompt_question_panel is not None),
        )
        def _question_panel_right(event) -> None:
            screen._clear_pending_escape()
            if screen._dispatch_prompt_question_key(UiKeyEvent.RIGHT):
                event.app.invalidate()

        @kb.add(
            "tab",
            eager=True,
            filter=Condition(lambda: screen._prompt_question_panel is not None),
        )
        @kb.add(
            "c-i",
            eager=True,
            filter=Condition(lambda: screen._prompt_question_panel is not None),
        )
        def _question_panel_tab(event) -> None:
            screen._clear_pending_escape()
            if screen._dispatch_prompt_question_key(UiKeyEvent.TAB):
                event.app.invalidate()

        @kb.add(
            "backspace",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                and screen._prompt_question_panel.is_editing_selected_input()
            ),
        )
        def _question_panel_backspace(event) -> None:
            screen._clear_pending_escape()
            panel = screen._prompt_question_panel
            if panel is not None:
                panel.pop_selected_input_char()
                event.app.invalidate()

        @kb.add(
            "space",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                and screen._prompt_question_panel.is_editing_selected_input()
            ),
        )
        def _question_panel_space_edit(event) -> None:
            screen._clear_pending_escape()
            panel = screen._prompt_question_panel
            if panel is not None:
                panel.append_selected_input_text(" ")
                event.app.invalidate()

        @kb.add(
            "space",
            eager=True,
            filter=Condition(
                lambda: screen._prompt_question_panel is not None
                and not screen._prompt_question_panel.is_editing_selected_input()
            ),
        )
        def _question_panel_space(event) -> None:
            screen._clear_pending_escape()
            if screen._dispatch_prompt_question_key(UiKeyEvent.SPACE):
                event.app.invalidate()

        @kb.add(
            "n",
            filter=Condition(lambda: ReplKeyBindingsFactory._search_navigation_active(screen)),
        )
        def _search_next(event) -> None:
            screen._clear_pending_escape()
            if screen._state.search.match_count <= 0:
                return
            screen._state.search.current_index = min(
                screen._state.search.current_index + 1,
                screen._state.search.match_count,
            )
            event.app.invalidate()

        @kb.add(
            "N",
            filter=Condition(lambda: ReplKeyBindingsFactory._search_navigation_active(screen)),
        )
        def _search_prev(event) -> None:
            screen._clear_pending_escape()
            if screen._state.search.match_count <= 0:
                return
            screen._state.search.current_index = max(screen._state.search.current_index - 1, 1)
            event.app.invalidate()

        @kb.add("down", eager=True, filter=Condition(lambda: screen._composer_completion_active()))
        def _composer_down(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if screen._move_composer_completion(1):
                event.app.invalidate()

        @kb.add("up", eager=True, filter=Condition(lambda: screen._composer_completion_active()))
        def _composer_up(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if screen._move_composer_completion(-1):
                event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._collapsed_footer_active(screen)
            ),
        )
        def _composer_up_clear_footer(event) -> None:
            screen._clear_pending_escape()
            if screen._clear_footer_selection():
                event.app.invalidate()

        @kb.add(
            "up",
            eager=True,
            filter=Condition(lambda: screen._can_history_backward()),
        )
        def _composer_history_up(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if screen._composer_history_backward():
                event.app.invalidate()

        @kb.add(
            "down",
            eager=True,
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not ReplKeyBindingsFactory._sidebar_surface_active(screen)
                and screen._state.screen_mode == "prompt"
                and screen._composer.buffer.complete_state is None
                and bool(screen._state.composer.suggestions)
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _composer_down_begin_completion(event) -> None:
            screen._clear_pending_escape()
            if screen._move_composer_completion(1):
                event.app.invalidate()
                return

        @kb.add(
            "up",
            eager=True,
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and not ReplKeyBindingsFactory._sidebar_surface_active(screen)
                and screen._state.screen_mode == "prompt"
                and bool(screen._state.composer.suggestions)
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _composer_up_move_completion(event) -> None:
            screen._clear_pending_escape()
            if screen._move_composer_completion(-1):
                event.app.invalidate()
                return

        @kb.add(
            "down",
            eager=True,
            filter=Condition(lambda: screen._can_history_forward()),
        )
        def _composer_history_down(event) -> None:
            if screen._state.screen_mode != "prompt":
                return
            screen._clear_pending_escape()
            if screen._composer_history_forward():
                event.app.invalidate()
                return
            if screen._select_first_footer_item():
                event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._btw_panel_active(screen)
            ),
        )
        def _btw_panel_down(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(1):
                event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._btw_panel_active(screen)
            ),
        )
        def _btw_panel_up(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(-1):
                event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._btw_panel_active(screen)
            ),
        )
        def _btw_panel_j(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(1):
                event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._btw_panel_active(screen)
            ),
        )
        def _btw_panel_k(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(-1):
                event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(lambda: ReplKeyBindingsFactory._tasks_panel_active(screen)),
        )
        def _tasks_panel_down(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(1):
                event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(lambda: ReplKeyBindingsFactory._tasks_panel_active(screen)),
        )
        def _tasks_panel_up(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(-1):
                event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(lambda: ReplKeyBindingsFactory._tasks_panel_active(screen)),
        )
        def _tasks_panel_j(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(1):
                event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(lambda: ReplKeyBindingsFactory._tasks_panel_active(screen)),
        )
        def _tasks_panel_k(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_move(-1):
                event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._config_panel_active(screen)
                and screen._config_panel.is_search_active
            ),
        )
        def _config_panel_search_down(event) -> None:
            screen._clear_pending_escape()
            screen._config_panel.accept_search_selection()
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._config_panel_active(screen)
                and not screen._config_panel.is_search_active
                and screen._config_panel.view != "language"
            ),
        )
        def _config_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._config_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._config_panel_active(screen)
                and not screen._config_panel.is_search_active
                and screen._config_panel.view != "language"
            ),
        )
        def _config_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._config_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._config_panel_active(screen)
                and not screen._config_panel.is_search_active
                and screen._config_panel.view != "language"
            ),
        )
        def _config_panel_j(event) -> None:
            screen._clear_pending_escape()
            screen._config_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._config_panel_active(screen)
                and not screen._config_panel.is_search_active
                and screen._config_panel.view != "language"
            ),
        )
        def _config_panel_k(event) -> None:
            screen._clear_pending_escape()
            screen._config_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(lambda: ReplKeyBindingsFactory._teams_panel_active(screen)),
        )
        def _teams_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._teams_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(lambda: ReplKeyBindingsFactory._teams_panel_active(screen)),
        )
        def _teams_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._teams_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(lambda: ReplKeyBindingsFactory._teams_panel_active(screen)),
        )
        def _teams_panel_j(event) -> None:
            screen._clear_pending_escape()
            screen._teams_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(lambda: ReplKeyBindingsFactory._teams_panel_active(screen)),
        )
        def _teams_panel_k(event) -> None:
            screen._clear_pending_escape()
            screen._teams_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and screen._provider_panel.is_search_active
            ),
        )
        def _provider_panel_search_down(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.accept_search_selection()
            screen._focus_provider_panel()
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and not screen._provider_panel.is_search_active
            ),
        )
        def _provider_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and not screen._provider_panel.is_search_active
            ),
        )
        def _provider_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and not screen._provider_panel.is_search_active
            ),
        )
        def _provider_panel_j(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and not screen._provider_panel.is_search_active
            ),
        )
        def _provider_panel_k(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "left",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and screen._provider_panel.current_text_input() is not None
            ),
        )
        def _provider_panel_cursor_left(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.text_cursor_left()
            event.app.invalidate()

        @kb.add(
            "right",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and screen._provider_panel.current_text_input() is not None
            ),
        )
        def _provider_panel_cursor_right(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.text_cursor_right()
            event.app.invalidate()

        @kb.add(
            "c-a",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and screen._provider_panel.current_text_input() is not None
            ),
        )
        def _provider_panel_cursor_home(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.text_cursor_home()
            event.app.invalidate()

        @kb.add(
            "c-e",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._provider_panel_active(screen)
                and screen._provider_panel.current_text_input() is not None
            ),
        )
        def _provider_panel_cursor_end(event) -> None:
            screen._clear_pending_escape()
            screen._provider_panel.text_cursor_end()
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._resume_panel_active(screen)
                and screen._resume_panel.is_search_active
            ),
        )
        def _resume_panel_search_down(event) -> None:
            screen._clear_pending_escape()
            screen._resume_panel.accept_search_selection()
            screen._focus_resume_panel()
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._resume_panel_active(screen)
                and not screen._resume_panel.is_search_active
            ),
        )
        def _resume_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._resume_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._resume_panel_active(screen)
                and not screen._resume_panel.is_search_active
            ),
        )
        def _resume_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._resume_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._resume_panel_active(screen)
                and not screen._resume_panel.is_search_active
            ),
        )
        def _resume_panel_j(event) -> None:
            screen._clear_pending_escape()
            screen._resume_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._resume_panel_active(screen)
                and not screen._resume_panel.is_search_active
            ),
        )
        def _resume_panel_k(event) -> None:
            screen._clear_pending_escape()
            screen._resume_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(lambda: ReplKeyBindingsFactory._rewind_panel_active(screen)),
        )
        def _rewind_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._rewind_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(lambda: ReplKeyBindingsFactory._rewind_panel_active(screen)),
        )
        def _rewind_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._rewind_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)
                and screen._mcp_panel.is_search_active
            ),
        )
        def _mcp_panel_search_down(event) -> None:
            screen._clear_pending_escape()
            screen._mcp_panel.accept_search_selection()
            screen._focus_mcp_panel()
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)
                and not screen._mcp_panel.is_search_active
            ),
        )
        def _mcp_panel_down(event) -> None:
            screen._clear_pending_escape()
            screen._mcp_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)
                and not screen._mcp_panel.is_search_active
            ),
        )
        def _mcp_panel_up(event) -> None:
            screen._clear_pending_escape()
            screen._mcp_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "j",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)
                and not screen._mcp_panel.is_search_active
            ),
        )
        def _mcp_panel_j(event) -> None:
            screen._clear_pending_escape()
            screen._mcp_panel.move(1)
            event.app.invalidate()

        @kb.add(
            "k",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)
                and not screen._mcp_panel.is_search_active
            ),
        )
        def _mcp_panel_k(event) -> None:
            screen._clear_pending_escape()
            screen._mcp_panel.move(-1)
            event.app.invalidate()

        @kb.add(
            "down",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_down(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_lines(1)

        @kb.add(
            "up",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_lines(-1)

        @kb.add(
            "j",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_j(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_lines(1)

        @kb.add(
            "k",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_k(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_lines(-1)

        @kb.add(
            "c-m",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._collapsed_footer_active(screen)),
        )
        def _collapsed_task_footer_enter(event) -> None:
            screen._clear_pending_escape()
            if screen._handle_footer_main_click():
                event.app.invalidate()

        @kb.add(
            "c-n",
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and screen._state.footer_selection == "none"
                and screen._collapsed_task_pill_available()
                and not screen._composer_completion_active()
                and not screen._can_history_forward()
                and not screen._state.overlay.visible
                and not screen._state.search.open
            ),
        )
        def _composer_ctrl_n_footer(event) -> None:
            screen._clear_pending_escape()
            if screen._select_first_footer_item():
                event.app.invalidate()

        @kb.add(
            "c-n",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_ctrl_n(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_lines(1)

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._btw_panel_active(screen)),
        )
        def _btw_panel_space(event) -> None:
            screen._clear_pending_escape()
            if screen._prompt_local_config_panel_space():
                event.app.invalidate()

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._config_panel_active(screen)),
        )
        def _config_panel_space(event) -> None:
            screen._clear_pending_escape()
            if screen._config_panel.is_search_active:
                screen._config_panel.search_input(" ")
            elif screen._config_panel.view == "language":
                screen._config_panel.language_input(" ")
            elif screen._config_panel.view == "list":
                screen._config_panel.activate()
            event.app.invalidate()

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._provider_panel_active(screen)),
        )
        def _provider_panel_space(event) -> None:
            screen._clear_pending_escape()
            if screen._provider_panel.is_search_active:
                screen._provider_panel.search_input(" ")
                event.app.invalidate()
                return
            if screen._provider_panel.is_provider_edit_open:
                screen._provider_panel.provider_edit_space()
                event.app.invalidate()
                return
            if screen._provider_panel.is_custom_provider_open:
                screen._provider_panel.custom_provider_space()
                event.app.invalidate()
                return
            if screen._provider_panel.is_model_features_open:
                async def _activate_provider_panel_space() -> None:
                    await screen._provider_panel.activate_selected()
                    screen._focus_provider_panel()
                    screen._invalidate()

                screen._submit_task = asyncio.create_task(_activate_provider_panel_space())
                event.app.invalidate()
                return

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._mcp_panel_active(screen)),
        )
        def _mcp_panel_space(event) -> None:
            screen._clear_pending_escape()
            if screen._mcp_panel.is_search_active:
                screen._mcp_panel.search_input(" ")
                event.app.invalidate()

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_space(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_page(1)

        @kb.add(
            "b",
            filter=Condition(lambda: ReplKeyBindingsFactory._transcript_surface_active(screen)),
        )
        def _transcript_b(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_transcript_page(-1)

        @kb.add(
            "down",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_down(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_lines(1)

        @kb.add(
            "up",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_up(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_lines(-1)

        @kb.add(
            "j",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_j(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_lines(1)

        @kb.add(
            "k",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_k(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_lines(-1)

        @kb.add(
            "c-n",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_ctrl_n(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_lines(1)

        @kb.add(
            "space",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_space(event) -> None:
            screen._clear_pending_escape()
            if screen._sidebar_viewer_active():
                if screen._clear_sidebar_selection():
                    event.app.invalidate()
                return
            screen._scroll_sidebar_page(1)

        @kb.add(
            "left",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_left(event) -> None:
            screen._clear_pending_escape()
            if screen._sidebar_viewer_active():
                if screen._clear_sidebar_selection():
                    event.app.invalidate()
                return
            if screen._task_panel_visible():
                screen._toggle_sidebar()
                event.app.invalidate()
                return

        @kb.add(
            "left",
            filter=Condition(lambda: ReplKeyBindingsFactory._tasks_panel_active(screen)),
        )
        def _tasks_panel_left(event) -> None:
            screen._clear_pending_escape()
            if screen._go_back_tasks_panel():
                event.app.invalidate()
                return

        @kb.add(
            "x",
            filter=Condition(
                lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)
                and ReplKeyBindingsFactory._sidebar_running_item_available(screen)
            ),
        )
        def _sidebar_stop_item(event) -> None:
            screen._clear_pending_escape()
            async def _stop_sidebar_item_task() -> None:
                await screen._stop_current_sidebar_item()

            screen._submit_task = asyncio.create_task(_stop_sidebar_item_task())
            event.app.invalidate()

        @kb.add(
            "b",
            filter=Condition(lambda: ReplKeyBindingsFactory._sidebar_surface_active(screen)),
        )
        def _sidebar_b(event) -> None:
            screen._clear_pending_escape()
            screen._scroll_sidebar_page(-1)

        @kb.add(
            "c",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_copy(event) -> None:
            screen._clear_pending_escape()
            if screen._copy_message_actions_text():
                event.app.invalidate()

        @kb.add(
            "p",
            filter=Condition(lambda: screen._message_actions_active()),
        )
        def _message_actions_copy_primary(event) -> None:
            screen._clear_pending_escape()
            if screen._copy_message_actions_primary():
                event.app.invalidate()

        @kb.add("enter")
        def _submit(event) -> None:
            screen._clear_pending_escape()
            if screen._message_actions_active():
                if screen._activate_message_actions_enter():
                    event.app.invalidate()
                return
            if screen._prompt_question_panel is not None:
                if screen._dispatch_prompt_question_key(UiKeyEvent.ENTER):
                    event.app.invalidate()
                return
            if ReplKeyBindingsFactory._btw_panel_active(screen):
                if screen._btw_panel.is_answered:
                    if screen._dismiss_btw_panel():
                        event.app.invalidate()
                return
            if ReplKeyBindingsFactory._config_panel_active(screen):
                if screen._config_panel.is_search_active:
                    screen._config_panel.accept_search_selection()
                elif screen._config_panel.view == "model":
                    screen._config_panel.model_confirm()
                elif screen._config_panel.view == "language":
                    screen._config_panel.language_confirm()
                else:
                    screen._config_panel.activate()
                screen._focus_config_panel()
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._provider_panel_active(screen):
                if screen._provider_panel.is_search_active:
                    screen._provider_panel.accept_search_selection()
                    screen._focus_provider_panel()
                    event.app.invalidate()
                    return

                async def _activate_provider_panel() -> None:
                    await screen._provider_panel.activate_selected()
                    screen._focus_provider_panel()
                    screen._invalidate()

                screen._submit_task = asyncio.create_task(_activate_provider_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._resume_panel_active(screen):
                if screen._resume_panel.is_search_active:
                    screen._resume_panel.accept_search_selection()
                    screen._focus_resume_panel()
                    event.app.invalidate()
                    return

                async def _activate_resume_panel() -> None:
                    await screen._activate_prompt_local_config_panel()

                screen._submit_task = asyncio.create_task(_activate_resume_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._rewind_panel_active(screen):
                async def _activate_rewind_panel() -> None:
                    await screen._activate_prompt_local_config_panel()

                screen._submit_task = asyncio.create_task(_activate_rewind_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._tasks_panel_active(screen):
                async def _activate_tasks_panel() -> None:
                    await screen._activate_prompt_local_config_panel()

                screen._submit_task = asyncio.create_task(_activate_tasks_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._mcp_panel_active(screen):
                if screen._mcp_panel.is_search_active:
                    screen._mcp_panel.accept_search_selection()
                    screen._focus_mcp_panel()
                    event.app.invalidate()
                    return

                async def _activate_mcp_panel() -> None:
                    await screen._mcp_panel.activate_selected()
                    screen._focus_mcp_panel()
                    screen._invalidate()

                screen._submit_task = asyncio.create_task(_activate_mcp_panel())
                event.app.invalidate()
                return
            if ReplKeyBindingsFactory._teams_panel_active(screen):
                async def _activate_teams_panel() -> None:
                    await screen._activate_prompt_local_config_panel()

                screen._submit_task = asyncio.create_task(_activate_teams_panel())
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "command_palette":
                choice = screen._selected_overlay_value()
                if choice and not choice.startswith("... "):
                    if choice.startswith("__screen__:"):
                        route_name = choice.split(":", 1)[1]
                        if route_name == "doctor":
                            screen._pending_route = ScreenRoute.doctor()
                        elif route_name == "resume":
                            async def _open_resume_from_palette() -> None:
                                screen._close_overlay()
                                await screen._open_resume_panel()

                            screen._submit_task = asyncio.create_task(_open_resume_from_palette())
                            event.app.invalidate()
                            return
                        event.app.exit()
                        return
                    screen._submit_task = asyncio.create_task(
                        screen._submit_text(
                            UserInput(
                                mode=PromptMode.AGENT,
                                command=choice,
                                status=PromptStatus.DEFAULT,
                            )
                        )
                    )
                screen._close_overlay()
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "model_picker":
                if screen._prompt_local_model_picker_search_active():
                    screen._prompt_local_model_picker_accept_search()
                    screen._focus_overlay_picker()
                    event.app.invalidate()
                    return
                async def _apply_model_picker() -> None:
                    await screen._apply_model_picker_selection()

                screen._submit_task = asyncio.create_task(_apply_model_picker())
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "theme_picker":
                async def _apply_theme_picker() -> None:
                    await screen._apply_theme_picker_selection()

                screen._submit_task = asyncio.create_task(_apply_theme_picker())
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "rewind_mode":
                rewind_choice = screen._rewind_pending_choice
                rewind_action = screen._selected_overlay_value()
                if rewind_choice is None or rewind_action is None:
                    screen._close_overlay()
                    event.app.invalidate()
                    return
                if rewind_action == "cancel":
                    screen._close_overlay()
                    event.app.invalidate()
                    return
                async def _apply_rewind_mode() -> None:
                    await screen._apply_rewind_selection(
                        RewindRequest(
                            choice=rewind_choice,
                            mode=cast(RewindMode, rewind_action),
                        )
                    )

                screen._submit_task = asyncio.create_task(
                    _apply_rewind_mode()
                )
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
                screen._execute_history_search_selection()
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "permission":
                choice = screen._selected_overlay_value()
                if choice in {"once", "always", "reject"}:
                    screen._submit_task = asyncio.create_task(
                        screen._reply_permission(
                            cast(Reply, choice),
                            message=screen._permission_dialog_feedback(cast(Reply, choice)),
                        )
                    )
                event.app.invalidate()
                return
            if screen._state.overlay.visible and screen._state.overlay.kind == "question":
                screen._submit_task = asyncio.create_task(
                    screen._reply_question(screen._state.overlay.selected_index)
                )
                event.app.invalidate()
                return
            if screen._state.overlay.visible:
                screen._close_overlay()
                event.app.invalidate()
                return
            if screen._prompt_local_config_panel_interaction_active():
                async def _activate_panel() -> None:
                    await screen._activate_prompt_local_config_panel()

                screen._submit_task = asyncio.create_task(_activate_panel())
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._palette_field.control:
                screen._focus_composer()
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._search_field.control:
                if screen._state.search.match_count <= 0:
                    screen._close_search(clear_query=True)
                else:
                    screen._close_search(clear_query=False)
                event.app.invalidate()
                return
            if event.app.layout.current_control is screen._sidebar_control:
                if screen._sidebar_viewer_active():
                    if screen._clear_sidebar_selection():
                        event.app.invalidate()
                    return
                current_session_id = (screen._backend.session_id or "").strip()
                selected_item = screen._current_selected_sidebar_item()
                if (
                        selected_item is not None
                        and TaskSidebarFormatter._is_synthetic_leader(selected_item)
                        and selected_item.session_id.strip()
                        and selected_item.session_id.strip() != current_session_id
                        and teammate_manager.get_teammate(current_session_id) is not None
                ):
                    async def _switch_selected_sidebar_teammate() -> None:
                        if await screen._switch_to_selected_teammate_session():
                            return
                        if screen._activate_sidebar_selection():
                            event.app.invalidate()

                    screen._submit_task = asyncio.create_task(_switch_selected_sidebar_teammate())
                    event.app.invalidate()
                    return
                if screen._activate_sidebar_selection():
                    event.app.invalidate()
                return
            if screen._teammate_tree_selecting():
                async def _confirm_teammate_tree() -> None:
                    await screen._confirm_teammate_tree_selection()

                screen._submit_task = asyncio.create_task(_confirm_teammate_tree())
                event.app.invalidate()
                return
            if (
                ReplKeyBindingsFactory._collapsed_task_footer_active(screen)
            ):
                if screen._open_collapsed_task_pill():
                    event.app.invalidate()
                return
            if event.app.layout.current_control is screen._composer.control:
                if screen._state.screen_mode != "prompt":
                    return
                if screen._state.composer.suggestions and not screen._exact_root_slash_match():
                    suggestion_index = max(screen._state.composer.selected_suggestion_index, 0)
                    suggestion_kind = (
                        screen._state.composer.suggestions[suggestion_index].kind
                        if screen._state.composer.suggestions
                        else "generic"
                    )
                    accepted = screen._accept_composer_completion()
                    if accepted:
                        screen._sync_composer_suggestions()
                        screen._refresh_inline_footer_hint()
                        event.app.invalidate()
                        if suggestion_kind != "command":
                            return
            text = event.current_buffer.text.strip()
            if screen._submit_task is not None and not screen._submit_task.done():
                return
            if (
                screen._active_turn_task is not None
                and not screen._active_turn_task.done()
                and not screen._state.busy
            ):
                return
            if not screen._can_submit_current_input(text):
                return
            payload = screen._build_submit_user_input(text)
            event.current_buffer.set_document(Document(""), bypass_readonly=True)
            screen._reset_prompt_mode_after_submit()
            submit_task = asyncio.create_task(screen._submit_text(payload))
            if screen._active_turn_task is not None and not screen._active_turn_task.done():
                screen._submit_task = submit_task
            else:
                screen._active_turn_task = submit_task
            event.app.invalidate()

        @kb.add(
            "f",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._teammate_tree_selecting()
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _teammate_tree_foreground(event) -> None:
            screen._clear_pending_escape()

            async def _foreground_teammate_tree() -> None:
                await screen._foreground_selected_teammate_tree_item()

            screen._submit_task = asyncio.create_task(_foreground_teammate_tree())
            event.app.invalidate()

        @kb.add(
            "k",
            eager=True,
            filter=Condition(
                lambda: screen._state.screen_mode == "prompt"
                and screen._teammate_tree_selecting()
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _teammate_tree_kill(event) -> None:
            screen._clear_pending_escape()

            async def _kill_teammate_tree() -> None:
                await screen._kill_selected_teammate_tree_item()

            screen._submit_task = asyncio.create_task(_kill_teammate_tree())
            event.app.invalidate()

        @kb.add(
            "tab",
            eager=True,
            filter=Condition(lambda: screen._state.overlay.visible and screen._state.overlay.kind == "permission"),
        )
        @kb.add(
            "c-i",
            eager=True,
            filter=Condition(lambda: screen._state.overlay.visible and screen._state.overlay.kind == "permission"),
        )
        def _permission_tab(event) -> None:
            screen._clear_pending_escape()
            if screen._permission_dialog_toggle_input_mode():
                event.app.invalidate()

        @kb.add(
            "c-v",
            eager=True,
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and screen._state.screen_mode == "prompt"
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _composer_paste(event) -> None:
            screen._clear_pending_escape()
            if screen._paste_clipboard_into_composer(
                buffer=event.current_buffer,
                clipboard_data=event.app.clipboard.get_data(),
            ):
                screen._refresh_inline_footer_hint()
                event.app.invalidate()

        @kb.add(
            Keys.BracketedPaste,
            eager=True,
            filter=Condition(
                lambda: screen._application is not None
                and screen._application.layout.current_control is screen._composer.control
                and screen._state.screen_mode == "prompt"
                and not screen._state.overlay.visible
                and not screen._prompt_local_panel_active()
            ),
        )
        def _composer_bracketed_paste(event) -> None:
            screen._clear_pending_escape()
            if screen._handle_composer_bracketed_paste(
                buffer=event.current_buffer,
                text=event.data or "",
            ):
                screen._refresh_inline_footer_hint()
                event.app.invalidate()

        @kb.add(
            "c-v",
            eager=True,
            filter=Condition(lambda: screen._prompt_local_config_panel_text_input_active()),
        )
        def _prompt_local_config_panel_paste(event) -> None:
            screen._clear_pending_escape()
            clipboard_data = event.app.clipboard.get_data()
            pasted_text = read_clipboard_text()
            if pasted_text is None:
                pasted_text = str(clipboard_data.text or "")
            if screen._prompt_local_config_panel_paste(pasted_text):
                event.app.invalidate()

        @kb.add(
            Keys.BracketedPaste,
            eager=True,
            filter=Condition(lambda: screen._prompt_local_config_panel_text_input_active()),
        )
        def _prompt_local_config_panel_bracketed_paste(event) -> None:
            screen._clear_pending_escape()
            pasted_text = (event.data or "").replace("\r\n", "\n").replace("\r", "\n")
            if screen._prompt_local_config_panel_paste(pasted_text):
                event.app.invalidate()

        @kb.add(
            "backspace",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._permission_input_active(screen)),
        )
        def _permission_backspace(event) -> None:
            screen._clear_pending_escape()
            if screen._permission_dialog_backspace():
                event.app.invalidate()

        @kb.add(
            "space",
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._permission_input_active(screen)),
        )
        def _permission_space(event) -> None:
            screen._clear_pending_escape()
            if screen._permission_dialog_append_text(" "):
                event.app.invalidate()

        @kb.add(
            Keys.Any,
            eager=True,
            filter=Condition(lambda: ReplKeyBindingsFactory._permission_input_active(screen)),
        )
        def _permission_text(event) -> None:
            data = getattr(event, "data", "") or ""
            if not data or len(data) != 1 or not data.isprintable() or data.isspace():
                return
            screen._clear_pending_escape()
            if screen._permission_dialog_append_text(data):
                event.app.invalidate()

        for key, option_index in (("1", 0), ("2", 1), ("3", 2), ("4", 3)):
            @kb.add(
                key,
                filter=Condition(
                    lambda idx=option_index: (
                        screen._prompt_question_panel is not None
                        or (
                            screen._state.overlay.visible
                            and screen._state.overlay.kind == "question"
                            and len(screen._state.overlay.items) > idx
                        )
                    )
                ),
            )
            def _focus_question_option(event, idx: int = option_index) -> None:
                screen._clear_pending_escape()
                if screen._prompt_question_panel is not None:
                    num_map = {
                        0: UiKeyEvent.NUM_1,
                        1: UiKeyEvent.NUM_2,
                        2: UiKeyEvent.NUM_3,
                        3: UiKeyEvent.NUM_4,
                    }
                    if screen._dispatch_prompt_question_key(num_map[idx]):
                        event.app.invalidate()
                    return
                if screen._focus_question_overlay_option(idx):
                    event.app.invalidate()

        return kb

    @staticmethod
    def _secondary_input_focused(screen: ReplScreen) -> bool:
        application = screen._application
        if application is None:
            return False
        current_control = application.layout.current_control
        if screen._prompt_local_model_picker_active() and current_control is screen._overlay_picker_control:
            return True
        return current_control in {
            screen._btw_panel_control,
            screen._config_panel_control,
            screen._search_field.control,
            screen._palette_field.control,
            screen._mcp_panel_control,
            screen._provider_panel_control,
            screen._resume_panel_control,
            screen._rewind_panel_control,
            screen._teams_panel_control,
        }

    @staticmethod
    def _escape_immediate_active(screen: ReplScreen) -> bool:
        return (
            screen._message_actions_active()
            or screen._prompt_question_panel is not None
            or ReplKeyBindingsFactory._btw_panel_active(screen)
            or ReplKeyBindingsFactory._config_panel_active(screen)
            or ReplKeyBindingsFactory._mcp_panel_active(screen)
            or ReplKeyBindingsFactory._provider_panel_active(screen)
            or ReplKeyBindingsFactory._resume_panel_active(screen)
            or ReplKeyBindingsFactory._rewind_panel_active(screen)
            or ReplKeyBindingsFactory._tasks_panel_active(screen)
            or ReplKeyBindingsFactory._teams_panel_active(screen)
        )

    @staticmethod
    def _escape_double_rewind_active(screen: ReplScreen) -> bool:
        _ = screen
        return False

    @staticmethod
    def _handle_escape(screen: ReplScreen, event) -> None:
        if screen._message_actions_active():
            screen._clear_pending_escape()
            if screen._clear_message_actions(collapse_first=True):
                event.app.invalidate()
            return
        if screen._prompt_question_panel is not None:
            screen._clear_pending_escape()
            if screen._dispatch_prompt_question_key(UiKeyEvent.ESCAPE):
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._btw_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_btw_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._config_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_config_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._mcp_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_mcp_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._provider_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_provider_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._resume_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_resume_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._rewind_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_rewind_panel():
                event.app.invalidate()
            return
        if screen._active_prompt_local_config_panel_kind() == "tasks_panel":
            screen._clear_pending_escape()
            if screen._dismiss_tasks_panel():
                event.app.invalidate()
            return
        if ReplKeyBindingsFactory._teams_panel_active(screen):
            screen._clear_pending_escape()
            if screen._dismiss_teams_panel():
                event.app.invalidate()
            return
        if screen._state.overlay.visible and screen._state.overlay.kind == "history_search":
            screen._clear_pending_escape()
            screen._accept_history_search_selection()
            event.app.invalidate()
            return
        if screen._state.overlay.visible:
            screen._clear_pending_escape()
            if screen._schedule_reject_interrupt_overlay():
                event.app.invalidate()
                return
            screen._close_overlay(
                restore_interrupt=screen._state.overlay.kind not in {"permission", "question"}
            )
            event.app.invalidate()
            return
        if screen._state.search.open:
            screen._clear_pending_escape()
            screen._close_search(clear_query=True)
            event.app.invalidate()
            return
        if screen._prompt_local_config_panel_interaction_active():
            screen._clear_pending_escape()
            if (
                screen._dismiss_btw_panel()
                or screen._dismiss_provider_panel()
                or screen._dismiss_resume_panel()
                or screen._dismiss_rewind_panel()
                or screen._dismiss_tasks_panel()
                or screen._dismiss_teams_panel()
                or screen._dismiss_mcp_panel()
                or screen._dismiss_config_panel()
            ):
                event.app.invalidate()
            return
        if screen._state.screen_mode == "transcript":
            should_prime_rewind = (
                screen._has_rewindable_history()
                and not screen._has_clearable_prompt_input(event.current_buffer)
            )
            if should_prime_rewind:
                screen._arm_pending_escape()
                screen._exit_transcript_mode()
                screen._schedule_pending_escape_invalidate()
                return
            else:
                screen._clear_pending_escape()
            screen._exit_transcript_mode()
            event.app.invalidate()
            return
        if (
            event.app.layout.current_control is screen._composer.control
            and screen._teammate_escape_return_available()
        ):
            screen._clear_pending_escape()

            async def _return_to_lead() -> None:
                await screen._switch_to_teammate_parent_session()

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            screen._submit_task = loop.create_task(_return_to_lead())
            event.app.invalidate()
            return
        if screen._exit_teammate_tree_selection():
            screen._clear_pending_escape()
            event.app.invalidate()
            return
        if (
            event.app.layout.current_control is screen._composer.control
            and screen._sidebar_viewer_active()
            and not screen._state.sidebar.visible
        ):
            screen._clear_pending_escape()
            if screen._clear_sidebar_selection():
                event.app.invalidate()
            return
        if (
            ReplKeyBindingsFactory._collapsed_footer_active(screen)
        ):
            screen._clear_pending_escape()
            if screen._clear_footer_selection():
                event.app.invalidate()
            return
        if event.app.layout.current_control is screen._sidebar_control:
            screen._clear_pending_escape()
            if screen._clear_sidebar_selection():
                event.app.invalidate()
                return
            if screen._task_panel_visible():
                screen._toggle_sidebar()
                event.app.invalidate()
                return
            return
        if event.app.layout.current_control is not screen._composer.control:
            screen._clear_pending_escape()
            screen._focus_composer()
            event.app.invalidate()
            return
        if event.current_buffer.complete_state is not None:
            event.current_buffer.cancel_completion()
            screen._sync_composer_suggestions()
            screen._refresh_inline_footer_hint()
            event.app.invalidate()
            return
        if screen._exit_shell_mode_from_cursor_start():
            screen._clear_pending_escape()
            event.app.invalidate()
            return
        if screen._interrupt_active_turn():
            screen._clear_pending_escape()
            event.app.invalidate()
            return
        if (
            screen._has_clearable_prompt_input(event.current_buffer)
            and screen._consume_pending_escape()
        ):
            screen._apply_single_ctrl_c_action(event.current_buffer)
            event.app.invalidate()
            return
        if screen._has_clearable_prompt_input(event.current_buffer):
            screen._arm_pending_escape()
            screen._state.footer_status = "Press Esc again to clear input"
            screen._state.footer_display_mode = "message"
            event.app.invalidate()
            return
        if screen._has_rewindable_history() and screen._consume_pending_escape():
            if screen._schedule_rewind_panel_open():
                event.app.invalidate()
            return
        if screen._has_rewindable_history():
            screen._arm_pending_escape()
            return

    @staticmethod
    def _btw_panel_active(screen: ReplScreen) -> bool:
        return screen._btw_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _config_panel_active(screen: ReplScreen) -> bool:
        return screen._config_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _provider_panel_active(screen: ReplScreen) -> bool:
        return screen._provider_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _resume_panel_active(screen: ReplScreen) -> bool:
        return screen._resume_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _rewind_panel_active(screen: ReplScreen) -> bool:
        return screen._rewind_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _tasks_panel_active(screen: ReplScreen) -> bool:
        return screen._tasks_panel_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _teams_panel_active(screen: ReplScreen) -> bool:
        return screen._teams_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _mcp_panel_active(screen: ReplScreen) -> bool:
        return screen._mcp_panel.is_open and screen._prompt_local_config_panel_interaction_active()

    @staticmethod
    def _search_navigation_active(screen: ReplScreen) -> bool:
        search = screen._state.search
        if not search.query.strip() or search.match_count <= 0:
            return False
        if not search.open and screen._state.screen_mode != "transcript":
            return False
        if screen._state.overlay.visible:
            return False
        application = screen._application
        if application is None:
            return screen._state.screen_mode == "transcript"
        return application.layout.current_control is not screen._search_field.control

    @staticmethod
    def _overlay_selection_active(screen: ReplScreen) -> bool:
        if not screen._state.overlay.visible or not screen._state.overlay.items:
            return False
        return screen._state.overlay.kind != "history_search"

    @staticmethod
    def _ctrl_p_active(screen: ReplScreen) -> bool:
        application = screen._application
        if ReplKeyBindingsFactory._overlay_selection_active(screen):
            return True
        if ReplKeyBindingsFactory._transcript_surface_active(screen):
            return True
        if ReplKeyBindingsFactory._sidebar_surface_active(screen):
            return True
        if application is None:
            return False
        return (
            ReplKeyBindingsFactory._collapsed_footer_active(screen)
        )

    @staticmethod
    def _ctrl_f_active(screen: ReplScreen) -> bool:
        return (
            ReplKeyBindingsFactory._transcript_surface_active(screen)
            or ReplKeyBindingsFactory._sidebar_surface_active(screen)
        )

    @staticmethod
    def _transcript_exit_active(screen: ReplScreen) -> bool:
        return (
            screen._state.screen_mode == "transcript"
            and
            not screen._state.search.open
            and ReplKeyBindingsFactory._transcript_surface_active(screen)
        )

    @staticmethod
    def _transcript_surface_active(screen: ReplScreen) -> bool:
        application = screen._application
        if application is None or screen._state.overlay.visible or screen._state.search.open:
            return False
        return application.layout.current_control is screen._transcript_control

    @staticmethod
    def _sidebar_surface_active(screen: ReplScreen) -> bool:
        application = screen._application
        if application is None or screen._state.overlay.visible or screen._state.search.open:
            return False
        return (
            application.layout.current_control is screen._sidebar_control
            or (
                screen._state.sidebar.visible
                and screen._state.focus_label == "sidebar"
            )
        )
