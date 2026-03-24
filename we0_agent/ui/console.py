from __future__ import annotations

from rich.color import Color
from rich.console import Console, ConsoleOptions, RenderResult, RenderableType
from rich.markdown import BlockQuote, CodeBlock, Heading, HorizontalRule, Markdown
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text
from rich.theme import Theme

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

_NEUTRAL_MARKDOWN_THEME = Theme(
    {
        "markdown.paragraph": "none",
        "markdown.block_quote": "#9ca3af",
        "markdown.hr": "dim",
        "markdown.item": "none",
        "markdown.item.bullet": "none",
        "markdown.item.number": "none",
        "markdown.link": "underline #60a5fa",
        "markdown.link_url": "underline #60a5fa",
        "markdown.h1": "bold white",
        "markdown.h1.border": "none",
        "markdown.h2": "bold white",
        "markdown.h3": "bold white",
        "markdown.h4": "bold white",
        "markdown.h5": "bold white",
        "markdown.h6": "bold white",
        "markdown.em": "italic",
        "markdown.strong": "bold",
        "markdown.s": "strike #9ca3af",
        "markdown.code": "bold #60a5fa",
        "markdown.table.border": "#a1a1aa",
        "markdown.table.header": "bold white",
        "status.spinner": "none",
    },
    inherit=True,
)


class _We0Heading(Heading):
    LEVEL_ALIGN = {
        "h1": "left",
        "h2": "left",
        "h3": "left",
        "h4": "left",
        "h5": "left",
        "h6": "left",
    }


class _We0BlockQuote(BlockQuote):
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


class _We0CodeBlock(CodeBlock):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        code = str(self.text).rstrip()
        syntax = Syntax(
            code,
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
            background_color="default",
            padding=0,
        )
        yield syntax


class _We0HorizontalRule(HorizontalRule):
    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        style = console.get_style("markdown.hr", default="none")
        yield Text("---", style=style)


class We0Markdown(Markdown):
    elements = {
        **Markdown.elements,
        "heading_open": _We0Heading,
        "fence": _We0CodeBlock,
        "code_block": _We0CodeBlock,
        "blockquote_open": _We0BlockQuote,
        "hr": _We0HorizontalRule,
    }


class _MarkdownRenderable:
    def __init__(self, markup: str, *, prefix: str | None = None) -> None:
        self._prefix = prefix
        self._markdown = We0Markdown(markup)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(
            self._markdown,
            options.update(height=None),
            pad=False,
            new_lines=False,
        )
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


def render_markdown(markup: str, *, prefix: str | None = None) -> RenderableType:
    return _MarkdownRenderable(markup, prefix=prefix)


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


def _prompt_style_from_rich_style(style: Style | None) -> str:
    if style is None:
        return ""
    tokens: list[str] = []
    if style.bold:
        tokens.append("bold")
    if style.italic:
        tokens.append("italic")
    if style.underline:
        tokens.append("underline")
    if style.strike:
        tokens.append("strike")
    if style.color is not None:
        tokens.append(f"fg:{_rich_color_token(style.color)}")
    if style.bgcolor is not None:
        tokens.append(f"bg:{_rich_color_token(style.bgcolor)}")
    return " ".join(tokens)


def renderable_to_formatted_lines(
    renderable: RenderableType,
    *,
    width: int,
) -> tuple[tuple[tuple[str, str], ...], ...]:
    lines = console.render_lines(
        renderable,
        console.options.update(width=max(width, 1), height=None),
        pad=False,
        new_lines=False,
    )
    formatted_lines: list[tuple[tuple[str, str], ...]] = []
    for line in lines:
        fragments: list[tuple[str, str]] = []
        for segment in line:
            if segment.control or not segment.text:
                continue
            fragments.append((_prompt_style_from_rich_style(segment.style), segment.text))
        formatted_lines.append(tuple(fragments))
    return tuple(formatted_lines)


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
    rendered = Text()
    for index, line in enumerate(lines):
        line_prefix = prefix if index == 0 else (" " * len(prefix) if prefix else "")
        rendered.append(f"{line_prefix or ''}{line}", style="bold red")
        if index != len(lines) - 1:
            rendered.append("\n")
    return rendered


console = Console(highlight=False, theme=_NEUTRAL_MARKDOWN_THEME)
