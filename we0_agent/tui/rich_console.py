from __future__ import annotations

import math

from rich.console import Console, ConsoleOptions, RenderResult, RenderableType
from rich.console import JustifyMethod
from rich.markdown import (
    BlockQuote,
    CodeBlock,
    Heading,
    HorizontalRule,
    Markdown,
    TableDataElement,
    TableElement,
)
from rich.segment import Segment
from rich.syntax import Syntax
from rich.text import Text
from rich.theme import Theme

from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import resolve_teammate_rich_color

_REJECTION_TEXT_MARKERS = (
    "[request interrupted by user]",
    "[request interrupted by user for tool use]",
    "the user rejected permission to use this specific tool call.",
    "the user rejected permission to use this specific tool call with the following feedback:",
    "permission rejected by user",
    "the user dismissed this question",
    "shutdown rejected.",
    "plan approval rejected.",
)

def _rich_color(color: str) -> str:
    return resolve_teammate_rich_color(color)


def _build_markdown_theme() -> Theme:
    palette = TuiThemeCatalog.palette()
    return Theme(
        {
            "markdown.paragraph": "none",
            "markdown.block_quote": _rich_color(palette.inactive),
            "markdown.hr": _rich_color(palette.subtle),
            "markdown.item": "none",
            "markdown.item.bullet": "none",
            "markdown.item.number": "none",
            "markdown.link": f"underline {_rich_color(palette.suggestion)}",
            "markdown.link_url": f"underline {_rich_color(palette.suggestion)}",
            "markdown.h1": f"bold {_rich_color(palette.text)}",
            "markdown.h1.border": "none",
            "markdown.h2": f"bold {_rich_color(palette.text)}",
            "markdown.h3": f"bold {_rich_color(palette.text)}",
            "markdown.h4": f"bold {_rich_color(palette.text)}",
            "markdown.h5": f"bold {_rich_color(palette.text)}",
            "markdown.h6": f"bold {_rich_color(palette.text)}",
            "markdown.em": "italic",
            "markdown.strong": "bold",
            "markdown.s": f"strike {_rich_color(palette.inactive)}",
            "markdown.code": f"bold {_rich_color(palette.suggestion)}",
            "markdown.table.border": _rich_color(palette.subtle),
            "markdown.table.header": f"bold {_rich_color(palette.text)}",
            "status.spinner": "none",
        },
        inherit=True,
    )

class ThemeAwareConsole:
    @staticmethod
    def _console() -> Console:
        return Console(highlight=False, theme=_build_markdown_theme())

    @property
    def options(self) -> ConsoleOptions:
        return self._console().options

    def render_lines(self, *args, **kwargs):
        return self._console().render_lines(*args, **kwargs)

    def print(self, *args, **kwargs) -> None:
        self._console().print(*args, **kwargs)


class _TuiHeading(Heading):
    LEVEL_ALIGN = {
        "h1": "left",
        "h2": "left",
        "h3": "left",
        "h4": "left",
        "h5": "left",
        "h6": "left",
    }


class _TuiBlockQuote(BlockQuote):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = self.style
        render_options = options.update(width=max(options.max_width - 2, 1))
        lines = console.render_lines(
            self.elements,
            render_options,
            style=style,
            pad=False,
            new_lines=False,
        )
        prefix = Segment("│ ", style)
        for index, line in enumerate(lines):
            yield prefix
            yield from line
            if index != len(lines) - 1:
                yield Segment.line()


class _TuiCodeBlock(CodeBlock):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        code = str(self.text).rstrip()
        if TuiThemeCatalog.syntax_highlighting_disabled():
            yield Text(code, style=_rich_color(TuiThemeCatalog.palette().text))
            return
        syntax = Syntax(
            code,
            self.lexer_name,
            theme=TuiThemeCatalog.syntax_theme_name(),
            word_wrap=True,
            background_color="default",
            padding=0,
        )
        yield syntax


class _TuiHorizontalRule(HorizontalRule):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("markdown.hr", default="none")
        yield Text("---", style=style)


