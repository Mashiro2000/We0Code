from __future__ import annotations

from typing import Any


def build_shell_result(
        output: str,
        *,
        transport: str | None = None,
        output_file: str | None = None,
        no_output_expected: bool = False,
        timed_out: bool = False,
        timeout_seconds: int | None = None,
        exit_code: int | None = None,
        signal: str | None = None,
        transport_output_truncated: bool = False,
        transport_output_byte_limit: int | None = None,
) -> tuple[str, dict[str, Any]]:
    metadata: dict[str, Any] = {"detail_kind": "shell"}
    if transport:
        metadata["transport"] = transport
    if output_file:
        metadata["output_file"] = output_file
    if no_output_expected:
        metadata["no_output_expected"] = True
    if timed_out:
        metadata["timed_out"] = True
        if timeout_seconds is not None:
            metadata["timeout_seconds"] = timeout_seconds
    if exit_code is not None:
        metadata["exit_code"] = exit_code
    if signal:
        metadata["signal"] = signal
    if transport_output_truncated:
        metadata["transport_output_truncated"] = True
        if transport_output_byte_limit is not None:
            metadata["transport_output_byte_limit"] = transport_output_byte_limit

    note_lines: list[str] = []
    if timed_out:
        if timeout_seconds is not None:
            note_lines.append(f"Command timed out after {timeout_seconds}s.")
        else:
            note_lines.append("Command timed out.")
    if transport_output_truncated:
        if transport_output_byte_limit is not None:
            note_lines.append(
                f"Terminal output truncated at {transport_output_byte_limit} bytes."
            )
        else:
            note_lines.append("Terminal output was truncated.")
    if signal:
        note_lines.append(f"Terminated by signal: {signal}")
    if exit_code is not None and exit_code != 0:
        note_lines.append(f"Exit code: {exit_code}")

    output_text = output.rstrip()
    notes_text = "\n".join(note_lines)
    if notes_text and output_text:
        return f"{notes_text}\n\n{output_text}", metadata
    if notes_text:
        return notes_text, metadata
    return output_text, metadata
