from __future__ import annotations

import base64
import importlib.metadata
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes, urlparse

import acp
from acp.exceptions import RequestError
from acp.schema import (
    BlobResourceContents,
    EmbeddedResourceContentBlock,
    ResourceContentBlock,
    TextContentBlock,
    TextResourceContents,
    ToolKind,
    ToolCallLocation,
)

from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    FilePart,
    MessageError,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
    ToolStatePending,
    ToolStateRunning,
)
from we0_agent.core.session.message_access import ToolStateReader
from we0_agent.tui.tool_labels import first_command_line
from .models import PromptBlock


def project_version() -> str:
    try:
        return importlib.metadata.version("agent-loop")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def text_from_prompt_block(block: PromptBlock) -> str:
    if isinstance(block, TextContentBlock):
        return block.text
    if isinstance(block, ResourceContentBlock):
        label = block.name or block.title or block.uri
        return f"[resource] {label}: {block.uri}"
    if isinstance(block, EmbeddedResourceContentBlock):
        resource = block.resource
        if isinstance(resource, TextResourceContents):
            return f"[embedded resource] {resource.uri}: {resource.text}"
        if isinstance(resource, BlobResourceContents):
            return f"[embedded resource] {resource.uri}: <{resource.mime_type or 'blob'}>"
    raise RequestError.invalid_params({"message": f"Unsupported content block type: {getattr(block, 'type', None)!r}"})


def iso_from_millis(value: float | int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value) / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def tool_kind(tool_name: str) -> ToolKind:
    name = (tool_name or "").lower()
    if name in {
        "read",
        "recall",
        "lsp",
        "lsp_diagnostics",
        "lsp_hover",
        "taskget",
        "tasklist",
        "taskoutput",
        "cronlist",
        "todoread",
    }:
        return "read"
    if name in {
        "write",
        "edit",
        "taskcreate",
        "taskupdate",
        "croncreate",
        "crondelete",
        "teamcreate",
        "teamdelete",
    }:
        return "edit"
    if name == "todowrite":
        return "think"
    if name in {"bash", "agent", "taskstop", "sendmessage"}:
        return "execute"
    if name in {"glob", "grep", "toolsearch"}:
        return "search"
    if name == "webfetch":
        return "fetch"
    if name == "websearch":
        return "fetch"
    if name in {"enterplanmode", "exitplanmode", "enterworktree", "exitworktree"}:
        return "switch_mode"
    return "other"


_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _tool_location_path(
        tool_input: dict[str, Any],
        metadata: dict[str, Any] | None = None,
) -> str | None:
    for source in (tool_input, metadata or {}):
        for key in ("path", "filepath", "file_path", "output_file", "output_path"):
            value = source.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _read_location_line(tool_input: dict[str, Any]) -> int | None:
    path_value = _tool_input_value(tool_input, "filepath", "file_path", "path")
    if not isinstance(path_value, str) or not path_value:
        return None
    if any(key in tool_input for key in ("old_string", "new_string", "content")):
        return None
    raw_offset = tool_input.get("offset")
    if isinstance(raw_offset, int) and raw_offset > 0:
        return raw_offset
    if "offset" in tool_input or "limit" in tool_input:
        return 1
    return 1


def _diff_location_lines(metadata: dict[str, Any] | None) -> list[int]:
    if not isinstance(metadata, dict):
        return []
    diff_text = metadata.get("diff")
    if not isinstance(diff_text, str) or not diff_text:
        return []
    lines: list[int] = []
    for line in diff_text.splitlines():
        match = _DIFF_HUNK_RE.match(line)
        if not match:
            continue
        start = int(match.group(1))
        if start not in lines:
            lines.append(start)
    return lines


def _metadata_locations(metadata: dict[str, Any] | None) -> list[ToolCallLocation]:
    if not isinstance(metadata, dict):
        return []
    raw_locations = metadata.get("locations")
    if not isinstance(raw_locations, list):
        return []

    locations: list[ToolCallLocation] = []
    for item in raw_locations:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path:
            continue
        line = item.get("line")
        if isinstance(line, int):
            locations.append(ToolCallLocation(path=path, line=line))
        else:
            locations.append(ToolCallLocation(path=path))
    return locations[:5]


