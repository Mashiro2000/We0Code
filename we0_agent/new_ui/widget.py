from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from rich.console import RenderableType

from we0_agent.new_ui.runtime_state import BackgroundJobState

Fragment = tuple[str, str]
FormattedLine = tuple[Fragment, ...]


class WidgetKind(str, Enum):
    TEXT_INPUT = "text_input"
    CHOICE = "choice"
    COMMAND_BROWSER = "command_browser"
    STREAM = "stream"
    TASK_PREVIEW = "task_preview"
    HERO_CARD = "hero_card"
    BADGE = "badge"
    FORMATTED_BLOCK = "formatted_block"
    RICH_BLOCK = "rich_block"


class SelectionMode(str, Enum):
    SINGLE = "single"
    MULTI = "multi"


@dataclass(frozen=True, slots=True)
class WidgetDescriptor:
    widget_id: str
    kind: WidgetKind
    title: str = ""
    blocking: bool = False
    sticky: bool = False


@dataclass(frozen=True, slots=True)
class Widget:
    descriptor: WidgetDescriptor

    @property
    def widget_id(self) -> str:
        return self.descriptor.widget_id

    def children(self) -> tuple[Widget, ...]:
        return tuple()


@dataclass(frozen=True, slots=True)
class TextInputWidget(Widget):
    prompt: str
    text: str = ""
    placeholder: str = ""
    multiline: bool = True
    draft_id: str = ""
    cursor_visible: bool = False
    cursor_text: str = "█"
    focused: bool = False
    frame_label: str = ""
    accent_style: str = ""
    separator_style: str = ""
    hint_text: str = ""
    hint_style: str = ""


@dataclass(frozen=True, slots=True)
class ChoiceItem:
    option_id: str
    label: str
    description: str = ""
    selected: bool = False
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class ChoiceWidget(Widget):
    question: str
    items: tuple[ChoiceItem, ...]
    selection_mode: SelectionMode = SelectionMode.SINGLE
    focused_index: int = 0
    freeform_text: str = ""
    allow_freeform: bool = False
    footer_hint: str = ""


@dataclass(frozen=True, slots=True)
class CommandItem:
    command_id: str
    label: str
    description: str = ""
    status: str = ""
    active: bool = False
    section_title: str = ""
    line_style: str = ""


@dataclass(frozen=True, slots=True)
class CommandBrowserWidget(Widget):
    scope_id: str
    items: tuple[CommandItem, ...]
    focused_index: int = 0
    detail_text: str = ""
    supports_search: bool = False
    header_lines: tuple[str, ...] = ()
    footer_hint: str = ""
    view_kind: str = "list"


@dataclass(frozen=True, slots=True)
class StreamLine:
    line_id: str
    source: str
    text: str
    fragments: FormattedLine = ()


@dataclass(frozen=True, slots=True)
class StreamWidget(Widget):
    lines: tuple[StreamLine, ...]
    streaming: bool = False


@dataclass(frozen=True, slots=True)
class FormattedBlockWidget(Widget):
    lines: tuple[FormattedLine, ...]


@dataclass(frozen=True, slots=True)
class RichBlockWidget(Widget):
    renderable: RenderableType


@dataclass(frozen=True, slots=True)
class TaskPreviewWidget(Widget):
    jobs: tuple[BackgroundJobState, ...]
    max_items: int = 3


@dataclass(frozen=True, slots=True)
class HeroCardWidget(Widget):
    eyebrow: str
    greeting: str
    logo_lines: tuple[str, ...]
    meta_lines: tuple[str, ...]
    tips_title: str
    tips_lines: tuple[str, ...]


