from __future__ import annotations

import base64
import json
from pathlib import Path
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import FilePart


@dataclass(frozen=True)
class ToolResultPreviewLine:
    text: str
    style: str = "grey50"


class ToolResultPreview(BaseModel):
    lines: tuple[ToolResultPreviewLine, ...] = ()
    markdown: str = ""
    overflow_count: int = 0


class TaskOutputPreview(BaseModel):
    retrieval_status: str = ""
    task_id: str = ""
    task_type: str = ""
    status: str = ""
    agent_type: str = ""
    duration: str = ""
    usage: str = ""
    exit_code: str = ""
    output: str = ""
    error: str = ""


class FileToolMetadata(BaseModel):
    diff: str = ""
    filepath: str = ""
    old_text: str | None = None
    new_text: str = ""


class ToolSearchMetadata(BaseModel):
    tool_references: tuple[str, ...] = ()


class ShellResultMetadata(BaseModel):
    detail_kind: str = "shell"
    output_file: str | None = None
    no_output_expected: bool = False
    timed_out: bool = False
    timeout_seconds: int | None = None
    exit_code: int | None = None
    signal: str = ""
    transport_output_truncated: bool = False
    transport_output_byte_limit: int | None = None


class AgentResultMetadata(BaseModel):
    detail_kind: str = "agent"
    sessionId: str = ""
    agent_type: str = ""
    description: str = ""
    background: bool = False
    output_file: str | None = None
    tool_use_count: int = 0
    token_count: int = 0


class QuestionResultMetadata(BaseModel):
    title: str = ""
    questions: tuple[str, ...] = ()
    answers: tuple[tuple[str, ...], ...] = ()


class SendMessageResultMetadata(BaseModel):
    success: bool = True
    message: str = ""
    request_id: str | None = None
    target: str = ""
    routing: bool = False


class SearchResultMetadata(BaseModel):
    mode: str = "files_with_matches"
    num_files: int | None = None
    filenames: tuple[str, ...] = ()
    content: str = ""
    num_lines: int | None = None
    num_matches: int | None = None


class SearchResultSummary(BaseModel):
    count: int
    count_label: str
    secondary_count: int | None = None
    secondary_label: str | None = None


class ReadResultMetadata(BaseModel):
    read_output_type: str = ""
    original_size: int | None = None
    num_lines: int | None = None
    total_lines: int | None = None
    num_cells: int | None = None
    num_pages: int | None = None
    file_path: str = ""


