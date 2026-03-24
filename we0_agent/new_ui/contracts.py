from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol

from prompt_toolkit.enums import EditingMode

from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.host_types import PromptInputValue

if TYPE_CHECKING:
    from we0_agent.new_ui.bridge_surface_runtime import LiveSurfaceSnapshot, PromptSurfaceSnapshot
    from we0_agent.new_ui.surface_status import LiveSurfaceStatus, PromptSurfaceStatus


class PromptSessionSurface(Protocol):
    def __enter__(self) -> "PromptSessionSurface":
        raise NotImplementedError

    def __exit__(self, *_: object) -> None:
        raise NotImplementedError

    async def prompt(self) -> PromptInputValue:
        raise NotImplementedError

    def set_editing_mode(self, editing_mode: EditingMode) -> EditingMode:
        raise NotImplementedError

    def waiting_hint(self) -> tuple[str, str]:
        raise NotImplementedError

    def status(self) -> "PromptSurfaceStatus":
        raise NotImplementedError

    def restore_agent_mode(self) -> None:
        raise NotImplementedError

    def suppress_rendered_team_notice_ids(self, notice_ids: Iterable[str]) -> None:
        raise NotImplementedError

    def clear_live_team_overlays(self) -> None:
        raise NotImplementedError

    def snapshot(self, *, viewport: Size | None = None) -> "PromptSurfaceSnapshot":
        raise NotImplementedError


class LiveSurface(Protocol):
    async def run(self) -> None:
        raise NotImplementedError

    def status(self) -> "LiveSurfaceStatus":
        raise NotImplementedError

    def request_idle_exit_after_overlay(self) -> None:
        raise NotImplementedError

    def snapshot(self, *, viewport: Size | None = None) -> "LiveSurfaceSnapshot":
        raise NotImplementedError
