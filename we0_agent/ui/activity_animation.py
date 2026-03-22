from __future__ import annotations

import time

from prompt_toolkit.formatted_text import FormattedText
from rich.text import Text

_ACTIVITY_SCAN_SPEED = 10.0
_ACTIVITY_SCAN_BAND = 2
_ACTIVITY_SCAN_SLOPE = 0


def _scan_style_name(distance: float) -> tuple[str, str]:
    if distance <= 0.5:
        return "bold fg:ansibrightyellow", "bold bright_yellow"
    if distance <= 1.5:
        return "bold fg:yellow", "bold yellow"
    if distance <= 2:
        return "bold fg:ansibrightred", "bold bright_red"
    return "bold fg:red", "bold red"


def scan_activity_formatted_text(
        text: str,
        *,
        now: float | None = None,
        speed: float = _ACTIVITY_SCAN_SPEED,
        band: int = _ACTIVITY_SCAN_BAND,
        slope: int = _ACTIVITY_SCAN_SLOPE,
) -> FormattedText:
    lines = text.splitlines(keepends=True)
    max_width = max((len(line.rstrip("\n")) for line in lines), default=0)
    if max_width <= 0:
        return FormattedText([("bold fg:red", text)])

    current = time.monotonic() if now is None else now
    phase = int(current * speed) % (max_width + band * 2 + 1)
    center_base = phase - band
    fragments: list[tuple[str, str]] = []

    for line_idx, line in enumerate(lines):
        has_newline = line.endswith("\n")
        core = line[:-1] if has_newline else line
        center = center_base + line_idx * slope
        for col_idx, ch in enumerate(core):
            prompt_style, _ = _scan_style_name(abs(col_idx - center))
            fragments.append((prompt_style, ch))
        if has_newline:
            fragments.append(("", "\n"))
    return FormattedText(fragments)


def scan_activity_rich_text(
        text: str,
        *,
        now: float | None = None,
        speed: float = _ACTIVITY_SCAN_SPEED,
        band: int = _ACTIVITY_SCAN_BAND,
        slope: int = _ACTIVITY_SCAN_SLOPE,
) -> Text:
    lines = text.splitlines(keepends=True)
    max_width = max((len(line.rstrip("\n")) for line in lines), default=0)
    if max_width <= 0:
        return Text(text, style="bold red")

    current = time.monotonic() if now is None else now
    phase = int(current * speed) % (max_width + band * 2 + 1)
    center_base = phase - band
    rendered = Text()

    for line_idx, line in enumerate(lines):
        has_newline = line.endswith("\n")
        core = line[:-1] if has_newline else line
        center = center_base + line_idx * slope
        for col_idx, ch in enumerate(core):
            _, rich_style = _scan_style_name(abs(col_idx - center))
            rendered.append(ch, style=rich_style)
        if has_newline:
            rendered.append("\n")
    return rendered