class ToolResultPreviewFormatter:
    _TASK_OUTPUT_TAG_RE = re.compile(
        r"<(?P<tag>[a-z_]+)>(?P<value>.*?)</(?P=tag)>",
        re.DOTALL,
    )
    _BASH_BACKGROUND_RE = re.compile(
        r"^Command running in background with ID: (?P<task_id>[^.]+)\. "
        r"Output is being written to: (?P<output_file>.+)$"
    )
    _DIFF_HUNK_RE = re.compile(
        r"^@@ -(?P<old_start>\d+)(?:,\d+)? \+(?P<new_start>\d+)(?:,\d+)? @@"
    )
    _QUESTION_ANSWER_RE = re.compile(r'"(?P<question>[^"]+)"="(?P<answer>[^"]*)"')
    _READ_NUMBERED_LINE_RE = re.compile(r"^\d+\|\s")
    _SEARCH_SUMMARY_RE = re.compile(
        r"^Found\s+(?P<count>\d+)\s+"
        r"(?P<label>line|lines|match|matches|file|files)"
        r"(?:\s+across\s+(?P<secondary>\d+)\s+"
        r"(?P<secondary_label>file|files))?$",
        re.IGNORECASE,
    )
    _MARKDOWN_BLOCK_RE = re.compile(
        r"(?m)(^#{1,6}\s+\S|^```|^\s*[-*+]\s+\S|^\s*\d+\.\s+\S|^\s*>\s+\S|^\s*(?:-{3,}|\*{3,}|_{3,})\s*$)"
    )
    _MARKDOWN_TABLE_SEPARATOR_RE = re.compile(
        r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$"
    )
    _DIFF_EMPHASIZED_STYLES = frozenset({"green", "red", "cyan"})
    _DIFF_PREVIEW_CONTEXT_RADIUS = 1

    @staticmethod
    def build_preview(
            tool_name: str,
            output: str,
            *,
            metadata: dict[str, Any] | None = None,
            attachments: list[FilePart] | None = None,
            max_lines: int = 4,
            max_width: int = 120,
    ) -> ToolResultPreview:
        normalized_output = output.strip()

        specialized = ToolResultPreviewFormatter._build_task_output_preview(
            tool_name=tool_name,
            output=normalized_output,
            max_lines=max_lines,
            max_width=max_width,
        )
        if specialized is not None:
            return specialized

        interactive_preview = ToolResultPreviewFormatter._build_interactive_tool_preview(
            tool_name=tool_name,
            output=normalized_output,
            metadata=metadata,
            max_lines=max_lines,
            max_width=max_width,
        )
        if interactive_preview is not None:
            return interactive_preview

        search_preview = ToolResultPreviewFormatter._build_tool_search_preview(
            tool_name=tool_name,
            metadata=metadata,
            max_lines=max_lines,
            max_width=max_width,
        )
        if search_preview is not None:
            return search_preview

        file_search_preview = ToolResultPreviewFormatter._build_file_search_preview(
            tool_name=tool_name,
            output=normalized_output,
            metadata=metadata,
            max_lines=max_lines,
            max_width=max_width,
        )
        if file_search_preview is not None:
            return file_search_preview

        file_preview = ToolResultPreviewFormatter._build_file_tool_preview(
            tool_name=tool_name,
            output=normalized_output,
            metadata=metadata,
            attachments=attachments,
            max_lines=max_lines,
            max_width=max_width,
        )
        if file_preview is not None:
            return file_preview

        if not normalized_output or normalized_output == "(no output)":
            return ToolResultPreview()
        return ToolResultPreviewFormatter._build_generic_preview(
            output=normalized_output,
            max_lines=max_lines,
            max_width=max_width,
        )

    @staticmethod
    def parse_task_output_preview(output: str) -> TaskOutputPreview | None:
        return ToolResultPreviewFormatter._parse_task_output_preview(output)

    @staticmethod
    def parse_agent_result_metadata(metadata: dict[str, Any] | None) -> AgentResultMetadata | None:
        return ToolResultPreviewFormatter._parse_agent_result_metadata(metadata)

    @staticmethod
    def parse_file_tool_metadata(metadata: dict[str, Any] | None) -> FileToolMetadata | None:
        return ToolResultPreviewFormatter._parse_file_tool_metadata(metadata)

    @staticmethod
    def build_structured_diff_lines(
            *,
            diff: str,
            max_width: int | None = None,
    ) -> list[ToolResultPreviewLine]:
        return ToolResultPreviewFormatter._build_structured_diff_lines(
            diff=diff,
            max_width=max_width,
        )

    @staticmethod
    def prioritize_diff_preview_lines(
            diff_lines: list[ToolResultPreviewLine],
            *,
            max_lines: int,
    ) -> tuple[list[ToolResultPreviewLine], int]:
        return ToolResultPreviewFormatter._prioritize_diff_preview_lines(
            diff_lines,
            max_lines=max_lines,
        )

    @staticmethod
    def humanize_task_type(task_type: str) -> str:
        return ToolResultPreviewFormatter._humanize_task_type(task_type)

    @staticmethod
    def format_usage(raw_usage: str) -> str:
        return ToolResultPreviewFormatter._format_usage(raw_usage)

    @staticmethod
    def has_markdown_markup(output: str) -> bool:
        return ToolResultPreviewFormatter._has_markdown_markup(output)

    @staticmethod
    def create_summary_text(*, filepath: str, line_count: int) -> str:
        return ToolResultPreviewFormatter._create_summary_text(filepath=filepath, line_count=line_count)

    @staticmethod
    def count_content_lines(content: str) -> int:
        return ToolResultPreviewFormatter._count_content_lines(content)

    @staticmethod
    def update_summary_text(*, additions: int, removals: int) -> str:
        return ToolResultPreviewFormatter._update_summary_text(additions=additions, removals=removals)

    @staticmethod
    def build_running_preview(
            tool_name: str,
            *,
            metadata: dict[str, Any] | None = None,
            max_lines: int = 3,
            max_width: int = 120,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()
        if normalized_tool != Constants.ToolNames.BASH.lower():
            return None
        shell_metadata = ToolResultPreviewFormatter._parse_shell_result_metadata(metadata)
        if shell_metadata is None or not shell_metadata.output_file:
            return None
        output_lines, total_lines = ToolResultPreviewFormatter._read_live_output_tail(
            shell_metadata.output_file,
            max_lines=max_lines,
        )
        if not output_lines:
            return None
        return ToolResultPreview(
            lines=tuple(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                    style="",
                )
                for line in output_lines
            ),
            overflow_count=max(total_lines - len(output_lines), 0),
        )

    @staticmethod
    def _build_interactive_tool_preview(
            *,
            tool_name: str,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()

        if normalized_tool == Constants.ToolNames.BASH.lower():
            return ToolResultPreviewFormatter._build_shell_tool_preview(
                output=output,
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool == Constants.ToolNames.AGENT.lower():
            return ToolResultPreviewFormatter._build_agent_tool_preview(
                output=output,
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool == Constants.ToolNames.ASK_USER_QUESTION.lower():
            return ToolResultPreviewFormatter._build_question_tool_preview(
                output=output,
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool == Constants.ToolNames.SEND_MESSAGE.lower():
            return ToolResultPreviewFormatter._build_send_message_tool_preview(
                output=output,
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )

        return None

    @staticmethod
    def _build_shell_tool_preview(
            *,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview:
        background_match = ToolResultPreviewFormatter._BASH_BACKGROUND_RE.match(output)
        if background_match is not None:
            lines = [
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(
                        "Running in the background (↓ manage)",
                        max_width=max_width,
                    ),
                    style="grey50",
                ),
            ]
            return ToolResultPreview(lines=tuple(lines[:max_lines]), overflow_count=max(len(lines) - max_lines, 0))

        shell_metadata = ToolResultPreviewFormatter._parse_shell_result_metadata(metadata)
        if shell_metadata is None:
            if not output:
                return ToolResultPreview(
                    lines=(ToolResultPreviewLine(text="(No output)", style="grey50"),),
                    overflow_count=0,
                )
            return ToolResultPreviewFormatter._build_generic_preview(
                output=output,
                max_lines=max_lines,
                max_width=max_width,
            )

        note_lines = ToolResultPreviewFormatter._shell_note_lines(shell_metadata)
        body_output = ToolResultPreviewFormatter._strip_note_prefix(output, note_lines)
        body_lines = ToolResultPreviewFormatter._shell_body_lines(
            body_output,
            max_lines=max(max_lines - len(note_lines), 0),
        )

        rendered_lines: list[ToolResultPreviewLine] = []
        for line in note_lines:
            rendered_lines.append(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                    style="grey50",
                )
            )

        for line in body_lines:
            rendered_lines.append(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                    style="",
                )
            )

        if not rendered_lines:
            rendered_lines.append(
                ToolResultPreviewLine(
                    text="Done" if shell_metadata.no_output_expected else "(No output)",
                    style="grey50",
                )
            )

        visible_lines = rendered_lines[:max_lines]
        return ToolResultPreview(
            lines=tuple(visible_lines),
            overflow_count=max(len(rendered_lines) - len(visible_lines), 0),
        )

    @staticmethod
    def _shell_body_lines(output: str, *, max_lines: int) -> list[str]:
        lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not lines or max_lines <= 0:
            return []
        if len(lines) <= max_lines:
            return lines
        return lines[-max_lines:]

    @staticmethod
    def _build_agent_tool_preview(
            *,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        agent_metadata = ToolResultPreviewFormatter._parse_agent_result_metadata(metadata)
        background = False
        if agent_metadata is not None:
            background = agent_metadata.background

        if not background:
            status = ToolResultPreviewFormatter._extract_prefixed_value(output, "Status:").lower()
            background = status == "running in background"

        if agent_metadata is None and not output:
            return None

        if background:
            summary = "Started in the background"
        else:
            summary = "Done"

        visible_lines = [
            ToolResultPreviewLine(
                text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                style="grey50",
            )
        ][:max_lines]
        return ToolResultPreview(
            lines=tuple(visible_lines),
            overflow_count=0,
        )

    @staticmethod
    def _build_question_tool_preview(
            *,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        del max_lines
        del max_width
        question_metadata = ToolResultPreviewFormatter._parse_question_result_metadata(metadata, output=output)
        if question_metadata is None:
            return None
        return ToolResultPreview()

    @staticmethod
    def _build_send_message_tool_preview(
            *,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        del max_lines
        message_metadata = ToolResultPreviewFormatter._parse_send_message_result_metadata(metadata, output=output)
        if message_metadata is None:
            return None
        if message_metadata.routing or (
                message_metadata.request_id is not None and message_metadata.target.strip()
        ):
            return ToolResultPreview()
        if not message_metadata.message.strip():
            return ToolResultPreview()
        return ToolResultPreview(
            lines=(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(
                        message_metadata.message.strip(),
                        max_width=max_width,
                    ),
                    style="grey50",
                ),
            ),
            overflow_count=0,
        )

    @staticmethod
    def _build_task_output_preview(
            *,
            tool_name: str,
            output: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        if tool_name.lower() != Constants.ToolNames.TASK_OUTPUT.lower():
            return None

        preview = ToolResultPreviewFormatter._parse_task_output_preview(output)
        if preview is None:
            return None

        summary_lines: list[str] = []
        status_bits: list[str] = []
        if preview.status:
            status_bits.append(f"Status: {preview.status}")
        if preview.task_type:
            status_bits.append(f"Type: {ToolResultPreviewFormatter._humanize_task_type(preview.task_type)}")
        if status_bits:
            summary_lines.append(" · ".join(status_bits))

        detail_bits: list[str] = []
        if preview.agent_type:
            detail_bits.append(f"Agent: {preview.agent_type}")
        if preview.duration:
            detail_bits.append(f"Runtime: {preview.duration}")
        if preview.exit_code:
            detail_bits.append(f"Exit: {preview.exit_code}")
        usage_text = ToolResultPreviewFormatter._format_usage(preview.usage)
        if usage_text:
            detail_bits.append(usage_text)
        if detail_bits:
            summary_lines.append(" · ".join(detail_bits))

        raw_tail = preview.error or preview.output
        tail_lines = [line.strip() for line in raw_tail.splitlines() if line.strip()]
        remaining_slots = max(max_lines - len(summary_lines), 0)
        visible_tail = tail_lines[-remaining_slots:] if remaining_slots > 0 else []
        overflow_count = max(len(tail_lines) - len(visible_tail), 0)

        return ToolResultPreview(
            lines=tuple(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                )
                for line in [*summary_lines, *visible_tail]
            ),
            overflow_count=overflow_count,
        )

    @staticmethod
    def _build_file_tool_preview(
            *,
            tool_name: str,
            output: str,
            metadata: dict[str, Any] | None,
            attachments: list[FilePart] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()

        if normalized_tool in {
            Constants.ToolNames.EDIT.lower(),
            "update",
            "editfile",
        }:
            preview = ToolResultPreviewFormatter._build_structured_file_preview(
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )
            if preview is not None:
                return preview
            return ToolResultPreviewFormatter._build_diff_preview(
                output=output,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool in {
            Constants.ToolNames.WRITE.lower(),
            "writefile",
        }:
            preview = ToolResultPreviewFormatter._build_structured_file_preview(
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )
            if preview is not None:
                return preview
            preview = ToolResultPreviewFormatter._build_write_preview(
                output=output,
                max_lines=max_lines,
                max_width=max_width,
            )
            if preview is not None:
                return preview
            return ToolResultPreviewFormatter._build_diff_preview(
                output=output,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            "readfile",
        }:
            return ToolResultPreviewFormatter._build_read_preview(
                output=output,
                attachments=attachments,
                metadata=metadata,
                max_lines=max_lines,
                max_width=max_width,
            )

        return None

    @staticmethod
    def _build_tool_search_preview(
            *,
            tool_name: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()
        if normalized_tool != Constants.ToolNames.TOOL_SEARCH.lower():
            return None
        search_metadata = ToolResultPreviewFormatter._parse_tool_search_metadata(metadata)
        if search_metadata is None or not search_metadata.tool_references:
            return None

        references = [item.strip() for item in search_metadata.tool_references if item.strip()]
        if not references:
            return None

        summary = f"Matched {len(references)} deferred {ToolResultPreviewFormatter._pluralize(len(references), 'tool')}"
        visible_names = references[: max(max_lines - 1, 0)]
        return ToolResultPreview(
            lines=tuple(
                [
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                        style="grey50",
                    ),
                    *[
                        ToolResultPreviewLine(
                            text=ToolResultPreviewFormatter._truncate_line(name, max_width=max_width),
                            style="",
                        )
                        for name in visible_names
                    ],
                ]
            ),
            overflow_count=max(len(references) - len(visible_names), 0),
        )

    @staticmethod
    def _build_file_search_preview(
            *,
            tool_name: str,
            output: str,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()
        if normalized_tool not in {
            Constants.ToolNames.GREP.lower(),
            Constants.ToolNames.GLOB.lower(),
        }:
            return None

        preview = ToolResultPreviewFormatter._search_preview_from_metadata(
            metadata=metadata,
            tool_name=normalized_tool,
            max_lines=max_lines,
            max_width=max_width,
        )
        if preview is not None:
            return preview
        preview = ToolResultPreviewFormatter._search_preview_from_output(
            output=output,
            tool_name=normalized_tool,
            max_lines=max_lines,
            max_width=max_width,
        )
        if preview is None:
            return None
        return preview

    @staticmethod
    def _search_preview_from_metadata(
            *,
            metadata: dict[str, Any] | None,
            tool_name: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        if not ToolResultPreviewFormatter._has_search_result_metadata(metadata):
            return None
        try:
            parsed = SearchResultMetadata.model_validate(
                {
                    "mode": ToolResultPreviewFormatter._string_or_default(
                        metadata.get("mode") or metadata.get("output_mode"),
                        default="files_with_matches",
                    ),
                    "num_files": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_files", metadata.get("numFiles"))
                    ),
                    "filenames": ToolResultPreviewFormatter._string_items(
                        metadata.get("filenames", metadata.get("files"))
                    ),
                    "content": ToolResultPreviewFormatter._string_or_default(
                        metadata.get("content"),
                    ),
                    "num_lines": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_lines", metadata.get("numLines"))
                    ),
                    "num_matches": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_matches", metadata.get("numMatches"))
                    ),
                }
            )
        except ValidationError:
            return None

        mode = parsed.mode.strip().lower() or "files_with_matches"
        if tool_name == Constants.ToolNames.GLOB.lower():
            summary = SearchResultSummary(
                count=parsed.num_files if parsed.num_files is not None else len(parsed.filenames),
                count_label="files",
            )
            body_lines = list(parsed.filenames)
            return ToolResultPreviewFormatter._search_summary_preview(
                summary=summary,
                max_width=max_width,
                body_lines=body_lines,
                max_lines=max_lines,
            )

        if mode == "content":
            summary = SearchResultSummary(
                count=parsed.num_lines if parsed.num_lines is not None else ToolResultPreviewFormatter._count_nonempty_lines(parsed.content),
                count_label="lines",
            )
            body_lines = [line.rstrip() for line in parsed.content.splitlines() if line.strip()]
            return ToolResultPreviewFormatter._search_summary_preview(
                summary=summary,
                max_width=max_width,
                body_lines=body_lines,
                max_lines=max_lines,
            )
        if mode == "count":
            summary = SearchResultSummary(
                count=parsed.num_matches or 0,
                count_label="matches",
                secondary_count=parsed.num_files,
                secondary_label="files",
            )
            body_lines = [line.rstrip() for line in parsed.content.splitlines() if line.strip()]
            return ToolResultPreviewFormatter._search_summary_preview(
                summary=summary,
                max_width=max_width,
                body_lines=body_lines,
                max_lines=max_lines,
            )

        summary = SearchResultSummary(
            count=parsed.num_files if parsed.num_files is not None else len(parsed.filenames),
            count_label="files",
        )
        body_lines = list(parsed.filenames)
        return ToolResultPreviewFormatter._search_summary_preview(
            summary=summary,
            max_width=max_width,
            body_lines=body_lines,
            max_lines=max_lines,
        )

    @staticmethod
    def _search_preview_from_output(
            *,
            output: str,
            tool_name: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return None
        if tool_name == Constants.ToolNames.GREP.lower():
            summary = ToolResultPreviewFormatter._parse_grep_output_summary(output)
        else:
            summary = ToolResultPreviewFormatter._parse_glob_output_summary(output)
        if summary is None:
            return None
        body_lines = raw_lines[1:] if ToolResultPreviewFormatter._parse_search_summary_line(raw_lines[0].strip()) is not None else raw_lines
        return ToolResultPreviewFormatter._search_summary_preview(
            summary=summary,
            max_width=max_width,
            body_lines=body_lines,
            max_lines=max_lines,
        )

    @staticmethod
    def _build_structured_file_preview(
            *,
            metadata: dict[str, Any] | None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        file_metadata = ToolResultPreviewFormatter._parse_file_tool_metadata(metadata)
        if file_metadata is None:
            return None
        if file_metadata.old_text is None:
            return ToolResultPreviewFormatter._build_file_create_preview(
                metadata=file_metadata,
                max_lines=max_lines,
                max_width=max_width,
            )
        return ToolResultPreviewFormatter._build_file_update_preview(
            metadata=file_metadata,
            max_lines=max_lines,
            max_width=max_width,
        )

    @staticmethod
    def _build_file_create_preview(
            *,
            metadata: FileToolMetadata,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        content_lines = metadata.new_text.splitlines()
        if not metadata.new_text and not metadata.filepath:
            return None

        summary = ToolResultPreviewFormatter._create_summary_text(
            filepath=metadata.filepath,
            line_count=ToolResultPreviewFormatter._count_content_lines(metadata.new_text),
        )
        if ToolResultPreviewFormatter._has_markdown_markup(metadata.new_text):
            return ToolResultPreview(
                lines=(
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                        style="grey50",
                    ),
                ),
                markdown=metadata.new_text,
                overflow_count=0,
            )
        visible_body_count = max(max_lines - 1, 0)
        visible_body = content_lines[:visible_body_count]
        return ToolResultPreview(
            lines=tuple(
                [
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                        style="grey50",
                    ),
                    *[
                        ToolResultPreviewLine(
                            text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                            style="",
                        )
                        for line in visible_body
                    ],
                ]
            ),
            overflow_count=max(len(content_lines) - len(visible_body), 0),
        )

    @staticmethod
    def _build_file_update_preview(
            *,
            metadata: FileToolMetadata,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        if not metadata.diff.strip():
            return None

        additions, removals = ToolResultPreviewFormatter._diff_stats(metadata.diff)
        summary = ToolResultPreviewFormatter._update_summary_text(additions=additions, removals=removals)
        diff_lines = ToolResultPreviewFormatter._build_structured_diff_lines(
            diff=metadata.diff,
            max_width=max_width,
        )
        if not diff_lines:
            return ToolResultPreview(
                lines=(
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                        style="grey50",
                    ),
                ),
                overflow_count=0,
            )

        visible_body_count = max(max_lines - 1, 0)
        visible_body, shown_diff_line_count = ToolResultPreviewFormatter._prioritize_diff_preview_lines(
            diff_lines,
            max_lines=visible_body_count,
        )
        return ToolResultPreview(
            lines=tuple(
                [
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                        style="grey50",
                    ),
                    *visible_body,
                ]
            ),
            overflow_count=max(len(diff_lines) - shown_diff_line_count, 0),
        )

    @staticmethod
    def _prioritize_diff_preview_lines(
            diff_lines: list[ToolResultPreviewLine],
            *,
            max_lines: int,
    ) -> tuple[list[ToolResultPreviewLine], int]:
        if max_lines <= 0 or not diff_lines:
            return [], 0
        if len(diff_lines) <= max_lines:
            return diff_lines[:], len(diff_lines)

        units = ToolResultPreviewFormatter._diff_preview_units(diff_lines)
        change_positions = [
            position
            for position, (kind, _indexes) in enumerate(units)
            if kind in {"pair", "change"}
        ]
        if not change_positions:
            visible_lines = diff_lines[:max_lines]
            return visible_lines, len(visible_lines)

        first_change = change_positions[0]
        last_change = change_positions[-1]
        start = max(first_change - ToolResultPreviewFormatter._DIFF_PREVIEW_CONTEXT_RADIUS, 0)
        end = min(
            last_change + ToolResultPreviewFormatter._DIFF_PREVIEW_CONTEXT_RADIUS,
            len(units) - 1,
        )

        selected_positions = list(range(start, end + 1))
        selected_indexes = [
            index
            for position in selected_positions
            for index in units[position][1]
        ]

        while len(selected_indexes) < max_lines and (
                start > 0 or end < len(units) - 1
        ):
            expanded = False
            if start > 0:
                candidate_indexes = list(units[start - 1][1])
                if len(selected_indexes) + len(candidate_indexes) <= max_lines:
                    start -= 1
                    selected_positions.insert(0, start)
                    selected_indexes = [
                        index
                        for position in selected_positions
                        for index in units[position][1]
                    ]
                    expanded = True
            if end < len(units) - 1:
                candidate_indexes = list(units[end + 1][1])
                if len(selected_indexes) + len(candidate_indexes) <= max_lines:
                    end += 1
                    selected_positions.append(end)
                    selected_indexes = [
                        index
                        for position in selected_positions
                        for index in units[position][1]
                    ]
                    expanded = True
            if not expanded:
                break

        ordered_indexes = sorted(set(selected_indexes))
        visible_lines: list[ToolResultPreviewLine] = []
        shown_diff_line_count = 0
        if ordered_indexes and ordered_indexes[0] > 0:
            visible_lines.append(ToolResultPreviewLine(text="...", style="grey70"))
        previous_index: int | None = None
        for index in ordered_indexes:
            if previous_index is not None and index - previous_index > 1:
                visible_lines.append(ToolResultPreviewLine(text="...", style="grey70"))
            visible_lines.append(diff_lines[index])
            shown_diff_line_count += 1
            previous_index = index
        if ordered_indexes and ordered_indexes[-1] < len(diff_lines) - 1:
            visible_lines.append(ToolResultPreviewLine(text="...", style="grey70"))

        if len(visible_lines) > max_lines:
            visible_lines = visible_lines[:max_lines]
        return visible_lines, shown_diff_line_count

    @staticmethod
    def _diff_preview_units(
            diff_lines: list[ToolResultPreviewLine],
    ) -> list[tuple[str, tuple[int, ...]]]:
        units: list[tuple[str, tuple[int, ...]]] = []
        index = 0
        while index < len(diff_lines):
            line = diff_lines[index]
            if line.text == "...":
                units.append(("ellipsis", (index,)))
                index += 1
                continue
            if (
                    line.style == "red"
                    and index + 1 < len(diff_lines)
                    and diff_lines[index + 1].style == "green"
            ):
                units.append(("pair", (index, index + 1)))
                index += 2
                continue
            kind = (
                "change"
                if line.style in ToolResultPreviewFormatter._DIFF_EMPHASIZED_STYLES
                else "context"
            )
            units.append((kind, (index,)))
            index += 1
        return units

    @staticmethod
    def _build_diff_preview(
            *,
            output: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return None

        has_diff_line = any(
            ToolResultPreviewFormatter._diff_line_style(line) != "grey50"
            for line in raw_lines
        )
        if not has_diff_line:
            return None

        preview_lines = raw_lines[:max_lines]
        return ToolResultPreview(
            lines=tuple(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                    style=ToolResultPreviewFormatter._diff_line_style(line),
                )
                for line in preview_lines
            ),
            overflow_count=max(len(raw_lines) - len(preview_lines), 0),
        )

    @staticmethod
    def _build_write_preview(
            *,
            output: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if len(raw_lines) <= 1:
            return None
        if not raw_lines[0].lower().startswith("wrote "):
            return None

        preview_lines: list[ToolResultPreviewLine] = [
            ToolResultPreviewLine(
                text=ToolResultPreviewFormatter._truncate_line(raw_lines[0], max_width=max_width),
                style="grey50",
            )
        ]

        remaining_slots = max(max_lines - 1, 0)
        for line in raw_lines[1:1 + remaining_slots]:
            prefix = line if line.startswith("+") else f"+ {line}"
            preview_lines.append(ToolResultPreviewLine(
                text=ToolResultPreviewFormatter._truncate_line(prefix, max_width=max_width),
                style="green",
            ))

        return ToolResultPreview(
            lines=tuple(preview_lines),
            overflow_count=max(len(raw_lines) - len(preview_lines), 0),
        )

    @staticmethod
    def _build_read_preview(
            *,
            output: str,
            attachments: list[FilePart] | None,
            metadata: dict[str, Any] | None = None,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        del max_lines
        metadata_preview = ToolResultPreviewFormatter._build_read_metadata_preview(
            metadata=metadata,
            max_width=max_width,
        )
        if metadata_preview is not None:
            return metadata_preview
        file_block_match = re.search(r"<file>\n(?P<body>.*)\n</file>", output, re.DOTALL)
        if file_block_match is not None:
            raw_body_lines = [
                line.rstrip()
                for line in file_block_match.group("body").splitlines()
            ]
            numbered_lines = [
                line
                for line in raw_body_lines
                if ToolResultPreviewFormatter._READ_NUMBERED_LINE_RE.match(line)
            ]
            if numbered_lines:
                count = len(numbered_lines)
            elif any(line.strip() == "(Empty file)" for line in raw_body_lines):
                count = 0
            else:
                content_lines = [
                    line.strip()
                    for line in raw_body_lines
                    if line.strip() and not ToolResultPreviewFormatter._is_parenthetical_note(line.strip())
                ]
                if not content_lines:
                    return None
                count = len(content_lines)
            return ToolResultPreview(
                lines=(
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(
                            f"Read {count} {ToolResultPreviewFormatter._pluralize(count, 'line')}",
                            max_width=max_width,
                        ),
                        style="grey50",
                    ),
                ),
                overflow_count=0,
            )

        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return ToolResultPreviewFormatter._build_read_attachment_preview(
                attachments=attachments,
                max_width=max_width,
            )
        if raw_lines[0].lower().startswith("read "):
            summary = raw_lines[0]
        elif raw_lines[0] == "Unchanged since last read":
            summary = raw_lines[0]
        else:
            return None

        return ToolResultPreview(
            lines=(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                    style="grey50",
                ),
            ),
            overflow_count=0,
        )

    @staticmethod
    def _build_read_metadata_preview(
            *,
            metadata: dict[str, Any] | None,
            max_width: int,
    ) -> ToolResultPreview | None:
        if not isinstance(metadata, dict) or "read_output_type" not in metadata:
            return None
        try:
            parsed = ReadResultMetadata.model_validate(metadata)
        except ValidationError:
            return None
        read_type = parsed.read_output_type.strip().lower()
        summary = ""
        if read_type == "image":
            summary = "Read image"
        elif read_type == "pdf":
            summary = "Read PDF"
        elif read_type == "notebook":
            if parsed.num_cells is None:
                summary = "Read notebook"
            else:
                summary = (
                    f"Read {parsed.num_cells} "
                    f"{ToolResultPreviewFormatter._pluralize(parsed.num_cells, 'cell')}"
                )
        elif read_type == "text":
            if parsed.num_lines is None:
                return None
            line_count = parsed.num_lines
            summary = f"Read {line_count} {ToolResultPreviewFormatter._pluralize(line_count, 'line')}"
        if not summary:
            return None
        if parsed.original_size is not None and read_type in {"image", "pdf"}:
            summary = f"{summary} ({ToolResultPreviewFormatter._format_byte_count(parsed.original_size)})"
        return ToolResultPreview(
            lines=(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                    style="grey50",
                ),
            ),
            overflow_count=0,
        )

    @staticmethod
    def _build_read_attachment_preview(
            *,
            attachments: list[FilePart] | None,
            max_width: int,
    ) -> ToolResultPreview | None:
        if not attachments:
            return None
        first = attachments[0]
        mime = (first.mime or "").strip().lower()
        filename = (first.filename or "").strip().lower()
        size_text = ToolResultPreviewFormatter._attachment_size_text(first)
        if mime.startswith("image/"):
            summary = "Read image"
        elif mime == "application/pdf":
            summary = "Read PDF"
        elif filename.endswith(".ipynb"):
            summary = "Read notebook"
        elif filename.endswith(".csv"):
            summary = "Read CSV"
        else:
            return None
        if size_text and (mime == "application/pdf" or mime.startswith("image/")):
            summary = f"{summary} ({size_text})"
        return ToolResultPreview(
            lines=(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(summary, max_width=max_width),
                    style="grey50",
                ),
            ),
            overflow_count=0,
        )

    @staticmethod
    def _build_generic_preview(
            *,
            output: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview:
        if ToolResultPreviewFormatter._has_markdown_markup(output):
            return ToolResultPreview(markdown=output)
        lines = [line for line in output.splitlines() if line.strip()]
        preview_lines = lines[:max_lines]
        return ToolResultPreview(
            lines=tuple(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                    style="grey50",
                )
                for line in preview_lines
            ),
            overflow_count=max(len(lines) - len(preview_lines), 0),
        )

    @staticmethod
    def _has_markdown_markup(output: str) -> bool:
        return (
            ToolResultPreviewFormatter._has_markdown_table(output)
            or ToolResultPreviewFormatter._MARKDOWN_BLOCK_RE.search(output) is not None
        )

    @staticmethod
    def _has_markdown_table(output: str) -> bool:
        raw_lines = [line.rstrip() for line in output.splitlines()]
        for index in range(len(raw_lines) - 1):
            header = raw_lines[index].strip()
            separator = raw_lines[index + 1].strip()
            if not header or not separator:
                continue
            if "|" not in header or "|" not in separator:
                continue
            if ToolResultPreviewFormatter._MARKDOWN_TABLE_SEPARATOR_RE.fullmatch(separator):
                return True
        return False

    @staticmethod
    def _diff_line_style(line: str) -> str:
        if line.startswith("+++"):
            return "green"
        if line.startswith("---"):
            return "red"
        if line.startswith("+"):
            return "green"
        if line.startswith("-"):
            return "red"
        if line.startswith("@@"):
            return "cyan"
        return "grey70"

    @staticmethod
    def _build_structured_diff_lines(
            *,
            diff: str,
            max_width: int | None,
    ) -> list[ToolResultPreviewLine]:
        rendered: list[ToolResultPreviewLine] = []
        old_line = 0
        new_line = 0
        seen_hunk = False

        for raw_line in diff.splitlines():
            if raw_line.startswith("---") or raw_line.startswith("+++"):
                continue
            hunk_match = ToolResultPreviewFormatter._DIFF_HUNK_RE.match(raw_line)
            if hunk_match is not None:
                if seen_hunk and rendered:
                    rendered.append(ToolResultPreviewLine(text="...", style="grey70"))
                old_line = int(hunk_match.group("old_start"))
                new_line = int(hunk_match.group("new_start"))
                seen_hunk = True
                continue
            if raw_line.startswith("\\") or not seen_hunk:
                continue

            if raw_line.startswith("+"):
                rendered_text = f"+ {new_line:>4} | {raw_line[1:]}"
                rendered.append(
                    ToolResultPreviewLine(
                        text=(
                            ToolResultPreviewFormatter._truncate_line(
                                rendered_text,
                                max_width=max_width,
                            )
                            if max_width is not None
                            else rendered_text
                        ),
                        style="green",
                    )
                )
                new_line += 1
                continue

            if raw_line.startswith("-"):
                rendered_text = f"- {old_line:>4} | {raw_line[1:]}"
                rendered.append(
                    ToolResultPreviewLine(
                        text=(
                            ToolResultPreviewFormatter._truncate_line(
                                rendered_text,
                                max_width=max_width,
                            )
                            if max_width is not None
                            else rendered_text
                        ),
                        style="red",
                    )
                )
                old_line += 1
                continue

            context_text = raw_line[1:] if raw_line.startswith(" ") else raw_line
            rendered_text = f"  {old_line:>4} {new_line:>4} | {context_text}"
            rendered.append(
                ToolResultPreviewLine(
                    text=(
                        ToolResultPreviewFormatter._truncate_line(
                            rendered_text,
                            max_width=max_width,
                        )
                        if max_width is not None
                        else rendered_text
                    ),
                    style="grey70",
                )
            )
            old_line += 1
            new_line += 1

        return rendered

    @staticmethod
    def _parse_search_result_metadata(
            *,
            metadata: dict[str, Any] | None,
            tool_name: str,
    ) -> SearchResultSummary | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        if not ToolResultPreviewFormatter._has_search_result_metadata(metadata):
            return None

        try:
            parsed = SearchResultMetadata.model_validate(
                {
                    "mode": ToolResultPreviewFormatter._string_or_default(
                        metadata.get("mode") or metadata.get("output_mode"),
                        default="files_with_matches",
                    ),
                    "num_files": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_files", metadata.get("numFiles"))
                    ),
                    "filenames": ToolResultPreviewFormatter._string_items(
                        metadata.get("filenames", metadata.get("files"))
                    ),
                    "content": ToolResultPreviewFormatter._string_or_default(
                        metadata.get("content"),
                    ),
                    "num_lines": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_lines", metadata.get("numLines"))
                    ),
                    "num_matches": ToolResultPreviewFormatter._optional_int(
                        metadata.get("num_matches", metadata.get("numMatches"))
                    ),
                }
            )
        except ValidationError:
            return None

        if tool_name == Constants.ToolNames.GLOB.lower():
            count = parsed.num_files if parsed.num_files is not None else len(parsed.filenames)
            return SearchResultSummary(count=count, count_label="files")

        mode = parsed.mode.strip().lower() or "files_with_matches"
        if mode == "content":
            count = parsed.num_lines if parsed.num_lines is not None else ToolResultPreviewFormatter._count_nonempty_lines(
                parsed.content
            )
            return SearchResultSummary(count=count, count_label="lines")
        if mode == "count":
            return SearchResultSummary(
                count=parsed.num_matches or 0,
                count_label="matches",
                secondary_count=parsed.num_files,
                secondary_label="files",
            )

        count = parsed.num_files if parsed.num_files is not None else len(parsed.filenames)
        return SearchResultSummary(count=count, count_label="files")

    @staticmethod
    def _parse_search_result_output(
            *,
            output: str,
            tool_name: str,
    ) -> SearchResultSummary | None:
        if not output:
            return None
        if tool_name == Constants.ToolNames.GREP.lower():
            return ToolResultPreviewFormatter._parse_grep_output_summary(output)
        return ToolResultPreviewFormatter._parse_glob_output_summary(output)

    @staticmethod
    def _parse_grep_output_summary(output: str) -> SearchResultSummary | None:
        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return None
        first_line = raw_lines[0].strip()
        if first_line == "No files found":
            return SearchResultSummary(count=0, count_label="matches")

        summary = ToolResultPreviewFormatter._parse_search_summary_line(first_line)
        if summary is None:
            return None
        if summary.count_label == "matches" and summary.secondary_count is None:
            file_count = ToolResultPreviewFormatter._count_grep_result_files(raw_lines[1:])
            if file_count > 0:
                summary = SearchResultSummary(
                    count=summary.count,
                    count_label=summary.count_label,
                    secondary_count=file_count,
                    secondary_label="files",
                )
        return summary

    @staticmethod
    def _parse_glob_output_summary(output: str) -> SearchResultSummary | None:
        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return None
        first_line = raw_lines[0].strip()
        if first_line == "No files found":
            return SearchResultSummary(count=0, count_label="files")

        summary = ToolResultPreviewFormatter._parse_search_summary_line(first_line)
        if summary is not None:
            return summary

        file_count = sum(
            1
            for line in raw_lines
            if line.strip() and not ToolResultPreviewFormatter._is_parenthetical_note(line.strip())
        )
        return SearchResultSummary(count=file_count, count_label="files")

    @staticmethod
    def _parse_search_summary_line(line: str) -> SearchResultSummary | None:
        match = ToolResultPreviewFormatter._SEARCH_SUMMARY_RE.match(line.strip())
        if match is None:
            return None
        secondary_count = match.group("secondary")
        secondary_label = match.group("secondary_label")
        return SearchResultSummary(
            count=int(match.group("count")),
            count_label=ToolResultPreviewFormatter._canonical_count_label(match.group("label")),
            secondary_count=int(secondary_count) if secondary_count is not None else None,
            secondary_label=(
                ToolResultPreviewFormatter._canonical_count_label(secondary_label)
                if secondary_label is not None
                else None
            ),
        )

    @staticmethod
    def _count_grep_result_files(lines: list[str]) -> int:
        count = 0
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("("):
                continue
            if line.startswith(" "):
                continue
            if stripped.endswith(":"):
                count += 1
        return count

    @staticmethod
    def _search_summary_preview(
            *,
            summary: SearchResultSummary,
            max_width: int,
            body_lines: list[str] | None = None,
            max_lines: int = 1,
    ) -> ToolResultPreview:
        text = (
            f"Found {summary.count} "
            f"{ToolResultPreviewFormatter._count_label_text(summary.count, summary.count_label)}"
        )
        if summary.secondary_count is not None and summary.secondary_label:
            text += (
                f" across {summary.secondary_count} "
                f"{ToolResultPreviewFormatter._count_label_text(summary.secondary_count, summary.secondary_label)}"
            )
        rendered_lines: list[ToolResultPreviewLine] = [
            ToolResultPreviewLine(
                text=ToolResultPreviewFormatter._truncate_line(text, max_width=max_width),
                style="grey50",
            ),
        ]
        if body_lines:
            remaining_slots = max(max_lines - 1, 0)
            for line in body_lines[:remaining_slots]:
                rendered_lines.append(
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                        style="",
                    )
                )
        return ToolResultPreview(
            lines=tuple(rendered_lines),
            overflow_count=max(len(body_lines or []) - max(len(rendered_lines) - 1, 0), 0),
        )

    @staticmethod
    def _has_search_result_metadata(metadata: dict[str, Any]) -> bool:
        return any(
            key in metadata
            for key in (
                "mode",
                "output_mode",
                "num_files",
                "numFiles",
                "filenames",
                "files",
                "content",
                "num_lines",
                "numLines",
                "num_matches",
                "numMatches",
            )
        )

    @staticmethod
    def _string_or_default(value: Any, *, default: str = "") -> str:
        if isinstance(value, str):
            return value
        return default

    @staticmethod
    def _string_items(value: Any) -> tuple[str, ...]:
        if not isinstance(value, (list, tuple)):
            return ()
        return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        return None

    @staticmethod
    def _count_nonempty_lines(content: str) -> int:
        return sum(1 for line in content.splitlines() if line.strip())

    @staticmethod
    def _is_parenthetical_note(line: str) -> bool:
        return line.startswith("(") and line.endswith(")")

    @staticmethod
    def _parse_file_tool_metadata(metadata: dict[str, Any] | None) -> FileToolMetadata | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        try:
            parsed = FileToolMetadata.model_validate(metadata)
        except ValidationError:
            return None
        if not parsed.diff.strip() and not parsed.new_text.strip() and not parsed.filepath.strip():
            return None
        return parsed

    @staticmethod
    def _parse_tool_search_metadata(metadata: dict[str, Any] | None) -> ToolSearchMetadata | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        try:
            parsed = ToolSearchMetadata.model_validate(metadata)
        except ValidationError:
            return None
        if not parsed.tool_references:
            return None
        return parsed

    @staticmethod
    def _parse_shell_result_metadata(metadata: dict[str, Any] | None) -> ShellResultMetadata | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        if metadata.get("detail_kind") != "shell":
            return None
        try:
            return ShellResultMetadata.model_validate(metadata)
        except ValidationError:
            return None

    @staticmethod
    def _parse_agent_result_metadata(metadata: dict[str, Any] | None) -> AgentResultMetadata | None:
        if not isinstance(metadata, dict) or not metadata:
            return None
        if metadata.get("detail_kind") != "agent":
            return None
        try:
            return AgentResultMetadata.model_validate(metadata)
        except ValidationError:
            return None

    @staticmethod
    def _parse_question_result_metadata(
            metadata: dict[str, Any] | None,
            *,
            output: str,
    ) -> QuestionResultMetadata | None:
        parsed_pairs = [
            (match.group("question").strip(), match.group("answer").strip())
            for match in ToolResultPreviewFormatter._QUESTION_ANSWER_RE.finditer(output)
        ]
        if isinstance(metadata, dict) and metadata:
            try:
                parsed = QuestionResultMetadata.model_validate(
                    {
                        "title": ToolResultPreviewFormatter._string_or_default(metadata.get("title")),
                        "questions": ToolResultPreviewFormatter._string_items(metadata.get("questions")),
                        "answers": tuple(
                            ToolResultPreviewFormatter._string_items(answer)
                            for answer in metadata.get("answers", ())
                            if isinstance(answer, (list, tuple))
                        ),
                    }
                )
            except ValidationError:
                parsed = None
            if parsed is not None:
                if parsed.questions or parsed.answers or parsed.title.strip():
                    return parsed
        if not parsed_pairs:
            return None
        return QuestionResultMetadata(
            title="User answered Claude's questions",
            questions=tuple(question for question, _ in parsed_pairs),
            answers=tuple(((answer,) if answer else ()) for _, answer in parsed_pairs),
        )

    @staticmethod
    def _parse_send_message_result_metadata(
            metadata: dict[str, Any] | None,
            *,
            output: str,
    ) -> SendMessageResultMetadata | None:
        if isinstance(metadata, dict) and metadata:
            try:
                parsed = SendMessageResultMetadata.model_validate(metadata)
            except ValidationError:
                parsed = None
            else:
                return parsed
        if not output:
            return None
        try:
            parsed_output = json.loads(output)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed_output, dict):
            return None
        try:
            return SendMessageResultMetadata.model_validate(parsed_output)
        except ValidationError:
            return None

    @staticmethod
    def _shell_note_lines(metadata: ShellResultMetadata) -> list[str]:
        lines: list[str] = []
        if metadata.timed_out:
            if metadata.timeout_seconds is not None:
                lines.append(f"Command timed out after {metadata.timeout_seconds}s.")
            else:
                lines.append("Command timed out.")
        if metadata.transport_output_truncated:
            if metadata.transport_output_byte_limit is not None:
                lines.append(f"Terminal output truncated at {metadata.transport_output_byte_limit} bytes.")
            else:
                lines.append("Terminal output was truncated.")
        if metadata.signal:
            lines.append(f"Terminated by signal: {metadata.signal}")
        if metadata.exit_code is not None and metadata.exit_code != 0:
            lines.append(f"Exit code: {metadata.exit_code}")
        return lines

    @staticmethod
    def _strip_note_prefix(output: str, note_lines: list[str]) -> str:
        stripped_output = output.strip()
        if not stripped_output or not note_lines:
            return stripped_output
        prefix = "\n".join(note_lines)
        if stripped_output.startswith(prefix):
            return stripped_output[len(prefix):].lstrip("\n")
        return stripped_output

    @staticmethod
    def _extract_prefixed_value(output: str, prefix: str) -> str:
        normalized_prefix = prefix.strip().lower()
        for raw_line in output.splitlines():
            stripped = raw_line.strip()
            if stripped.lower().startswith(normalized_prefix):
                return stripped[len(prefix):].strip()
        return ""

    @staticmethod
    def _read_live_output_tail(output_file: str, *, max_lines: int) -> tuple[tuple[str, ...], int]:
        if not output_file:
            return (), 0
        try:
            content = Path(output_file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return (), 0
        lines = content.splitlines()
        if not lines:
            return (), 0
        return tuple(lines[-max_lines:]), len(lines)

    @staticmethod
    def _diff_stats(diff: str) -> tuple[int, int]:
        additions = 0
        removals = 0
        for line in diff.splitlines():
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                additions += 1
            elif line.startswith("-"):
                removals += 1
        return additions, removals

    @staticmethod
    def _create_summary_text(*, filepath: str, line_count: int) -> str:
        count_text = f"{line_count} {ToolResultPreviewFormatter._pluralize(line_count, 'line')}"
        display_path = ToolResultPreviewFormatter._display_path(filepath)
        if display_path:
            return f"Wrote {count_text} to {display_path}"
        return f"Wrote {count_text}"

    @staticmethod
    def _update_summary_text(*, additions: int, removals: int) -> str:
        parts: list[str] = []
        if additions > 0:
            parts.append(f"Added {additions} {ToolResultPreviewFormatter._pluralize(additions, 'line')}")
        if removals > 0:
            parts.append(
                f"removed {removals} {ToolResultPreviewFormatter._pluralize(removals, 'line')}"
            )
        if parts:
            return ", ".join(parts)
        return "Updated file"

    @staticmethod
    def _count_content_lines(content: str) -> int:
        if not content:
            return 0
        return len(content.splitlines())

    @staticmethod
    def _display_path(filepath: str) -> str:
        cleaned = filepath.strip()
        if not cleaned:
            return ""
        try:
            return Instance.display_path(cleaned)
        except Exception:
            return Path(cleaned).name or cleaned

    @staticmethod
    def _attachment_size_text(attachment: FilePart) -> str:
        data_url = (attachment.url or "").strip()
        if ";base64," not in data_url:
            return ""
        encoded = data_url.split(";base64,", 1)[1].strip()
        if not encoded:
            return ""
        try:
            byte_count = len(base64.b64decode(encoded, validate=False))
        except Exception:
            return ""
        return ToolResultPreviewFormatter._format_byte_count(byte_count)

    @staticmethod
    def _format_byte_count(byte_count: int) -> str:
        if byte_count < 1024:
            return f"{byte_count} B"
        if byte_count < 1024 * 1024:
            return f"{byte_count / 1024:.1f} KB"
        return f"{byte_count / (1024 * 1024):.1f} MB"

    @staticmethod
    def _canonical_count_label(label: str) -> str:
        normalized = label.strip().lower()
        mapping = {
            "line": "lines",
            "lines": "lines",
            "match": "matches",
            "matches": "matches",
            "file": "files",
            "files": "files",
        }
        return mapping.get(normalized, normalized)

    @staticmethod
    def _count_label_text(count: int, label: str) -> str:
        canonical = ToolResultPreviewFormatter._canonical_count_label(label)
        singular = {
            "lines": "line",
            "matches": "match",
            "files": "file",
        }.get(canonical, canonical)
        if count == 1:
            return singular
        return canonical

    @staticmethod
    def _pluralize(count: int, singular: str) -> str:
        if count == 1:
            return singular
        return f"{singular}s"

    @staticmethod
    def _parse_task_output_preview(output: str) -> TaskOutputPreview | None:
        values = {
            match.group("tag"): match.group("value").strip()
            for match in ToolResultPreviewFormatter._TASK_OUTPUT_TAG_RE.finditer(output)
        }
        preview = TaskOutputPreview(
            retrieval_status=values.get("retrieval_status", ""),
            task_id=values.get("task_id", ""),
            task_type=values.get("task_type", ""),
            status=values.get("status", ""),
            agent_type=values.get("agent_type", ""),
            duration=values.get("duration", ""),
            usage=values.get("usage", ""),
            exit_code=values.get("exit_code", ""),
            output=values.get("output", ""),
            error=values.get("error", ""),
        )
        if not any(preview.model_dump().values()):
            return None
        return preview

    @staticmethod
    def _humanize_task_type(task_type: str) -> str:
        return task_type.replace("_", " ").strip()

    @staticmethod
    def _format_usage(raw_usage: str) -> str:
        if not raw_usage:
            return ""

        values: dict[str, int] = {}
        for chunk in raw_usage.split():
            if "=" not in chunk:
                continue
            key, value = chunk.split("=", 1)
            try:
                values[key.strip()] = int(value.strip())
            except ValueError:
                continue

        tool_uses = values.get("tool_uses")
        total_tokens = values.get("total_tokens")
        parts: list[str] = []
        if tool_uses is not None:
            parts.append(f"{tool_uses} tools")
        if total_tokens is not None:
            parts.append(ToolResultPreviewFormatter._format_tokens(total_tokens))
        return " · ".join(parts)

    @staticmethod
    def _format_tokens(tokens: int) -> str:
        if tokens < 1_000:
            return f"{tokens} tokens"
        if tokens < 1_000_000:
            return f"{tokens / 1_000:.1f}k tokens"
        return f"{tokens / 1_000_000:.1f}M tokens"

    @staticmethod
    def _truncate_line(line: str, *, max_width: int) -> str:
        if len(line) <= max_width:
            return line
        if max_width <= 1:
            return line[:max_width]
        return f"{line[:max_width - 1]}…"