def tool_locations(
        tool_input: dict[str, Any],
        *,
        metadata: dict[str, Any] | None = None,
) -> list[ToolCallLocation] | None:
    metadata_locations = _metadata_locations(metadata)
    if metadata_locations:
        return metadata_locations

    path_value = _tool_location_path(tool_input, metadata)
    if path_value:
        diff_lines = _diff_location_lines(metadata)
        if diff_lines:
            return [
                ToolCallLocation(path=path_value, line=line)
                for line in diff_lines[:5]
            ]

        read_line = _read_location_line(tool_input)
        if read_line is not None:
            return [ToolCallLocation(path=path_value, line=read_line)]

        return [ToolCallLocation(path=path_value)]
    for key in ("paths", "files", "filepaths"):
        value = tool_input.get(key)
        if isinstance(value, list):
            locations = [
                ToolCallLocation(path=item)
                for item in value
                if isinstance(item, str) and item
            ]
            if locations:
                return locations[:5]
    return None


def _coerce_optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return value or None


def _tool_input_value(tool_input: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = tool_input.get(key)
        if value is not None:
            return value
    return None


def _display_tool_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    path = Path(text)
    if path.is_absolute():
        return Instance.display_path(path.as_posix())
    return text


def _format_read_title(tool_input: dict[str, Any]) -> str | None:
    path = _display_tool_path(_tool_input_value(tool_input, "filepath", "file_path", "path"))
    if not path:
        return None

    limit = ""
    offset = tool_input.get("offset")
    line_limit = tool_input.get("limit")
    if isinstance(line_limit, int) and line_limit > 0:
        start = offset if isinstance(offset, int) else 1
        limit = f" ({start} - {start + line_limit - 1})"
    elif isinstance(offset, int) and offset > 0:
        limit = f" (from line {offset})"
    return f"Read {path}{limit}"


def _format_write_title(tool_name: str, tool_input: dict[str, Any]) -> str | None:
    path = _display_tool_path(_tool_input_value(tool_input, "filepath", "file_path", "path"))
    if not path:
        return None
    return f"{tool_name} {path}"


def _format_glob_title(tool_input: dict[str, Any]) -> str | None:
    label = "Find"
    path = _display_tool_path(tool_input.get("path"))
    pattern = tool_input.get("pattern")
    if path:
        label += f" `{path}`"
    if isinstance(pattern, str) and pattern:
        label += f" `{pattern}`"
    return label


def _format_grep_title(tool_input: dict[str, Any]) -> str | None:
    label = "grep"

    if tool_input.get("-i"):
        label += " -i"
    if tool_input.get("-n"):
        label += " -n"

    for flag in ("-A", "-B", "-C"):
        value = tool_input.get(flag)
        if value is not None:
            label += f" {flag} {value}"

    output_mode = tool_input.get("output_mode")
    if output_mode == "files_with_matches":
        label += " -l"
    elif output_mode == "count":
        label += " -c"

    head_limit = tool_input.get("head_limit")
    if head_limit is not None:
        label += f" | head -{head_limit}"

    glob = tool_input.get("glob") or tool_input.get("include")
    if isinstance(glob, str) and glob:
        label += f' --include="{glob}"'

    grep_type = tool_input.get("type")
    if isinstance(grep_type, str) and grep_type:
        label += f" --type={grep_type}"

    if tool_input.get("multiline"):
        label += " -P"

    pattern = tool_input.get("pattern")
    if isinstance(pattern, str) and pattern:
        label += f' "{pattern}"'

    path = _display_tool_path(tool_input.get("path"))
    if path:
        label += f" {path}"

    return label


def _format_web_fetch_title(tool_input: dict[str, Any]) -> str:
    url = tool_input.get("url")
    if isinstance(url, str) and url:
        return f"Fetch {url}"
    return "Fetch"


def _format_web_search_title(tool_input: dict[str, Any]) -> str | None:
    query = _tool_input_value(tool_input, "query", "q")
    if not isinstance(query, str) or not query:
        return None
    label = f'"{query}"'
    allowed_domains = _tool_input_value(tool_input, "allowed_domains", "allowedDomains")
    blocked_domains = _tool_input_value(tool_input, "blocked_domains", "blockedDomains")
    if isinstance(allowed_domains, list) and allowed_domains:
        label += f" (allowed: {', '.join(str(item) for item in allowed_domains)})"
    if isinstance(blocked_domains, list) and blocked_domains:
        label += f" (blocked: {', '.join(str(item) for item in blocked_domains)})"
    return label


def _format_todo_title(tool_input: dict[str, Any]) -> str:
    todos = tool_input.get("todos")
    if isinstance(todos, list):
        labels = [
            str(todo.get("content", "")).strip()
            for todo in todos
            if isinstance(todo, dict) and str(todo.get("content", "")).strip()
        ]
        if labels:
            return f"Update TODOs: {', '.join(labels)}"
    return "Update TODOs"


def tool_display_title(tool_name: str, tool_input: dict[str, Any]) -> str | None:
    normalized_name = (tool_name or "").lower()
    if normalized_name == "enterplanmode":
        return "EnterPlanMode"
    if normalized_name == "read":
        return _format_read_title(tool_input)
    if normalized_name in {"write", "edit"}:
        return _format_write_title(tool_name, tool_input)
    if normalized_name == "glob":
        return _format_glob_title(tool_input)
    if normalized_name == "grep":
        return _format_grep_title(tool_input)
    if normalized_name == "webfetch":
        return _format_web_fetch_title(tool_input)
    if normalized_name == "websearch":
        return _format_web_search_title(tool_input)
    if normalized_name == "todowrite":
        return _format_todo_title(tool_input)
    if normalized_name == "bash":
        command = _tool_input_value(tool_input, "command", "cmd")
        if isinstance(command, str) and command.strip():
            return first_command_line(command)
        description = tool_input.get("description")
        if isinstance(description, str) and description.strip():
            return description.strip()
        return "Terminal"
    if normalized_name in {"agent", "task"}:
        description = tool_input.get("description")
        if isinstance(description, str) and description.strip():
            return description.strip()
        return "Task"
    if normalized_name == "exitplanmode":
        return "Ready to code?"
    return None


def resolve_tool_title(
        tool_name: str,
        tool_input: dict[str, Any],
        explicit_title: str | None = None,
) -> str:
    stripped_title = explicit_title.strip() if isinstance(explicit_title, str) else ""
    if stripped_title and stripped_title != tool_name:
        return stripped_title
    generated = tool_display_title(tool_name, tool_input)
    if generated:
        return generated
    if stripped_title:
        return stripped_title
    return tool_name


def _should_suppress_completed_tool_output(tool_name: str | None) -> bool:
    return (tool_name or "").lower() in {"glob", "grep"}


def _tool_diff_content_item(
        tool_name: str | None,
        *,
        tool_input: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
) -> Any | None:
    normalized_name = (tool_name or "").lower()
    if normalized_name not in {"write", "edit"}:
        return None

    sources = [metadata or {}, tool_input or {}]
    path_value: str | None = None
    for source in sources:
        for key in ("filepath", "file_path", "path", "output_file", "output_path"):
            value = source.get(key)
            if isinstance(value, str) and value:
                path_value = value
                break
        if path_value:
            break

    if not path_value:
        return None

    if normalized_name == "write":
        new_text = next((
            value
            for value in (
            (metadata or {}).get("new_text"),
            (tool_input or {}).get("content"),
        )
            if isinstance(value, str)
        ), None)
        if new_text is None:
            return None
        old_text = _coerce_optional_text((metadata or {}).get("old_text"))
        return acp.tool_diff_content(path=path_value, new_text=new_text, old_text=old_text)

    old_text = next((
        value
        for value in (
        (metadata or {}).get("old_text"),
        (tool_input or {}).get("old_string"),
    )
        if isinstance(value, str)
    ), None)
    new_text = next((
        value
        for value in (
        (metadata or {}).get("new_text"),
        (tool_input or {}).get("new_string"),
    )
        if isinstance(value, str)
    ), None)
    if new_text is None:
        return None
    return acp.tool_diff_content(
        path=path_value,
        new_text=new_text,
        old_text=_coerce_optional_text(old_text),
    )


def _tool_terminal_content_item(
        *,
        metadata: dict[str, Any] | None = None,
) -> Any | None:
    if not isinstance(metadata, dict):
        return None
    if metadata.get("detail_kind") != "shell":
        return None
    if metadata.get("transport") != "acp-terminal":
        return None
    terminal_id = metadata.get("terminal_id")
    if not isinstance(terminal_id, str) or not terminal_id:
        return None
    return acp.tool_terminal_ref(terminal_id)


def _tool_search_content_item(
        *,
        metadata: dict[str, Any] | None = None,
) -> Any | None:
    if not isinstance(metadata, dict):
        return None
    references = metadata.get("tool_references")
    if not isinstance(references, list):
        return None
    names = [str(item).strip() for item in references if str(item).strip()]
    if not names:
        return None
    if len(names) == 1:
        return acp.tool_content(acp.text_block(f"Tool: {names[0]}"))
    return acp.tool_content(acp.text_block(f"Tools found: {', '.join(names)}"))


def tool_field_meta(
        *,
        metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(metadata, dict):
        return None
    if metadata.get("detail_kind") != "shell":
        return None
    if metadata.get("transport") != "acp-terminal":
        return None

    terminal_id = metadata.get("terminal_id")
    if not isinstance(terminal_id, str) or not terminal_id:
        return None

    field_meta: dict[str, Any] = {
        "terminal_info": {
            "terminal_id": terminal_id,
        }
    }

    output_data = metadata.get("terminal_output_data")
    if isinstance(output_data, str):
        field_meta["terminal_output"] = {
            "terminal_id": terminal_id,
            "data": output_data,
        }

    exit_code = metadata.get("exit_code")
    signal = metadata.get("signal")
    if isinstance(exit_code, int) or signal is not None:
        field_meta["terminal_exit"] = {
            "terminal_id": terminal_id,
            "exit_code": int(exit_code) if isinstance(exit_code, int) else 0,
            "signal": signal if isinstance(signal, str) or signal is None else None,
        }

    return field_meta


def _resource_link_for_path(path_value: str, *, label: str) -> Any | None:
    parsed = urlparse(path_value)
    if parsed.scheme:
        uri = path_value
        name = Path(parsed.path).name or label
    else:
        path = Path(path_value)
        if not path.is_absolute():
            return None
        uri = path.as_uri()
        name = path.name or label
    return acp.tool_content(acp.resource_link_block(
        name=name,
        uri=uri,
        title=label,
    ))


def _data_uri_payload(uri: str) -> tuple[str, str, bytes] | None:
    if not uri.startswith("data:"):
        return None
    header, separator, payload = uri.partition(",")
    if not separator:
        return None

    media_spec = header[5:]
    mime = (media_spec.split(";", 1)[0] or "application/octet-stream").strip()
    if ";base64" in media_spec:
        try:
            data_bytes = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        return mime, payload, data_bytes

    data_bytes = unquote_to_bytes(payload)
    return mime, base64.b64encode(data_bytes).decode("ascii"), data_bytes


def _tool_content_from_file_part(part: FilePart) -> Any | None:
    label = part.filename or part.url
    resource_uri = part.filename or part.url
    data_uri = _data_uri_payload(part.url)

    if data_uri is not None:
        _, base64_payload, raw_bytes = data_uri
        if part.mime.startswith("image/"):
            return acp.tool_content(acp.image_block(
                base64_payload,
                part.mime,
                uri=resource_uri,
            ))
        if part.mime.startswith("audio/"):
            return acp.tool_content(acp.audio_block(base64_payload, part.mime))
        if part.mime.startswith("text/"):
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                return acp.tool_content(acp.resource_block(acp.embedded_text_resource(
                    resource_uri,
                    text,
                    mime_type=part.mime,
                )))
        return acp.tool_content(acp.resource_block(acp.embedded_blob_resource(
            resource_uri,
            base64_payload,
            mime_type=part.mime,
        )))

    return acp.tool_content(acp.resource_link_block(
        name=label,
        uri=part.url,
        mime_type=part.mime,
        title=label,
    ))


def content_block_from_file_part(part: FilePart) -> Any | None:
    item = _tool_content_from_file_part(part)
    if item is None:
        return None
    content = getattr(item, "content", None)
    if content is not None:
        return content
    if isinstance(item, dict):
        return item.get("content")
    return None


def tool_content_items(
        value: Any,
        *,
        attachments: list[FilePart] | None = None,
        metadata: dict[str, Any] | None = None,
        tool_name: str | None = None,
        tool_input: dict[str, Any] | None = None,
) -> list[Any] | None:
    items: list[Any] = []
    rendered_value = value
    diff_item = _tool_diff_content_item(
        tool_name,
        tool_input=tool_input,
        metadata=metadata,
    )
    terminal_item = _tool_terminal_content_item(metadata=metadata)
    tool_search_item = _tool_search_content_item(metadata=metadata)
    diff_text = metadata.get("diff") if isinstance(metadata, dict) else None

    if diff_item is not None:
        items.append(diff_item)
        if isinstance(rendered_value, str) and isinstance(diff_text, str) and diff_text:
            stripped = rendered_value.replace(diff_text, "").strip()
            rendered_value = stripped or None

    if terminal_item is not None:
        items.append(terminal_item)
        rendered_value = None

    if tool_search_item is not None:
        items.append(tool_search_item)

    if metadata:
        for key, label in (("output_file", "Live output"), ("output_path", "Full output")):
            path_value = metadata.get(key)
            if isinstance(path_value, str) and path_value:
                resource = _resource_link_for_path(path_value, label=label)
                if resource is not None:
                    items.append(resource)

        if diff_item is None and isinstance(diff_text, str) and diff_text.strip():
            items.append(acp.tool_content(acp.text_block(f"```diff\n{diff_text}\n```")))

        todos = metadata.get("todos")
        if isinstance(todos, list) and todos:
            todo_lines: list[str] = []
            for todo in todos:
                if not isinstance(todo, dict):
                    continue
                todo_id = str(todo.get("id", "")).strip()
                status = str(todo.get("status", "pending")).strip()
                priority = str(todo.get("priority", "medium")).strip()
                content = str(todo.get("content", "")).strip()
                if not content:
                    continue
                prefix = f"#{todo_id} " if todo_id else ""
                todo_lines.append(f"- {prefix}[{status}] [{priority}] {content}")
            if todo_lines:
                items.append(acp.tool_content(acp.text_block("Todo list:\n" + "\n".join(todo_lines))))
                if isinstance(rendered_value, str):
                    stripped = rendered_value.strip()
                    if stripped.startswith("[") and stripped.endswith("]"):
                        rendered_value = None

    for attachment in attachments or []:
        content = _tool_content_from_file_part(attachment)
        if content is not None:
            items.append(content)

    if rendered_value is not None:
        text = rendered_value if isinstance(rendered_value, str) else json.dumps(rendered_value, ensure_ascii=False,
                                                                                 default=str)
        if text:
            items.append(acp.tool_content(acp.text_block(text)))

    return items or None


def tool_call_snapshot(part: ToolPart) -> dict[str, Any] | None:
    status: str | None = None
    title: str | None = None
    raw_input: Any = None
    raw_output: Any = None
    content: list[Any] | None = None
    field_meta: dict[str, Any] | None = None

    if isinstance(part.state, ToolStatePending):
        status = "pending"
        raw_input = part.state.raw or part.state.input
        title = resolve_tool_title(part.tool, part.state.input)
        content = tool_content_items(
            None,
            tool_name=part.tool,
            tool_input=part.state.input,
        )
    elif isinstance(part.state, ToolStateRunning):
        status = "in_progress"
        raw_input = part.state.input
        title = resolve_tool_title(part.tool, part.state.input, part.state.title)
        metadata = part.state.metadata if isinstance(part.state.metadata, dict) else None
        field_meta = tool_field_meta(metadata=metadata)
        content = tool_content_items(
            None,
            metadata=metadata,
            tool_name=part.tool,
            tool_input=part.state.input,
        )
    elif isinstance(part.state, ToolStateCompleted):
        status = "completed"
        raw_input = part.state.input
        raw_output = None if _should_suppress_completed_tool_output(part.tool) else part.state.output
        title = resolve_tool_title(part.tool, part.state.input, part.state.title)
        field_meta = tool_field_meta(metadata=part.state.metadata)
        content = tool_content_items(
            None if _should_suppress_completed_tool_output(part.tool) else part.state.output,
            attachments=part.state.attachments,
            metadata=part.state.metadata,
            tool_name=part.tool,
            tool_input=part.state.input,
        )
    elif isinstance(part.state, ToolStateError):
        status = "failed"
        raw_input = part.state.input
        raw_output = part.state.error
        title = resolve_tool_title(part.tool, part.state.input)
        metadata = part.state.metadata if isinstance(part.state.metadata, dict) else None
        field_meta = tool_field_meta(metadata=metadata)
        content = tool_content_items(
            part.state.error,
            metadata=metadata,
            tool_name=part.tool,
            tool_input=part.state.input,
        )

    if status is None or title is None:
        return None

    normalized_tool_name = (part.tool or "").lower()
    if normalized_tool_name == "enterplanmode":
        title = "EnterPlanMode"
    elif normalized_tool_name == "exitplanmode":
        if status == "completed":
            title = "Exited Plan Mode"
        else:
            title = "Ready to code?"

    locations = tool_locations(
        ToolStateReader.input_dict(part.state),
        metadata=ToolStateReader.metadata_dict(part.state) or None,
    )
    return {
        "title": title,
        "kind": tool_kind(part.tool),
        "status": status,
        "locations": locations,
        "raw_input": raw_input,
        "raw_output": raw_output,
        "content": content,
        "field_meta": field_meta,
    }


def render_message_error(error: MessageError | None) -> str | None:
    if error is None:
        return None
    message = getattr(error, "message", None)
    if isinstance(message, str) and message.strip():
        return message.strip()
    return str(error)
