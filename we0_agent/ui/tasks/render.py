from __future__ import annotations

import textwrap

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.tasks.models import AgentDetail, AgentToolProgress, TaskItem, TaskSnapshot

_SHELL_OUTPUT_LINE_LIMIT = 9


def _formatted_fragments(value: FormattedText) -> list[tuple[str, str]]:
    return [(fragment[0], fragment[1]) for fragment in value]


def render_task_list(
        snapshot: TaskSnapshot,
        *,
        selected_key: str | None,
        width: int,
        input_frame: InputFrameRenderer,
        toast_text: str = "",
) -> FormattedText:
    counts = _format_task_counts(
        active_shells=snapshot.active_shells,
        active_agents=snapshot.active_agents,
    )
    lines: list[tuple[str, str]] = []
    if toast_text:
        lines.append(("fg:#9ca3af", toast_text))
        lines.append(("", ""))

    lines.append(("bold fg:#ffffff", "  Background tasks"))
    lines.append(("fg:#d1d5db", f"  {counts}"))

    if not snapshot.items:
        lines.append(("", ""))
        lines.append(("fg:#9ca3af", "  No background tasks"))
    else:
        lines.append(("", ""))
        if snapshot.shells:
            if snapshot.agents:
                lines.append(("bold fg:#d1d5db", f"    Bashes ({len(snapshot.shells)})"))
            for item in snapshot.shells:
                lines.append(_render_list_item(item, selected_key=selected_key, width=width))
            if snapshot.agents:
                lines.append(("", ""))

        if snapshot.agents:
            lines.append(("bold fg:#d1d5db", f"    Local agents ({len(snapshot.agents)})"))
            for item in snapshot.agents:
                lines.append(_render_list_item(item, selected_key=selected_key, width=width))

    hint = "↑/↓ to select · Enter to view · x to stop · Esc to close"
    if snapshot.agents:
        hint = "↑/↓ to select · Enter to view · x to stop · ctrl+f to stop all agents · Esc to close"
    return _compose_panel(
        width=width,
        input_frame=input_frame,
        lines=lines,
        hint=hint,
    )


def render_shell_detail(
        item: TaskItem,
        *,
        output_lines: tuple[str, ...],
        total_lines: int,
        width: int,
        input_frame: InputFrameRenderer,
        toast_text: str = "",
) -> FormattedText:
    lines: list[tuple[str, str]] = []
    if toast_text:
        lines.append(("fg:#9ca3af", toast_text))
        lines.append(("", ""))

    lines.append(("bold fg:#ffffff", "  Shell details"))
    lines.append(("", ""))
    lines.append(("fg:#d1d5db", f"  Status: {item.status}"))
    lines.append(("fg:#d1d5db", f"  Runtime: {_format_duration(item.duration)}"))
    lines.extend(
        _render_wrapped_value(
            label="  Command: ",
            value=item.command,
            width=width,
        )
    )
    lines.append(("", ""))
    lines.append(("bold fg:#ffffff", "  Output:"))
    for output_line in _render_output_box(output_lines, width=width):
        lines.append(("fg:#e5e7eb", output_line))
    lines.append(("fg:#6b7280", f"  Showing {min(total_lines, len(output_lines))} lines"))

    return _compose_panel(
        width=width,
        input_frame=input_frame,
        lines=lines,
        hint="← to go back · x to stop",
    )


def render_agent_detail(
        item: TaskItem,
        *,
        detail: AgentDetail,
        width: int,
        input_frame: InputFrameRenderer,
        toast_text: str = "",
) -> FormattedText:
    lines: list[tuple[str, str]] = []
    display_tokens = max(item.token_count, detail.token_count)
    display_tools = max(item.tool_use_count, detail.tool_use_count)
    if toast_text:
        lines.append(("fg:#9ca3af", toast_text))
        lines.append(("", ""))

    title = f"{item.agent_type} › {item.title}" if item.agent_type else item.title
    lines.append(("bold fg:#ffffff", f"  {title}"))
    lines.append((
        "fg:#d1d5db",
        f"  {_format_duration(item.duration)} · {_format_tokens(display_tokens)} · {display_tools} tools",
    ))
    if item.status != "running":
        lines.append(("fg:#d1d5db", f"  Status: {item.status}"))

    if detail.recent_tools:
        lines.append(("", ""))
        progress_rows: list[tuple[str, str]] = []
        highlighted_index = _progress_highlight_index(detail.recent_tools)
        for index, tool_info in enumerate(detail.recent_tools):
            prefix = "› " if index == highlighted_index else ""
            style = _progress_style(tool_info, highlighted=index == highlighted_index)
            progress_rows.append((style, f"{prefix}{tool_info.title}"))
        lines.extend(
            _render_section_rows(
                title="Progress",
                rows=progress_rows,
                width=width,
            )
        )

    prompt_lines = detail.prompt_lines or ((item.description or item.title).strip(),)
    if prompt_lines:
        lines.append(("", ""))
        lines.extend(
            _render_section_text(
                title="Prompt",
                values=prompt_lines[:6],
                width=width,
                preserve_indent=True,
            )
        )

    if item.error:
        lines.append(("", ""))
        lines.extend(
            _render_section_text(
                title="Error",
                values=(item.error,),
                width=width,
                style="fg:#fca5a5",
                title_style="bold fg:#fca5a5",
                preserve_indent=True,
            )
        )
    elif item.result:
        lines.append(("", ""))
        result_lines = tuple(str(item.result).splitlines()[:4]) or ("",)
        lines.extend(
            _render_section_text(
                title="Result",
                values=result_lines,
                width=width,
                preserve_indent=True,
            )
        )

    return _compose_panel(
        width=width,
        input_frame=input_frame,
        lines=lines,
        hint="← to go back · x to stop",
    )


