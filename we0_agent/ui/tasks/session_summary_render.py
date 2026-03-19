from __future__ import annotations

from prompt_toolkit.formatted_text import FormattedText
from rich.console import Group, RenderableType
from rich.text import Text

from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.tasks.session_summary import SessionTaskSummaryItem, SessionTaskSummarySnapshot

_MAX_VISIBLE_TASKS = 7


def render_session_task_summary_formatted(
        snapshot: SessionTaskSummarySnapshot,
        *,
        width: int,
        input_frame: InputFrameRenderer,
) -> FormattedText:
    if not snapshot.has_session or snapshot.total_count <= 0:
        return FormattedText([])

    _ = input_frame
    parts: list[tuple[str, str]] = []
    lines = _summary_lines(snapshot)
    if lines:
        for index, (style, line) in enumerate(lines):
            parts.append((style, _truncate(line, width)))
            if index != len(lines) - 1:
                parts.append(("", "\n"))
    return FormattedText(parts)


def render_session_task_summary_rich(
        snapshot: SessionTaskSummarySnapshot,
        *,
        width: int,
) -> RenderableType:
    if not snapshot.has_session or snapshot.total_count <= 0:
        return Text("")

    blocks: list[RenderableType] = []
    for style, line in _summary_lines(snapshot):
        blocks.append(Text(_truncate(line, width), style=_rich_style(style)))
    return Group(*blocks)


def _summary_lines(snapshot: SessionTaskSummarySnapshot) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = [
        ("fg:#d1d5db", f"  ⎿  {_count_line(snapshot)}"),
    ]
    visible = snapshot.visible_items(limit=_MAX_VISIBLE_TASKS)
    rows = [(_item_style(item), _item_text(item)) for item in visible]
    overflow = snapshot.total_count - len(visible)
    if overflow > 0:
        rows.append(("fg:#6b7280", f"… +{overflow} more tasks"))
    for index, (style, line) in enumerate(rows):
        branch = "└─" if index == len(rows) - 1 else "├─"
        lines.append((style, f"     {branch} {line}"))
    return lines


def _item_text(item: SessionTaskSummaryItem) -> str:
    base = f"{item.symbol} #{item.id} {item.subject}"
    detail = item.detail_text
    if detail:
        return f"{base} › {detail}"
    return base


def _item_style(item: SessionTaskSummaryItem) -> str:
    return {
        "running": "bold fg:#f87171",
        "running_blocked": "bold fg:#fb7185",
        "open": "fg:#e5e7eb",
        "blocked": "fg:#e5e7eb",
        "completed": "fg:#86efac",
    }[item.tone]


def _count_line(snapshot: SessionTaskSummarySnapshot) -> str:
    count = snapshot.total_count
    label = "task" if count == 1 else "tasks"
    parts: list[str] = []
    if snapshot.completed_count > 0:
        parts.append(f"{snapshot.completed_count} done")
    if snapshot.in_progress_count > 0:
        parts.append(f"{snapshot.in_progress_count} in progress")
    if snapshot.open_count > 0:
        parts.append(f"{snapshot.open_count} open")
    if not parts:
        return f"{count} {label}"
    return f"{count} {label} ({', '.join(parts)})"


def _rich_style(style: str) -> str:
    return style.replace("fg:#", "#").replace("bold ", "bold ")


def _truncate(text: str, width: int) -> str:
    limit = max(width - 1, 1)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return ""
    return text[: limit - 1] + "…"
