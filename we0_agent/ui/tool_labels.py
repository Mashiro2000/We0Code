from __future__ import annotations

from typing import Any

from we0_agent.common.constants.constants import Constants


def _truncate(text: str, *, max_length: int | None) -> str:
    value = text.strip()
    if max_length is None or len(value) <= max_length:
        return value
    if max_length <= 1:
        return value[:max_length]
    return value[: max_length - 1] + "…"


def first_command_line(command: str, *, max_length: int | None = 120) -> str:
    if not command:
        return ""
    line = command.splitlines()[0].strip()
    return _truncate(line, max_length=max_length)


def format_glob_label(pattern: str, *, path: str | None = None) -> str:
    parts = [f'pattern: "{pattern}"']
    if path:
        parts.append(f'path: "{path}"')
    return ", ".join(parts)


def format_grep_label(
        pattern: str,
        *,
        path: str | None = None,
        include: str | None = None,
) -> str:
    parts = [f'pattern: "{pattern}"']
    if path:
        parts.append(f'path: "{path}"')
    if include:
        parts.append(f'include: "{include}"')
    return ", ".join(parts)


def fallback_tool_label(tool_name: str, tool_input: dict[str, Any]) -> str:
    name = tool_name.lower()

    if name in (Constants.ToolNames.READ.lower(), "readfile"):
        return str(tool_input.get("file_path") or tool_input.get("filepath") or "").strip()

    if name in (Constants.ToolNames.WRITE.lower(), "writefile"):
        return str(tool_input.get("file_path") or tool_input.get("filepath") or "").strip()

    if name == Constants.ToolNames.EDIT.lower():
        return str(tool_input.get("file_path") or tool_input.get("filepath") or "").strip()

    if name in (Constants.ToolNames.BASH.lower(), "shell", "run_command", "execute"):
        command = str(tool_input.get("command") or tool_input.get("cmd") or "")
        return first_command_line(command)

    if name == Constants.ToolNames.GLOB.lower():
        pattern = str(tool_input.get("pattern") or "").strip()
        path = str(tool_input.get("path") or "").strip() or None
        return format_glob_label(pattern, path=path) if pattern else ""

    if name == Constants.ToolNames.GREP.lower():
        pattern = str(tool_input.get("pattern") or "").strip()
        path = str(tool_input.get("path") or "").strip() or None
        include = str(tool_input.get("include") or "").strip() or None
        return format_grep_label(pattern, path=path, include=include) if pattern else ""

    if name in (
            Constants.ToolNames.LSP.lower(),
            Constants.ToolNames.LSP_DIAGNOSTICS.lower(),
            Constants.ToolNames.LSP_HOVER.lower(),
    ):
        op = str(tool_input.get("operation") or "").strip()
        path = str(tool_input.get("path") or "").strip()
        query = str(tool_input.get("query") or "").strip()
        if op and path:
            return f"{op} {path}"
        if op and query:
            return f"{op} {query}"
        return op

    if name in (Constants.ToolNames.WEB_FETCH.lower(), "url_fetcher", "fetch"):
        return _truncate(str(tool_input.get("url") or ""), max_length=120)

    if name == Constants.ToolNames.AGENT.lower():
        text = str(tool_input.get("description") or tool_input.get("task") or "")
        return _truncate(text, max_length=120)

    for value in tool_input.values():
        if isinstance(value, str) and value.strip():
            return _truncate(value.splitlines()[0], max_length=120)
    return ""


def format_tool_header(tool_name: str, label: str) -> str:
    normalized_tool = (tool_name or "").strip()
    normalized_label = (label or "").strip()
    if not normalized_tool:
        return normalized_label
    if not normalized_label:
        return normalized_tool
    return f"{normalized_tool}({normalized_label})"
