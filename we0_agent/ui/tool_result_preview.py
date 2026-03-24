from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants


@dataclass(frozen=True)
class ToolResultPreviewLine:
    text: str
    style: str = "grey50"


class ToolResultPreview(BaseModel):
    lines: tuple[ToolResultPreviewLine, ...] = ()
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


class ToolResultPreviewFormatter:
    _TASK_OUTPUT_TAG_RE = re.compile(
        r"<(?P<tag>[a-z_]+)>(?P<value>.*?)</(?P=tag)>",
        re.DOTALL,
    )

    @staticmethod
    def build_preview(
            tool_name: str,
            output: str,
            *,
            max_lines: int = 4,
            max_width: int = 120,
    ) -> ToolResultPreview:
        normalized_output = output.strip()
        if not normalized_output or normalized_output == "(no output)":
            return ToolResultPreview()

        specialized = ToolResultPreviewFormatter._build_task_output_preview(
            tool_name=tool_name,
            output=normalized_output,
            max_lines=max_lines,
            max_width=max_width,
        )
        if specialized is not None:
            return specialized

        file_preview = ToolResultPreviewFormatter._build_file_tool_preview(
            tool_name=tool_name,
            output=normalized_output,
            max_lines=max_lines,
            max_width=max_width,
        )
        if file_preview is not None:
            return file_preview

        return ToolResultPreviewFormatter._build_generic_preview(
            output=normalized_output,
            max_lines=max_lines,
            max_width=max_width,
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
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        normalized_tool = (tool_name or "").strip().lower()

        if normalized_tool in {
            Constants.ToolNames.EDIT.lower(),
            "update",
            "editfile",
        }:
            return ToolResultPreviewFormatter._build_diff_preview(
                output=output,
                max_lines=max_lines,
                max_width=max_width,
            )

        if normalized_tool in {
            Constants.ToolNames.WRITE.lower(),
            "writefile",
        }:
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
                max_lines=max_lines,
                max_width=max_width,
            )

        return None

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
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview | None:
        file_block_match = re.search(r"<file>\n(?P<body>.*)\n</file>", output, re.DOTALL)
        if file_block_match is not None:
            raw_body_lines = [line.rstrip() for line in file_block_match.group("body").splitlines() if line.strip()]
            if not raw_body_lines:
                return None
            content_lines = [
                                line
                                for line in raw_body_lines
                                if not (line.startswith("(") and line.endswith(")"))
                            ] or raw_body_lines
            count = len(content_lines)
            return ToolResultPreview(
                lines=(
                    ToolResultPreviewLine(
                        text=ToolResultPreviewFormatter._truncate_line(f"Read {count} lines", max_width=max_width),
                        style="grey50",
                    ),
                ),
                overflow_count=0,
            )

        raw_lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        if not raw_lines:
            return None
        if raw_lines[0].lower().startswith("read "):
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
    def _build_generic_preview(
            *,
            output: str,
            max_lines: int,
            max_width: int,
    ) -> ToolResultPreview:
        lines = [line for line in output.splitlines() if line.strip()]
        preview_lines = lines[:max_lines]
        return ToolResultPreview(
            lines=tuple(
                ToolResultPreviewLine(
                    text=ToolResultPreviewFormatter._truncate_line(line, max_width=max_width),
                )
                for line in preview_lines
            ),
            overflow_count=max(len(lines) - len(preview_lines), 0),
        )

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
        return "grey50"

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