def _render_list_item(item: TaskItem, *, selected_key: str | None, width: int) -> tuple[str, str]:
    focused = item.key == selected_key
    prefix = "❯ " if focused else "  "
    style = "bold fg:#4fc3f7" if focused else _status_style(item.status)
    line = f"  {prefix}{item.title} ({item.status})"
    return style, _truncate(line, width, reserve=2)


def _compose_panel(
        *,
        width: int,
        input_frame: InputFrameRenderer,
        lines: list[tuple[str, str]],
        hint: str,
) -> FormattedText:
    parts: list[tuple[str, str]] = []
    parts.extend(_formatted_fragments(input_frame.render_top_border_formatted(width)))
    if lines:
        parts.append(("", "\n"))
        for index, (style, line) in enumerate(lines):
            parts.append((style, _truncate(line, width)))
            if index != len(lines) - 1:
                parts.append(("", "\n"))
    parts.append(("", "\n\n"))
    parts.append(("fg:#6b7280", _truncate(f"  {hint}", width)))
    return FormattedText(parts)


def _format_task_counts(*, active_shells: int, active_agents: int) -> str:
    parts: list[str] = []
    if active_shells:
        parts.append(f"{active_shells} active shell" + ("s" if active_shells != 1 else ""))
    if active_agents:
        parts.append(f"{active_agents} active agent" + ("s" if active_agents != 1 else ""))
    if not parts:
        return "0 active tasks"
    return " · ".join(parts)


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


def _render_output_box(output_lines: tuple[str, ...], *, width: int) -> tuple[str, ...]:
    visible_lines = list(output_lines[-_SHELL_OUTPUT_LINE_LIMIT:])
    while len(visible_lines) < _SHELL_OUTPUT_LINE_LIMIT:
        visible_lines.append("")

    content_width = max(min(width - 12, 62), 16)
    top = f"  ╭{'─' * (content_width + 2)}╮"
    bottom = f"  ╰{'─' * (content_width + 2)}╯"

    body = []
    for line in visible_lines:
        clipped = _truncate(line, content_width + 1, reserve=0)
        body.append(f"  │ {clipped.ljust(content_width)} │")
    return tuple([top, *body, bottom])


def _render_section_text(
        *,
        title: str,
        values: tuple[str, ...],
        width: int,
        style: str = "fg:#d1d5db",
        title_style: str = "bold fg:#ffffff",
        preserve_indent: bool = False,
) -> list[tuple[str, str]]:
    rows = []
    for value in values:
        rows.extend(
            _render_wrapped_value(
                label="  │ ",
                value=value,
                width=width,
                style=style,
                preserve_indent=preserve_indent,
                continuation_label="  │ ",
            )
        )
    return _render_section_rows(title=title, rows=rows, width=width, title_style=title_style, raw_rows=True)


def _render_section_rows(
        *,
        title: str,
        rows: list[tuple[str, str]],
        width: int,
        title_style: str = "bold fg:#ffffff",
        raw_rows: bool = False,
) -> list[tuple[str, str]]:
    rendered: list[tuple[str, str]] = [(title_style, f"  {title}")]
    for style, row in rows:
        if raw_rows:
            rendered.append((style, _truncate(row, width)))
        else:
            rendered.extend(
                _render_wrapped_value(
                    label="  │ ",
                    value=row,
                    width=width,
                    style=style,
                    preserve_indent=True,
                    continuation_label="  │ ",
                )
            )
    return rendered


def _truncate(text: str, width: int, *, reserve: int = 2) -> str:
    available = max(width - reserve, 1)
    if len(text) <= available:
        return text
    if available <= 1:
        return text[:available]
    return text[: available - 1] + "…"


def _render_wrapped_value(
        *,
        label: str,
        value: str,
        width: int,
        style: str = "fg:#d1d5db",
        preserve_indent: bool = False,
        continuation_label: str | None = None,
) -> list[tuple[str, str]]:
    available = max(width - len(label) - 2, 12)
    if preserve_indent and not value.strip():
        return [(style, label.rstrip())]
    continuation = continuation_label if continuation_label is not None else " " * len(label)
    wrapped = textwrap.wrap(
        value or "",
        width=available,
        replace_whitespace=not preserve_indent,
        drop_whitespace=not preserve_indent,
    ) or [""]
    lines: list[tuple[str, str]] = []
    for index, chunk in enumerate(wrapped):
        prefix = label if index == 0 else continuation
        lines.append((style, f"{prefix}{chunk}" if chunk else prefix))
    return lines


def _status_style(status: str) -> str:
    if status == "running":
        return "fg:#ffffff"
    if status == "completed":
        return "fg:#9ca3af"
    if status in {"failed", "error"}:
        return "fg:#fca5a5"
    return "fg:#d1d5db"


def _progress_highlight_index(entries: tuple[AgentToolProgress, ...]) -> int:
    for index in range(len(entries) - 1, -1, -1):
        if entries[index].status == "running":
            return index
    return len(entries) - 1


def _progress_style(entry: AgentToolProgress, *, highlighted: bool) -> str:
    if entry.status == "error":
        return "bold fg:#fca5a5" if highlighted else "fg:#fca5a5"
    if highlighted:
        return "bold fg:#ffffff"
    if entry.status == "completed":
        return "fg:#d1d5db"
    return "fg:#ffffff"
