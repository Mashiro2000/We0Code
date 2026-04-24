from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from typing import Callable

from prompt_toolkit.formatted_text import FormattedText
from sqlalchemy import select
from sqlmodel import col

from we0_agent.common.domain.entities.bus_message import SessionInfo, SessionTime
from we0_agent.core.project.instance import Instance
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.db import get_session
from we0_agent.core.storage.schema import SessionRow
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.panel_search import PanelSearchRenderer, PanelSearchState
from we0_agent.tui.prompt_local_panel import (
    PromptLocalInputFrameRenderer,
    PromptLocalPanelFormatter,
    PromptLocalPanelLine,
    PromptLocalPanelSpec,
)
from we0_agent.tui.theme_tokens import style as themed_style
from we0_agent.tui.viewport_lines import FixedWindowViewport


@dataclass(slots=True)
class ResumePanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class ResumePanelSnapshot:
    sessions: tuple[SessionInfo, ...] = ()
    error: str | None = None

    @property
    def total_count(self) -> int:
        return len(self.sessions)


class ResumePanelSessionLoader:
    @staticmethod
    def _include_row(row: SessionRow) -> bool:
        return not str(row.parent_id or "").strip()

    @staticmethod
    async def load(directory: str | None) -> tuple[SessionInfo, ...]:
        if directory:
            return await Instance.provide(
                directory,
                lambda: ResumePanelSessionLoader._load_rows(directory),
                init=storage_db.init,
            )
        return await ResumePanelSessionLoader._load_rows(None)

    @staticmethod
    async def _load_rows(directory: str | None) -> tuple[SessionInfo, ...]:
        async for db in get_session():
            stmt = select(SessionRow)
            if directory is not None:
                stmt = stmt.where(col(SessionRow.directory) == directory)
            result = await db.execute(
                stmt.order_by(
                    col(SessionRow.time_updated).desc(),
                    col(SessionRow.time_created).desc(),
                    col(SessionRow.id).desc(),
                )
            )
            rows = result.scalars().all()
            return tuple(
                ResumePanelSessionLoader._to_session_info(row)
                for row in rows
                if ResumePanelSessionLoader._include_row(row)
            )
        return ()

    @staticmethod
    def _to_session_info(row: SessionRow) -> SessionInfo:
        return SessionInfo(
            id=row.id,
            slug=row.slug,
            project_id=row.project_id,
            directory=row.directory,
            parent_id=row.parent_id,
            title=row.title,
            version=row.version,
            time=SessionTime(
                created=float(row.time_created or 0),
                updated=float(row.time_updated or 0),
                compacting=float(row.time_compacting) if row.time_compacting is not None else None,
                archived=float(row.time_archived) if row.time_archived is not None else None,
            ),
            summary=None,
            permission=None,
            revert=None,
        )


