from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import shlex
import sys
import traceback
from io import StringIO
from typing import Any, TextIO, cast

from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl

from we0_agent.core.log.log import current_log_file
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db
from we0_agent.core.utils.stderr_redirect import open_original_stderr
from we0_agent.tui.console import console
from we0_agent.tui.screen import TuiScreen
from we0_agent.tui.screen_route import ScreenRoute
from we0_agent.tui.screens.doctor import DoctorScreen
from we0_agent.tui.screens.repl import ReplScreen
from we0_agent.tui.screens.resume import ResumeConversationScreen


def _install_prompt_toolkit_window_too_small_patch() -> None:
    import prompt_toolkit.layout.containers as pt_containers

    containers_module = cast(Any, pt_containers)
    if getattr(containers_module, "_we0_window_too_small_patched", False):
        return

    def _blank_window_too_small() -> Window:
        # Never expose prompt_toolkit's fallback banner to users; keep rendering blank instead.
        return Window(FormattedTextControl(text=[]))

    setattr(containers_module, "_window_too_small", _blank_window_too_small)
    setattr(containers_module, "_we0_window_too_small_patched", True)


_install_prompt_toolkit_window_too_small_patch()


class ResumeTargetError(RuntimeError):
    pass


async def _resolve_resume_session_id(session_id: str | None) -> str | None:
    reference = Session.normalize_title_text(session_id or "")
    if not reference:
        return None
    await storage_db.init()
    resolution = await Session.resolve_reference(
        reference,
        project_id=Instance.project().id,
    )
    if resolution.info is None:
        raise ResumeTargetError(resolution.error or f"Session not found: {reference}")
    return resolution.info.id


@dataclass(slots=True)
class TuiApp:
    """Top-level application router for the new terminal UI module."""

    session_id: str | None = None
    screen_name: str | None = None
    _last_resume_hint_reference: str | None = field(default=None, init=False, repr=False)

    def resolve_route(self) -> ScreenRoute:
        if self.screen_name == DoctorScreen.name:
            return ScreenRoute.doctor()
        if self.screen_name == ResumeConversationScreen.name:
            return ScreenRoute.resume(session_id=self.session_id)
        if self.session_id:
            return ScreenRoute.repl(session_id=self.session_id)
        return ScreenRoute.repl()

    def build_screen(self) -> TuiScreen:
        route = self.resolve_route()
        if route.name == DoctorScreen.name:
            return DoctorScreen()
        if route.name == ResumeConversationScreen.name:
            return ResumeConversationScreen(session_id=route.session_id)
        return ReplScreen(session_id=route.session_id, load_history=True)

    async def run(self) -> None:
        screen = self.build_screen()
        await screen.run()
        final_screen: TuiScreen = screen
        if isinstance(screen, ResumeConversationScreen) and screen.selected_session_id is None:
            final_screen = ReplScreen(session_id=self.session_id, load_history=True)
            await final_screen.run()
        self._last_resume_hint_reference = await TuiApp._resume_hint_reference(final_screen)

    @property
    def last_resume_hint_reference(self) -> str | None:
        return self._last_resume_hint_reference

    @staticmethod
    async def _resume_hint_reference(screen: TuiScreen) -> str | None:
        session_id = getattr(screen, "exited_session_id", None)
        if session_id is None:
            return None
        if not isinstance(session_id, str):
            session_id = str(session_id)
        row = await Session.get(session_id)
        if row is None:
            return session_id
        normalized_name = Session.normalize_name_text(row.name or "")
        return normalized_name or session_id

    @staticmethod
    def print_resume_hint(reference: str | None) -> None:
        if not reference:
            return
        console.print(f"[dim]\nResume this session with:\nwe0 --resume {shlex.quote(reference)}\n[/dim]")


async def main(session_id: str | None = None) -> None:
    def _report_exception(exc: BaseException) -> None:
        log_path = current_log_file().as_posix()
        buffer = StringIO()
        buffer.write("\nUnhandled TUI exception:\n")
        traceback.print_exception(type(exc), exc, exc.__traceback__, file=buffer)
        buffer.write(f"\nLog file: {log_path}\n")
        payload = buffer.getvalue().encode("utf-8", errors="replace")
        with open_original_stderr() as stream:
            if stream is not None:
                stream.write(payload)
                stream.flush()
                return
        fallback = cast(TextIO, sys.__stderr__ if sys.__stderr__ is not None else sys.stderr)
        fallback.write(payload.decode("utf-8", errors="replace"))
        fallback.flush()

    def _loop_exception_handler(_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        exception = context.get("exception")
        if isinstance(exception, BaseException):
            _report_exception(exception)
            return
        message = str(context.get("message") or "Unhandled event loop exception")
        log_path = current_log_file().as_posix()
        payload = f"\n{message}\nLog file: {log_path}\n".encode("utf-8", errors="replace")
        with open_original_stderr() as stream:
            if stream is not None:
                stream.write(payload)
                stream.flush()
                return
        fallback = cast(TextIO, sys.__stderr__ if sys.__stderr__ is not None else sys.stderr)
        fallback.write(payload.decode("utf-8", errors="replace"))
        fallback.flush()

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(_loop_exception_handler)
        try:
            resolved_session_id = await _resolve_resume_session_id(session_id)
            app = TuiApp(session_id=resolved_session_id)
            try:
                await app.run()
                TuiApp.print_resume_hint(app.last_resume_hint_reference)
            except BaseException as exc:
                _report_exception(exc)
                raise
        finally:
            loop.set_exception_handler(previous_handler)

    await Instance.provide(".", _run)
