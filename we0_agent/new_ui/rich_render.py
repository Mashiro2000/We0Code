from __future__ import annotations

from collections.abc import Iterable
from typing import TypeAlias

from rich.color import Color
from rich.console import Console, RenderableType
from rich.segment import Segment
from rich.style import Style as RichStyle

Fragment: TypeAlias = tuple[str, str]
StyledLine: TypeAlias = tuple[Fragment, ...]


def prompt_style_to_rich_style(style: str) -> str:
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


def rich_style_to_prompt_style(style: RichStyle | None) -> str:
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


def renderable_to_styled_lines(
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
            fragments.append((rich_style_to_prompt_style(segment.style), segment.text))
        lines.append(tuple(fragments))
    return lines


def formatted_text_to_styled_lines(
        formatted_text: Iterable[Fragment],
        *,
        width: int | None = None,
) -> list[StyledLine]:
    lines: list[list[Fragment]] = [[]]
    for style, text in formatted_text:
        if not text:
            continue
        chunks = text.split("\n")
        for index, chunk in enumerate(chunks):
            if chunk:
                _append_fragment(lines[-1], style or "", chunk)
            if index != len(chunks) - 1:
                lines.append([])
    return [_trim_styled_line(tuple(line), width=width) for line in lines]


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


def _append_fragment(line: list[Fragment], style: str, text: str) -> None:
    if not text:
        return
    if line and line[-1][0] == style:
        prev_style, prev_text = line[-1]
        line[-1] = (prev_style, prev_text + text)
        return
    line.append((style, text))


def _trim_styled_line(line: StyledLine, *, width: int | None) -> StyledLine:
    if width is None:
        return line
    if width <= 0:
        return tuple()
    trimmed: list[Fragment] = []
    remaining = width
    for style, text in line:
        if remaining <= 0:
            break
        if not text:
            continue
        part = text[:remaining]
        if part:
            trimmed.append((style, part))
            remaining -= len(part)
    return tuple(trimmed)