class _TuiTableElement(TableElement):
    _SAFETY_MARGIN = 4
    _MIN_COLUMN_WIDTH = 3
    _MAX_ROW_LINES = 4
    _WRAP_INDENT = "  "
    _VERTICAL_SEPARATOR_MAX_WIDTH = 40

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        header_cells = self._header_cells()
        if not header_cells:
            return

        column_widths, needs_hard_wrap = self._column_layout(
            max_width=max(options.max_width, 1)
        )
        border_style = console.get_style("markdown.table.border", default="none")
        header_style = console.get_style("markdown.table.header", default="none")

        if self._should_use_vertical_format(
                console,
                column_widths=column_widths,
                needs_hard_wrap=needs_hard_wrap,
                header_style=header_style,
        ):
            yield from self._render_vertical(
                console,
                options,
                header_style=header_style,
                border_style=border_style,
            )
            return

        lines = self._render_horizontal(
            console,
            column_widths=column_widths,
            needs_hard_wrap=needs_hard_wrap,
            header_style=header_style,
            border_style=border_style,
        )
        max_line_width = max(
            (sum(segment.cell_length for segment in line) for line in lines),
            default=0,
        )
        if max_line_width > max(options.max_width - self._SAFETY_MARGIN, 1):
            yield from self._render_vertical(
                console,
                options,
                header_style=header_style,
                border_style=border_style,
            )
            return

        for index, line in enumerate(lines):
            yield from line
            if index != len(lines) - 1:
                yield Segment.line()

    def _render_horizontal(
            self,
            console: Console,
            *,
            column_widths: list[int],
            needs_hard_wrap: bool,
            header_style,
            border_style,
    ) -> list[list[Segment]]:
        body_rows = self._body_rows()
        lines: list[list[Segment]] = [
            self._render_border_line(column_widths, kind="top", border_style=border_style),
            *self._render_row_lines(
                console,
                self._header_cells(),
                column_widths=column_widths,
                is_header=True,
                needs_hard_wrap=needs_hard_wrap,
                header_style=header_style,
                border_style=border_style,
            ),
            self._render_border_line(column_widths, kind="middle", border_style=border_style),
        ]
        for index, row in enumerate(body_rows):
            lines.extend(
                self._render_row_lines(
                    console,
                    row,
                    column_widths=column_widths,
                    is_header=False,
                    needs_hard_wrap=needs_hard_wrap,
                    header_style=header_style,
                    border_style=border_style,
                )
            )
            if index != len(body_rows) - 1:
                lines.append(
                    self._render_border_line(
                        column_widths,
                        kind="middle",
                        border_style=border_style,
                    )
                )
        lines.append(
            self._render_border_line(column_widths, kind="bottom", border_style=border_style)
        )
        return lines

    def _render_vertical(
            self,
            console: Console,
            options: ConsoleOptions,
            *,
            header_style,
            border_style,
    ) -> RenderResult:
        terminal_width = max(options.max_width - self._SAFETY_MARGIN, 10)
        separator_width = max(
            min(terminal_width - 1, self._VERTICAL_SEPARATOR_MAX_WIDTH),
            1,
        )
        separator = [Segment("─" * separator_width, border_style)]
        header_cells = self._header_cells()
        body_rows = self._body_rows()

        for row_index, row in enumerate(body_rows):
            if row_index > 0:
                yield from separator
                yield Segment.line()
            for column_index, cell in enumerate(row):
                label = header_cells[column_index].content.copy()
                label.rstrip()
                label.stylize(header_style)
                value = cell.content.copy()
                value.rstrip()
                label_width = label.cell_len
                value_width = max(terminal_width - label_width - 2, 1)
                wrapped_value = list(
                    value.wrap(
                        console,
                        value_width,
                        justify="left",
                        overflow="fold",
                    )
                ) or [Text("")]
                first_line = [
                    *list(label.render(console)),
                    Segment(": "),
                    *list(wrapped_value[0].render(console)),
                ]
                yield from first_line
                for continuation in wrapped_value[1:]:
                    yield Segment.line()
                    yield Segment(self._WRAP_INDENT)
                    yield from continuation.render(console)
                if column_index != len(row) - 1:
                    yield Segment.line()

    def _should_use_vertical_format(
            self,
            console: Console,
            *,
            column_widths: list[int],
            needs_hard_wrap: bool,
            header_style,
    ) -> bool:
        max_row_lines = self._row_height(
            console,
            self._header_cells(),
            column_widths=column_widths,
            is_header=True,
            needs_hard_wrap=needs_hard_wrap,
            header_style=header_style,
        )
        for row in self._body_rows():
            max_row_lines = max(
                max_row_lines,
                self._row_height(
                    console,
                    row,
                    column_widths=column_widths,
                    is_header=False,
                    needs_hard_wrap=needs_hard_wrap,
                    header_style=header_style,
                ),
            )
        return max_row_lines > self._MAX_ROW_LINES

    def _row_height(
            self,
            console: Console,
            cells: list[TableDataElement],
            *,
            column_widths: list[int],
            is_header: bool,
            needs_hard_wrap: bool,
            header_style,
    ) -> int:
        return max(
            len(
                self._wrap_cell_lines(
                    console,
                    cell,
                    width=column_widths[index],
                    is_header=is_header,
                    needs_hard_wrap=needs_hard_wrap,
                    header_style=header_style,
                )
            )
            for index, cell in enumerate(cells)
        ) if cells else 1

    def _render_row_lines(
            self,
            console: Console,
            cells: list[TableDataElement],
            *,
            column_widths: list[int],
            is_header: bool,
            needs_hard_wrap: bool,
            header_style,
            border_style,
    ) -> list[list[Segment]]:
        wrapped_cells = [
            self._wrap_cell_lines(
                console,
                cell,
                width=column_widths[index],
                is_header=is_header,
                needs_hard_wrap=needs_hard_wrap,
                header_style=header_style,
            )
            for index, cell in enumerate(cells)
        ]
        row_height = max((len(lines) for lines in wrapped_cells), default=1)
        vertical_offsets = [
            math.floor((row_height - len(lines)) / 2)
            for lines in wrapped_cells
        ]
        rendered: list[list[Segment]] = []
        for line_index in range(row_height):
            row_segments: list[Segment] = [Segment("│", border_style)]
            for column_index, cell_lines in enumerate(wrapped_cells):
                offset = vertical_offsets[column_index]
                content_index = line_index - offset
                row_segments.append(Segment(" "))
                if 0 <= content_index < len(cell_lines):
                    row_segments.extend(cell_lines[content_index])
                else:
                    row_segments.append(Segment(" " * column_widths[column_index]))
                row_segments.append(Segment(" "))
                row_segments.append(Segment("│", border_style))
            rendered.append(row_segments)
        return rendered

    def _render_border_line(
            self,
            column_widths: list[int],
            *,
            kind: str,
            border_style,
    ) -> list[Segment]:
        left, mid, junction, right = {
            "top": ("┌", "─", "┬", "┐"),
            "middle": ("├", "─", "┼", "┤"),
            "bottom": ("└", "─", "┴", "┘"),
        }[kind]
        segments: list[Segment] = [Segment(left, border_style)]
        for index, width in enumerate(column_widths):
            segments.append(Segment(mid * (width + 2), border_style))
            segments.append(
                Segment(junction if index != len(column_widths) - 1 else right, border_style)
            )
        return segments

    def _column_layout(self, *, max_width: int) -> tuple[list[int], bool]:
        header_cells = self._header_cells()
        body_rows = self._body_rows()
        column_count = len(header_cells)
        min_widths: list[int] = []
        ideal_widths: list[int] = []
        for column_index in range(column_count):
            column_cells = [header_cells[column_index]]
            column_cells.extend(
                row[column_index]
                for row in body_rows
                if column_index < len(row)
            )
            min_widths.append(
                max(self._cell_min_width(cell) for cell in column_cells)
            )
            ideal_widths.append(
                max(self._cell_ideal_width(cell) for cell in column_cells)
            )

        border_overhead = 1 + column_count * 3
        available_width = max(
            max_width - border_overhead - self._SAFETY_MARGIN,
            column_count * self._MIN_COLUMN_WIDTH,
        )

        total_min = sum(min_widths)
        total_ideal = sum(ideal_widths)
        if total_ideal <= available_width:
            return ideal_widths, False

        if total_min <= available_width:
            widths = list(min_widths)
            extra_space = available_width - total_min
            overflows = [ideal - minimum for ideal, minimum in zip(ideal_widths, min_widths)]
            total_overflow = sum(overflows)
            fractional_parts: list[tuple[float, int]] = []
            for index, overflow in enumerate(overflows):
                if total_overflow <= 0 or overflow <= 0:
                    fractional_parts.append((0.0, index))
                    continue
                raw_extra = (overflow / total_overflow) * extra_space
                applied = math.floor(raw_extra)
                widths[index] += applied
                fractional_parts.append((raw_extra - applied, index))
            remainder = available_width - sum(widths)
            for _fraction, index in sorted(fractional_parts, reverse=True):
                if remainder <= 0:
                    break
                widths[index] += 1
                remainder -= 1
            return widths, False

        scale = available_width / total_min
        widths = [
            max(math.floor(width * scale), self._MIN_COLUMN_WIDTH)
            for width in min_widths
        ]
        while sum(widths) > available_width:
            widest_index = max(
                (
                    index
                    for index, width in enumerate(widths)
                    if width > self._MIN_COLUMN_WIDTH
                ),
                key=lambda index: widths[index],
                default=None,
            )
            if widest_index is None:
                break
            widths[widest_index] -= 1
        while sum(widths) < available_width:
            widest_index = max(
                range(len(widths)),
                key=lambda index: min_widths[index] - widths[index],
                default=0,
            )
            widths[widest_index] += 1
        return widths, True

    @staticmethod
    def _cell_min_width(cell: TableDataElement) -> int:
        words = [
            word
            for line in cell.content.plain.splitlines()
            for word in line.split()
            if word
        ]
        if not words:
            return _TuiTableElement._MIN_COLUMN_WIDTH
        return max(
            max(Text(word).cell_len for word in words),
            _TuiTableElement._MIN_COLUMN_WIDTH,
        )

    @staticmethod
    def _cell_ideal_width(cell: TableDataElement) -> int:
        lines = cell.content.plain.splitlines() or [cell.content.plain]
        return max(
            max(Text(line).cell_len, _TuiTableElement._MIN_COLUMN_WIDTH)
            for line in lines
        )

    @staticmethod
    def _cell_justify(cell: TableDataElement) -> JustifyMethod:
        justify = getattr(cell, "justify", "default")
        if justify in {"left", "center", "right"}:
            return justify
        return "left"

    def _header_cells(self) -> list[TableDataElement]:
        if self.header is None or self.header.row is None:
            return []
        return list(self.header.row.cells)

    def _body_rows(self) -> list[list[TableDataElement]]:
        if self.body is None:
            return []
        return [list(row.cells) for row in self.body.rows]

    def _wrap_cell_lines(
            self,
            console: Console,
            cell: TableDataElement,
            *,
            width: int,
            is_header: bool,
            needs_hard_wrap: bool,
            header_style,
    ) -> list[list[Segment]]:
        text = cell.content.copy()
        text.rstrip()
        if is_header:
            text.stylize(header_style)
        justify = "center" if is_header else self._cell_justify(cell)
        wrapped_lines = list(
            text.wrap(
                console,
                max(width, 1),
                justify=justify,
                overflow="fold" if needs_hard_wrap else "fold",
            )
        ) or [Text("")]
        return [
            Segment.adjust_line_length(list(line.render(console)), width, pad=True)
            for line in wrapped_lines
        ]


