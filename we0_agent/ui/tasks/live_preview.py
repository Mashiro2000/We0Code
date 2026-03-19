from __future__ import annotations

import time
from typing import Any

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.text import Text

from we0_agent.core.session.message import ToolPart, ToolStateRunning
from we0_agent.ui.tasks.models import AgentToolProgress, TaskItem
from we0_agent.ui.tasks.store import TaskStore

_PREVIEW_STORE = TaskStore(shells_provider=lambda: [], agents_provider=lambda: [])
_PANEL_WIDTH = 72
_PANEL_PADDING = (0, 1)


def has_live_tool_preview(part: ToolPart) -> bool:
    state = part.state
    if not isinstance(state, ToolStateRunning):
        return False
    metadata = state.metadata or {}
    return (
            metadata.get("detail_kind") in {"shell", "agent"}
            and isinstance(metadata.get("output_file"), str)
            and bool(metadata.get("output_file"))
    )


def render_live_tool_preview(part: ToolPart, *, label: str, width: int) -> RenderableType | None:
    state = part.state
    if not isinstance(state, ToolStateRunning):
        return None

    metadata = state.metadata or {}
    detail_kind = metadata.get("detail_kind")
    output_file = metadata.get("output_file")
    if not isinstance(output_file, str) or not output_file:
        return None

    panel_width = max(min(width - 4, _PANEL_WIDTH), 24)
    duration = _duration_from_tool_start(state.time.start)

    if detail_kind == "shell":
        item = TaskItem(
            key=f"tool-shell:{part.call_id}",
            kind="shell",
            id=part.call_id,
            title=label,
            status="running",
            duration=duration,
            output_file=output_file,
            command=str(state.input.get("command") or label),
            description=str(state.input.get("description") or ""),
        )
        return _render_shell_preview(item, width=panel_width)

    if detail_kind == "agent":
        item = TaskItem(
            key=f"tool-agent:{part.call_id}",
            kind="agent",
            id=str(metadata.get("sessionId") or part.call_id),
            title=label,
            status="running",
            duration=duration,
            output_file=output_file,
            description=label,
            agent_type=str(metadata.get("agent_type") or ""),
            token_count=_as_int(metadata.get("token_count")),
            tool_use_count=_as_int(metadata.get("tool_use_count")),
        )
        detail = _PREVIEW_STORE.read_agent_detail(item)
        return _render_agent_preview(
            item,
            detail.recent_tools,
            detail.prompt_lines,
            detail.token_count,
            detail.tool_use_count,
            width=panel_width,
        )

    return None


def _render_shell_preview(item: TaskItem, *, width: int) -> RenderableType:
    output_lines, total_lines = _PREVIEW_STORE.read_shell_output(item.output_file)
    output_renderables: list[RenderableType] = []
    visible_lines = list(output_lines[-9:])
    if not visible_lines:
        visible_lines = ["(waiting for output)"]
    for line in visible_lines:
        output_renderables.append(Text(line or " ", style="grey82"))

    output_panel = Panel(
        Group(*output_renderables),
        box=box.ROUNDED,
        border_style="grey27",
        padding=_PANEL_PADDING,
        width=max(width - 4, 20),
    )
    body = Group(
        Text(f"Status: {item.status}", style="grey82"),
        Text(f"Runtime: {_format_duration(item.duration)}", style="grey82"),
        Text(f"Command: {item.command}", style="grey82"),
        Text(""),
        Text("Output", style="bold white"),
        output_panel,
        Text(
            f"Showing {min(total_lines, len(output_lines))} lines" if total_lines else "Showing 0 lines",
            style="grey50",
        ),
    )
    return Panel(body, box=box.ROUNDED, border_style="grey35", padding=_PANEL_PADDING, width=width)


def _render_agent_preview(
        item: TaskItem,
        recent_tools: tuple[AgentToolProgress, ...],
        prompt_lines: tuple[str, ...],
        detail_token_count: int,
        detail_tool_use_count: int,
        *,
        width: int,
) -> RenderableType:
    display_tokens = max(item.token_count, detail_token_count)
    display_tools = max(item.tool_use_count, detail_tool_use_count)
    rows: list[RenderableType] = [
        Text(
            f"{_format_duration(item.duration)} · {_format_tokens(display_tokens)} · {display_tools} tools",
            style="grey82",
        ),
    ]

    if recent_tools:
        rows.append(Text(""))
        rows.append(Text("Progress", style="bold white"))
        highlighted_index = _progress_highlight_index(recent_tools)
        for index, tool in enumerate(recent_tools):
            prefix = "› " if index == highlighted_index else ""
            rows.append(
                Text(f"│ {prefix}{tool.title}", style=_progress_style(tool, highlighted=index == highlighted_index)))

    if prompt_lines:
        rows.append(Text(""))
        rows.append(Text("Prompt", style="bold white"))
        for prompt_line in prompt_lines[:6]:
            rows.append(Text(f"│ {prompt_line}" if prompt_line else "│", style="grey82"))

    return Panel(Group(*rows), box=box.ROUNDED, border_style="grey35", padding=_PANEL_PADDING, width=width)


def _format_duration(seconds: float) -> str:
    total = max(int(seconds), 0)
    if total < 60:
        return f"{total}s"
    minutes, remainder = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {remainder}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _format_tokens(tokens: int) -> str:
    if tokens <= 0:
        return "0 tokens"
    if tokens < 1_000:
        return f"{tokens} tokens"
    if tokens < 1_000_000:
        return f"{tokens / 1_000:.1f}k tokens"
    return f"{tokens / 1_000_000:.1f}M tokens"


def _progress_highlight_index(entries: tuple[AgentToolProgress, ...]) -> int:
    for index in range(len(entries) - 1, -1, -1):
        if entries[index].status == "running":
            return index
    return len(entries) - 1


def _progress_style(entry: AgentToolProgress, *, highlighted: bool) -> str:
    if entry.status == "error":
        return "bold red" if highlighted else "red"
    if highlighted:
        return "bold white"
    if entry.status == "completed":
        return "grey82"
    return "white"


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _duration_from_tool_start(raw_start: Any) -> float:
    try:
        start = float(raw_start or 0)
    except (TypeError, ValueError):
        return 0.0
    if start <= 0:
        return 0.0
    # ToolStateRunning.time.start is stored in milliseconds.
    if start > 10_000_000_000:
        start /= 1000.0
    return max(time.time() - start, 0.0)
