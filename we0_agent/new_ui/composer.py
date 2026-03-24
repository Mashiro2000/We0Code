from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from we0_agent.new_ui.page import LivePageState, ModalPageState, PromptPageState, ResolvedPageLayout
from we0_agent.new_ui.runtime_state import SessionActivityKind, SessionRuntimeSnapshot, SurfaceKind
from we0_agent.new_ui.spec import BodyAnchorMode, BoxSlot, SurfaceMode
from we0_agent.new_ui.surface import PageSurfaceTree, SurfaceAssembler, WidgetBundle
from we0_agent.new_ui.widget import StreamLine, Widget, WidgetFactory


@dataclass(frozen=True, slots=True)
class CompositionContext:
    mode: SurfaceMode
    layout: ResolvedPageLayout
    runtime: SessionRuntimeSnapshot | None = None
    prompt_state: PromptPageState | None = None
    live_state: LivePageState | None = None
    modal_state: ModalPageState | None = None


@dataclass(frozen=True, slots=True)
class Contribution:
    slot: BoxSlot
    widgets: tuple[Widget, ...]
    priority: int = 0


@dataclass(frozen=True, slots=True)
class CompositionResult:
    context: CompositionContext
    widgets: WidgetBundle
    tree: PageSurfaceTree


class PageContribution(ABC):
    priority: int = 0

    @abstractmethod
    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        raise NotImplementedError


class StaticWidgetContribution(PageContribution):
    def __init__(
            self,
            *,
            slot: BoxSlot,
            widgets: tuple[Widget, ...],
            priority: int = 0,
    ) -> None:
        self._slot = slot
        self._widgets = widgets
        self.priority = priority

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        del context
        if not self._widgets:
            return tuple()
        return (
            Contribution(
                slot=self._slot,
                widgets=self._widgets,
                priority=self.priority,
            ),
        )


@dataclass(slots=True)
class ContributionRegistry:
    _items: list[PageContribution] = field(default_factory=list)
    body_scroll_offset: int = 0
    body_anchor: BodyAnchorMode = BodyAnchorMode.BOTTOM

    def register(self, contribution: PageContribution) -> None:
        self._items.append(contribution)
        self._items.sort(key=lambda item: item.priority, reverse=True)

    def items(self) -> tuple[PageContribution, ...]:
        return tuple(self._items)


@dataclass(slots=True)
class PageComposer:
    registry: ContributionRegistry = field(default_factory=ContributionRegistry)

    def compose(self, context: CompositionContext) -> CompositionResult:
        slot_widgets: dict[BoxSlot, list[tuple[int, Widget]]] = {}
        for contribution in self.registry.items():
            for item in contribution.build(context):
                bucket = slot_widgets.setdefault(item.slot, [])
                for widget in item.widgets:
                    bucket.append((item.priority, widget))

        bundle = WidgetBundle.from_mapping({
            slot: tuple(widget for _priority, widget in sorted(items, key=lambda pair: pair[0], reverse=True))
            for slot, items in slot_widgets.items()
        }).with_body_scroll_offset(self.registry.body_scroll_offset).with_body_anchor(self.registry.body_anchor)
        tree = SurfaceAssembler.assemble(context.layout, widgets=bundle)
        return CompositionResult(context=context, widgets=bundle, tree=tree)


class RuntimeTaskPreviewContribution(PageContribution):
    priority = 40

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        runtime = context.runtime
        if runtime is None:
            return tuple()
        previews = runtime.visible_task_previews(limit=3)
        if not previews:
            return tuple()
        return (
            Contribution(
                slot=BoxSlot.BODY,
                priority=self.priority,
                widgets=(
                    WidgetFactory.task_preview(
                        widget_id="runtime-task-preview",
                        jobs=previews,
                        max_items=3,
                    ),
                ),
            ),
        )