class TuiMarkdown(Markdown):
    elements = {
        **Markdown.elements,
        "heading_open": _TuiHeading,
        "fence": _TuiCodeBlock,
        "code_block": _TuiCodeBlock,
        "blockquote_open": _TuiBlockQuote,
        "hr": _TuiHorizontalRule,
        "table_open": _TuiTableElement,
    }


class _MarkdownRenderable:
    def __init__(self, markup: str, *, prefix: str | None = None) -> None:
        self._prefix = prefix
        self._markdown = TuiMarkdown(markup)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(
            self._markdown,
            options.update(height=None),
            pad=False,
            new_lines=False,
        )
        lines = self._trim_blank_margins(lines)
        if not lines:
            if self._prefix:
                yield Segment(self._prefix)
            return
        for index, line in enumerate(lines):
            if index == 0 and self._prefix:
                yield Segment(self._prefix)
            yield from line
            if index != len(lines) - 1:
                yield Segment.line()

    @staticmethod
    def _trim_blank_margins(lines: list[list[Segment]]) -> list[list[Segment]]:
        start = 0
        end = len(lines)
        while start < end and not "".join(segment.text for segment in lines[start]).strip():
            start += 1
        while end > start and not "".join(segment.text for segment in lines[end - 1]).strip():
            end -= 1
        return lines[start:end]


def render_markdown(markup: str, *, prefix: str | None = None) -> RenderableType:
    return _MarkdownRenderable(markup, prefix=prefix)


def is_rejection_text(text: str) -> bool:
    normalized = (text or "").strip().lower()
    if not normalized:
        return False
    return any(
        normalized == marker or normalized.startswith(marker)
        for marker in _REJECTION_TEXT_MARKERS
    )


def render_assistant_text(markup: str, *, prefix: str | None = None) -> RenderableType:
    if not is_rejection_text(markup):
        return render_markdown(markup, prefix=prefix)

    lines = (markup or "").splitlines() or [""]
    palette = TuiThemeCatalog.palette()
    rendered = Text()
    for index, line in enumerate(lines):
        line_prefix = prefix if index == 0 else (" " * len(prefix) if prefix else "")
        rendered.append(f"{line_prefix or ''}{line}", style=f"bold {_rich_color(palette.error)}")
        if index != len(lines) - 1:
            rendered.append("\n")
    return rendered


console = ThemeAwareConsole()
