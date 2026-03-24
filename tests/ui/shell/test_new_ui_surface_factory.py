from __future__ import annotations

from prompt_toolkit.enums import EditingMode

from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.surface_config import LiveSurfaceConfig, PromptSurfaceConfig
from we0_agent.new_ui.surface_factory import ShellSurfaceFactory
from we0_agent.new_ui.surface_status import LiveSurfaceStatus, PromptSurfaceStatus
from we0_agent.ui.prompt import UserInput


class _DummyPromptSurface:
    def __enter__(self) -> "_DummyPromptSurface":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    async def prompt(self) -> UserInput:
        raise NotImplementedError

    def set_editing_mode(self, editing_mode: EditingMode) -> EditingMode:
        return editing_mode

    def waiting_hint(self) -> tuple[str, str]:
        return "", ""

    def status(self) -> PromptSurfaceStatus:
        return PromptSurfaceStatus()

    def restore_agent_mode(self) -> None:
        return None

    def suppress_rendered_team_notice_ids(self, notice_ids: object) -> None:
        _ = notice_ids
        return None

    def clear_live_team_overlays(self) -> None:
        return None

    def snapshot(self, *, viewport: Size | None = None) -> object:
        _ = viewport
        raise NotImplementedError


class _DummyLiveSurface:
    async def run(self) -> None:
        raise NotImplementedError

    def status(self) -> LiveSurfaceStatus:
        return LiveSurfaceStatus()

    def request_idle_exit_after_overlay(self) -> None:
        return None

    def snapshot(self, *, viewport: Size | None = None) -> object:
        _ = viewport
        raise NotImplementedError


def test_surface_factory_creates_prompt_surface_from_typed_config() -> None:
    seen: list[PromptSurfaceConfig] = []
    prompt_surface = _DummyPromptSurface()
    factory = ShellSurfaceFactory(
        prompt_builder=lambda config: seen.append(config) or prompt_surface,
        live_builder=lambda config: _DummyLiveSurface(),
    )

    result = factory.create_prompt_session(
        PromptSurfaceConfig(session_id_provider=lambda: "prompt-session")
    )

    assert result is prompt_surface
    assert seen[0].session_id_provider() == "prompt-session"


def test_surface_factory_creates_live_surface_from_typed_config() -> None:
    seen: list[LiveSurfaceConfig] = []
    live_surface = _DummyLiveSurface()
    factory = ShellSurfaceFactory(
        prompt_builder=lambda config: _DummyPromptSurface(),
        live_builder=lambda config: seen.append(config) or live_surface,
    )

    result = factory.create_live_surface(
        LiveSurfaceConfig(session_id="live-session", interactive_keyboard=True)
    )

    assert result is live_surface
    assert seen[0].session_id == "live-session"
    assert seen[0].interactive_keyboard is True