class WidgetFactory:
    @staticmethod
    def input(
            *,
            widget_id: str,
            prompt: str,
            text: str = "",
            placeholder: str = "",
            draft_id: str = "",
            cursor_visible: bool = False,
            cursor_text: str = "█",
            focused: bool = False,
            frame_label: str = "",
            accent_style: str = "",
            separator_style: str = "",
            hint_text: str = "",
            hint_style: str = "",
    ) -> TextInputWidget:
        return TextInputWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.TEXT_INPUT,
                title=prompt,
                sticky=True,
            ),
            prompt=prompt,
            text=text,
            placeholder=placeholder,
            draft_id=draft_id,
            cursor_visible=cursor_visible,
            cursor_text=cursor_text,
            focused=focused,
            frame_label=frame_label,
            accent_style=accent_style,
            separator_style=separator_style,
            hint_text=hint_text,
            hint_style=hint_style,
        )

    @staticmethod
    def choice(
            *,
            widget_id: str,
            title: str,
            question: str,
            items: tuple[ChoiceItem, ...],
            blocking: bool = True,
            selection_mode: SelectionMode = SelectionMode.SINGLE,
            focused_index: int = 0,
            allow_freeform: bool = False,
            freeform_text: str = "",
            footer_hint: str = "",
    ) -> ChoiceWidget:
        return ChoiceWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.CHOICE,
                title=title,
                blocking=blocking,
            ),
            question=question,
            items=items,
            selection_mode=selection_mode,
            focused_index=focused_index,
            allow_freeform=allow_freeform,
            freeform_text=freeform_text,
            footer_hint=footer_hint,
        )

    @staticmethod
    def command_browser(
            *,
            widget_id: str,
            title: str,
            scope_id: str,
            items: tuple[CommandItem, ...],
            focused_index: int = 0,
            detail_text: str = "",
            supports_search: bool = False,
            header_lines: tuple[str, ...] = (),
            footer_hint: str = "",
            view_kind: str = "list",
    ) -> CommandBrowserWidget:
        return CommandBrowserWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.COMMAND_BROWSER,
                title=title,
            ),
            scope_id=scope_id,
            items=items,
            focused_index=focused_index,
            detail_text=detail_text,
            supports_search=supports_search,
            header_lines=header_lines,
            footer_hint=footer_hint,
            view_kind=view_kind,
        )

    @staticmethod
    def stream(
            *,
            widget_id: str,
            title: str,
            lines: tuple[StreamLine, ...],
            streaming: bool = False,
    ) -> StreamWidget:
        return StreamWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.STREAM,
                title=title,
            ),
            lines=lines,
            streaming=streaming,
        )

    @staticmethod
    def formatted_block(
            *,
            widget_id: str,
            title: str,
            lines: tuple[FormattedLine, ...],
    ) -> FormattedBlockWidget:
        return FormattedBlockWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.FORMATTED_BLOCK,
                title=title,
            ),
            lines=lines,
        )

    @staticmethod
    def rich_block(
            *,
            widget_id: str,
            title: str,
            renderable: RenderableType,
    ) -> RichBlockWidget:
        return RichBlockWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.RICH_BLOCK,
                title=title,
            ),
            renderable=renderable,
        )

    @staticmethod
    def task_preview(
            *,
            widget_id: str,
            jobs: tuple[BackgroundJobState, ...],
            max_items: int = 3,
    ) -> TaskPreviewWidget:
        return TaskPreviewWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.TASK_PREVIEW,
                title="tasks",
            ),
            jobs=jobs,
            max_items=max_items,
        )

    @staticmethod
    def hero_card(
            *,
            widget_id: str,
            eyebrow: str,
            greeting: str,
            logo_lines: tuple[str, ...],
            meta_lines: tuple[str, ...],
            tips_title: str,
            tips_lines: tuple[str, ...],
    ) -> HeroCardWidget:
        return HeroCardWidget(
            descriptor=WidgetDescriptor(
                widget_id=widget_id,
                kind=WidgetKind.HERO_CARD,
                title=eyebrow,
            ),
            eyebrow=eyebrow,
            greeting=greeting,
            logo_lines=logo_lines,
            meta_lines=meta_lines,
            tips_title=tips_title,
            tips_lines=tips_lines,
        )
