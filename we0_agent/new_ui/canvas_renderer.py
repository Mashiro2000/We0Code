from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from hashlib import md5
from typing import TypeAlias

from rich import box
from rich.align import Align
from rich.color import Color
from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style as RichStyle
from rich.table import Table
from rich.text import Text

from we0_agent.new_ui.chrome import ChromePainter
from we0_agent.new_ui.layout_engine import LayoutPlan, SurfaceFrame
from we0_agent.new_ui.spec import BodyAnchorMode, BoxSlot
from we0_agent.new_ui.surface import PageSurfaceTree, SurfaceNode
from we0_agent.new_ui.theme import ChromeTheme
from we0_agent.new_ui.widget import (
    ChoiceWidget,
    CommandItem,
    CommandBrowserWidget,
    FormattedBlockWidget,
    HeroCardWidget,
    RichBlockWidget,
    StreamLine,
    StreamWidget,
    TaskPreviewWidget,
    TextInputWidget,
    Widget,
)

Fragment: TypeAlias = tuple[str, str]
StyledLine: TypeAlias = tuple[Fragment, ...]
_TEAMMATE_COLOR_PALETTE: tuple[str, ...] = (
    "#60a5fa",
    "#34d399",
    "#f59e0b",
    "#f472b6",
    "#a78bfa",
    "#facc15",
    "#38bdf8",
)


def _prompt_style_to_rich_style(style: str) -> str:
    tokens: list[str] = []
    for token in (style or "").split():
        if token.startswith("fg:"):
            tokens.append(token[3:])
        elif token.startswith("bg:"):
            tokens.append(f"on {token[3:]}")
        elif token == "noreverse":
            continue
        else:
            tokens.append(token)
    return " ".join(tokens)


def _rich_style_to_prompt_style(style: RichStyle | None) -> str:
    if style is None:
        return ""
    tokens: list[str] = []
    if style.bold:
        tokens.append("bold")
    if style.italic:
        tokens.append("italic")
    if style.underline:
        tokens.append("underline")
    if style.color is not None:
        tokens.append(f"fg:{_rich_color_token(style.color)}")
    if style.bgcolor is not None:
        tokens.append(f"bg:{_rich_color_token(style.bgcolor)}")
    return " ".join(tokens)


def _renderable_to_styled_lines(
        renderable: RenderableType,
        *,
        width: int,
        height: int | None = None,
) -> list[StyledLine]:
    console = Console(
        force_terminal=True,
        color_system="truecolor",
        width=max(width, 1),
        record=False,
    )
    options = console.options.update(
        width=max(width, 1),
        height=height or 10_000,
    )
    segments = console.render(renderable, options=options)
    lines: list[StyledLine] = []
    for rich_line in Segment.split_lines(segments):
        fragments: list[Fragment] = []
        for segment in rich_line:
            if segment.control or not segment.text:
                continue
            fragments.append((_rich_style_to_prompt_style(segment.style), segment.text))
        lines.append(tuple(fragments))
    return lines


def _rich_color_token(color: Color) -> str:
    triplet = color.triplet
    if triplet is not None:
        return f"#{triplet.red:02x}{triplet.green:02x}{triplet.blue:02x}"
    truecolor = color.get_truecolor()
    if truecolor is not None:
        return f"#{truecolor.red:02x}{truecolor.green:02x}{truecolor.blue:02x}"
    if color.name:
        return color.name
    return "default"


@dataclass(frozen=True, slots=True)
class CanvasRenderResult:
    lines: tuple[str, ...]
    formatted_lines: tuple[StyledLine, ...]

    def text(self) -> str:
        return "\n".join(self.lines)

    def formatted_text(self) -> list[Fragment]:
        result: list[Fragment] = []
        for index, line in enumerate(self.formatted_lines):
            result.extend(line)
            if index != len(self.formatted_lines) - 1:
                result.append(("", "\n"))
        return result


class WidgetPresenter(ABC):
    @abstractmethod
    def present(self, widget: Widget, *, width: int) -> list[str]:
        raise NotImplementedError


