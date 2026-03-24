from __future__ import annotations

import time
from dataclasses import dataclass

from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.new_ui.interaction_stack import InteractionStackSnapshot
from we0_agent.new_ui.page import LivePageState, PromptPageState
from we0_agent.new_ui.runtime_state import (
    BackgroundJobKind,
    BackgroundJobState,
    SessionMode,
    SessionRuntimeController,
    SessionRuntimeSnapshot,
    SourceKind,
)
from we0_agent.new_ui.scene_runtime import SessionSceneRenderRequest
from we0_agent.new_ui.widget import StreamLine, Widget, WidgetFactory
from we0_agent.new_ui.window import InteractionRequestContext, WindowRole
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot


@dataclass(frozen=True, slots=True)
class PromptRenderState:
    page_state: PromptPageState
    runtime_snapshot: SessionRuntimeSnapshot


@dataclass(frozen=True, slots=True)
class LiveRenderState:
    page_state: LivePageState
    runtime_snapshot: SessionRuntimeSnapshot


@dataclass(frozen=True, slots=True)
class LegacySurfaceRenderState:
    request: SessionSceneRenderRequest
    runtime_snapshot: SessionRuntimeSnapshot
    interaction_snapshot: InteractionStackSnapshot


class LegacySurfaceCommon:
    @staticmethod
    def presenter_session_id(session_id: str) -> str | None:
        foreground = foreground_session_store.current()
        if foreground:
            return foreground
        return session_id or None

    @staticmethod
    def window_role(session_id: str) -> WindowRole:
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return WindowRole.SOLO
        if info.is_lead:
            return WindowRole.LEAD
        return WindowRole.TEAMMATE

    @staticmethod
    def lead_session_id(session_id: str) -> str | None:
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return None
        if info.is_lead:
            return session_id
        lead_session_id = str(getattr(info, "lead_session_id", "") or "").strip()
        return lead_session_id or None

    @staticmethod
    def interaction_request(session_id: str) -> InteractionRequestContext:
        foreground_session_id = foreground_session_store.current()
        lead_session_id = LegacySurfaceCommon.lead_session_id(session_id)
        presenter_candidates = tuple(
            candidate
            for candidate in (
                foreground_session_id,
                session_id,
                lead_session_id,
            )
            if candidate
        )
        return InteractionRequestContext(
            window_session_id=session_id,
            source_session_id=session_id,
            lead_session_id=lead_session_id,
            foreground_session_id=foreground_session_id,
            presenter_candidates=presenter_candidates,
        )

    @staticmethod
    def background_jobs_from_task_summary(snapshot: SessionTaskSummarySnapshot) -> tuple[BackgroundJobState, ...]:
        items = snapshot.items
        jobs: list[BackgroundJobState] = []
        now_ms = int(time.time() * 1000)
        for item in items:
            status = str(item.status or "").strip()
            if status == "completed":
                continue
            jobs.append(
                BackgroundJobState(
                    job_id=f"task:{item.id}",
                    kind=BackgroundJobKind.TASK,
                    owner_session_id=str(snapshot.session_id or ""),
                    title=str(item.subject or "").strip() or f"Task {item.id}",
                    preview=str(item.detail_text or "").strip(),
                    running=status == "in_progress",
                    created_at_ms=now_ms,
                    source=SourceKind.SYSTEM,
                )
            )
        return tuple(jobs)

    @staticmethod
    def create_runtime_controller(*, session_id: str, mode: SessionMode) -> SessionRuntimeController:
        controller = SessionRuntimeController(session_id=session_id, mode=mode)
        controller.bind_foreground(
            foreground_session_id=foreground_session_store.current(),
            presenter_session_id=LegacySurfaceCommon.presenter_session_id(session_id),
        )
        return controller

    @staticmethod
    def stream_widget(*, widget_id: str, title: str, lines: list[str]) -> Widget | None:
        cleaned = [line.rstrip() for line in lines if line.rstrip()]
        if not cleaned:
            return None
        return WidgetFactory.stream(
            widget_id=widget_id,
            title=title,
            lines=tuple(
                StreamLine(
                    line_id=f"{widget_id}:{index}",
                    source=widget_id,
                    text=line,
                )
                for index, line in enumerate(cleaned)
            ),
        )
