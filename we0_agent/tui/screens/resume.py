from __future__ import annotations

from datetime import datetime
import shutil
from typing import cast

from prompt_toolkit.filters import Condition
from prompt_toolkit.keys import Keys
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import HSplit, VSplit, Window
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from rich.text import Text

from we0_agent.common.domain.entities.bus_message import SessionInfo, SessionSummary
from we0_agent.core.project.bootstrap import instance_bootstrap_foreground
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db
from we0_agent.tui.components.standalone import StandaloneChrome, StandaloneStyleFactory
from we0_agent.tui.fullscreen import (
    FullscreenCapabilityResolver,
    PromptToolkitOutputFactory,
    SmoothResizeApplication,
)
from we0_agent.tui.console import console
from we0_agent.tui.panel_search import PanelSearchRenderer, PanelSearchState, SEARCH_BOX_LINE_COUNT
from we0_agent.tui.prompt_local_panel import PromptLocalPanelLine
from we0_agent.tui.screen import TuiScreen
from we0_agent.tui.screens.repl import ReplScreen
from we0_agent.tui.theme import TuiThemeCatalog


class ResumeConversationScreen(TuiScreen):
    name = "resume"

    def __init__(self, *, session_id: str | None = None) -> None:
        self._preset_session_id = session_id
        self._selected_session_id: str | None = None
        self._exited_session_id: str | None = None
        self._cursor = 0
        self._search = PanelSearchState()

    async def run(self) -> None:
        if self._preset_session_id:
            repl = ReplScreen(session_id=self._preset_session_id, load_history=True)
            await repl.run()
            self._exited_session_id = repl.exited_session_id
            return

        await storage_db.init()
        await instance_bootstrap_foreground()
        sessions = await Session.list()
        if not sessions:
            console.print(Text("No sessions available to resume.", style=TuiThemeCatalog.palette().warning))
            return
        capability = FullscreenCapabilityResolver.resolve()
        kb = self._build_key_bindings(sessions)

        list_control = FormattedTextControl(
            lambda: self._render_session_list_panel(self._filter_sessions(sessions)),
            focusable=True,
            show_cursor=False,
        )

        list_panel = StandaloneChrome.build_panel(
            title=lambda: self._render_list_panel_title(sessions),
            body=HSplit(
                [
                    self._build_search_box_window(),
                    Window(
                        content=list_control,
                        wrap_lines=False,
                        always_hide_cursor=True,
                        right_margins=[ScrollbarMargin(display_arrows=False)],
                        style="class:panel",
                    ),
                ],
                style="class:panel",
            ),
            style="class:panel",
        )
        preview_panel = StandaloneChrome.build_panel(
            title=lambda: [("class:subheader", " Preview ")],
            body=Window(
                content=FormattedTextControl(
                    lambda: self._render_selected_session_preview(self._filter_sessions(sessions))
                ),
                wrap_lines=True,
                always_hide_cursor=True,
                right_margins=[ScrollbarMargin(display_arrows=False)],
                style="class:panel.alt",
            ),
            style="class:panel.alt",
        )
        toolbar = Window(
            content=FormattedTextControl(lambda: self._render_toolbar_title(sessions)),
            dont_extend_height=True,
            width=Dimension(weight=1),
            style="class:panel",
        )
        body = HSplit(
            [
                Window(height=1, char=" ", style="class:panel"),
                toolbar,
                StandaloneChrome.divider(),
                VSplit(
                    [
                        list_panel,
                        Window(width=1, char="│", style="class:standalone.divider.vertical"),
                        preview_panel,
                    ],
                    padding=1,
                    style="class:panel",
                ),
            ],
            style="class:panel",
        )
        app = SmoothResizeApplication(
            key_bindings=kb,
            full_screen=True,
            mouse_support=capability.mouse_tracking_enabled,
            min_redraw_interval=capability.min_redraw_interval,
            layout=Layout(
                StandaloneChrome.build_shell(
                    title="Resume Conversation",
                    meta="",
                    focus_label="",
                    body=body,
                    footer=lambda: self._render_footer(self._filter_sessions(sessions)),
                ),
                focused_element=list_control,
            ),
            style=StandaloneStyleFactory.build(),
            output=PromptToolkitOutputFactory.create(capability),
        )
        app.preserve_alternate_screen_on_exit(True)
        selected = await app.run_async()
        self._selected_session_id = selected
        if selected:
            repl = ReplScreen(session_id=selected, load_history=True)
            await repl.run()
            self._exited_session_id = repl.exited_session_id

    def _build_search_box_window(self) -> Window:
        return Window(
            content=FormattedTextControl(
                self._render_search_box,
                focusable=False,
                show_cursor=False,
            ),
            height=SEARCH_BOX_LINE_COUNT,
            dont_extend_height=True,
            wrap_lines=False,
            always_hide_cursor=True,
            style="class:panel",
        )

    def _build_key_bindings(self, sessions: list[SessionInfo]) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("up")
        def _up(event) -> None:
            filtered = self._filter_sessions(sessions)
            self._cursor = max(0, self._cursor - 1)
            if filtered:
                self._cursor = min(self._cursor, len(filtered) - 1)
            event.app.invalidate()

        @kb.add("down", filter=Condition(lambda: self._search.active), eager=True)
        def _handoff_search_down(event) -> None:
            self._handoff_search_to_list(sessions)
            event.app.invalidate()

        @kb.add("enter", filter=Condition(lambda: self._search.active), eager=True)
        def _handoff_search_enter(event) -> None:
            self._handoff_search_to_list(sessions)
            event.app.invalidate()

        @kb.add("down")
        def _down(event) -> None:
            filtered = self._filter_sessions(sessions)
            if not filtered:
                return
            self._cursor = min(len(filtered) - 1, self._cursor + 1)
            event.app.invalidate()

        @kb.add("enter")
        def _select(event) -> None:
            filtered = self._filter_sessions(sessions)
            if not filtered:
                return
            event.app.exit(result=filtered[self._cursor].id)

        @kb.add("/", filter=Condition(lambda: not self._search.active))
        def _focus_search(event) -> None:
            self._search.activate()
            event.app.invalidate()

        @kb.add("escape")
        def _escape(event) -> None:
            if self._clear_search():
                self._sync_filtered_cursor(sessions)
                event.app.invalidate()
                return
            event.app.exit(result=None)

        @kb.add("c-c")
        def _exit(event) -> None:
            event.app.exit(result=None)

        @kb.add("backspace", filter=Condition(lambda: self._search.active), eager=True)
        @kb.add("c-h", filter=Condition(lambda: self._search.active), eager=True)
        def _search_backspace(event) -> None:
            if self._search.query:
                self._search.backspace()
                self._sync_filtered_cursor(sessions)
            event.app.invalidate()

        @kb.add(Keys.Any, filter=Condition(lambda: self._search.active), eager=True)
        def _search_input(event) -> None:
            data = event.data
            if not data or any(ord(char) < 32 for char in data):
                return
            self._search.input(data)
            self._sync_filtered_cursor(sessions)
            event.app.invalidate()

        return kb

    @property
    def exited_session_id(self) -> str | None:
        return self._exited_session_id

    @property
    def selected_session_id(self) -> str | None:
        return self._selected_session_id

    @property
    def query(self) -> str:
        return self._search.query

    def _render_toolbar_title(self, sessions: list[SessionInfo]) -> list[tuple[str, str]]:
        filtered = self._filter_sessions(sessions)
        current = min(self._cursor + 1, len(filtered)) if filtered else 0
        return [
            ("class:standalone.meta", f" {current}/{len(filtered)} visible "),
        ]

    def _render_list_panel_title(self, sessions: list[SessionInfo]) -> list[tuple[str, str]]:
        filtered = self._filter_sessions(sessions)
        return [
            ("class:subheader", " Conversations "),
            ("class:standalone.meta", f" {len(filtered)} shown "),
        ]

    def _render_footer(self, sessions: list[SessionInfo]) -> list[tuple[str, str]]:
        current = min(self._cursor + 1, len(sessions)) if sessions else 0
        return [
            ("class:footer.badge.mode", " RESUME "),
            ("class:footer.text", " ↑↓ navigate  Enter resume  / search  Esc cancel "),
            ("class:footer.meta", f" {current}/{len(sessions)} "),
        ]

    def _render_session_rows(self, sessions: list[SessionInfo]) -> list[tuple[str, str]]:
        start_index, visible_sessions = self._visible_session_window(sessions)
        if not sessions:
            if self.query.strip():
                return [("class:standalone.empty", " No conversations match the current filter.")]
            return [("class:standalone.empty", " No sessions available.")]

        rows: list[tuple[str, str]] = []
        for offset, item in enumerate(visible_sessions):
            index = start_index + offset
            selected = index == self._cursor
            marker_style = (
                "class:resume.row.marker.selected" if selected else "class:resume.row.marker"
            )
            title_style = (
                "class:resume.row.title.selected" if selected else "class:resume.row.title"
            )
            meta_style = (
                "class:resume.row.meta.selected" if selected else "class:resume.row.meta"
            )
            title = Session.display_label(
                name=item.name,
                title=item.title,
                session_id=item.id,
            )
            updated = self._format_timestamp(item.time.updated)
            summary_label = self._summary_label(item.summary)
            rows.extend([
                (marker_style, f" {'›' if selected else ' '} "),
                (title_style, title),
                ("", "\n"),
                ("", "   "),
                (meta_style, f"{updated}  ·  {item.id}"),
            ])
            if summary_label:
                rows.extend([
                    ("", "\n"),
                    ("", "   "),
                    (meta_style, summary_label),
                ])
            if offset != len(visible_sessions) - 1:
                rows.extend([("", "\n"), ("", "\n")])
        return rows

    def _render_session_list_panel(self, sessions: list[SessionInfo]) -> list[tuple[str, str]]:
        rendered = self._render_session_rows(sessions)
        if rendered:
            return rendered
        return [("class:standalone.empty", " No sessions available.")]

    def _render_search_box(self) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        PanelSearchRenderer.append_search_box(
            lines,
            width=self._list_panel_width(),
            state=self._search,
            placeholder="conversations",
        )
        fragments: list[tuple[str, str]] = []
        for index, entry in enumerate(lines):
            if isinstance(entry, list):
                fragments.extend(entry)
            elif (
                isinstance(entry, tuple)
                and len(entry) == 2
                and isinstance(entry[0], str)
                and isinstance(entry[1], str)
            ):
                fragments.append(cast(tuple[str, str], entry))
            else:
                fragments.extend(cast(tuple[tuple[str, str], ...], entry))
            if index != len(lines) - 1:
                fragments.append(("", "\n"))
        return FormattedText(fragments)

    def _filter_sessions(self, sessions: list[SessionInfo]) -> list[SessionInfo]:
        if not self._search.has_query:
            return sessions
        filtered: list[SessionInfo] = []
        for item in sessions:
            if self._search.matches(
                item.name,
                item.title,
                item.id,
                item.directory,
            ):
                filtered.append(item)
        return filtered

    def _sync_filtered_cursor(self, sessions: list[SessionInfo]) -> None:
        filtered = self._filter_sessions(sessions)
        if not filtered:
            self._cursor = 0
            return
        self._cursor = min(self._cursor, len(filtered) - 1)

    def _clear_search(self) -> bool:
        if self._search.has_query:
            self._search.clear()
            return True
        if self._search.active:
            self._search.deactivate()
            return True
        return False

    def _handoff_search_to_list(self, sessions: list[SessionInfo]) -> None:
        if self._search.active:
            self._search.deactivate()
        self._sync_filtered_cursor(sessions)

    def _render_selected_session_preview(
            self,
            sessions: list[SessionInfo],
    ) -> list[tuple[str, str]]:
        if not sessions:
            return [
                ("class:standalone.empty", " Pick a session from the left to inspect it here."),
            ]
        item = sessions[min(max(self._cursor, 0), len(sessions) - 1)]
        permission_count = self._permission_count(item)
        summary_label = self._summary_label(item.summary) or "No file summary recorded"
        created_label = self._format_timestamp(item.time.created)
        updated_label = self._format_timestamp(item.time.updated)
        rows: list[tuple[str, str]] = [
            ("class:resume.preview.title", f" {Session.display_label(name=item.name, title=item.title, session_id=item.id)}"),
            ("", "\n"),
            ("class:resume.preview.meta", f" {updated_label}"),
            ("", "\n"),
            ("", "\n"),
            ("class:resume.preview.key", " id: "),
            ("class:resume.preview.value", item.id),
            ("", "\n"),
        ]
        if item.name:
            rows.extend([
                ("class:resume.preview.key", " name: "),
                ("class:resume.preview.value", item.name),
                ("", "\n"),
            ])
        rows.extend([
            ("class:resume.preview.key", " directory: "),
            ("class:resume.preview.value", item.directory),
            ("", "\n"),
            ("class:resume.preview.key", " created: "),
            ("class:resume.preview.value", created_label),
            ("", "\n"),
            ("class:resume.preview.key", " updated: "),
            ("class:resume.preview.value", updated_label),
            ("", "\n"),
            ("class:resume.preview.key", " version: "),
            ("class:resume.preview.value", item.version),
            ("", "\n"),
            ("class:resume.preview.key", " permissions: "),
            ("class:resume.preview.value", f"{permission_count} explicit rule(s)"),
            ("", "\n"),
            ("class:resume.preview.key", " summary: "),
            ("class:resume.preview.accent", summary_label),
        ])
        if item.parent_id:
            rows.extend([
                ("", "\n"),
                ("class:resume.preview.key", " parent: "),
                ("class:resume.preview.value", item.parent_id),
            ])
        if item.time.archived is not None:
            rows.extend([
                ("", "\n"),
                ("class:resume.preview.key", " archived: "),
                ("class:resume.preview.value", self._format_timestamp(item.time.archived)),
            ])
        rows.extend([
            ("", "\n"),
            ("", "\n"),
            ("class:resume.preview.meta", " Press Enter to restore this conversation into the REPL."),
        ])
        return rows

    def _render_selected_session_detail(self, sessions: list[SessionInfo]) -> str:
        return "".join(text for _style, text in self._render_selected_session_preview(sessions))

    def _visible_session_window(
            self,
            sessions: list[SessionInfo],
    ) -> tuple[int, list[SessionInfo]]:
        if not sessions:
            return 0, []
        cursor = min(max(self._cursor, 0), len(sessions) - 1)
        start_index = cursor
        end_index = cursor + 1
        available_lines = self._list_body_available_lines()

        while True:
            expanded = False
            if (
                start_index > 0
                and self._session_window_line_count(sessions, start_index - 1, end_index) <= available_lines
            ):
                start_index -= 1
                expanded = True
            if (
                end_index < len(sessions)
                and self._session_window_line_count(sessions, start_index, end_index + 1) <= available_lines
            ):
                end_index += 1
                expanded = True
            if not expanded:
                break

        return start_index, sessions[start_index:end_index]

    @staticmethod
    def _list_body_available_lines() -> int:
        terminal_rows = shutil.get_terminal_size((120, 40)).lines
        # Shell header + footer, body spacer, toolbar, divider, panel title, search box.
        chrome_lines = 9
        return max(terminal_rows - chrome_lines, 1)

    def _session_window_line_count(
            self,
            sessions: list[SessionInfo],
            start_index: int,
            end_index: int,
    ) -> int:
        total = 0
        for index in range(start_index, end_index):
            item = sessions[index]
            total += 2  # title + timestamp/session id
            if self._summary_label(item.summary):
                total += 1
            if index != end_index - 1:
                total += 1  # blank separator row
        return total

    @staticmethod
    def _list_panel_width() -> int:
        columns = shutil.get_terminal_size((120, 40)).columns
        return max((columns // 2) - 8, 24)

    @staticmethod
    def _summary_label(summary: SessionSummary | None) -> str | None:
        if summary is None:
            return None
        return f"+{summary.additions}  -{summary.deletions}  ·  {summary.files} file(s)"

    @staticmethod
    def _permission_count(session: SessionInfo) -> int:
        if isinstance(session.permission, list):
            return len(session.permission)
        return 0

    @staticmethod
    def _format_timestamp(value: float | int | None) -> str:
        if not value:
            return "unknown"
        try:
            return datetime.fromtimestamp(float(value) / 1000).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return "unknown"
