from __future__ import annotations

from typing import Any


def _render_sectioned_output(header: str, body: str) -> str:
    header_text = header.strip()
    body_text = body.strip()
    if header_text and body_text:
        return f"{header_text}\n\n{body_text}"
    if header_text:
        return header_text
    return body_text


def build_lsp_result(
        *,
        operation: str,
        target: str,
        body: str,
        metadata: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    result_metadata: dict[str, Any] = {
        "detail_kind": "lsp",
        "operation": operation,
        "target": target,
    }
    if metadata:
        result_metadata.update(metadata)
    return _render_sectioned_output(f"Target: {target}", body), result_metadata


def build_agent_result(
        *,
        session_id: str,
        agent_type: str,
        description: str,
        model: dict[str, str],
        background: bool,
        result_text: str | None = None,
        output_file: str | None = None,
        tool_use_count: int = 0,
        token_count: int = 0,
) -> tuple[str, dict[str, Any]]:
    result_metadata: dict[str, Any] = {
        "detail_kind": "agent",
        "sessionId": session_id,
        "agent_type": agent_type,
        "description": description,
        "model": model,
        "background": background,
        "tool_use_count": max(int(tool_use_count or 0), 0),
        "token_count": max(int(token_count or 0), 0),
    }
    if output_file:
        result_metadata["output_file"] = output_file

    lines = [
        f"Task ID: {session_id}",
        f"Status: {'running in background' if background else 'completed'}",
        f"Agent: {agent_type}",
    ]
    if description.strip():
        lines.append(f"Description: {description.strip()}")

    if background:
        lines.extend([
            "",
            "Use TaskOutput with this task ID to check status and retrieve results.",
        ])
        return "\n".join(lines), result_metadata

    lines.extend([
        "",
        "Reuse this task ID to resume the same subagent session if needed.",
    ])
    if result_text and result_text.strip():
        lines.extend(["", result_text.strip()])
    return "\n".join(lines), result_metadata
