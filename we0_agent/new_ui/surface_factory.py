from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from we0_agent.new_ui.contracts import LiveSurface, PromptSessionSurface
from we0_agent.new_ui.surface_config import LiveSurfaceConfig, PromptSurfaceConfig

PromptSurfaceBuilder = Callable[[PromptSurfaceConfig], PromptSessionSurface]
LiveSurfaceBuilder = Callable[[LiveSurfaceConfig], LiveSurface]


@dataclass(slots=True)
class ShellSurfaceFactory:
    """
    shell-facing surface factory.

    `shell_app` 只描述当前要创建哪种 prompt/live surface 以及配置，
    具体由哪个 adapter 实现、未来如何 cutover，由 factory 决定。
    """

    prompt_builder: PromptSurfaceBuilder
    live_builder: LiveSurfaceBuilder

    def create_prompt_session(self, config: PromptSurfaceConfig) -> PromptSessionSurface:
        return self.prompt_builder(config)

    def create_live_surface(self, config: LiveSurfaceConfig) -> LiveSurface:
        return self.live_builder(config)
