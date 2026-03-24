from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from we0_agent.new_ui.canvas_renderer import CanvasRenderResult
from we0_agent.new_ui.composer import CompositionContext
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.pipeline import RenderPipeline, RenderScene


class ViewportProvider(ABC):
    @abstractmethod
    def get_viewport(self) -> Size:
        raise NotImplementedError


class RenderTarget(ABC):
    @abstractmethod
    def submit(self, frame: CanvasRenderResult) -> None:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class DriverSnapshot:
    viewport: Size
    frame: CanvasRenderResult


@dataclass(frozen=True, slots=True)
class DriverResult:
    scene: RenderScene
    changed: bool


@dataclass(slots=True)
class MemoryRenderTarget(RenderTarget):
    submitted: list[CanvasRenderResult] = field(default_factory=list)

    def submit(self, frame: CanvasRenderResult) -> None:
        self.submitted.append(frame)


@dataclass(slots=True)
class StaticViewportProvider(ViewportProvider):
    viewport: Size

    def get_viewport(self) -> Size:
        return self.viewport


@dataclass(slots=True)
class RenderDriver:
    pipeline: RenderPipeline = field(default_factory=RenderPipeline)
    viewport_provider: ViewportProvider = field(default_factory=lambda: StaticViewportProvider(Size(80, 24)))
    render_target: RenderTarget = field(default_factory=MemoryRenderTarget)
    _last_snapshot: DriverSnapshot | None = None

    def render(self, context: CompositionContext) -> DriverResult:
        viewport = self.viewport_provider.get_viewport()
        scene = self.pipeline.render(context, viewport=viewport)
        changed = self._should_submit(viewport=viewport, frame=scene.frame)
        if changed:
            self.render_target.submit(scene.frame)
            self._last_snapshot = DriverSnapshot(viewport=viewport, frame=scene.frame)
        return DriverResult(scene=scene, changed=changed)

    def reset(self) -> None:
        self._last_snapshot = None

    def _should_submit(self, *, viewport: Size, frame: CanvasRenderResult) -> bool:
        previous = self._last_snapshot
        if previous is None:
            return True
        if previous.viewport != viewport:
            return True
        if previous.frame.lines != frame.lines:
            return True
        if previous.frame.formatted_lines != frame.formatted_lines:
            return True
        return False