class RuntimeQueuedEventContribution(PageContribution):
    priority = 35

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        runtime = context.runtime
        if runtime is None:
            return tuple()
        events = [
            event
            for event in runtime.queued_events
            if event.surface_kind() == SurfaceKind.BODY_ITEM
        ]
        if not events:
            return tuple()
        return (
            Contribution(
                slot=BoxSlot.BODY,
                priority=self.priority,
                widgets=(
                    WidgetFactory.stream(
                        widget_id="runtime-queued-events",
                        title="queue",
                        lines=tuple(
                            StreamLine(
                                line_id=f"runtime-queue:{event.event_id}",
                                source=event.source_kind().value,
                                text=event.text.strip() or event.kind.value,
                            )
                            for event in events
                        ),
                    ),
                ),
            ),
        )


class RuntimeFooterContribution(PageContribution):
    priority = 20

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        runtime = context.runtime
        if runtime is None:
            return tuple()
        lines = [
            StreamLine(
                line_id="runtime-footer:mode",
                source="runtime",
                text=f"mode: {runtime.mode.value}",
            ),
        ]
        if runtime.activity.kind != SessionActivityKind.IDLE:
            detail = runtime.activity.reason.strip()
            text = f"activity: {runtime.activity.kind.value}"
            if detail:
                text = f"{text} ({detail})"
            lines.append(
                StreamLine(
                    line_id="runtime-footer:activity",
                    source="runtime",
                    text=text,
                )
            )
        return (
            Contribution(
                slot=BoxSlot.FOOTER,
                priority=self.priority,
                widgets=(
                    WidgetFactory.stream(
                        widget_id="runtime-footer",
                        title="footer",
                        lines=tuple(lines),
                    ),
                ),
            ),
        )


class PromptInputContribution(PageContribution):
    priority = 30

    def __init__(
            self,
            *,
            draft: str = "",
            prompt: str = "❯",
            placeholder: str = "",
            draft_id: str = "",
    ) -> None:
        self._draft = draft
        self._prompt = prompt
        self._placeholder = placeholder
        self._draft_id = draft_id

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        if context.mode != SurfaceMode.PROMPT:
            return tuple()
        return (
            Contribution(
                slot=BoxSlot.INPUT,
                priority=self.priority,
                widgets=(
                    WidgetFactory.input(
                        widget_id="prompt-input",
                        prompt=self._prompt,
                        text=self._draft,
                        placeholder=self._placeholder,
                        draft_id=self._draft_id,
                    ),
                ),
            ),
        )


class LiveInputContribution(PageContribution):
    priority = 30

    def __init__(
            self,
            *,
            draft: str = "",
            prompt: str = "❯",
            placeholder: str = "",
            draft_id: str = "",
    ) -> None:
        self._draft = draft
        self._prompt = prompt
        self._placeholder = placeholder
        self._draft_id = draft_id

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        if context.mode != SurfaceMode.LIVE:
            return tuple()
        return (
            Contribution(
                slot=BoxSlot.INPUT,
                priority=self.priority,
                widgets=(
                    WidgetFactory.input(
                        widget_id="live-input",
                        prompt=self._prompt,
                        text=self._draft,
                        placeholder=self._placeholder,
                        draft_id=self._draft_id,
                    ),
                ),
            ),
        )


class ModalBrowserContribution(PageContribution):
    priority = 30

    def __init__(self, *, widget_id: str, title: str, detail_text: str = "") -> None:
        self._widget_id = widget_id
        self._title = title
        self._detail_text = detail_text

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        if context.mode != SurfaceMode.MODAL:
            return tuple()
        return (
            Contribution(
                slot=BoxSlot.MODAL,
                priority=self.priority,
                widgets=(
                    WidgetFactory.command_browser(
                        widget_id=self._widget_id,
                        title=self._title,
                        scope_id=self._title,
                        items=(),
                        detail_text=self._detail_text,
                    ),
                ),
            ),
        )