class ResumePanel:
    _MAX_RENDERED_SESSIONS = 3

    def __init__(
        self,
        controller: ResumePanelController,
        *,
        current_directory: str | None,
        notify: Callable[[str], None],
        input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._current_directory = current_directory
        self._notify = notify
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._snapshot = ResumePanelSnapshot()
        self._list_search = PanelSearchState()
        self._selected_index = 0
        self._window_start = 0

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def is_searchable(self) -> bool:
        return True

    @property
    def is_search_active(self) -> bool:
        return self._list_search.active

    @property
    def search_query(self) -> str:
        return self._list_search.query

    @property
    def selected_session_id(self) -> str | None:
        item = self.current_item()
        return item.id if item is not None else None

    def open(self, initial_query: str = "") -> None:
        self._controller.open()
        self._list_search.reset()
        if initial_query.strip():
            self._list_search.query = initial_query.strip()
        self._selected_index = 0
        self._window_start = 0

    def close(self) -> None:
        self._controller.close()
        self._list_search.reset()
        self._selected_index = 0
        self._window_start = 0

    async def refresh(self) -> bool:
        previous_snapshot = self._snapshot
        try:
            sessions = await ResumePanelSessionLoader.load(self._current_directory)
            self._snapshot = ResumePanelSnapshot(sessions=sessions)
        except Exception as exc:
            self._snapshot = ResumePanelSnapshot(error=str(exc))
            self._notify(f"Failed to load sessions: {exc}")
        self._ensure_selection()
        return self._snapshot != previous_snapshot

    def move(self, delta: int) -> None:
        items = self._visible_sessions()
        if not items:
            return
        self._selected_index = max(0, min(len(items) - 1, self._selected_index + delta))
        self._window_start = FixedWindowViewport.next_start(
            total_items=len(items),
            focus_index=self._selected_index,
            current_start=self._window_start,
            max_visible=self._MAX_RENDERED_SESSIONS,
        )

    def start_search(self) -> None:
        self._list_search.activate()
        self._ensure_selection()

    def accept_search_selection(self) -> None:
        self._list_search.deactivate()
        self._ensure_selection()

    def clear_search(self) -> bool:
        if self._list_search.has_query:
            self._list_search.clear()
            self._ensure_selection()
            return True
        if self._list_search.active:
            self._list_search.deactivate()
            return True
        return False

    def search_input(self, char: str) -> None:
        self._list_search.activate()
        self._list_search.input(char)
        self._ensure_selection()

    def search_backspace(self) -> None:
        if self._list_search.query:
            self._list_search.backspace()
            self._ensure_selection()
            return
        self._list_search.deactivate()

    def set_search_query(self, query: str) -> None:
        self._list_search.query = query
        self._ensure_selection()

    def resume_search_backspace(self) -> bool:
        if self._list_search.active or not self._list_search.has_query:
            return False
        self._list_search.activate()
        self._list_search.backspace()
        self._ensure_selection()
        return True

    def current_item(self) -> SessionInfo | None:
        sessions = self._visible_sessions()
        if not sessions:
            return None
        return sessions[max(0, min(self._selected_index, len(sessions) - 1))]

    def preferred_height(self, *, width: int, max_height: int, toast_text: str = "") -> int:
        spec = self._build_spec(width=width, height=max_height, toast_text=toast_text)
        preferred = PromptLocalPanelFormatter.preferred_height(
            lines=spec.lines,
            width=width,
            max_height=max_height,
            hint=spec.hint,
        )
        if spec.hidden_above or spec.hidden_below:
            preferred = min(preferred + 2, max_height)
        return preferred

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        spec = self._build_spec(width=width, height=height, toast_text=toast_text)
        return PromptLocalPanelFormatter.compose(
            spec=spec,
            input_frame=self._input_frame,
        )

    def _build_spec(self, *, width: int, height: int, toast_text: str) -> PromptLocalPanelSpec:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        pinned_top_line_count = 0

        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))

        visible_sessions = self._visible_sessions()
        current = min(self._selected_index + 1, len(visible_sessions)) if visible_sessions else 0
        total = len(visible_sessions)
        lines.append((themed_style("accent", bold=True), f"  Resume Session ({current} of {total})"))
        lines.append(("", ""))
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._list_search,
            placeholder="",
        )
        project_label = self._project_label()
        if project_label:
            lines.append((themed_style("text", bold=True), f"  {project_label}"))
            lines.append(("", ""))
        pinned_top_line_count = len(lines)

        if self._snapshot.error:
            lines.append((themed_style("warning"), f"  Failed to load sessions: {self._snapshot.error}"))
        elif not self._snapshot.sessions:
            lines.append((themed_style("subtle"), "  No sessions available in this project."))
        elif not visible_sessions:
            lines.append((themed_style("subtle"), "  No sessions match the current filter."))
        else:
            windowed_sessions, _window_start, has_above, has_below = FixedWindowViewport.slice_items(
                list(visible_sessions),
                focus_index=self._selected_index,
                current_start=self._window_start,
                max_visible=self._MAX_RENDERED_SESSIONS,
            )
            for offset, (absolute_index, item) in enumerate(windowed_sessions):
                selected = absolute_index == self._selected_index
                prefix = "❯" if selected else " "
                title_style = themed_style("accent", bold=True) if selected else themed_style("text", bold=True)
                meta_style = themed_style("inactive")
                lines.append((title_style, f"  {prefix} {self._title_for(item)}"))
                if selected:
                    focus_line = len(lines) - 1
                lines.append((meta_style, f"    {self._metadata_for(item)}"))
                if offset != len(windowed_sessions) - 1:
                    lines.append(("", ""))

        return PromptLocalPanelSpec(
            width=width,
            height=height,
            lines=lines,
            hint="↑↓ to navigate · Enter to resume · / to search · Esc to cancel",
            focus_line=focus_line,
            pinned_top_line_count=pinned_top_line_count,
            hidden_above=has_above if visible_sessions else False,
            hidden_below=has_below if visible_sessions else False,
        )

    def _ensure_selection(self) -> None:
        sessions = self._visible_sessions()
        if not sessions:
            self._selected_index = 0
            self._window_start = 0
            return
        self._selected_index = max(0, min(self._selected_index, len(sessions) - 1))
        self._window_start = FixedWindowViewport.next_start(
            total_items=len(sessions),
            focus_index=self._selected_index,
            current_start=self._window_start,
            max_visible=self._MAX_RENDERED_SESSIONS,
        )

    def _visible_sessions(self) -> tuple[SessionInfo, ...]:
        if not self._list_search.has_query:
            return self._snapshot.sessions
        return tuple(
            session
            for session in self._snapshot.sessions
            if self._list_search.matches(
                session.title,
                session.slug,
                session.id,
                session.directory,
            )
        )

    def _project_label(self) -> str:
        directory = (self._current_directory or "").strip()
        if not directory:
            return "Current project"
        name = os.path.basename(directory.rstrip(os.sep))
        return name or directory

    @staticmethod
    def _title_for(item: SessionInfo) -> str:
        title = (item.title or "").strip()
        if title:
            return title
        slug = (item.slug or "").strip()
        if slug:
            return slug
        return item.id

    @staticmethod
    def _metadata_for(item: SessionInfo) -> str:
        parts = [ResumePanel._relative_time(item.time.updated)]
        session_id = (item.id or "").strip()
        if session_id:
            parts.append(session_id)
        return " · ".join(part for part in parts if part)

    @staticmethod
    def _relative_time(value: float | int | None) -> str:
        if not value:
            return "unknown"
        try:
            ts = float(value) / 1000.0
            delta = max(datetime.now(timezone.utc).timestamp() - ts, 0.0)
        except Exception:
            return "unknown"
        if delta < 60:
            return "just now"
        if delta < 3600:
            minutes = int(delta // 60)
            return f"{minutes} min ago"
        if delta < 86400:
            hours = int(delta // 3600)
            return f"{hours} hour{'s' if hours != 1 else ''} ago"
        if delta < 86400 * 7:
            days = int(delta // 86400)
            return f"{days} day{'s' if days != 1 else ''} ago"
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        except Exception:
            return "unknown"