class DefaultWidgetPresenter(WidgetPresenter):
    def __init__(self, theme: ChromeTheme | None = None) -> None:
        self._theme = theme or ChromeTheme()

    def present(self, widget: Widget, *, width: int) -> list[str]:
        if width <= 0:
            return []
        if isinstance(widget, TextInputWidget):
            content = widget.text or widget.placeholder
            return [self._truncate(f"{widget.prompt} {content}".rstrip(), width)]
        if isinstance(widget, FormattedBlockWidget):
            return [
                self._truncate("".join(fragment for _style, fragment in line), width)
                for line in widget.lines
            ]
        if isinstance(widget, RichBlockWidget):
            return [
                self._truncate("".join(fragment for _style, fragment in line), width)
                for line in _renderable_to_styled_lines(widget.renderable, width=width)
            ]
        if isinstance(widget, HeroCardWidget):
            return self._present_hero_card(widget, width=width)
        if isinstance(widget, ChoiceWidget):
            lines = [self._truncate(widget.question, width)]
            for index, item in enumerate(widget.items):
                prefix = (
                    self._theme.active_pointer
                    if index == widget.focused_index
                    else self._theme.inactive_pointer
                )
                selected = " [x]" if item.selected else ""
                lines.append(self._truncate(f"{prefix} {item.label}{selected}", width))
                if item.description:
                    lines.append(self._truncate(f"  {item.description}", width))
            if widget.allow_freeform:
                lines.append(self._truncate(f"  {widget.freeform_text or 'Type something'}", width))
            return lines
        if isinstance(widget, CommandBrowserWidget):
            lines = [self._truncate(widget.descriptor.title or widget.scope_id, width)]
            for index, item in enumerate(widget.items):
                prefix = (
                    self._theme.active_pointer
                    if index == widget.focused_index
                    else self._theme.inactive_pointer
                )
                status = f" [{item.status}]" if item.status else ""
                lines.append(self._truncate(f"{prefix} {item.label}{status}", width))
            if widget.detail_text:
                for line in widget.detail_text.splitlines():
                    lines.append(self._truncate(f"  {line}", width))
            return lines
        if isinstance(widget, TaskPreviewWidget):
            lines: list[str] = []
            for job in widget.jobs[: widget.max_items]:
                preview = f" · {job.preview}" if job.preview else ""
                lines.append(self._truncate(f"{self._theme.activity_bullet} {job.title}{preview}", width))
            return [self._truncate(line, width) for line in lines] or [self._truncate("No active tasks", width)]
        if isinstance(widget, StreamWidget):
            if not widget.lines:
                return [self._truncate(widget.descriptor.title, width)]
            return [self._truncate(line.text, width) for line in widget.lines]
        return [self._truncate(widget.descriptor.title, width)]

    def _present_hero_card(self, widget: HeroCardWidget, *, width: int) -> list[str]:
        inset = min(self._theme.hero_inset, max(width // 8, 0))
        available_width = max(width - inset, 12)
        card_width = max(min(available_width, self._theme.hero_max_width),
                         min(self._theme.hero_min_width, available_width))
        if card_width >= width:
            inset = 0
            card_width = width

        inner_width = max(card_width - 2, 1)
        right_width = max(min(28, inner_width // 3), 20)
        left_width = max(inner_width - right_width - 3, 20)
        divider = " │ "
        horizontal = self._theme.horizontal
        pad = " " * inset

        left_lines = [
            widget.greeting,
            "",
            *widget.logo_lines,
            "",
            *widget.meta_lines,
        ]
        right_lines = [
            widget.tips_title,
            "",
            *widget.tips_lines,
        ]
        row_count = max(len(left_lines), len(right_lines), 1)

        title = f" {widget.eyebrow} "
        top_inner = (title + horizontal * max(inner_width - len(title), 0))[:inner_width]
        lines = [f"{pad}{self._theme.top_left}{top_inner}{self._theme.top_right}"]
        for index in range(row_count):
            left_text = self._truncate(left_lines[index] if index < len(left_lines) else "", left_width)
            right_text = self._truncate(right_lines[index] if index < len(right_lines) else "", right_width)
            row = (
                f"{pad}{self._theme.vertical}"
                f"{left_text.ljust(left_width)}"
                f"{divider}"
                f"{right_text.ljust(right_width)}"
                f"{self._theme.vertical}"
            )
            lines.append(row[: inset + card_width])
        lines.append(f"{pad}{self._theme.bottom_left}{horizontal * inner_width}{self._theme.bottom_right}")
        return lines

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return text[:1]
        return text[: width - 1] + "…"


class _Canvas:
    def __init__(self, width: int, height: int) -> None:
        self._width = max(width, 0)
        self._height = max(height, 0)
        self._rows = [[" " for _ in range(self._width)] for _ in range(self._height)]
        self._styles = [["" for _ in range(self._width)] for _ in range(self._height)]

    def draw_text(self, x: int, y: int, text: str, *, style: str = "") -> None:
        self.draw_fragments(x, y, ((style, text),))

    def draw_fragments(self, x: int, y: int, fragments: StyledLine) -> None:
        if y < 0 or y >= self._height:
            return
        if x >= self._width:
            return
        cursor = x
        for style, text in fragments:
            for ch in text:
                if cursor >= self._width:
                    return
                if cursor >= 0:
                    self._rows[y][cursor] = ch
                    self._styles[y][cursor] = style
                cursor += 1

    def draw_box(self, frame: SurfaceFrame, *, title: str = "") -> None:
        rect = frame.rect
        if rect.width <= 1 or rect.height <= 1:
            return
        left = rect.x
        top = rect.y
        bottom = rect.y + rect.height - 1
        self.draw_text(left, top, "┌" + "─" * max(rect.width - 2, 0) + "┐")
        for row in range(top + 1, bottom):
            self.draw_text(left, row, "│" + " " * max(rect.width - 2, 0) + "│")
        self.draw_text(left, bottom, "└" + "─" * max(rect.width - 2, 0) + "┘")
        if title:
            title_text = f" {title} "
            self.draw_text(left + 1, top, title_text[: max(rect.width - 2, 0)])

    def render(self) -> CanvasRenderResult:
        plain_lines: list[str] = []
        styled_lines: list[StyledLine] = []
        for row, styles in zip(self._rows, self._styles, strict=True):
            trimmed = len(row)
            while trimmed > 0 and row[trimmed - 1] == " ":
                trimmed -= 1
            chars = row[:trimmed]
            cell_styles = styles[:trimmed]
            plain_lines.append("".join(chars))
            if not chars:
                styled_lines.append(tuple())
                continue
            fragments: list[Fragment] = []
            current_style = cell_styles[0]
            buffer = [chars[0]]
            for ch, style in zip(chars[1:], cell_styles[1:], strict=True):
                if style == current_style:
                    buffer.append(ch)
                    continue
                fragments.append((current_style, "".join(buffer)))
                current_style = style
                buffer = [ch]
            fragments.append((current_style, "".join(buffer)))
            styled_lines.append(tuple(fragments))
        return CanvasRenderResult(lines=tuple(plain_lines), formatted_lines=tuple(styled_lines))


class CanvasRenderer:
    def __init__(
            self,
            presenter: WidgetPresenter | None = None,
            *,
            theme: ChromeTheme | None = None,
    ) -> None:
        self._theme = theme or ChromeTheme()
        self._presenter = presenter or DefaultWidgetPresenter(self._theme)
        self._chrome = ChromePainter(self._theme)

    def render(self, tree: PageSurfaceTree, plan: LayoutPlan) -> CanvasRenderResult:
        canvas = _Canvas(plan.viewport.width, plan.viewport.height)
        for frame in plan.visible_frames():
            node = tree.slot(frame.slot)
            if node is None:
                continue
            if frame.slot == BoxSlot.BODY:
                self._draw_body(canvas, frame, node)
                continue
            if frame.slot == BoxSlot.INPUT:
                self._draw_input_dock(canvas, frame, node)
                continue
            if frame.slot == BoxSlot.FOOTER:
                self._draw_footer_dock(canvas, frame, node)
                continue
            if frame.slot == BoxSlot.PANEL:
                self._draw_panel_surface(canvas, frame, node)
                continue
            self._draw_boxed_surface(canvas, frame, node)
        return canvas.render()

    def _draw_body(self, canvas: _Canvas, frame: SurfaceFrame, node: SurfaceNode) -> None:
        lines = self._styled_widget_lines(node.widgets, width=frame.rect.width, slot=BoxSlot.BODY)
        visible_lines = self._body_visible_lines(
            lines,
            height=max(frame.rect.height, 0),
            scroll_offset=max(node.descriptor.scroll_offset, 0),
            body_anchor=node.descriptor.body_anchor,
            width=frame.rect.width,
        )
        for index, line in enumerate(visible_lines):
            canvas.draw_fragments(frame.rect.x, frame.rect.y + index, line)

    def _body_visible_lines(
            self,
            lines: list[StyledLine],
            *,
            height: int,
            scroll_offset: int,
            body_anchor: BodyAnchorMode,
            width: int,
    ) -> list[StyledLine]:
        if height <= 0:
            return []
        if len(lines) <= height:
            return lines[:height]

        max_scroll = max(len(lines) - height, 0)
        offset = min(max(scroll_offset, 0), max_scroll)
        if body_anchor == BodyAnchorMode.TOP and offset == 0:
            start = 0
        else:
            start = max(len(lines) - height - offset, 0)
        end = min(start + height, len(lines))
        visible = list(lines[start:end])

        hidden_above = start
        hidden_below = max(len(lines) - end, 0)
        if hidden_above > 0 and visible:
            visible[0] = self._trim_fragments(
                ((self._theme.body_muted_style, f"  ↑ {hidden_above} earlier lines"),),
                width,
            )
        if hidden_below > 0 and visible:
            visible[-1] = self._trim_fragments(
                ((self._theme.body_muted_style, f"  ↓ {hidden_below} newer lines"),),
                width,
            )
        return visible[:height]

    def _draw_input_dock(self, canvas: _Canvas, frame: SurfaceFrame, node: SurfaceNode) -> None:
        if frame.rect.height <= 0:
            return
        if self._uses_formatted_block(node.widgets):
            lines = self._styled_widget_lines(node.widgets, width=frame.rect.width, slot=BoxSlot.INPUT)
            for index, line in enumerate(lines[: max(frame.rect.height, 0)]):
                canvas.draw_fragments(frame.rect.x, frame.rect.y + index, line)
            return
        input_widget = self._input_widget(node.widgets)
        has_hint = input_widget is not None and bool(input_widget.hint_text)
        if has_hint and input_widget is not None:
            canvas.draw_text(
                frame.rect.x + self._theme.dock_inset,
                frame.rect.y,
                self._truncate(input_widget.hint_text, max(frame.rect.width - (self._theme.dock_inset * 2), 0)),
                style=input_widget.hint_style or self._theme.body_muted_style,
            )
        separator_style = (
            input_widget.separator_style
            if input_widget is not None and input_widget.separator_style
            else self._theme.input_separator_style
        )
        separator_y = frame.rect.y + (1 if has_hint else 0)
        separator_line = self._dock_separator_line(
            frame.rect.width,
            label=input_widget.frame_label if input_widget is not None else "",
        )
        canvas.draw_fragments(frame.rect.x, separator_y, separator_line(separator_style))
        content_width = max(frame.rect.width - (self._theme.dock_inset * 2), 1)
        lines = self._styled_widget_lines(node.widgets, width=content_width, slot=BoxSlot.INPUT)
        content_start_y = min(separator_y + 1, frame.rect.y + frame.rect.height - 1)
        for index, line in enumerate(lines[: max(frame.rect.height - 1, 0)]):
            canvas.draw_fragments(
                frame.rect.x + self._theme.dock_inset,
                content_start_y + index,
                line,
            )

    def _draw_footer_dock(self, canvas: _Canvas, frame: SurfaceFrame, node: SurfaceNode) -> None:
        if frame.rect.height <= 0:
            return
        if self._uses_formatted_block(node.widgets):
            lines = self._styled_widget_lines(node.widgets, width=frame.rect.width, slot=BoxSlot.FOOTER)
            for index, line in enumerate(lines[: max(frame.rect.height, 0)]):
                canvas.draw_fragments(frame.rect.x, frame.rect.y + index, line)
            return
        separator = self._dock_separator_line(frame.rect.width)
        canvas.draw_fragments(
            frame.rect.x,
            frame.rect.y,
            separator(self._theme.input_separator_style),
        )
        content_width = max(frame.rect.width - (self._theme.dock_inset * 2), 1)
        lines = self._styled_widget_lines(node.widgets, width=content_width, slot=BoxSlot.FOOTER)
        for index, line in enumerate(lines[: max(frame.rect.height - 1, 0)]):
            canvas.draw_fragments(
                frame.rect.x + self._theme.dock_inset,
                frame.rect.y + 1 + index,
                line,
            )

    def _draw_panel_surface(self, canvas: _Canvas, frame: SurfaceFrame, node: SurfaceNode) -> None:
        if frame.rect.height <= 0:
            return
        for row in range(frame.rect.y, frame.rect.y + frame.rect.height):
            canvas.draw_text(frame.rect.x, row, " " * frame.rect.width)
        content_y = frame.rect.y
        content_height = frame.rect.height
        if self._panel_uses_separator(frame):
            separator = self._dock_separator_line(frame.rect.width)
            canvas.draw_fragments(
                frame.rect.x,
                frame.rect.y,
                separator(self._theme.panel_border_style),
            )
            content_y += 1
            content_height = max(content_height - 1, 0)
        if content_height <= 0:
            return
        lines = self._styled_widget_lines(node.widgets, width=frame.rect.width, slot=BoxSlot.PANEL)
        lines = self._clip_panel_lines(node.widgets, lines=lines, content_height=content_height)
        for index, line in enumerate(lines[:content_height]):
            canvas.draw_fragments(frame.rect.x, content_y + index, line)

    def _draw_boxed_surface(self, canvas: _Canvas, frame: SurfaceFrame, node: SurfaceNode) -> None:
        title = self._surface_title(node)
        border_style, title_style = self._surface_chrome_style(frame.slot)
        top_border, bottom_border = self._chrome.draw_surface_box(frame, title=title)
        canvas.draw_text(frame.rect.x, frame.rect.y, top_border, style=border_style)
        if title:
            title_text = f" {title} "[: max(frame.rect.width - 2, 0)]
            canvas.draw_text(frame.rect.x + 1, frame.rect.y, title_text, style=title_style)
        for row in range(frame.rect.y + 1, frame.rect.y + frame.rect.height - 1):
            canvas.draw_text(
                frame.rect.x,
                row,
                self._chrome.empty_line(frame.rect.width),
                style=border_style,
            )
        if frame.rect.height > 1:
            canvas.draw_text(frame.rect.x, frame.rect.y + frame.rect.height - 1, bottom_border, style=border_style)
        content_width = max(frame.rect.width - 2, 0)
        content_height = max(frame.rect.height - 2, 0)
        lines = self._styled_widget_lines(node.widgets, width=content_width, slot=frame.slot)
        for index, line in enumerate(lines[:content_height]):
            canvas.draw_fragments(frame.rect.x + 1, frame.rect.y + 1 + index, line)

    def _styled_widget_lines(
            self,
            widgets: tuple[Widget, ...],
            *,
            width: int,
            slot: BoxSlot,
    ) -> list[StyledLine]:
        lines: list[StyledLine] = []
        for widget in widgets:
            lines.extend(self._styled_lines_for_widget(widget, width=width, slot=slot))
        return lines

    def _styled_lines_for_widget(self, widget: Widget, *, width: int, slot: BoxSlot) -> list[StyledLine]:
        if width <= 0:
            return []
        if isinstance(widget, TextInputWidget):
            return [self._styled_input_line(widget, width=width)]
        if isinstance(widget, FormattedBlockWidget):
            return [self._trim_fragments(line, width) for line in widget.lines]
        if isinstance(widget, RichBlockWidget):
            return [
                self._trim_fragments(line, width)
                for line in _renderable_to_styled_lines(widget.renderable, width=width)
            ]
        if isinstance(widget, HeroCardWidget):
            return self._styled_hero_card(widget, width=width)
        if isinstance(widget, ChoiceWidget):
            return self._styled_choice_lines(widget, width=width, slot=slot)
        if isinstance(widget, CommandBrowserWidget):
            return self._styled_command_browser_lines(widget, width=width, slot=slot)
        if isinstance(widget, TaskPreviewWidget):
            return self._styled_task_preview_lines(widget, width=width)
        if isinstance(widget, StreamWidget):
            return self._styled_stream_lines(widget, width=width, slot=slot)
        return [((self._theme.body_system_style, self._truncate(widget.descriptor.title, width)),)]

    def _styled_input_line(self, widget: TextInputWidget, *, width: int) -> StyledLine:
        prompt_style = widget.accent_style or self._theme.input_prompt_style
        fragments: list[Fragment] = [
            (prompt_style, widget.prompt),
            ("", " "),
        ]
        if widget.text:
            fragments.append((self._theme.input_text_style, widget.text))
            if widget.cursor_visible:
                fragments.append((self._theme.cursor_style, widget.cursor_text))
        else:
            if widget.cursor_visible:
                fragments.append((self._theme.cursor_style, widget.cursor_text))
                if widget.placeholder:
                    fragments.append(("", " "))
            if widget.placeholder:
                fragments.append((self._theme.input_placeholder_style, widget.placeholder))
        return self._trim_fragments(tuple(fragments), width)

    def _styled_hero_card(self, widget: HeroCardWidget, *, width: int) -> list[StyledLine]:
        return [
            self._trim_fragments(line, width)
            for line in _renderable_to_styled_lines(
                self._hero_card_renderable(widget, width=width),
                width=width,
            )
        ]

    def _styled_choice_lines(
            self,
            widget: ChoiceWidget,
            *,
            width: int,
            slot: BoxSlot,
    ) -> list[StyledLine]:
        lines: list[StyledLine] = []
        for question_line in widget.question.splitlines():
            if question_line.strip():
                lines.append(((self._theme.choice_question_style, self._truncate(question_line, width)),))
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            prefix = self._theme.active_pointer if active else self._theme.inactive_pointer
            style = self._theme.choice_active_style if active else self._theme.choice_inactive_style
            selected = " [x]" if item.selected else ""
            indent = "  " if slot == BoxSlot.PANEL else ""
            lines.append(((style, self._truncate(f"{indent}{prefix} {item.label}{selected}", width)),))
            if item.description:
                lines.append(((self._theme.choice_description_style, self._truncate(f"  {item.description}", width)),))
        if widget.allow_freeform:
            text = widget.freeform_text or "Type something"
            lines.append(((self._theme.choice_description_style, self._truncate(f"  {text}", width)),))
        if widget.footer_hint.strip():
            lines.append(tuple())
            lines.append(((self._theme.body_muted_style, self._truncate(widget.footer_hint, width)),))
        return lines

    def _styled_command_browser_lines(
            self,
            widget: CommandBrowserWidget,
            *,
            width: int,
            slot: BoxSlot,
    ) -> list[StyledLine]:
        if slot == BoxSlot.PANEL:
            return self._styled_panel_command_browser_lines(widget, width=width)
        lines: list[StyledLine] = []
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            prefix = self._theme.active_pointer if active else self._theme.inactive_pointer
            base_style = self._theme.command_active_style if active else self._theme.command_inactive_style
            label = self._truncate(f"{prefix} {item.label}", width)
            if item.status:
                status = f" [{item.status}]"
                remaining = max(width - len(label), 0)
                status_text = self._truncate(status, remaining) if remaining > 0 else ""
                lines.append(((base_style, label), (self._theme.command_status_style, status_text)))
            else:
                lines.append(((base_style, label),))
        if widget.detail_text:
            for line in widget.detail_text.splitlines():
                lines.append(((self._theme.choice_description_style, self._truncate(f"  {line}", width)),))
        return lines

    def _styled_panel_command_browser_lines(
            self,
            widget: CommandBrowserWidget,
            *,
            width: int,
    ) -> list[StyledLine]:
        scope = self._panel_scope(widget)
        if scope == "team":
            return self._styled_team_panel_lines(widget, width=width)
        if scope == "tasks":
            return self._styled_tasks_panel_lines(widget, width=width)
        if scope == "mcp":
            return self._styled_mcp_panel_lines(widget, width=width)
        if scope == "config":
            return self._styled_config_panel_lines(widget, width=width)
        return self._styled_generic_panel_command_lines(widget, width=width)

    def _styled_team_panel_lines(self, widget: CommandBrowserWidget, *, width: int) -> list[StyledLine]:
        lines: list[StyledLine] = []
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            is_hide = item.command_id == "__hide__" or item.label == "hide"
            is_lead = item.command_id == "team-lead"
            marker = "└─" if is_hide else ("┌─" if is_lead else ("╞═" if active else "├─"))
            prefix_fragments = self._team_row_prefix(marker=marker, active=active)
            label_style = self._team_identity_style(item.label, active=active, is_lead=is_lead, is_hide=is_hide)
            label_text = item.label if (is_lead or is_hide) else self._team_label(item.label)
            body_style = "fg:#d1d5db"
            fragments: list[Fragment] = [*prefix_fragments, (label_style, label_text)]
            if item.status:
                fragments.append((body_style, f": {item.status}"))
            if active and is_hide:
                fragments.append((body_style, " · enter to collapse"))
            elif active and not is_lead:
                fragments.append((body_style, " · ↑/↓ to select · enter to view"))
            lines.append(self._trim_fragments(tuple(fragments), width))
            if item.description and not is_hide:
                lines.append(((self._theme.choice_description_style, self._truncate(f"  {item.description}", width)),))
        return lines

    def _styled_tasks_panel_lines(self, widget: CommandBrowserWidget, *, width: int) -> list[StyledLine]:
        if widget.view_kind in {"tasks_shell_detail", "tasks_agent_detail"}:
            return self._styled_detail_command_browser_lines(widget, width=width)
        running_count = len([item for item in widget.items if item.command_id != "job:none"])
        lines = self._styled_panel_header_lines(
            widget,
            width=width,
            defaults=(
                "  Background tasks",
                f"  {running_count} active task" + ("s" if running_count != 1 else ""),
            ),
        )
        previous_section = ""
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            previous_section = self._append_panel_section_heading(
                lines,
                width=width,
                title=item.section_title,
                previous_title=previous_section,
                scope="tasks",
            )
            lines.append(self._task_entry_line(item, width=width, active=active))
        self._append_panel_footer_hint(lines, widget, width=width,
                                       default_hint="  ↑/↓ to select · Enter to view · x to stop · Esc to close")
        return lines

    def _styled_mcp_panel_lines(self, widget: CommandBrowserWidget, *, width: int) -> list[StyledLine]:
        if widget.view_kind in {"mcp_detail", "mcp_tools"}:
            return self._styled_detail_command_browser_lines(widget, width=width)
        count = len(widget.items)
        lines = self._styled_panel_header_lines(
            widget,
            width=width,
            defaults=(
                "  Manage MCP servers",
                f"  {count} server" + ("s" if count != 1 else ""),
            ),
        )
        previous_section = ""
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            previous_section = self._append_panel_section_heading(
                lines,
                width=width,
                title=item.section_title,
                previous_title=previous_section,
                scope="mcp",
            )
            lines.append(self._mcp_entry_line(item, width=width, active=active))
        self._append_panel_footer_hint(lines, widget, width=width,
                                       default_hint="  ↑/↓ to navigate · Enter to confirm · Esc to cancel")
        return lines

    def _styled_config_panel_lines(self, widget: CommandBrowserWidget, *, width: int) -> list[StyledLine]:
        lines = self._styled_panel_header_lines(
            widget,
            width=width,
            defaults=("  Config",),
        )
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            lines.append(self._command_entry_line(item, width=width, active=active))
        self._append_panel_footer_hint(lines, widget, width=width, default_hint="")
        return lines

    def _styled_generic_panel_command_lines(
            self,
            widget: CommandBrowserWidget,
            *,
            width: int,
    ) -> list[StyledLine]:
        lines = self._styled_panel_header_lines(
            widget,
            width=width,
            defaults=(
                (f"  {self._surface_title_from_value(widget.descriptor.title)}",) if widget.descriptor.title.strip() else ()),
        )
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            lines.append(self._command_entry_line(item, width=width, active=active))
        if widget.detail_text:
            lines.append(tuple())
            for line in widget.detail_text.splitlines():
                lines.append(((self._detail_line_style(line), self._truncate(line, width)),))
        self._append_panel_footer_hint(lines, widget, width=width, default_hint="")
        return lines

    def _styled_detail_command_browser_lines(
            self,
            widget: CommandBrowserWidget,
            *,
            width: int,
    ) -> list[StyledLine]:
        lines = self._styled_panel_header_lines(widget, width=width, defaults=())
        for index, item in enumerate(widget.items):
            active = index == widget.focused_index
            lines.append(self._command_entry_line(item, width=width, active=active))
        if widget.detail_text:
            if lines and widget.items:
                lines.append(tuple())
            for line in widget.detail_text.splitlines():
                lines.append(((self._detail_line_style(line), self._truncate(line, width)),))
        self._append_panel_footer_hint(lines, widget, width=width, default_hint="")
        return lines

    def _styled_panel_header_lines(
            self,
            widget: CommandBrowserWidget,
            *,
            width: int,
            defaults: tuple[str, ...],
    ) -> list[StyledLine]:
        source_lines = widget.header_lines or defaults
        lines: list[StyledLine] = []
        if not source_lines:
            return lines
        for index, line in enumerate(source_lines):
            if not line:
                lines.append(tuple())
                continue
            style = self._panel_header_style(line, index=index)
            lines.append(((style, self._truncate(line, width)),))
        if widget.items:
            lines.append(tuple())
        return lines

    def _append_panel_footer_hint(
            self,
            lines: list[StyledLine],
            widget: CommandBrowserWidget,
            *,
            width: int,
            default_hint: str,
    ) -> None:
        hint = widget.footer_hint or default_hint
        if not hint:
            return
        lines.append(tuple())
        lines.append(((self._theme.body_muted_style, self._truncate(hint, width)),))

    def _append_panel_section_heading(
            self,
            lines: list[StyledLine],
            *,
            width: int,
            title: str,
            previous_title: str,
            scope: str,
    ) -> str:
        if not title or title == previous_title:
            return previous_title
        if previous_title:
            lines.append(tuple())
        lines.append(((self._section_heading_style(title, scope=scope), self._truncate(title, width)),))
        return title

    def _panel_header_style(self, line: str, *, index: int) -> str:
        if line.startswith("  ╭") or line.startswith("  │") or line.startswith("  ╰"):
            return self._theme.body_question_style
        stripped = line.strip()
        if not stripped:
            return ""
        if index == 0:
            return self._theme.choice_question_style
        if stripped in {"Output:", "Progress", "Prompt", "Result", "Error"}:
            return self._theme.choice_question_style
        if stripped.startswith("Showing "):
            return self._theme.body_muted_style
        return self._theme.command_inactive_style

    def _detail_line_style(self, line: str) -> str:
        if line.startswith("  ╭") or line.startswith("  │") or line.startswith("  ╰"):
            return self._theme.body_question_style
        if line.startswith("  │ "):
            return self._theme.command_inactive_style
        if line.strip().startswith("Showing "):
            return self._theme.body_muted_style
        if line.strip() in {"Progress", "Prompt", "Result", "Error"}:
            return self._theme.choice_question_style
        return self._theme.command_inactive_style

    def _styled_task_preview_lines(self, widget: TaskPreviewWidget, *, width: int) -> list[StyledLine]:
        if not widget.jobs:
            return [((self._theme.task_preview_style, self._truncate("No active tasks", width)),)]
        return [
            ((self._theme.task_preview_style, self._truncate(
                f"{self._theme.activity_bullet} {job.title}{f' · {job.preview}' if job.preview else ''}",
                width,
            )),)
            for job in widget.jobs[: widget.max_items]
        ]

    def _styled_stream_lines(self, widget: StreamWidget, *, width: int, slot: BoxSlot) -> list[StyledLine]:
        if not widget.lines:
            return []
        lines: list[StyledLine] = []
        for line in widget.lines:
            if line.fragments:
                lines.append(self._trim_fragments(line.fragments, width))
                continue
            if slot == BoxSlot.FOOTER:
                lines.append(self._styled_footer_line(line, width=width))
                continue
            style = self._stream_style(line.source, slot=slot)
            text = self._truncate(line.text, width)
            lines.append(((style, text),))
        return lines

    def _styled_footer_line(self, line: StreamLine, *, width: int) -> StyledLine:
        left_text, right_text = self._split_footer_text(line.text)
        if left_text:
            return self._render_footer_status_line(
                width=width,
                left_text=left_text,
                right_text=right_text,
            )
        style = self._stream_style(line.source, slot=BoxSlot.FOOTER)
        text = self._truncate(right_text or line.text, width)
        padding = max(width - len(text), 0)
        return (("", " " * padding), (style, text))

    @staticmethod
    def _split_footer_text(text: str) -> tuple[str, str]:
        left, separator, right = text.rpartition("    ")
        if separator and left.strip() and right.strip():
            return left.strip(), right.strip()
        return "", text.strip()

    @staticmethod
    def _uses_formatted_block(widgets: tuple[Widget, ...]) -> bool:
        return any(isinstance(widget, FormattedBlockWidget) for widget in widgets)

    def _render_footer_status_line(
            self,
            *,
            width: int,
            left_text: str,
            right_text: str,
    ) -> StyledLine:
        if width <= 0:
            return tuple()
        left_prefix = "[ "
        left_suffix = " ]"
        gap = 2 if right_text else 0
        available = max(width - len(left_prefix) - len(left_suffix) - gap, 1)
        left_budget = max(16, available // 2)
        right_budget = max(24, available - left_budget) if right_text else 0
        if right_text and left_budget + right_budget > available:
            overflow = left_budget + right_budget - available
            if right_budget > 24:
                shrink = min(overflow, right_budget - 24)
                right_budget -= shrink
                overflow -= shrink
            if overflow > 0:
                left_budget = max(left_budget - overflow, 1)

        trimmed_left = self._truncate(left_text, left_budget)
        trimmed_right = self._truncate(
            right_text,
            max(available - len(trimmed_left), 1) if right_text else 0,
        )
        left_len = len(left_prefix) + len(trimmed_left) + len(left_suffix)
        right_len = len(trimmed_right)
        spacer_width = max(width - left_len - right_len, gap if right_text else 0)
        return (
            (self._theme.footer_muted_style, left_prefix),
            (self._theme.footer_text_style, trimmed_left),
            (self._theme.footer_muted_style, left_suffix),
            ("", " " * spacer_width),
            (self._theme.footer_text_style, trimmed_right),
        )

    def _stream_style(self, source: str, *, slot: BoxSlot) -> str:
        if slot == BoxSlot.FOOTER:
            if source == "muted":
                return self._theme.footer_muted_style
            return self._theme.footer_text_style
        if source == "accent":
            return self._theme.body_accent_style
        if source == "info":
            return self._theme.body_info_style
        if source == "question":
            return self._theme.body_question_style
        if source == "muted":
            return self._theme.body_muted_style
        if source == "user":
            return self._theme.body_user_style
        if source == "assistant":
            return self._theme.body_assistant_style
        if source in {"system", "runtime"}:
            return self._theme.body_system_style
        if source == "tool":
            return self._theme.body_tool_style
        return self._theme.body_assistant_style

    def _surface_chrome_style(self, slot: BoxSlot) -> tuple[str, str]:
        if slot == BoxSlot.OVERLAY:
            return self._theme.overlay_border_style, self._theme.overlay_title_style
        if slot == BoxSlot.MODAL:
            return self._theme.modal_border_style, self._theme.modal_title_style
        return self._theme.panel_border_style, self._theme.panel_title_style

    def _surface_title(self, node: SurfaceNode) -> str:
        title = (node.descriptor.payload or node.descriptor.title or "").strip()
        if not title:
            return ""
        title_map = {
            "prompt_permission": "Permission",
            "permission": "Permission",
            "question": "Question",
            "btw": "BTW",
            "tasks": "Tasks",
            "team": "Team",
            "config": "Config",
            "mcp": "MCP",
            "model_selector": "Model",
            "session_selector": "Resume",
            "rewind_selector": "Rewind",
        }
        return title_map.get(title, title.replace("_", " ").title())

    def _panel_uses_separator(self, frame: SurfaceFrame) -> bool:
        payload = (frame.payload or "").strip()
        return payload not in {"team", "team_panel"}

    def _clip_panel_lines(
            self,
            widgets: tuple[Widget, ...],
            *,
            lines: list[StyledLine],
            content_height: int,
    ) -> list[StyledLine]:
        if content_height <= 0 or len(lines) <= content_height:
            return lines
        command_widget = self._command_browser_widget(widgets)
        if command_widget is None or self._panel_scope(command_widget) != "mcp":
            return lines
        focus_line = self._panel_focus_line(command_widget)
        target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
        start = max(0, min(target - content_height // 2, len(lines) - content_height))
        end = start + content_height
        visible = list(lines[start:end])
        if start > 0 and visible:
            visible[0] = ((self._theme.body_muted_style, "  ↑"),)
        if end < len(lines) and visible:
            visible[-1] = ((self._theme.body_muted_style, "  ↓"),)
        return visible

    def _panel_scope(self, widget: CommandBrowserWidget) -> str:
        for value in (widget.scope_id, widget.descriptor.title, widget.widget_id):
            normalized = str(value or "").strip().lower()
            if not normalized:
                continue
            if "team" in normalized:
                return "team"
            if "task" in normalized:
                return "tasks"
            if "mcp" in normalized:
                return "mcp"
            if "config" in normalized:
                return "config"
        return ""

    def _panel_focus_line(self, widget: CommandBrowserWidget) -> int | None:
        if not widget.items:
            return None
        line_index = len(widget.header_lines)
        if widget.items:
            line_index += 1
        previous_section = ""
        for index, item in enumerate(widget.items):
            if item.section_title and item.section_title != previous_section:
                if previous_section:
                    line_index += 1
                line_index += 1
                previous_section = item.section_title
            if index == widget.focused_index:
                return line_index
            line_index += 1
        return None

    def _command_entry_line(
            self,
            item: CommandItem,
            *,
            width: int,
            active: bool,
    ) -> StyledLine:
        prefix_fragments = self._panel_active_prefix(active=active)
        base_style = self._theme.command_active_style if active else (
                    item.line_style or self._command_item_style(item.status))
        status_style = self._command_status_style(item.status)
        label_prefix = f"{item.label}"
        available = max(width - self._fragments_length(prefix_fragments), 1)
        if item.status:
            status_text = f" · {item.status}"
            label_budget = max(available - len(status_text), 1)
            label_text = self._truncate(label_prefix, label_budget)
            fragments = [
                *prefix_fragments,
                (base_style, label_text),
                (status_style, self._truncate(status_text, max(available - len(label_text), 0))),
            ]
            return self._trim_fragments(tuple(fragments), width)
        return self._trim_fragments(tuple([*prefix_fragments, (base_style, self._truncate(label_prefix, available))]),
                                    width)

    def _task_entry_line(
            self,
            item: CommandItem,
            *,
            width: int,
            active: bool,
    ) -> StyledLine:
        style = self._theme.command_active_style if active else (
                item.line_style or self._task_item_style(item.status)
        )
        prefix = f"  {self._theme.active_pointer} " if active else "    "
        line = f"{prefix}{item.label}"
        if item.status:
            line += f" ({item.status})"
        return ((style, self._truncate(line, width)),)

    def _mcp_entry_line(
            self,
            item: CommandItem,
            *,
            width: int,
            active: bool,
    ) -> StyledLine:
        prefix = f"  {self._theme.active_pointer} " if active else "    "
        style = self._theme.command_active_style if active else (
                item.line_style or self._mcp_item_style(item.status)
        )
        line = f"{prefix}{item.label}"
        if item.status:
            line += f" · {item.status}"
        return ((style, self._truncate(line, width)),)

    def _panel_active_prefix(self, *, active: bool) -> list[Fragment]:
        if active:
            return [
                (self._theme.command_active_style, f"  {self._theme.active_pointer} "),
            ]
        return [
            ("", "    "),
        ]

    def _team_row_prefix(self, *, marker: str, active: bool) -> list[Fragment]:
        if active:
            return [
                (self._theme.command_active_style, self._theme.active_pointer),
                (self._theme.body_muted_style, marker),
                (self._theme.body_muted_style, " "),
            ]
        return [
            (self._theme.body_muted_style, marker),
            (self._theme.body_muted_style, " "),
        ]

    def _command_item_style(self, status: str) -> str:
        value = status.lower()
        if any(token in value for token in ("failed", "error", "reject")):
            return "fg:#fca5a5"
        if any(token in value for token in ("running", "busy", "allow")):
            return "fg:#ffffff"
        if any(token in value for token in ("connected", "enabled")):
            return "fg:#34d399"
        if any(token in value for token in ("done", "completed", "disabled", "idle")):
            return "fg:#9ca3af"
        return self._theme.command_inactive_style

    def _command_status_style(self, status: str) -> str:
        value = status.lower()
        if any(token in value for token in ("failed", "error", "reject")):
            return "fg:#fca5a5"
        if any(token in value for token in ("connected", "enabled")):
            return "fg:#34d399"
        if any(token in value for token in ("running", "busy", "allow")):
            return "fg:#ffffff"
        if "unknown" in value:
            return "fg:#fbbf24"
        if any(token in value for token in ("idle", "done", "completed", "disabled")):
            return "fg:#9ca3af"
        return self._theme.command_status_style

    def _task_item_style(self, status: str) -> str:
        value = status.lower()
        if any(token in value for token in ("failed", "error")):
            return "fg:#fca5a5"
        if "running" in value:
            return "fg:#ffffff"
        if any(token in value for token in ("completed", "done", "idle")):
            return "fg:#9ca3af"
        return self._theme.command_inactive_style

    def _mcp_item_style(self, status: str) -> str:
        value = status.lower()
        if any(token in value for token in ("failed", "error")):
            return "fg:#fca5a5"
        if any(token in value for token in ("connected", "enabled")):
            return "fg:#34d399"
        if "unknown" in value:
            return "fg:#fbbf24"
        if "disabled" in value:
            return "fg:#9ca3af"
        return self._theme.command_inactive_style

    def _section_heading_style(self, title: str, *, scope: str) -> str:
        stripped = title.strip()
        if scope == "mcp" and stripped != "builtin":
            return self._theme.body_muted_style
        return "bold fg:#d1d5db"

    @staticmethod
    def _team_label(label: str) -> str:
        if label == "team-lead":
            return "@main"
        if label.startswith("@"):
            return label
        return f"@{label}"

    def _team_identity_style(self, label: str, *, active: bool, is_lead: bool, is_hide: bool) -> str:
        if is_hide:
            return self._theme.choice_question_style
        if is_lead:
            return "bold fg:#ffffff"
        color = self._team_identity_color(label)
        prefix = "bold " if active else ""
        return f"{prefix}fg:{color}"

    @staticmethod
    def _team_identity_color(label: str) -> str:
        digest = md5(label.encode("utf-8")).digest()
        return _TEAMMATE_COLOR_PALETTE[digest[0] % len(_TEAMMATE_COLOR_PALETTE)]

    def _surface_title_from_value(self, value: str) -> str:
        title_map = {
            "prompt_permission": "Permission",
            "permission": "Permission",
            "question": "Question",
            "btw": "BTW",
            "tasks": "Tasks",
            "team": "Team",
            "config": "Config",
            "mcp": "MCP",
            "model_selector": "Model",
            "session_selector": "Resume",
            "rewind_selector": "Rewind",
        }
        normalized = (value or "").strip()
        if not normalized:
            return ""
        return title_map.get(normalized, normalized.replace("_", " ").title())

    @staticmethod
    def _fragments_length(fragments: list[Fragment]) -> int:
        return sum(len(text) for _style, text in fragments)

    @staticmethod
    def _input_widget(widgets: tuple[Widget, ...]) -> TextInputWidget | None:
        for widget in widgets:
            if isinstance(widget, TextInputWidget):
                return widget
        return None

    @staticmethod
    def _command_browser_widget(widgets: tuple[Widget, ...]) -> CommandBrowserWidget | None:
        for widget in widgets:
            if isinstance(widget, CommandBrowserWidget):
                return widget
        return None

    def _dock_separator_line(self, width: int, *, label: str = ""):
        line_width = max(width, 0)
        value = (label or "").strip()

        def _builder(style: str) -> StyledLine:
            if line_width <= 0:
                return tuple()
            if not value:
                return ((style, self._theme.dock_separator * line_width),)
            decorated = f"{self._theme.horizontal * 2}{value}{self._theme.horizontal * 2}"
            if len(decorated) >= line_width:
                return ((style, decorated[:line_width]),)
            prefix = self._theme.dock_separator * max(line_width - len(decorated), 0)
            return (
                (style, prefix),
                (self._theme.input_frame_label_style, decorated),
            )

        return _builder

    @staticmethod
    def _pad_text(text: str, width: int, *, style: str) -> list[Fragment]:
        padded = text[:width]
        remainder = max(width - len(padded), 0)
        fragments: list[Fragment] = []
        if padded:
            fragments.append((style, padded))
        if remainder > 0:
            fragments.append(("", " " * remainder))
        return fragments

    @staticmethod
    def _trim_fragments(fragments: StyledLine, width: int) -> StyledLine:
        if width <= 0:
            return tuple()
        trimmed: list[Fragment] = []
        remaining = width
        for style, text in fragments:
            if remaining <= 0:
                break
            if not text:
                continue
            part = text[:remaining]
            trimmed.append((style, part))
            remaining -= len(part)
        return tuple(trimmed)

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return text[:1]
        return text[: width - 1] + "…"

    def _hero_card_renderable(self, widget: HeroCardWidget, *, width: int):
        inset = min(self._theme.hero_inset, max(width // 8, 0))
        available_width = max(width - inset, 12)
        logo_padding = self._leading_logo_padding(widget.logo_lines)
        greeting_text = f"{logo_padding}{widget.greeting}"
        left_candidates = [
            len(greeting_text),
            *(len(line) for line in widget.logo_lines),
            *(len(f"{logo_padding}{line}") for line in widget.meta_lines),
        ]
        right_candidates = [
            len(widget.tips_title),
            *(len(line) for line in widget.tips_lines),
        ]
        left_width = self._clamp(max(left_candidates, default=0), 34, 60)
        right_width = self._clamp(max(right_candidates, default=0), 24, 38)
        preferred = left_width + right_width + 10
        upper = max(min(self._theme.hero_max_width, available_width), 56)
        lower = min(self._theme.hero_min_width, upper)
        panel_width = self._clamp(preferred, lower, upper)

        left_group = Group(
            Text(greeting_text, style=_prompt_style_to_rich_style(self._theme.hero_greeting_style)),
            Text(""),
            Text("\n".join(widget.logo_lines), style=_prompt_style_to_rich_style(self._theme.hero_logo_style)),
            Text(""),
            *[
                Text(
                    f"{logo_padding}{line}",
                    style=_prompt_style_to_rich_style(self._theme.hero_meta_style),
                    overflow="fold",
                    no_wrap=False,
                )
                for line in widget.meta_lines
            ],
        )
        right_group = Group(
            Text(widget.tips_title, style=_prompt_style_to_rich_style(self._theme.hero_tip_title_style)),
            *[
                Text(line, style=_prompt_style_to_rich_style(self._theme.hero_tip_text_style))
                for line in widget.tips_lines
            ],
        )
        layout = Table.grid(expand=True, padding=(0, 1))
        layout.add_column(ratio=8)
        layout.add_column(width=1)
        layout.add_column(ratio=4)
        layout.add_row(
            Align.left(left_group, vertical="middle"),
            Text("│", style=_prompt_style_to_rich_style(self._theme.chrome_border_style)),
            right_group,
        )
        title = Text(widget.eyebrow, style=_prompt_style_to_rich_style(self._theme.hero_title_style))
        return Align.left(
            Panel(
                layout,
                box=box.ROUNDED,
                border_style=_prompt_style_to_rich_style(self._theme.chrome_border_style),
                title=title,
                title_align="left",
                width=panel_width,
                padding=(1, 1),
            ),
            vertical="top",
        )

    @staticmethod
    def _clamp(value: int, lower: int, upper: int) -> int:
        if lower > upper:
            lower = upper
        return max(lower, min(value, upper))

    @staticmethod
    def _leading_logo_padding(lines: tuple[str, ...]) -> str:
        prefixes = [len(line) - len(line.lstrip(" ")) for line in lines if line.strip()]
        if not prefixes:
            return ""
        return " " * min(prefixes)
