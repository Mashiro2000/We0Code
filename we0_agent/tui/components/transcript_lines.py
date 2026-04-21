from __future__ import annotations

from collections.abc import Sequence
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
import json
import math
import re
import time
from html import escape, unescape
from typing import cast

from rich.segment import Segment
from rich.syntax import Syntax
from rich.style import Style as RichStyle
from prompt_toolkit.utils import get_cwidth

from we0_agent.common.domain.entities.bus_message import SessionRevert
from we0_agent.common.constants.constants import Constants
from we0_agent.core.background.task_notification_codec import TaskNotificationCodec
from we0_agent.core.session.message import (
    APIError,
    AbortedError,
    AssistantMessage,
    ContextOverflowError,
    FilePart,
    MicrocompactBoundaryMetadata,
    ReasoningPart,
    TextPart,
    TimeRangeCompacted,
    ToolPart,
    ToolStatePending,
    ToolState,
    ToolStateCompleted,
    ToolStateError,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.storage.inbox_storage import InboxMessage
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.message_visibility import TeamMessageVisibility
from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.tui.components.chrome import QueuedCommandFormatter
from we0_agent.tui.image_refs import InlineImageReferenceCodec
from we0_agent.tui.models import (
    QueuedCommandPreview,
    TranscriptActionKind,
    TranscriptBlock,
    TranscriptChunk,
    TranscriptLine,
)
from we0_agent.tui.rich_console import console, render_assistant_text, render_markdown
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import remap_rich_color_name
from we0_agent.tui.tool_labels import (
    fallback_tool_label,
    first_command_line,
    format_glob_label,
    format_grep_label,
)
from we0_agent.tui.components.tool_result_preview import (
    TaskOutputPreview,
    ToolResultPreview,
    ToolResultPreviewLine,
    ToolResultPreviewFormatter,
)
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.transcript_support import (
    _display_teammate_name,
    _resolve_member_color,
    render_teammate_messages,
    render_user_message_with_images,
    visible_messages,
)

_TEAM_MESSAGE_BLOCK_RE = re.compile(
    r"<teammate-message(?P<attrs>[^>]*)>\s*(?P<body>.*?)\s*</teammate-message>",
    re.DOTALL,
)
_TEAM_MESSAGE_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
_USER_MEMORY_INPUT_RE = re.compile(
    r"<user-memory-input>\s*(?P<body>.*?)\s*</user-memory-input>",
    re.DOTALL,
)
_BASH_INPUT_RE = re.compile(
    r"<bash-input>\s*(?P<body>.*?)\s*</bash-input>",
    re.DOTALL,
)
_BASH_STDOUT_RE = re.compile(
    r"<bash-stdout>\s*(?P<body>.*?)\s*</bash-stdout>",
    re.DOTALL,
)
_BASH_STDERR_RE = re.compile(
    r"<bash-stderr>\s*(?P<body>.*?)\s*</bash-stderr>",
    re.DOTALL,
)
_PERSISTED_OUTPUT_RE = re.compile(
    r"<persisted-output>\s*(?P<body>.*?)\s*</persisted-output>",
    re.DOTALL,
)
_ULTRATHINK_TRIGGER_RE = re.compile(r"\bultrathink\b", re.IGNORECASE)
_WORD_DIFF_TOKEN_RE = re.compile(r"\s+|[A-Za-z0-9_.-]+|[^A-Za-z0-9_.\-\s]+")
_SYSTEM_REMINDER_CLOSE = "</system-reminder>"
_MEMORY_CONFIRMATIONS = ("Got it.", "Good to know.", "Noted.")
_USER_DISPLAY_MAX_CHARS = 10_000
_USER_TRUNCATE_HEAD_CHARS = 2_500
_USER_TRUNCATE_TAIL_CHARS = 2_500
_AGENT_OUTPUT_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)


def _word_diff_opcodes(
    old_text: str,
    new_text: str,
) -> tuple[list[str], list[str], list[tuple[str, int, int, int, int]]]:
    old_tokens = _WORD_DIFF_TOKEN_RE.findall(old_text)
    new_tokens = _WORD_DIFF_TOKEN_RE.findall(new_text)
    matcher = SequenceMatcher(a=old_tokens, b=new_tokens)
    opcodes = [
        (str(tag), i1, i2, j1, j2)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
    ]
    return old_tokens, new_tokens, opcodes


class TranscriptGlyphs:
    USER_PREFIX = "❯ "
    ASSISTANT_PREFIX = "● "
    CONTINUATION_PREFIX = "  "
    USER_META_PREFIX = "  ⎿  "


class TranscriptBlockBuilder:
    _INTERRUPTED_USER_TEXT = "[Request interrupted by user]"
    _ABORTED_ERROR_RE = re.compile(
        r"^\s*name='MessageAbortedError'\s+message='aborted'\s*$",
        re.IGNORECASE,
    )

    @staticmethod
    def build(
            messages: list[MessageWithParts],
            *,
            revert: SessionRevert | None = None,
            session_id: str | None = None,
            width: int | None = None,
            tail_collapsed_group_active: bool = False,
            collapse_tool_groups: bool = True,
    ) -> list[TranscriptBlock]:
        del session_id
        visible = visible_messages(messages, revert)
        blocks: list[TranscriptBlock] = []
        team_message_turn_ids = TeamMessageVisibility.collect_turn_ids(visible)

        def append(
                lines: Sequence[TranscriptLine],
                *,
                kind: str,
                expanded_lines: Sequence[TranscriptLine] | None = None,
                source_message_id: str = "",
                source_role: str = "",
                continuation_group: str = "",
                counts_as_unseen_message: bool = False,
                prompt_preview: str = "",
                display_meta: str = "",
                primary_action_text: str = "",
                primary_action_label: str = "",
                action_kind: TranscriptActionKind = "none",
        ) -> None:
            if not lines:
                return
            blocks.append(
                TranscriptBlock(
                    kind=kind,
                    lines=tuple(lines),
                    expanded_lines=tuple(expanded_lines or ()),
                    source_message_id=source_message_id,
                    source_role=source_role,
                    continuation_group=continuation_group,
                    counts_as_unseen_message=counts_as_unseen_message,
                    prompt_preview=prompt_preview,
                    display_meta=display_meta,
                    primary_action_text=primary_action_text,
                    primary_action_label=primary_action_label,
                    action_kind=action_kind,
                )
            )

        index = 0
        while index < len(visible):
            message = visible[index]
            if isinstance(message.info, UserMessage):
                collapsed_background_shell_count = (
                    NotificationTranscriptFormatter.collapsible_background_shell_count(
                        visible,
                        start_index=index,
                    )
                )
                if collapsed_background_shell_count > 1:
                    append(
                        NotificationTranscriptFormatter.build_collapsed_background_shell_lines(
                            collapsed_background_shell_count
                        ),
                        kind="content",
                    )
                    index += collapsed_background_shell_count
                    continue

                team_lines = TranscriptBlockBuilder._build_team_notice_lines(message, width=width)
                if team_lines:
                    append(
                        team_lines,
                        kind="team_notice",
                        source_message_id=message.info.id,
                        source_role="user",
                        action_kind="team_notice",
                    )

                user_lines = TranscriptBlockBuilder._build_user_lines(message, width=width)
                if user_lines:
                    append(
                        user_lines,
                        kind="content",
                        source_message_id=message.info.id,
                        source_role="user",
                        continuation_group=TranscriptBlockBuilder._user_continuation_group(message),
                        prompt_preview=TranscriptBlockBuilder._user_prompt_preview(message),
                        action_kind="user",
                    )

                boundary_lines = TranscriptBlockBuilder._build_microcompact_lines(message)
                if boundary_lines:
                    append(
                        boundary_lines,
                        kind="content",
                        source_message_id=message.info.id,
                        source_role="user",
                    )
                index += 1
                continue

            if not isinstance(message.info, AssistantMessage):
                index += 1
                continue

            if message.info.parent_id in team_message_turn_ids:
                assistant_text = "\n".join(
                    part.text.strip()
                    for part in message.parts
                    if isinstance(part, TextPart) and part.text.strip()
                ).strip()
                if assistant_text:
                    append(
                        TranscriptBlockBuilder._build_assistant_text_lines(
                            assistant_text,
                            width=width,
                        ),
                        kind="content",
                        source_message_id=message.info.id,
                        source_role="assistant",
                        counts_as_unseen_message=True,
                        action_kind="assistant",
                    )
                index += 1
                continue

            assistant_display_meta = TranscriptBlockBuilder._assistant_display_meta(message)
            if collapse_tool_groups:
                collapsed_tool_group, next_index = SearchReadTranscriptFormatter.collect_message_group(
                    visible,
                    start_index=index,
                    tail_collapsed_group_active=tail_collapsed_group_active,
                )
                if collapsed_tool_group is not None:
                    if collapsed_tool_group.summary_lines:
                        append(
                            collapsed_tool_group.summary_lines,
                            kind="tool",
                            expanded_lines=collapsed_tool_group.expanded_lines,
                            source_message_id=message.info.id,
                            source_role="assistant",
                            display_meta="",
                            action_kind="collapsed_tool",
                        )
                    index = next_index
                    continue

            content_counts_as_unseen_message = False
            content_lines: list[TranscriptLine] = []
            if (
                message.info.error is not None
                and not TranscriptBlockBuilder._assistant_error_shadowed_by_text(message)
            ):
                content_lines.extend(
                    TranscriptBlockBuilder._build_assistant_error_lines(message.info.error)
                )
                content_counts_as_unseen_message = True
            part_index = 0
            while part_index < len(message.parts):
                part = message.parts[part_index]
                if isinstance(part, ReasoningPart) and part.text.strip():
                    flushed_content = bool(content_lines)
                    append(
                        content_lines,
                        kind="content",
                        source_message_id=message.info.id,
                        source_role="assistant",
                        counts_as_unseen_message=content_counts_as_unseen_message,
                        display_meta=assistant_display_meta,
                        action_kind="assistant",
                    )
                    if flushed_content:
                        assistant_display_meta = ""
                    content_lines = []
                    content_counts_as_unseen_message = False
                    append(
                        TranscriptBlockBuilder._build_reasoning_lines(
                            part.text.strip(),
                            width=width,
                        ),
                        kind="reasoning",
                        source_message_id=message.info.id,
                        source_role="assistant",
                    )
                    part_index += 1
                    continue
                if isinstance(part, TextPart) and part.text.strip():
                    content_lines.extend(
                        TranscriptBlockBuilder._build_assistant_text_lines(
                            part.text.strip(),
                            width=width,
                        )
                    )
                    content_counts_as_unseen_message = True
                    part_index += 1
                    continue
                if isinstance(part, ToolPart):
                    if collapse_tool_groups:
                        grouped_agent_tools, next_index = GroupedAgentToolRenderer.collect_group(
                            message.parts,
                            start_index=part_index,
                            width=max((width or 120) - 8, 24),
                        )
                        if grouped_agent_tools is not None:
                            flushed_content = bool(content_lines)
                            append(
                                content_lines,
                                kind="content",
                                source_message_id=message.info.id,
                                source_role="assistant",
                                counts_as_unseen_message=content_counts_as_unseen_message,
                                display_meta=assistant_display_meta,
                            )
                            if flushed_content:
                                assistant_display_meta = ""
                            content_lines = []
                            content_counts_as_unseen_message = False
                            append(
                                grouped_agent_tools.summary_lines,
                                kind="tool",
                                expanded_lines=grouped_agent_tools.expanded_lines,
                                source_message_id=message.info.id,
                                source_role="assistant",
                                display_meta="",
                                primary_action_text=ToolCallFormatter.primary_action_text(
                                    part.tool,
                                    part.state.input,
                                ),
                                primary_action_label=ToolCallFormatter.primary_action_label(
                                    part.tool,
                                    part.state.input,
                                ),
                                action_kind="collapsed_tool",
                            )
                            part_index = next_index
                            continue
                        collapsed_group, next_index = SearchReadTranscriptFormatter.collect_group(
                            message.parts,
                            start_index=part_index,
                            tail_collapsed_group_active=(
                                tail_collapsed_group_active
                                and index == len(visible) - 1
                            ),
                        )
                        if collapsed_group is not None:
                            if collapsed_group.summary_lines:
                                flushed_content = bool(content_lines)
                                append(
                                    content_lines,
                                    kind="content",
                                    source_message_id=message.info.id,
                                    source_role="assistant",
                                    counts_as_unseen_message=content_counts_as_unseen_message,
                                    display_meta=assistant_display_meta,
                                )
                                if flushed_content:
                                    assistant_display_meta = ""
                                content_lines = []
                                content_counts_as_unseen_message = False
                                append(
                                    collapsed_group.summary_lines,
                                    kind="tool",
                                    expanded_lines=collapsed_group.expanded_lines,
                                    source_message_id=message.info.id,
                                    source_role="assistant",
                                    display_meta="",
                                    primary_action_text=ToolCallFormatter.primary_action_text(
                                        part.tool,
                                        part.state.input,
                                    ),
                                    primary_action_label=ToolCallFormatter.primary_action_label(
                                        part.tool,
                                        part.state.input,
                                    ),
                                    action_kind="collapsed_tool",
                                )
                            part_index = next_index
                            continue
                    tool_lines = TranscriptBlockBuilder._build_tool_lines(part, width=width)
                    if tool_lines:
                        flushed_content = bool(content_lines)
                        append(
                            content_lines,
                            kind="content",
                            source_message_id=message.info.id,
                            source_role="assistant",
                            counts_as_unseen_message=content_counts_as_unseen_message,
                            display_meta=assistant_display_meta,
                        )
                        if flushed_content:
                            assistant_display_meta = ""
                        content_lines = []
                        content_counts_as_unseen_message = False
                        append(
                            tool_lines,
                            kind="tool",
                            source_message_id=message.info.id,
                            source_role="assistant",
                            display_meta="",
                            primary_action_text=ToolCallFormatter.primary_action_text(
                                part.tool,
                                part.state.input,
                            ),
                            primary_action_label=ToolCallFormatter.primary_action_label(
                                part.tool,
                                part.state.input,
                            ),
                            action_kind="tool",
                        )
                    part_index += 1
                    continue
                part_index += 1
            append(
                content_lines,
                kind="content",
                source_message_id=message.info.id,
                source_role="assistant",
                counts_as_unseen_message=content_counts_as_unseen_message,
                display_meta=assistant_display_meta,
                action_kind="assistant",
            )
            index += 1

        return blocks

    @staticmethod
    def flatten_text(blocks: list[TranscriptBlock]) -> str:
        if not blocks:
            return ""

        rendered: list[str] = []
        previous_block: TranscriptBlock | None = None
        for block in blocks:
            if previous_block is not None:
                rendered.extend([""] * TranscriptBlockBuilder.block_gap_lines(previous_block, block))
            rendered.extend(line.plain_text for line in block.lines)
            previous_block = block
        return "\n".join(rendered).rstrip()

    @staticmethod
    def block_gap_lines(previous: TranscriptBlock, current: TranscriptBlock) -> int:
        if previous.kind == "tool" and current.kind == "tool":
            return 1
        if TranscriptBlockBuilder._shares_assistant_turn(previous, current):
            return 0
        if TranscriptBlockBuilder._shares_user_continuation_rhythm(previous, current):
            return 0
        if previous.kind == "viewer_header":
            return 0
        if previous.kind == "pending" and current.kind == "busy":
            return 0
        if previous.kind == "pending" and current.kind == "queued":
            return 0
        if previous.kind == "busy" and current.kind == "queued":
            return 0
        if previous.kind == "queued" and current.kind == "queued":
            return 0
        return 1


    @staticmethod
    def _shares_assistant_turn(previous: TranscriptBlock, current: TranscriptBlock) -> bool:
        if previous.source_role != "assistant" or current.source_role != "assistant":
            return False
        if not previous.source_message_id or previous.source_message_id != current.source_message_id:
            return False
        return previous.kind in {"content", "tool", "reasoning"} and current.kind in {"content", "tool", "reasoning"}

    @staticmethod
    def _shares_user_continuation_rhythm(previous: TranscriptBlock, current: TranscriptBlock) -> bool:
        return (
            previous.source_role == "user"
            and current.source_role == "user"
            and previous.kind == "content"
            and current.kind == "content"
            and bool(previous.continuation_group)
            and previous.continuation_group == current.continuation_group
        )

    @staticmethod
    def _user_continuation_group(message: MessageWithParts) -> str:
        has_bash = False
        has_memory = False
        has_plain_prompt = False
        has_images = False
        for part in message.parts:
            if isinstance(part, FilePart) and part.mime.startswith("image/"):
                has_images = True
                continue
            if not isinstance(part, TextPart) or part.synthetic or part.ignored:
                continue
            raw_text = part.text.strip()
            if not raw_text:
                continue
            if TranscriptBlockBuilder._extract_bash_input(raw_text):
                has_bash = True
                continue
            if TranscriptBlockBuilder._extract_bash_output(raw_text) is not None:
                has_bash = True
                continue
            if TranscriptBlockBuilder._extract_user_memory_input(raw_text):
                has_memory = True
                continue
            if not raw_text.startswith("<"):
                has_plain_prompt = True
        if has_bash:
            return "bash"
        if has_memory:
            return "memory"
        if has_plain_prompt or has_images:
            return "user"
        return ""

    @staticmethod
    def pending_user_echo_block(text: str) -> TranscriptBlock | None:
        stripped = text.strip()
        if not stripped:
            return None
        lines = TranscriptChromeRefiner.refine_pending_lines(
            TranscriptLineFactory.prefixed_text(
                stripped,
                first_prefix=TranscriptGlyphs.USER_PREFIX,
                rest_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                prefix_style="class:transcript.pending.prefix",
                text_style="class:transcript.pending.text",
            )
        )
        return TranscriptBlock(
            kind="pending",
            lines=tuple(lines),
            source_role="user",
            prompt_preview=stripped,
        )

    @staticmethod
    def submitted_user_echo_block(text: str) -> TranscriptBlock | None:
        return TranscriptBlockBuilder.submitted_user_input_block(text=text, image_labels=())

    @staticmethod
    def submitted_user_input_block(
            *,
            text: str,
            image_labels: Sequence[str],
            width: int | None = None,
    ) -> TranscriptBlock | None:
        stripped = InlineImageReferenceCodec.strip(text)
        labels = [label.strip() for label in image_labels if label.strip()]
        if not stripped and not labels:
            return None
        lines = TranscriptBlockBuilder._build_submitted_user_lines(
            stripped,
            labels,
        )
        return TranscriptBlock(
            kind="content",
            lines=tuple(lines),
            source_role="user",
            continuation_group="user",
            prompt_preview=stripped if stripped else (labels[0] if labels else ""),
            action_kind="user",
        )

    @staticmethod
    def submitted_user_image_label(
        filename: str,
        index: int,
        *,
        image_id: int | None = None,
    ) -> str:
        return InlineImageReferenceCodec.display_label(
            image_id=image_id,
            filename=filename,
            fallback_index=index,
        )

    @staticmethod
    def busy_spinner_block(
            *,
            frame: str,
            message: str,
            detail: str = "",
    ) -> TranscriptBlock | None:
        spinner_frame = frame.strip() or "·"
        spinner_message = message.strip()
        if not spinner_message:
            return None
        chunks = [
            TranscriptChunk(f"{spinner_frame} ", "class:transcript.spinner.prefix"),
            TranscriptChunk(spinner_message, "class:transcript.spinner.text"),
        ]
        if detail.strip():
            chunks.append(TranscriptChunk(" · ", "class:transcript.spinner.meta"))
            chunks.append(TranscriptChunk(detail.strip(), "class:transcript.spinner.detail"))
        return TranscriptBlock(
            kind="busy",
            lines=(TranscriptLineFactory.line(*chunks),),
            source_role="assistant",
        )

    @staticmethod
    def queued_command_blocks(previews: list[QueuedCommandPreview]) -> list[TranscriptBlock]:
        return QueuedCommandTranscriptFormatter.build_blocks(previews)

    @staticmethod
    def _user_prompt_preview(message: MessageWithParts) -> str:
        text_fragments: list[str] = []
        image_parts: list[FilePart] = []
        for part in message.parts:
            if isinstance(part, TextPart):
                if part.synthetic or part.ignored:
                    continue
                cleaned = TranscriptBlockBuilder._strip_system_reminders(part.text).strip()
                if not cleaned or cleaned.startswith("<"):
                    continue
                text_fragments.append(cleaned)
                continue
            if isinstance(part, FilePart) and part.mime.startswith("image/"):
                image_parts.append(part)

        prompt_text = "\n".join(fragment for fragment in text_fragments if fragment).strip()
        if prompt_text:
            return prompt_text
        image_labels = [
            TranscriptBlockBuilder._user_image_label(part, index)
            for index, part in enumerate(image_parts, start=1)
        ]
        if image_labels:
            return image_labels[0]
        return ""

    @staticmethod
    def _strip_system_reminders(text: str) -> str:
        stripped = text.lstrip()
        while stripped.startswith("<system-reminder>"):
            end = stripped.find(_SYSTEM_REMINDER_CLOSE)
            if end < 0:
                break
            stripped = stripped[end + len(_SYSTEM_REMINDER_CLOSE):].lstrip()
        return stripped

    @staticmethod
    def unseen_divider_block(count: int) -> TranscriptBlock:
        noun = "message" if count == 1 else "messages"
        return TranscriptBlock(
            kind="divider",
            lines=(
                TranscriptLineFactory.single_style_line(
                    f"── {count} new {noun} ──",
                    "class:transcript.divider",
                ),
            ),
        )

    @staticmethod
    def _build_user_lines(
            message: MessageWithParts,
            *,
            width: int | None,
    ) -> list[TranscriptLine]:
        texts: list[str] = []
        memory_inputs: list[str] = []
        bash_inputs: list[str] = []
        bash_outputs: list[tuple[str, str]] = []
        for part in message.parts:
            if not isinstance(part, TextPart) or part.synthetic or part.ignored or not part.text.strip():
                continue
            raw_text = part.text.strip()
            memory_input = TranscriptBlockBuilder._extract_user_memory_input(raw_text)
            if memory_input:
                memory_inputs.append(memory_input)
                continue
            bash_input = TranscriptBlockBuilder._extract_bash_input(raw_text)
            if bash_input:
                bash_inputs.append(bash_input)
                continue
            bash_output = TranscriptBlockBuilder._extract_bash_output(raw_text)
            if bash_output is not None:
                bash_outputs.append(bash_output)
                continue
            texts.append(raw_text)
        notification_lines = NotificationTranscriptFormatter.build_lines(message)
        image_parts = [
            part
            for part in message.parts
            if isinstance(part, FilePart) and part.mime.startswith("image/")
        ]
        if not texts and not image_parts and memory_inputs:
            lines = TranscriptBlockBuilder._build_user_memory_lines(memory_inputs)
            lines.extend(notification_lines)
            return lines
        if not texts and not image_parts and bash_inputs:
            lines = TranscriptBlockBuilder._build_user_bash_input_lines(bash_inputs)
            lines.extend(notification_lines)
            return lines
        if not texts and not image_parts and bash_outputs:
            lines = TranscriptBlockBuilder._build_bash_output_lines(bash_outputs)
            lines.extend(notification_lines)
            return lines
        if not texts and not image_parts:
            return notification_lines
        image_labels = [
            TranscriptBlockBuilder._user_image_label(part, index)
            for index, part in enumerate(image_parts, start=1)
        ]
        display_text = InlineImageReferenceCodec.strip("\n".join(texts).strip())
        if (
                getattr(message.info, "variant", "") == "team_message"
                and (display_text or image_labels)
        ):
            render_width = max(width or 120, 20)
            rendered_lines = RichStyleAdapter.renderable_to_transcript_lines(
                render_user_message_with_images(
                    TranscriptBlockBuilder._truncate_user_display_text(display_text),
                    image_labels,
                ),
                width=render_width,
                fallback_style="class:transcript.user.text",
            )
            if rendered_lines:
                rendered_lines.extend(notification_lines)
                return rendered_lines
        lines = TranscriptBlockBuilder._build_submitted_user_lines(
            TranscriptBlockBuilder._truncate_user_display_text(display_text),
            image_labels,
        )
        lines.extend(notification_lines)
        return lines

    @staticmethod
    def _build_submitted_user_lines(
        text: str,
        image_labels: Sequence[str],
    ) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        stripped = text.strip()
        if stripped:
            text_lines = TranscriptBlockBuilder._build_highlighted_user_lines(stripped)
            lines.extend(TranscriptChromeRefiner.refine_user_lines(text_lines))
        if image_labels:
            if not lines:
                lines.append(
                    TranscriptLineFactory.single_style_line(
                        image_labels[0],
                        "class:transcript.image.text",
                    )
                )
                remaining = image_labels[1:]
            else:
                remaining = image_labels
            for label in remaining:
                lines.append(
                    TranscriptLineFactory.line(
                        TranscriptChunk("  ⎿  ", "class:transcript.image.prefix"),
                        TranscriptChunk(label, "class:transcript.image.text"),
                    )
                )
        return lines

    @staticmethod
    def _build_highlighted_user_lines(text: str) -> list[TranscriptLine]:
        palette = TuiThemeCatalog.palette()
        rainbow_colors = (
            palette.rainbow_red,
            palette.rainbow_orange,
            palette.rainbow_yellow,
            palette.rainbow_green,
            palette.rainbow_blue,
            palette.rainbow_indigo,
            palette.rainbow_violet,
        )
        lines: list[TranscriptLine] = []
        for index, raw_line in enumerate(text.splitlines() or [""]):
            prefix = (
                TranscriptGlyphs.USER_PREFIX
                if index == 0
                else TranscriptGlyphs.CONTINUATION_PREFIX
            )
            chunks = [
                TranscriptChunk(prefix, "class:transcript.user.prefix"),
                *TranscriptBlockBuilder._highlighted_user_chunks(
                    raw_line,
                    rainbow_colors=rainbow_colors,
                ),
            ]
            lines.append(TranscriptLine(chunks=tuple(chunks)))
        return lines

    @staticmethod
    def _highlighted_user_chunks(
        text: str,
        *,
        rainbow_colors: tuple[str, ...],
    ) -> list[TranscriptChunk]:
        if not text:
            return [TranscriptChunk("", "class:transcript.user.text")]

        chunks: list[TranscriptChunk] = []
        cursor = 0
        for match in _ULTRATHINK_TRIGGER_RE.finditer(text):
            if match.start() > cursor:
                chunks.append(
                    TranscriptChunk(
                        text[cursor:match.start()],
                        "class:transcript.user.text",
                    )
                )
            matched_text = match.group(0)
            for offset, character in enumerate(matched_text):
                color = rainbow_colors[offset % len(rainbow_colors)]
                chunks.append(TranscriptChunk(character, f"fg:{color}"))
            cursor = match.end()
        if cursor < len(text):
            chunks.append(
                TranscriptChunk(
                    text[cursor:],
                    "class:transcript.user.text",
                )
            )
        return chunks or [TranscriptChunk(text, "class:transcript.user.text")]

    @staticmethod
    def _truncate_user_display_text(text: str) -> str:
        if len(text) <= _USER_DISPLAY_MAX_CHARS:
            return text
        head = text[:_USER_TRUNCATE_HEAD_CHARS]
        tail = text[-_USER_TRUNCATE_TAIL_CHARS:]
        hidden_lines = (
            TranscriptBlockBuilder._count_char_in_string(
                text,
                "\n",
                stop=_USER_TRUNCATE_HEAD_CHARS,
            )
            - TranscriptBlockBuilder._count_char_in_string(tail, "\n")
        )
        return f"{head}\n… +{hidden_lines} lines …\n{tail}"

    @staticmethod
    def _count_char_in_string(text: str, character: str, *, stop: int | None = None) -> int:
        if stop is None:
            return text.count(character)
        return text[:stop].count(character)

    @staticmethod
    def _extract_user_memory_input(text: str) -> str:
        match = _USER_MEMORY_INPUT_RE.search(text)
        if match is None:
            return ""
        return " ".join((match.group("body") or "").split()).strip()

    @staticmethod
    def _build_user_memory_lines(memory_inputs: list[str]) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for index, value in enumerate(memory_inputs):
            if not value:
                continue
            lines.append(
                TranscriptLineFactory.line(
                    TranscriptChunk("#", "class:transcript.memory.hash"),
                    TranscriptChunk(f" {value} ", "class:transcript.memory.text"),
                )
            )
            lines.append(
                TranscriptLineFactory.line(
                    TranscriptChunk("  ⎿  ", "class:transcript.memory.response.prefix"),
                    TranscriptChunk(
                        _MEMORY_CONFIRMATIONS[index % len(_MEMORY_CONFIRMATIONS)],
                        "class:transcript.memory.response.text",
                    ),
                )
            )
        return lines

    @staticmethod
    def _extract_bash_input(text: str) -> str:
        match = _BASH_INPUT_RE.search(text)
        if match is None:
            return ""
        return unescape((match.group("body") or "").strip())

    @staticmethod
    def _build_user_bash_input_lines(values: list[str]) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for value in values:
            if not value:
                continue
            lines.append(
                TranscriptLineFactory.line(
                    TranscriptChunk("! ", "class:transcript.bash_input.prefix"),
                    TranscriptChunk(value, "class:transcript.bash_input.text"),
                )
            )
        return lines

    @staticmethod
    def _extract_bash_output(text: str) -> tuple[str, str] | None:
        stdout_match = _BASH_STDOUT_RE.search(text)
        stderr_match = _BASH_STDERR_RE.search(text)
        if stdout_match is None and stderr_match is None:
            return None
        stdout = unescape((stdout_match.group("body") or "").strip()) if stdout_match else ""
        stderr = unescape((stderr_match.group("body") or "").strip()) if stderr_match else ""
        persisted_match = _PERSISTED_OUTPUT_RE.search(stdout)
        if persisted_match is not None:
            stdout = (persisted_match.group("body") or "").strip()
        return stdout, stderr

    @staticmethod
    def _build_bash_output_lines(
            values: list[tuple[str, str]],
    ) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for stdout, stderr in values:
            combined = "\n".join(part for part in [stdout, stderr] if part).strip()
            if not combined:
                lines.append(
                    TranscriptLineFactory.line(
                        TranscriptChunk("  ⎿  ", "class:transcript.output.prefix"),
                        TranscriptChunk("(no content)", "class:transcript.output.text"),
                    )
                )
                continue
            preview = ToolResultPreviewFormatter.build_preview(Constants.ToolNames.BASH, combined)
            if not preview.lines:
                lines.append(
                    TranscriptLineFactory.line(
                        TranscriptChunk("  ⎿  ", "class:transcript.output.prefix"),
                        TranscriptChunk("(no content)", "class:transcript.output.text"),
                    )
                )
                continue
            for index, line in enumerate(preview.lines):
                lines.append(
                    TranscriptLineFactory.line(
                        ToolChromeFormatter.body_prefix(first_line=index == 0),
                        TranscriptChunk(
                            line.text,
                            ToolPreviewStyleMapper.body_style(line.style),
                        ),
                    )
                )
            if preview.overflow_count > 0:
                lines.append(
                    TranscriptLineFactory.line(
                        ToolChromeFormatter.body_prefix(first_line=not preview.lines),
                        TranscriptChunk(
                            f"… +{preview.overflow_count} more lines",
                            "class:transcript.tool.meta",
                        ),
                    )
                )
        return lines

    @staticmethod
    def _build_microcompact_lines(message: MessageWithParts) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for part in message.parts:
            if not isinstance(part, TextPart):
                continue
            if not part.synthetic or not part.text.strip():
                continue
            metadata = part.metadata or {}
            if metadata.get("source") != "microcompact_boundary":
                continue
            try:
                boundary = MicrocompactBoundaryMetadata.model_validate(metadata.get("microcompact") or {})
            except Exception:
                boundary = MicrocompactBoundaryMetadata()
            compacted = len(boundary.compacted_tool_ids)
            saved = boundary.tokens_saved
            summary = f"Context microcompacted · cleared {compacted} tool results"
            if saved > 0:
                summary += f" · saved ~{saved} tokens"
            lines.append(
                TranscriptLineFactory.single_style_line(
                    summary,
                    "class:transcript.system",
                )
            )
        return lines

    @staticmethod
    def _build_team_notice_lines(
            message: MessageWithParts,
            *,
            width: int | None,
    ) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for part in message.parts:
            if not isinstance(part, TextPart):
                continue
            if not TeamMessageVisibility.is_team_message_part(part):
                continue
            raw_text = part.text.strip()
            if not _TEAM_MESSAGE_BLOCK_RE.search(raw_text):
                lines.extend(
                    TranscriptBlockBuilder._build_assistant_text_lines(
                        raw_text,
                        width=width,
                    )
                )
                continue
            lines.extend(TeammateTranscriptFormatter.build_lines(raw_text, width=width))
        return lines

    @staticmethod
    def _build_tool_lines(
            part: ToolPart,
            *,
            width: int | None = None,
    ) -> list[TranscriptLine]:
        state = part.state
        if isinstance(state, ToolStatePending):
            return []
        header_label = ToolCallFormatter.header_label(part.tool, state)
        if (
            isinstance(state, ToolStateRunning)
            and not ToolCallFormatter.running_input_ready(part.tool, state)
        ):
            return []
        if isinstance(state, ToolStateRunning):
            hint = ToolCallFormatter.hint_text(part.tool, state.input)
            if not header_label.detail and not hint:
                return []
        header_chunks = ToolCallFormatter.header_chunks(part.tool, state)
        status_tail = ToolChromeFormatter.status_tail(state)
        if status_tail is not None:
            header_chunks.append(status_tail)
        header = TranscriptLineFactory.line(*header_chunks)

        if isinstance(state, ToolStateCompleted):
            if (
                    (part.tool or "").strip().lower()
                    == Constants.ToolNames.AGENT.lower()
            ):
                agent_lines = AgentToolRenderer.build_lines(
                    output=state.output or "",
                    metadata=state.metadata,
                    time_range=state.time,
                    width=max((width or 120) - 8, 24),
                    max_lines=max(ToolCallFormatter.preview_max_lines(part.tool), 5),
                )
                if agent_lines is not None:
                    return [header, *agent_lines]
            file_update_lines = FileUpdateToolRenderer.build_lines(
                tool_name=part.tool,
                metadata=state.metadata,
                max_width=max((width or 120) - 8, 24),
                max_lines=max(ToolCallFormatter.preview_max_lines(part.tool), 9),
            )
            if file_update_lines is not None:
                return [header, *file_update_lines]
            file_create_lines = FileCreateToolRenderer.build_lines(
                tool_name=part.tool,
                metadata=state.metadata,
                width=max((width or 120) - 8, 24),
                max_lines=max(ToolCallFormatter.preview_max_lines(part.tool), 5),
            )
            if file_create_lines is not None:
                return [header, *file_create_lines]
            preview_max_lines = ToolCallFormatter.preview_max_lines(part.tool)
            if (
                    (part.tool or "").strip().lower()
                    == Constants.ToolNames.TASK_OUTPUT.lower()
            ):
                task_output_lines = TaskOutputToolRenderer.build_lines(
                    output=state.output or "",
                    width=max((width or 120) - 8, 24),
                    max_lines=max(preview_max_lines, 6),
                )
                if task_output_lines is not None:
                    return [header, *task_output_lines]
            preview = ToolResultPreviewFormatter.build_preview(
                part.tool,
                state.output or "",
                metadata=state.metadata,
                attachments=state.attachments,
                max_lines=preview_max_lines,
                max_width=max((width or 120) - 8, 24),
            )
            if (
                not preview.lines
                and not preview.markdown.strip()
                and not header_label.detail
                and not ToolCallFormatter.keep_header_without_preview(part.tool)
            ):
                return []
            if not preview.lines and not preview.markdown.strip():
                return [header]
            lines = [header]
            if preview.markdown.strip():
                rendered_markdown_lines, markdown_overflow = (
                    TranscriptBlockBuilder._build_tool_markdown_preview_lines(
                        preview.markdown,
                        width=max((width or 120) - 8, 24),
                        max_lines=preview_max_lines,
                    )
                )
                lines.extend(rendered_markdown_lines)
            else:
                markdown_overflow = 0
                for index, line in enumerate(preview.lines):
                    lines.append(
                        TranscriptLineFactory.line(
                            ToolChromeFormatter.body_prefix(first_line=index == 0),
                            TranscriptChunk(
                                line.text,
                                ToolPreviewStyleMapper.body_style(line.style),
                            ),
                        )
                    )
            overflow_count = preview.overflow_count + markdown_overflow
            if (
                    overflow_count > 0
                    and (part.tool or "").strip().lower() != Constants.ToolNames.BASH.lower()
            ):
                lines.append(
                    TranscriptLineFactory.line(
                        ToolChromeFormatter.body_prefix(first_line=not preview.lines and not preview.markdown.strip()),
                        TranscriptChunk(
                            f"… +{overflow_count} more lines",
                            "class:transcript.tool.meta",
                        ),
                    )
                )
            return lines

        if isinstance(state, ToolStateError):
            error = (state.error or "").strip() or "Tool execution failed"
            return [
                header,
                TranscriptLineFactory.line(
                    ToolChromeFormatter.body_prefix(first_line=True),
                    TranscriptChunk(f"ERROR: {error}", "class:transcript.tool.error"),
                ),
            ]

        if isinstance(state, ToolStateRunning):
            if (
                    (part.tool or "").strip().lower()
                    == Constants.ToolNames.AGENT.lower()
            ):
                agent_running_lines = AgentToolRenderer.build_running_lines(
                    metadata=state.metadata,
                    width=max((width or 120) - 8, 24),
                )
                if agent_running_lines is not None:
                    return [header, *agent_running_lines]
            if (part.tool or "").strip().lower() == Constants.ToolNames.BASH.lower():
                return [header, *BashToolRenderer.build_running_lines(state=state)]
            preview = ToolResultPreviewFormatter.build_running_preview(
                part.tool,
                metadata=state.metadata,
                max_lines=9,
                max_width=max((width or 120) - 8, 24),
            )
            if preview is not None and preview.lines:
                lines = [header]
                for index, line in enumerate(preview.lines):
                    lines.append(
                        TranscriptLineFactory.line(
                            ToolChromeFormatter.body_prefix(first_line=index == 0),
                            TranscriptChunk(
                                line.text,
                                ToolPreviewStyleMapper.body_style(line.style),
                            ),
                        )
                    )
                if preview.overflow_count > 0:
                    lines.append(
                        TranscriptLineFactory.line(
                            ToolChromeFormatter.body_prefix(first_line=False),
                            TranscriptChunk(
                                f"… +{preview.overflow_count} more lines",
                                "class:transcript.tool.meta",
                            ),
                        )
                    )
                return lines
            hint = ToolCallFormatter.hint_text(part.tool, state.input)
            if hint and hint != header_label.detail:
                return [
                    header,
                    TranscriptLineFactory.line(
                        ToolChromeFormatter.hint_prefix(),
                        TranscriptChunk(hint, "class:transcript.tool.hint"),
                    ),
                ]
            return [header]

        return [header]

    @staticmethod
    def _user_image_label(part: FilePart, index: int) -> str:
        return InlineImageReferenceCodec.display_label(
            image_id=part.display_ref_id,
            filename=part.filename or "",
            fallback_index=index,
        )

    @staticmethod
    def _build_assistant_text_lines(text: str, *, width: int | None) -> list[TranscriptLine]:
        stripped_text = TranscriptBlockBuilder._normalize_interrupted_text(text)
        if stripped_text == TranscriptBlockBuilder._INTERRUPTED_USER_TEXT:
            return TranscriptChromeRefiner.refine_assistant_lines(
                TranscriptLineFactory.prefixed_text(
                    stripped_text,
                    first_prefix="● ",
                    rest_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                    prefix_style="class:transcript.assistant.error",
                    text_style="class:transcript.assistant.error",
                )
            )
        render_width = max(width or 120, 20)
        renderable = render_assistant_text(stripped_text, prefix=TranscriptGlyphs.ASSISTANT_PREFIX)
        rendered_lines = console.render_lines(
            renderable,
            console.options.update(width=render_width),
            pad=False,
            new_lines=False,
        )
        lines = [
            RichStyleAdapter.to_transcript_line(
                segments,
                fallback_style="class:transcript.assistant.text",
                first_prefix_style="class:transcript.assistant.prefix",
            )
            for segments in rendered_lines
        ]
        if lines:
            return TranscriptChromeRefiner.refine_assistant_lines(lines)
        return TranscriptChromeRefiner.refine_assistant_lines(
            TranscriptLineFactory.prefixed_text(
                stripped_text,
                first_prefix=TranscriptGlyphs.ASSISTANT_PREFIX,
                rest_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                prefix_style="class:transcript.assistant.prefix",
                text_style="class:transcript.assistant.text",
            )
        )

    @staticmethod
    def _build_reasoning_lines(text: str, *, width: int | None) -> list[TranscriptLine]:
        stripped_text = text.strip()
        if not stripped_text:
            return []
        render_width = max((width or 120) - 2, 18)
        body_lines = RichStyleAdapter.renderable_to_transcript_lines(
            render_markdown(stripped_text),
            width=render_width,
            fallback_style="class:transcript.reasoning.text",
        )
        lines: list[TranscriptLine] = [
            TranscriptLineFactory.line(
                TranscriptChunk("∴ ", "class:transcript.reasoning.prefix"),
                TranscriptChunk("Thinking…", "class:transcript.reasoning.text"),
            )
        ]
        for line in body_lines:
            lines.append(
                TranscriptLine(
                    chunks=(
                        TranscriptChunk(
                            TranscriptGlyphs.CONTINUATION_PREFIX,
                            "class:transcript.reasoning.prefix",
                        ),
                        *line.chunks,
                    )
                )
            )
        return lines

    @staticmethod
    def _build_tool_markdown_preview_lines(
            markup: str,
            *,
            width: int,
            max_lines: int,
    ) -> tuple[list[TranscriptLine], int]:
        rendered_lines = RichStyleAdapter.renderable_to_transcript_lines(
            render_markdown(markup),
            width=max(width, 1),
            fallback_style="class:transcript.tool.body",
        )
        visible_lines = rendered_lines[:max_lines]
        prefixed_lines = [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=index == 0),
                *line.chunks,
            )
            for index, line in enumerate(visible_lines)
        ]
        return prefixed_lines, max(len(rendered_lines) - len(visible_lines), 0)

    @staticmethod
    def _build_assistant_error_lines(error) -> list[TranscriptLine]:
        details = AssistantErrorDetails.from_error(error)
        if details.message == TranscriptBlockBuilder._INTERRUPTED_USER_TEXT:
            return TranscriptChromeRefiner.refine_assistant_lines(
                TranscriptLineFactory.prefixed_text(
                    details.message,
                    first_prefix="● ",
                    rest_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                    prefix_style="class:transcript.assistant.error",
                    text_style="class:transcript.assistant.error",
                )
            )
        lines = TranscriptChromeRefiner.refine_assistant_lines(
            TranscriptLineFactory.prefixed_text(
                details.message,
                first_prefix=TranscriptGlyphs.ASSISTANT_PREFIX,
                rest_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                prefix_style="class:transcript.assistant.prefix",
                text_style="class:transcript.assistant.error",
            )
        )
        if details.response_body:
            lines.extend(
                TranscriptLineFactory.prefixed_text(
                    details.response_body,
                    first_prefix="  ⎿ ",
                    rest_prefix="    ",
                    prefix_style="class:transcript.assistant.meta",
                    text_style="class:transcript.assistant.error_detail",
                )
            )
        return lines

    @staticmethod
    def _assistant_display_meta(message: MessageWithParts) -> str:
        return AssistantMetadataFormatter.build(message)

    @staticmethod
    def _normalize_interrupted_text(text: str) -> str:
        normalized = (text or "").strip()
        if not normalized:
            return ""
        if normalized == TranscriptBlockBuilder._INTERRUPTED_USER_TEXT:
            return normalized
        if TranscriptBlockBuilder._ABORTED_ERROR_RE.fullmatch(normalized):
            return TranscriptBlockBuilder._INTERRUPTED_USER_TEXT
        return normalized

    @staticmethod
    def _assistant_error_shadowed_by_text(message: MessageWithParts) -> bool:
        if not isinstance(message.info, AssistantMessage):
            return False
        if not isinstance(message.info.error, AbortedError):
            return False
        return any(
            isinstance(part, TextPart)
            and TranscriptBlockBuilder._normalize_interrupted_text(part.text)
            == TranscriptBlockBuilder._INTERRUPTED_USER_TEXT
            for part in message.parts
        )


@dataclass(slots=True, frozen=True)
class AssistantErrorDetails:
    message: str
    response_body: str = ""

    @staticmethod
    def from_error(error: object) -> AssistantErrorDetails:
        if isinstance(error, (APIError, ContextOverflowError)):
            message = error.message.strip() or str(error).strip()
            response_body = (error.response_body or "").strip()
            return AssistantErrorDetails(message=message, response_body=response_body)
        raw = str(error).strip()
        if (
            raw == "[Request interrupted by user for tool use]"
            or raw == "[Request interrupted by user]"
            or TranscriptBlockBuilder._ABORTED_ERROR_RE.fullmatch(raw)
        ):
            return AssistantErrorDetails(message=TranscriptBlockBuilder._INTERRUPTED_USER_TEXT)
        return AssistantErrorDetails(message=raw)


class AssistantMetadataFormatter:
    _MAX_REASONABLE_SECONDS = 100_000_000_000
    _MAX_REASONABLE_UNIX_SECONDS = 4_102_444_800.0

    @staticmethod
    def build(message: MessageWithParts) -> str:
        if not isinstance(message.info, AssistantMessage):
            return ""
        if not AssistantMetadataFormatter._has_text_content(message):
            return ""
        timestamp = AssistantMetadataFormatter._timestamp_text(message.info)
        if timestamp:
            return timestamp
        return ""

    @staticmethod
    def _has_text_content(message: MessageWithParts) -> bool:
        return any(
            isinstance(part, TextPart) and part.text.strip()
            for part in message.parts
        )

    @staticmethod
    def _timestamp_text(message: AssistantMessage) -> str:
        completed = message.time.completed
        created = message.time.created
        timestamp = completed if completed is not None and completed > 0 else created
        if timestamp <= 0:
            return ""
        normalized_timestamp = AssistantMetadataFormatter._normalize_timestamp(timestamp)
        if normalized_timestamp <= 0:
            return ""
        try:
            return datetime.fromtimestamp(normalized_timestamp).strftime("%I:%M %p")
        except (OverflowError, OSError, ValueError):
            return ""

    @staticmethod
    def _normalize_timestamp(timestamp: float) -> float:
        normalized = timestamp
        while normalized >= AssistantMetadataFormatter._MAX_REASONABLE_SECONDS:
            normalized /= 1000.0
        if not math.isfinite(normalized):
            return 0.0
        if normalized > AssistantMetadataFormatter._MAX_REASONABLE_UNIX_SECONDS:
            return 0.0
        return normalized


@dataclass(slots=True, frozen=True)
class _CollapsedToolGroupRender:
    summary_lines: tuple[TranscriptLine, ...]
    expanded_lines: tuple[TranscriptLine, ...]


class TranscriptLineFactory:
    @staticmethod
    def line(*chunks: TranscriptChunk) -> TranscriptLine:
        return TranscriptLine(chunks=tuple(chunks))

    @staticmethod
    def single_style_line(text: str, style: str) -> TranscriptLine:
        return TranscriptLineFactory.line(TranscriptChunk(text, style))

    @staticmethod
    def prefixed_text(
            text: str,
            *,
            first_prefix: str,
            rest_prefix: str,
            prefix_style: str,
            text_style: str,
    ) -> list[TranscriptLine]:
        if not text:
            return []
        raw_lines = text.splitlines() or [text]
        rendered: list[TranscriptLine] = []
        for index, line in enumerate(raw_lines):
            prefix = first_prefix if index == 0 else rest_prefix
            rendered.append(
                TranscriptLineFactory.line(
                    TranscriptChunk(prefix, prefix_style),
                    TranscriptChunk(line, text_style),
                )
            )
        return rendered


class TranscriptChromeRefiner:
    @staticmethod
    def refine_user_lines(lines: list[TranscriptLine]) -> list[TranscriptLine]:
        refined: list[TranscriptLine] = []
        for index, line in enumerate(lines):
            if index == 0:
                refined.append(
                    TranscriptChromeRefiner._split_prefix(
                        line,
                        prefix=TranscriptGlyphs.USER_PREFIX,
                        prefix_style="class:transcript.user.prefix",
                    )
                )
                continue
            if line.plain_text.startswith(TranscriptGlyphs.USER_META_PREFIX):
                refined.append(
                    TranscriptChromeRefiner._split_prefix(
                        line,
                        prefix=TranscriptGlyphs.USER_META_PREFIX,
                        prefix_style="class:transcript.user.meta",
                    )
                )
                continue
            refined.append(
                TranscriptChromeRefiner._split_prefix(
                    line,
                    prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
                    prefix_style="class:transcript.user.meta",
                )
            )
        return refined

    @staticmethod
    def refine_assistant_lines(lines: list[TranscriptLine]) -> list[TranscriptLine]:
        return TranscriptChromeRefiner._refine_role_lines(
            lines,
            first_prefix=TranscriptGlyphs.ASSISTANT_PREFIX,
            first_prefix_style="class:transcript.assistant.prefix",
            continuation_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
            continuation_prefix_style="class:transcript.assistant.meta",
            prepend_continuation_if_missing=True,
        )

    @staticmethod
    def refine_pending_lines(lines: list[TranscriptLine]) -> list[TranscriptLine]:
        return TranscriptChromeRefiner._refine_role_lines(
            lines,
            first_prefix=TranscriptGlyphs.USER_PREFIX,
            first_prefix_style="class:transcript.pending.prefix",
            continuation_prefix=TranscriptGlyphs.CONTINUATION_PREFIX,
            continuation_prefix_style="class:transcript.pending.meta",
        )

    @staticmethod
    def _refine_role_lines(
            lines: list[TranscriptLine],
            *,
            first_prefix: str,
            first_prefix_style: str,
            continuation_prefix: str,
            continuation_prefix_style: str,
            prepend_continuation_if_missing: bool = False,
    ) -> list[TranscriptLine]:
        refined: list[TranscriptLine] = []
        for index, line in enumerate(lines):
            prefix = first_prefix if index == 0 else continuation_prefix
            prefix_style = first_prefix_style if index == 0 else continuation_prefix_style
            refined_line = TranscriptChromeRefiner._split_prefix(
                line,
                prefix=prefix,
                prefix_style=prefix_style,
            )
            if (
                    index > 0
                    and prepend_continuation_if_missing
                    and line.plain_text
                    and not line.plain_text.startswith(continuation_prefix)
            ):
                refined_line = TranscriptLine(
                    chunks=(
                        TranscriptChunk(continuation_prefix, continuation_prefix_style),
                        *refined_line.chunks,
                    )
                )
            refined.append(refined_line)
        return refined

    @staticmethod
    def _split_prefix(
            line: TranscriptLine,
            *,
            prefix: str,
            prefix_style: str,
    ) -> TranscriptLine:
        if not prefix or not line.chunks or not line.plain_text.startswith(prefix):
            return line

        rebuilt: list[TranscriptChunk] = []
        remaining_prefix = prefix
        index = 0
        chunks = line.chunks
        while index < len(chunks) and remaining_prefix:
            chunk = chunks[index]
            if not chunk.text:
                index += 1
                continue
            if chunk.text.startswith(remaining_prefix):
                rebuilt.append(TranscriptChunk(remaining_prefix, prefix_style))
                tail = chunk.text[len(remaining_prefix):]
                if tail:
                    rebuilt.append(TranscriptChunk(tail, chunk.style))
                remaining_prefix = ""
                index += 1
                break
            if not remaining_prefix.startswith(chunk.text):
                return line
            rebuilt.append(TranscriptChunk(chunk.text, prefix_style))
            remaining_prefix = remaining_prefix[len(chunk.text):]
            index += 1

        if remaining_prefix:
            return line

        rebuilt.extend(chunks[index:])
        return TranscriptLine(chunks=tuple(rebuilt))


class QueuedCommandTranscriptFormatter:
    @staticmethod
    def build_blocks(previews: list[QueuedCommandPreview]) -> list[TranscriptBlock]:
        blocks: list[TranscriptBlock] = []
        for preview in previews:
            block = QueuedCommandTranscriptFormatter._build_block(preview)
            if block is not None:
                blocks.append(block)
        return blocks

    @staticmethod
    def _build_block(preview: QueuedCommandPreview) -> TranscriptBlock | None:
        label = preview.label.strip()
        if not label:
            return None
        prefix, prefix_style, text_style = QueuedCommandFormatter.styles(preview)
        return TranscriptBlock(
            kind="queued",
            lines=(
                TranscriptLineFactory.line(
                    TranscriptChunk(prefix, prefix_style),
                    TranscriptChunk(label, text_style),
                ),
            ),
            source_role="user",
        )


class NotificationTranscriptFormatter:
    @classmethod
    def build_lines(cls, message: MessageWithParts) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for part in message.parts:
            if not isinstance(part, TextPart):
                continue
            if not cls._is_notification_part(part):
                continue
            line = cls._build_line(part.text)
            if line is not None:
                lines.append(line)
        return lines

    @classmethod
    def collapsible_background_shell_count(
            cls,
            messages: list[MessageWithParts],
            *,
            start_index: int,
    ) -> int:
        count = 0
        for offset in range(start_index, len(messages)):
            if not cls._is_completed_background_shell_message(messages[offset]):
                break
            count += 1
        return count

    @classmethod
    def build_collapsed_background_shell_lines(cls, count: int) -> list[TranscriptLine]:
        summary = f"{count} background commands completed"
        return [
            TranscriptLineFactory.line(
                TranscriptChunk("● ", "class:transcript.notification.prefix.completed"),
                TranscriptChunk(summary, "class:transcript.notification.text.completed"),
            )
        ]

    @classmethod
    def _is_completed_background_shell_message(cls, message: MessageWithParts) -> bool:
        if not isinstance(message.info, UserMessage):
            return False
        notification_parts = [
            part
            for part in message.parts
            if isinstance(part, TextPart) and cls._is_notification_part(part)
        ]
        if len(notification_parts) != 1:
            return False
        snapshot = TaskNotificationCodec.parse(notification_parts[0].text)
        return snapshot is not None and snapshot.task_type == "background_shell" and snapshot.status == "completed"

    @classmethod
    def _is_notification_part(cls, part: TextPart) -> bool:
        if not part.synthetic:
            return False
        metadata = part.metadata or {}
        source = str(metadata.get("source") or "").strip() if isinstance(metadata, dict) else ""
        return source == "notification" or TaskNotificationCodec.parse(part.text) is not None

    @classmethod
    def _build_line(cls, text: str) -> TranscriptLine | None:
        snapshot = TaskNotificationCodec.parse(text)
        if snapshot is None:
            return None
        label = snapshot.summary or snapshot.description or "Task update"
        status_token = cls._status_token(snapshot.status)
        detail_bits = [bit for bit in [snapshot.agent_type or snapshot.task_type, snapshot.duration] if bit]
        chunks = [
            TranscriptChunk(f"{status_token} ", cls._prefix_style(snapshot.status)),
            TranscriptChunk(label, cls._text_style(snapshot.status)),
        ]
        if detail_bits:
            chunks.append(TranscriptChunk(" · ", "class:transcript.notification.meta"))
            chunks.append(TranscriptChunk(detail_bits[0], "class:transcript.notification.detail"))
            for bit in detail_bits[1:]:
                chunks.append(TranscriptChunk(" · ", "class:transcript.notification.meta"))
                chunks.append(TranscriptChunk(bit, "class:transcript.notification.detail"))
        return TranscriptLineFactory.line(*chunks)

    @staticmethod
    def _status_token(status: str) -> str:
        if status == "completed":
            return "●"
        if status == "failed":
            return "✕"
        if status == "cancelled":
            return "◌"
        return "•"

    @staticmethod
    def _prefix_style(status: str) -> str:
        if status == "completed":
            return "class:transcript.notification.prefix.completed"
        if status == "failed":
            return "class:transcript.notification.prefix.failed"
        if status == "cancelled":
            return "class:transcript.notification.prefix.cancelled"
        return "class:transcript.notification.prefix"

    @staticmethod
    def _text_style(status: str) -> str:
        if status == "completed":
            return "class:transcript.notification.text.completed"
        if status == "failed":
            return "class:transcript.notification.text.failed"
        if status == "cancelled":
            return "class:transcript.notification.text.cancelled"
        return "class:transcript.notification.text"


@dataclass(frozen=True)
class _CollapsedSummaryPart:
    kind: str
    count: int


@dataclass(frozen=True)
class ToolHeaderLabel:
    name: str
    detail: str = ""


class ToolCallFormatter:
    _MAX_DETAIL_CHARS = 120
    _MAX_HINT_CHARS = 300
    _GENERIC_TITLE_PLACEHOLDERS = frozenset({
        "path",
        "file",
        "file path",
        "filepath",
        "file_path",
        "pattern",
        "query",
        "url",
        "command",
        "cmd",
        "prompt",
        "description",
        "task",
        "input",
    })

    @classmethod
    def header_chunks(cls, tool_name: str, state: ToolState) -> list[TranscriptChunk]:
        label = cls.header_label(tool_name, state)
        header_style = ToolPreviewStyleMapper.header_style(state)
        detail_style = ToolPreviewStyleMapper.header_detail_style(state)
        chunks = [
            TranscriptChunk(
                ToolPreviewStyleMapper.prefix_text(state),
                ToolPreviewStyleMapper.prefix_style(state),
            ),
            TranscriptChunk(label.name, header_style),
        ]
        if label.detail:
            chunks.append(TranscriptChunk("(", detail_style))
            chunks.append(TranscriptChunk(label.detail, detail_style))
            chunks.append(TranscriptChunk(")", detail_style))
        return chunks

    @classmethod
    def header_label(cls, tool_name: str, state: ToolState) -> ToolHeaderLabel:
        name = cls._display_name(tool_name, state)
        detail = cls._detail_text(tool_name, state)
        title = cls._state_title(state)
        if not detail and title and title != name:
            detail = cls._truncate(title, width=cls._MAX_DETAIL_CHARS)
        if not name:
            fallback_name = title or (tool_name or "").strip()
            name = fallback_name or "Tool"
        return ToolHeaderLabel(name=name, detail=detail)

    @classmethod
    def hint_text(cls, tool_name: str, tool_input: dict[str, object]) -> str:
        normalized_tool = cls._normalized_tool_name(tool_name)
        if normalized_tool == Constants.ToolNames.BASH.lower():
            command = cls._string_value(tool_input, "command", "cmd")
            return cls._command_as_hint(command)
        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.WRITE.lower(),
            Constants.ToolNames.EDIT.lower(),
        }:
            return cls._truncate(
                cls._display_path(
                    cls._string_value(tool_input, "file_path", "filepath", "path"),
                ),
                width=cls._MAX_HINT_CHARS,
            )
        if normalized_tool == Constants.ToolNames.GREP.lower():
            return cls._pattern_hint(tool_input)
        if normalized_tool == Constants.ToolNames.GLOB.lower():
            pattern = cls._string_value(tool_input, "pattern", "glob")
            path = cls._string_value(tool_input, "path")
            if pattern and path:
                return cls._truncate(f'{pattern} in {path}', width=cls._MAX_HINT_CHARS)
            return cls._truncate(pattern or path, width=cls._MAX_HINT_CHARS)
        if normalized_tool == Constants.ToolNames.RECALL.lower():
            query = cls._string_value(tool_input, "query")
            if not query:
                return ""
            return cls._truncate(f'"{query}"', width=cls._MAX_HINT_CHARS)
        detail = cls._detail_text(tool_name, tool_input)
        return cls._truncate(detail, width=cls._MAX_HINT_CHARS)

    @classmethod
    def running_input_ready(cls, tool_name: str, state: ToolStateRunning) -> bool:
        normalized_tool = cls._normalized_tool_name(tool_name)
        tool_input = state.input
        if normalized_tool == Constants.ToolNames.BASH.lower():
            return bool(cls._string_value(tool_input, "command", "cmd"))
        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.WRITE.lower(),
            Constants.ToolNames.EDIT.lower(),
        }:
            return bool(cls._string_value(tool_input, "file_path", "filepath", "path"))
        if normalized_tool == Constants.ToolNames.GREP.lower():
            return bool(cls._string_value(tool_input, "pattern"))
        if normalized_tool == Constants.ToolNames.GLOB.lower():
            return bool(
                cls._string_value(tool_input, "pattern", "glob")
                or cls._string_value(tool_input, "path")
            )
        if normalized_tool in {
            Constants.ToolNames.RECALL.lower(),
            Constants.ToolNames.WEB_SEARCH.lower(),
            Constants.ToolNames.TOOL_SEARCH.lower(),
        }:
            return bool(cls._string_value(tool_input, "query"))
        if normalized_tool == Constants.ToolNames.WEB_FETCH.lower():
            return bool(cls._string_value(tool_input, "url"))
        if normalized_tool in {
            Constants.ToolNames.AGENT.lower(),
            Constants.ToolNames.TASK_CREATE.lower(),
            Constants.ToolNames.TASK_UPDATE.lower(),
            Constants.ToolNames.TASK_LIST.lower(),
        }:
            return bool(cls._string_value(tool_input, "prompt", "description", "task"))
        return bool(cls._detail_text(tool_name, tool_input))

    @classmethod
    def primary_action_text(cls, tool_name: str, tool_input: dict[str, object]) -> str:
        normalized_tool = cls._normalized_tool_name(tool_name)
        if normalized_tool == Constants.ToolNames.BASH.lower():
            return cls._string_value(tool_input, "command", "cmd")
        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.WRITE.lower(),
            Constants.ToolNames.EDIT.lower(),
        }:
            return cls._string_value(tool_input, "file_path", "filepath", "path")
        if normalized_tool in {
            Constants.ToolNames.GREP.lower(),
            Constants.ToolNames.GLOB.lower(),
        }:
            return cls._string_value(tool_input, "pattern", "glob", "path")
        if normalized_tool in {
            Constants.ToolNames.RECALL.lower(),
            Constants.ToolNames.TOOL_SEARCH.lower(),
        }:
            return cls._string_value(tool_input, "query")
        if normalized_tool in {
            Constants.ToolNames.AGENT.lower(),
        }:
            return cls._string_value(tool_input, "prompt", "description", "task")
        return ""

    @classmethod
    def preview_max_lines(cls, tool_name: str) -> int:
        normalized_tool = cls._normalized_tool_name(tool_name)
        if normalized_tool in {
            Constants.ToolNames.EDIT.lower(),
            Constants.ToolNames.WRITE.lower(),
        }:
            return 6
        if normalized_tool == Constants.ToolNames.BASH.lower():
            return 9
        return 4

    @classmethod
    def primary_action_label(cls, tool_name: str, tool_input: dict[str, object]) -> str:
        del tool_input
        normalized_tool = cls._normalized_tool_name(tool_name)
        if normalized_tool == Constants.ToolNames.BASH.lower():
            return "command"
        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.WRITE.lower(),
            Constants.ToolNames.EDIT.lower(),
        }:
            return "path"
        if normalized_tool in {
            Constants.ToolNames.GREP.lower(),
            Constants.ToolNames.GLOB.lower(),
        }:
            return "pattern"
        if normalized_tool in {
            Constants.ToolNames.RECALL.lower(),
            Constants.ToolNames.WEB_SEARCH.lower(),
            Constants.ToolNames.TOOL_SEARCH.lower(),
        }:
            return "query"
        if normalized_tool == Constants.ToolNames.WEB_FETCH.lower():
            return "url"
        if normalized_tool in {
            Constants.ToolNames.AGENT.lower(),
            Constants.ToolNames.TASK_CREATE.lower(),
            Constants.ToolNames.TASK_UPDATE.lower(),
            Constants.ToolNames.TASK_LIST.lower(),
        }:
            return "prompt"
        return "input"

    @classmethod
    def _display_name(cls, tool_name: str, state: ToolState) -> str:
        tool_input = state.input
        normalized_tool = cls._normalized_tool_name(tool_name)
        if normalized_tool == Constants.ToolNames.GREP.lower():
            return "Search"
        if normalized_tool == Constants.ToolNames.GLOB.lower():
            return "Search"
        if normalized_tool == Constants.ToolNames.RECALL.lower():
            return "Memory"
        if normalized_tool == Constants.ToolNames.EDIT.lower():
            return "Create" if cls._is_create_edit(state) else "Update"
        if normalized_tool == Constants.ToolNames.WRITE.lower():
            return "Update" if cls._is_overwrite_write(state) else "Write"
        if normalized_tool == Constants.ToolNames.READ.lower():
            file_path = cls._string_value(tool_input, "file_path", "filepath", "path")
            if cls._agent_output_task_id(file_path) is not None:
                return "Read agent output"
        if normalized_tool == Constants.ToolNames.AGENT.lower():
            return "Agent"
        if normalized_tool == Constants.ToolNames.TOOL_SEARCH.lower():
            return "Search tools"
        return (tool_name or "").strip() or "Tool"

    @staticmethod
    def _is_create_edit(state: ToolState) -> bool:
        tool_input = state.input
        if "old_string" in tool_input and ToolCallFormatter._string_value(tool_input, "old_string") == "":
            return True
        if not isinstance(state, ToolStateCompleted):
            return False
        metadata = state.metadata or {}
        if "old_text" in metadata and not str(metadata.get("old_text") or "").strip():
            return True
        return False

    @staticmethod
    def _is_overwrite_write(state: ToolState) -> bool:
        if not isinstance(state, ToolStateCompleted):
            return False
        metadata = state.metadata or {}
        return metadata.get("old_text") is not None

    @classmethod
    def _detail_text(
            cls,
            tool_name: str,
            state_or_input: ToolState | dict[str, object],
    ) -> str:
        normalized_tool = cls._normalized_tool_name(tool_name)
        if isinstance(state_or_input, dict):
            tool_input = state_or_input
            state: ToolState | None = None
        else:
            state = state_or_input
            tool_input = state.input
        if normalized_tool in {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.WRITE.lower(),
            Constants.ToolNames.EDIT.lower(),
        }:
            metadata_path = ""
            if isinstance(state, ToolStateCompleted):
                metadata = state.metadata or {}
                metadata_path = str(
                    metadata.get("filepath")
                    or metadata.get("file_path")
                    or ""
                ).strip()
            if normalized_tool == Constants.ToolNames.READ.lower():
                file_path = metadata_path or cls._string_value(tool_input, "file_path", "filepath", "path")
                agent_task_id = cls._agent_output_task_id(file_path)
                if agent_task_id is not None:
                    return cls._truncate(agent_task_id, width=cls._MAX_DETAIL_CHARS)
            if metadata_path:
                return cls._truncate(
                    cls._title_path(metadata_path),
                    width=cls._MAX_DETAIL_CHARS,
                )
            return cls._truncate(
                cls._display_path(
                    cls._string_value(tool_input, "file_path", "filepath", "path"),
                ),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.BASH.lower():
            return cls._truncate(
                first_command_line(cls._string_value(tool_input, "command", "cmd"), max_length=None),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.GREP.lower():
            pattern = cls._string_value(tool_input, "pattern")
            if not pattern:
                return ""
            path = cls._display_path(cls._string_value(tool_input, "path"))
            include = cls._string_value(tool_input, "include")
            return cls._truncate(
                format_grep_label(pattern, path=path or None, include=include or None),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.GLOB.lower():
            pattern = cls._string_value(tool_input, "pattern", "glob")
            path = cls._display_path(cls._string_value(tool_input, "path"))
            if pattern:
                return cls._truncate(
                    format_glob_label(pattern, path=path or None),
                    width=cls._MAX_DETAIL_CHARS,
                )
            return cls._truncate(path, width=cls._MAX_DETAIL_CHARS)
        if normalized_tool == Constants.ToolNames.RECALL.lower():
            query = cls._string_value(tool_input, "query")
            if not query:
                return ""
            return cls._truncate(f'"{query}"', width=cls._MAX_DETAIL_CHARS)
        if normalized_tool == Constants.ToolNames.AGENT.lower():
            return cls._truncate(
                cls._string_value(tool_input, "description", "task"),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.TOOL_SEARCH.lower():
            return cls._truncate(
                cls._string_value(tool_input, "query"),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.WEB_FETCH.lower():
            return cls._truncate(
                cls._string_value(tool_input, "url"),
                width=cls._MAX_DETAIL_CHARS,
            )
        if normalized_tool == Constants.ToolNames.SEND_MESSAGE.lower():
            send_message_detail = cls._send_message_detail(tool_input)
            if send_message_detail:
                return cls._truncate(send_message_detail, width=cls._MAX_DETAIL_CHARS)
            return ""
        return cls._truncate(
            fallback_tool_label(tool_name, tool_input).strip(),
            width=cls._MAX_DETAIL_CHARS,
        )

    @staticmethod
    def _normalized_tool_name(tool_name: str) -> str:
        return (tool_name or "").strip().lower()

    @staticmethod
    def _state_title(state: ToolState) -> str:
        if isinstance(state, ToolStateRunning):
            return ToolCallFormatter._clean_state_title(state.title or "")
        if isinstance(state, ToolStateCompleted):
            return ToolCallFormatter._clean_state_title(state.title)
        return ""

    @classmethod
    def _clean_state_title(cls, title: str) -> str:
        cleaned = title.strip()
        if not cleaned:
            return ""
        normalized = re.sub(r"[\s_]+", " ", cleaned).strip().lower()
        normalized = normalized.strip(":")
        if normalized in cls._GENERIC_TITLE_PLACEHOLDERS:
            return ""
        return cleaned

    @staticmethod
    def _string_value(tool_input: dict[str, object], *keys: str) -> str:
        for key in keys:
            value = tool_input.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @classmethod
    def _send_message_detail(cls, tool_input: dict[str, object]) -> str:
        recipient = cls._string_value(tool_input, "to")
        message = tool_input.get("message")
        if not isinstance(message, dict):
            return ""
        message_dict = cast(dict[str, object], message)
        message_type = str(message_dict.get("type") or "").strip()
        if message_type != "plan_approval_response":
            return ""
        approve = bool(message_dict.get("approve"))
        if recipient:
            return f'{"approve" if approve else "reject"} plan from: {recipient}'
        return "approve plan" if approve else "reject plan"

    @classmethod
    def keep_header_without_preview(cls, tool_name: str) -> bool:
        normalized_tool = cls._normalized_tool_name(tool_name)
        return normalized_tool == Constants.ToolNames.SEND_MESSAGE.lower()

    @classmethod
    def _pattern_hint(cls, tool_input: dict[str, object]) -> str:
        pattern = cls._string_value(tool_input, "pattern")
        path = cls._display_path(cls._string_value(tool_input, "path"))
        include = cls._string_value(tool_input, "include")
        if not pattern:
            return cls._truncate(path, width=cls._MAX_HINT_CHARS)
        quoted_pattern = f'"{pattern}"'
        if path and include:
            return cls._truncate(f"{quoted_pattern} in {path} ({include})", width=cls._MAX_HINT_CHARS)
        if path:
            return cls._truncate(f"{quoted_pattern} in {path}", width=cls._MAX_HINT_CHARS)
        if include:
            return cls._truncate(f"{quoted_pattern} ({include})", width=cls._MAX_HINT_CHARS)
        return cls._truncate(quoted_pattern, width=cls._MAX_HINT_CHARS)

    @classmethod
    def _command_as_hint(cls, command: str) -> str:
        if not command:
            return ""
        cleaned_lines = [
            " ".join(line.split())
            for line in command.splitlines()
            if line.strip()
        ]
        if not cleaned_lines:
            return ""
        hint = "$ " + "\n".join(cleaned_lines)
        return cls._truncate(hint, width=cls._MAX_HINT_CHARS)

    @staticmethod
    def _truncate(text: str, *, width: int) -> str:
        clean = text.strip()
        if not clean or width <= 0:
            return ""
        if len(clean) <= width:
            return clean
        if width == 1:
            return "…"
        return f"{clean[:width - 1]}…"

    @staticmethod
    def _display_path(path: str) -> str:
        clean = path.strip()
        if not clean:
            return ""
        try:
            return Instance.display_path(clean)
        except Exception:
            return clean

    @staticmethod
    def _title_path(path: str) -> str:
        return path.strip()

    @staticmethod
    def _agent_output_task_id(path: str) -> str | None:
        clean = path.strip()
        if not clean:
            return None
        prefix = f"{Constants.PathConstants.OptPutPath.rstrip('/')}/agents/"
        suffix = ".output"
        if not clean.startswith(prefix) or not clean.endswith(suffix):
            return None
        task_id = clean[len(prefix):-len(suffix)]
        if not task_id:
            return None
        if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task_id) is None:
            return None
        return task_id


class ToolChromeFormatter:
    @staticmethod
    def body_prefix(*, first_line: bool) -> TranscriptChunk:
        return TranscriptChunk(
            "  ⎿  " if first_line else "     ",
            "class:transcript.tool.body.prefix" if first_line else "class:transcript.tool.branch",
        )

    @staticmethod
    def hint_prefix() -> TranscriptChunk:
        return TranscriptChunk("  ⎿  ", "class:transcript.tool.hint.prefix")

    @staticmethod
    def summary_prefix(*, active: bool = False) -> TranscriptChunk:
        return TranscriptChunk(
            TranscriptGlyphs.ASSISTANT_PREFIX,
            "class:transcript.tool.summary.prefix.running.dynamic"
            if active
            else "class:transcript.tool.summary.prefix",
        )

    @staticmethod
    def status_tail(state: ToolState) -> TranscriptChunk | None:
        del state
        return None


class TaskOutputToolRenderer:
    _AGENT_TASK_TYPES = frozenset({"background_agent", "local_agent", "remote_agent"})

    @staticmethod
    def build_lines(
            *,
            output: str,
            width: int,
            max_lines: int,
    ) -> list[TranscriptLine] | None:
        preview = ToolResultPreviewFormatter.parse_task_output_preview(output)
        if preview is None:
            return None
        task_type = (preview.task_type or "").strip().lower()
        if task_type not in TaskOutputToolRenderer._AGENT_TASK_TYPES:
            return None

        summary_lines = TaskOutputToolRenderer._summary_lines(preview)
        if TaskOutputToolRenderer._is_running(preview):
            running_lines = TaskOutputToolRenderer._prefixed_text_lines(
                "Task is still running…",
                style="class:transcript.tool.meta",
                first_line=not summary_lines,
            )
            return [*summary_lines, *running_lines][:max_lines]

        body_markup = (preview.output or preview.error or "").strip()
        body_limit = max(max_lines - len(summary_lines), 0)
        if not body_markup or body_limit <= 0:
            return summary_lines[:max_lines]

        rendered_body = RichStyleAdapter.renderable_to_transcript_lines(
            render_markdown(body_markup),
            width=max(width, 1),
            fallback_style="class:transcript.tool.body",
        )
        visible_body = rendered_body[:body_limit]
        prefixed_body = [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=False),
                *line.chunks,
            )
            for line in visible_body
        ]
        overflow_count = max(len(rendered_body) - len(visible_body), 0)
        if overflow_count > 0 and len(summary_lines) + len(prefixed_body) < max_lines:
            prefixed_body.append(
                TranscriptLineFactory.line(
                    ToolChromeFormatter.body_prefix(first_line=False),
                    TranscriptChunk(
                        f"… +{overflow_count} more lines",
                        "class:transcript.tool.meta",
                    ),
                )
            )
        return [*summary_lines, *prefixed_body][:max_lines]

    @staticmethod
    def _summary_lines(preview: TaskOutputPreview) -> list[TranscriptLine]:
        status_bits: list[str] = []
        if preview.status:
            status_bits.append(f"Status: {preview.status}")
        if preview.task_type:
            status_bits.append(
                f"Type: {ToolResultPreviewFormatter.humanize_task_type(preview.task_type)}"
            )

        detail_bits: list[str] = []
        if preview.agent_type:
            detail_bits.append(f"Agent: {preview.agent_type}")
        if preview.duration:
            detail_bits.append(f"Runtime: {preview.duration}")
        if preview.exit_code:
            detail_bits.append(f"Exit: {preview.exit_code}")
        usage_text = ToolResultPreviewFormatter.format_usage(preview.usage)
        if usage_text:
            detail_bits.append(usage_text)

        rendered: list[TranscriptLine] = []
        if status_bits:
            rendered.extend(
                TaskOutputToolRenderer._prefixed_text_lines(
                    " · ".join(status_bits),
                    style="class:transcript.tool.meta",
                    first_line=True,
                )
            )
        if detail_bits:
            rendered.extend(
                TaskOutputToolRenderer._prefixed_text_lines(
                    " · ".join(detail_bits),
                    style="class:transcript.tool.meta",
                    first_line=not rendered,
                )
            )
        if not rendered:
            rendered.extend(
                TaskOutputToolRenderer._prefixed_text_lines(
                    "Done",
                    style="class:transcript.tool.meta",
                    first_line=True,
                )
            )
        return rendered

    @staticmethod
    def _prefixed_text_lines(
            text: str,
            *,
            style: str,
            first_line: bool,
    ) -> list[TranscriptLine]:
        raw_lines = text.splitlines() or [text]
        return [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=first_line and index == 0),
                TranscriptChunk(line, style),
            )
            for index, line in enumerate(raw_lines)
        ]

    @staticmethod
    def _is_running(preview: TaskOutputPreview) -> bool:
        retrieval_status = (preview.retrieval_status or "").strip().lower()
        status = (preview.status or "").strip().lower()
        return retrieval_status in {"not_ready", "timeout"} or status in {"running", "pending"}


class AgentToolRenderer:
    _PROGRESS_MESSAGE_LIMIT = 3
    _PROGRESS_TOOL_LIMIT = 6
    _RESULT_MARKER = "Reuse this task ID to resume the same subagent session if needed."

    @staticmethod
    def build_lines(
            *,
            output: str,
            metadata: dict[str, object] | None,
            time_range: TimeRangeCompacted,
            width: int,
            max_lines: int,
    ) -> list[TranscriptLine] | None:
        agent_metadata = ToolResultPreviewFormatter.parse_agent_result_metadata(metadata)
        if agent_metadata is None:
            return None
        if agent_metadata.background:
            return None

        tool_use_count, token_count = AgentToolRenderer._summary_stats(agent_metadata)
        summary_lines = AgentToolRenderer._summary_lines(
            tool_use_count=tool_use_count,
            token_count=token_count,
            duration_seconds=AgentToolRenderer._duration_seconds(time_range),
        )
        del output, width
        return summary_lines[:max_lines]

    @staticmethod
    def build_running_lines(
            *,
            metadata: dict[str, object] | None,
            width: int,
    ) -> list[TranscriptLine] | None:
        agent_metadata = ToolResultPreviewFormatter.parse_agent_result_metadata(metadata)
        if agent_metadata is None or agent_metadata.background:
            return None
        transcript_lines = AgentToolRenderer._build_output_file_progress_lines(
            agent_metadata=agent_metadata,
            width=width,
        )
        if transcript_lines:
            return transcript_lines
        return [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=True),
                TranscriptChunk("Initializing…", "class:transcript.tool.meta"),
            )
        ]

    @staticmethod
    def _summary_lines(
            *,
            tool_use_count: int,
            token_count: int,
            duration_seconds: float,
    ) -> list[TranscriptLine]:
        tool_use_count = max(int(tool_use_count), 0)
        noun = "tool use" if tool_use_count == 1 else "tool uses"
        token_count = max(int(token_count), 0)
        detail_bits = [
            f"{tool_use_count} {noun}",
            f"{token_count:,} tokens",
            format_activity_duration(duration_seconds),
        ]
        summary = f"Done ({' · '.join(detail_bits)})"
        return [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=True),
                TranscriptChunk(summary, "class:transcript.tool.meta"),
            )
        ]

    @staticmethod
    def _build_output_file_progress_lines(
            *,
            agent_metadata,
            width: int,
    ) -> list[TranscriptLine] | None:
        output_file = (agent_metadata.output_file or "").strip()
        if not output_file:
            return None
        nested_parts = AgentToolRenderer._collect_nested_tool_parts(
            output_file,
            recent_only=True,
        )
        if not nested_parts:
            return None
        rendered: list[TranscriptLine] = []
        total_parts = len(nested_parts)
        for block_index, part in enumerate(nested_parts):
            state = part.state
            if isinstance(state, ToolStatePending):
                continue
            if (
                isinstance(state, ToolStateRunning)
                and not ToolCallFormatter.running_input_ready(part.tool, state)
            ):
                continue
            rendered.append(
                TranscriptLineFactory.line(
                    AgentToolRenderer._nested_block_prefix(
                        block_index=block_index,
                        line_index=0,
                        total_blocks=total_parts,
                    ),
                    *ToolCallFormatter.header_chunks(part.tool, state),
                )
            )
        if rendered:
            rendered.append(
                TranscriptLineFactory.line(
                    AgentToolRenderer._nested_block_prefix(
                        block_index=total_parts - 1,
                        line_index=1,
                        total_blocks=total_parts,
                    ),
                    TranscriptChunk("Running…", "class:transcript.tool.meta"),
                )
            )
        return rendered

    @staticmethod
    def _nested_block_prefix(
            *,
            block_index: int,
            line_index: int,
            total_blocks: int,
    ) -> TranscriptChunk:
        del block_index, total_blocks
        return ToolChromeFormatter.body_prefix(first_line=line_index == 0)

    @staticmethod
    def _collect_nested_tool_parts(
            output_file: str,
            *,
            recent_only: bool,
    ) -> list[ToolPart]:
        messages = [
            message
            for message in _AGENT_OUTPUT_READER.read_agent_messages(output_file)
            if isinstance(message.info, AssistantMessage)
        ]
        if recent_only:
            messages = messages[-AgentToolRenderer._PROGRESS_MESSAGE_LIMIT:]

        parts: list[ToolPart] = []
        seen_part_keys: set[str] = set()
        for message in messages:
            for part in message.parts:
                if not isinstance(part, ToolPart):
                    continue
                part_key = part.id or part.call_id or f"{message.info.id}:{len(parts)}"
                if part_key in seen_part_keys:
                    continue
                seen_part_keys.add(part_key)
                parts.append(part)
        if recent_only and len(parts) > AgentToolRenderer._PROGRESS_TOOL_LIMIT:
            return parts[-AgentToolRenderer._PROGRESS_TOOL_LIMIT:]
        return parts

    @staticmethod
    def _summary_stats(agent_metadata) -> tuple[int, int]:
        tool_use_count = max(int(agent_metadata.tool_use_count), 0)
        token_count = max(int(agent_metadata.token_count), 0)
        output_file = (agent_metadata.output_file or "").strip()
        if not output_file:
            return tool_use_count, token_count

        visible_tool_ids: set[str] = set()
        for part in AgentToolRenderer._collect_nested_tool_parts(
            output_file,
            recent_only=False,
        ):
            tool_id = part.id or part.call_id
            if tool_id:
                visible_tool_ids.add(tool_id)

        parsed_detail = _AGENT_OUTPUT_READER.read_agent_detail_by_output_file(output_file)
        resolved_tool_use_count = len(visible_tool_ids) if visible_tool_ids else tool_use_count
        resolved_token_count = max(token_count, parsed_detail.token_count)
        return resolved_tool_use_count, resolved_token_count

    @staticmethod
    def _duration_seconds(time_range: TimeRangeCompacted) -> float:
        start = float(time_range.start or 0.0)
        end = float(time_range.end or 0.0)
        if max(abs(start), abs(end)) > 10_000_000_000:
            start /= 1000.0
            end /= 1000.0
        return max(end - start, 0.0)


@dataclass(frozen=True)
class _GroupedAgentEntry:
    part: ToolPart
    label: str
    status_text: str
    is_resolved: bool
    is_error: bool
    is_backgrounded: bool
    tool_use_count: int
    token_count: int
    agent_type: str


class GroupedAgentToolRenderer:
    _STATUS_LINE_CONTINUATION_PREFIX = "  │  ⎿  "
    _STATUS_LINE_LAST_PREFIX = "     ⎿  "

    @classmethod
    def collect_group(
        cls,
        parts: Sequence[object],
        *,
        start_index: int,
        width: int,
    ) -> tuple[_CollapsedToolGroupRender | None, int]:
        if start_index >= len(parts):
            return None, start_index
        current = parts[start_index]
        if not isinstance(current, ToolPart):
            return None, start_index
        if (current.tool or "").strip().lower() != Constants.ToolNames.AGENT.lower():
            return None, start_index

        grouped_parts: list[ToolPart] = []
        index = start_index
        while index < len(parts):
            candidate = parts[index]
            if not isinstance(candidate, ToolPart):
                break
            if (candidate.tool or "").strip().lower() != Constants.ToolNames.AGENT.lower():
                break
            grouped_parts.append(candidate)
            index += 1

        if len(grouped_parts) < 2:
            return None, start_index

        summary_lines = cls._summary_lines(grouped_parts, width=width)
        expanded_lines: list[TranscriptLine] = []
        for offset, part in enumerate(grouped_parts):
            if offset > 0:
                expanded_lines.append(TranscriptLineFactory.line())
            expanded_lines.extend(
                TranscriptBlockBuilder._build_tool_lines(part, width=width)
            )
        return (
            _CollapsedToolGroupRender(
                summary_lines=tuple(summary_lines),
                expanded_lines=tuple(expanded_lines),
            ),
            index,
        )

    @classmethod
    def _summary_lines(
        cls,
        parts: Sequence[ToolPart],
        *,
        width: int,
    ) -> list[TranscriptLine]:
        entries = [cls._entry_from_part(part, width=width) for part in parts]
        any_unresolved = any(not entry.is_resolved for entry in entries)
        any_error = any(entry.is_error for entry in entries)
        all_complete = not any_unresolved
        all_backgrounded = all(entry.is_backgrounded for entry in entries)
        common_type = cls._common_agent_type(entries)

        summary_chunks: list[TranscriptChunk] = [
            cls._group_prefix_chunk(
                unresolved=any_unresolved,
                error=any_error,
            ),
        ]
        text_style = (
            "class:transcript.tool.summary.text.running"
            if any_unresolved
            else "class:transcript.tool.summary.text"
        )
        count_style = (
            "class:transcript.tool.count.running"
            if any_unresolved
            else "class:transcript.tool.count"
        )
        summary_chunks.append(
            TranscriptChunk(
                "Running " if any_unresolved else "",
                text_style,
            )
        )
        summary_chunks.append(
            TranscriptChunk(str(len(entries)), count_style)
        )
        summary_chunks.append(
            TranscriptChunk(
                cls._summary_suffix(
                    count=len(entries),
                    unresolved=any_unresolved,
                    all_backgrounded=all_backgrounded,
                    common_type=common_type,
                    all_complete=all_complete,
                ),
                text_style,
            )
        )
        if any_unresolved:
            summary_chunks.append(TranscriptChunk("…", text_style))

        rendered: list[TranscriptLine] = [TranscriptLineFactory.line(*summary_chunks)]
        for index, entry in enumerate(entries):
            is_last = index == len(entries) - 1
            rendered.extend(cls._entry_lines(entry, is_last=is_last))
        return rendered

    @classmethod
    def _entry_from_part(cls, part: ToolPart, *, width: int) -> _GroupedAgentEntry:
        state = part.state
        label = cls._agent_label(part)
        agent_type = cls._agent_type(part)
        metadata = state.metadata if isinstance(state, (ToolStateRunning, ToolStateCompleted)) else None
        parsed = ToolResultPreviewFormatter.parse_agent_result_metadata(metadata)
        tool_use_count = max(int(parsed.tool_use_count), 0) if parsed is not None else 0
        token_count = max(int(parsed.token_count), 0) if parsed is not None else 0
        is_backgrounded = bool(parsed.background) if parsed is not None else False
        if isinstance(state, ToolStateCompleted) and not is_backgrounded:
            preview = ToolResultPreviewFormatter.build_preview(
                part.tool,
                state.output or "",
                metadata=state.metadata,
                max_lines=1,
                max_width=max(width, 1),
            )
            if preview.lines and preview.lines[0].text.strip().lower() == "started in the background":
                is_backgrounded = True
        if isinstance(state, ToolStateRunning):
            status_text = cls._running_status_text(part, width=width) or "Initializing…"
            return _GroupedAgentEntry(
                part=part,
                label=label,
                status_text=status_text,
                is_resolved=False,
                is_error=False,
                is_backgrounded=False,
                tool_use_count=tool_use_count,
                token_count=token_count,
                agent_type=agent_type,
            )
        if isinstance(state, ToolStateError):
            return _GroupedAgentEntry(
                part=part,
                label=label,
                status_text="Done",
                is_resolved=True,
                is_error=True,
                is_backgrounded=False,
                tool_use_count=tool_use_count,
                token_count=token_count,
                agent_type=agent_type,
            )
        return _GroupedAgentEntry(
            part=part,
            label=label,
            status_text="Done",
            is_resolved=True,
            is_error=False,
            is_backgrounded=is_backgrounded,
            tool_use_count=tool_use_count,
            token_count=token_count,
            agent_type=agent_type,
        )

    @classmethod
    def _entry_lines(
        cls,
        entry: _GroupedAgentEntry,
        *,
        is_last: bool,
    ) -> list[TranscriptLine]:
        noun = "tool use" if entry.tool_use_count == 1 else "tool uses"
        main_chunks: list[TranscriptChunk] = [
            TranscriptChunk(
                "  └─ " if is_last else "  ├─ ",
                "class:transcript.tool.branch",
            ),
            TranscriptChunk(entry.label, "class:transcript.tool.header"),
        ]
        if not entry.is_backgrounded:
            main_chunks.append(TranscriptChunk(" · ", "class:transcript.tool.meta"))
            main_chunks.append(
                TranscriptChunk(
                    f"{entry.tool_use_count} {noun}",
                    "class:transcript.tool.meta",
                )
            )
            main_chunks.append(TranscriptChunk(" · ", "class:transcript.tool.meta"))
            main_chunks.append(
                TranscriptChunk(
                    f"{entry.token_count:,} tokens",
                    "class:transcript.tool.meta",
                )
            )
        lines = [TranscriptLineFactory.line(*main_chunks)]
        if entry.is_backgrounded:
            return lines
        status_prefix = (
            cls._STATUS_LINE_LAST_PREFIX if is_last else cls._STATUS_LINE_CONTINUATION_PREFIX
        )
        lines.append(
            TranscriptLineFactory.line(
                TranscriptChunk(status_prefix, "class:transcript.tool.branch"),
                TranscriptChunk(entry.status_text, "class:transcript.tool.meta"),
            )
        )
        return lines

    @classmethod
    def _summary_suffix(
        cls,
        *,
        count: int,
        unresolved: bool,
        all_backgrounded: bool,
        common_type: str | None,
        all_complete: bool,
    ) -> str:
        del count
        if unresolved:
            return f" {common_type}…" if common_type else " agents"
        if all_backgrounded:
            return " background agents launched"
        if all_complete:
            return f" {common_type} finished" if common_type else " agents finished"
        return " agents"

    @classmethod
    def _group_prefix_chunk(
        cls,
        *,
        unresolved: bool,
        error: bool,
    ) -> TranscriptChunk:
        if unresolved:
            text = TranscriptGlyphs.ASSISTANT_PREFIX
            style = "class:transcript.tool.summary.prefix.running.dynamic"
        elif error:
            text = TranscriptGlyphs.ASSISTANT_PREFIX
            style = "class:transcript.tool.prefix.error"
        else:
            text = TranscriptGlyphs.ASSISTANT_PREFIX
            style = "class:transcript.tool.prefix.completed"
        return TranscriptChunk(text, style)

    @classmethod
    def _common_agent_type(cls, entries: Sequence[_GroupedAgentEntry]) -> str | None:
        agent_types = {
            entry.agent_type.strip()
            for entry in entries
            if entry.agent_type.strip()
        }
        if len(agent_types) != 1:
            return None
        common = next(iter(agent_types))
        if common.lower() == "agent":
            return None
        return f"{common} agents"

    @classmethod
    def _agent_label(cls, part: ToolPart) -> str:
        label = ToolCallFormatter.header_label(part.tool, part.state)
        if label.detail:
            return f"{label.name}({label.detail})"
        return label.name

    @classmethod
    def _agent_type(cls, part: ToolPart) -> str:
        state = part.state
        metadata = state.metadata if isinstance(state, (ToolStateRunning, ToolStateCompleted)) else None
        parsed = ToolResultPreviewFormatter.parse_agent_result_metadata(metadata)
        if parsed is not None and parsed.agent_type.strip():
            return parsed.agent_type.strip()
        detail = ToolCallFormatter._string_value(part.state.input, "subagent_type")
        return detail or "Agent"

    @classmethod
    def _running_status_text(cls, part: ToolPart, *, width: int) -> str:
        state = part.state
        metadata = state.metadata if isinstance(state, ToolStateRunning) else None
        parsed = ToolResultPreviewFormatter.parse_agent_result_metadata(metadata)
        output_file = (parsed.output_file or "").strip() if parsed is not None else ""
        if not output_file:
            return ""
        messages = _AGENT_OUTPUT_READER.read_agent_messages(output_file)
        if not messages:
            return ""
        nested_blocks = TranscriptBlockBuilder.build(
            list(messages[-3:]),
            width=max(width - 5, 18),
            collapse_tool_groups=False,
        )
        for block in reversed(nested_blocks):
            if block.kind != "tool":
                continue
            for line in block.lines:
                text = line.plain_text.strip()
                if text:
                    return text
        return ""


class BashToolRenderer:
    @staticmethod
    def build_running_lines(
            *,
            state: ToolStateRunning,
    ) -> list[TranscriptLine]:
        del state
        return [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=True),
                TranscriptChunk(
                    "Running…",
                    "class:transcript.tool.meta",
                ),
            )
        ]


class FileCreateToolRenderer:
    _CACHE: OrderedDict[tuple[object, ...], tuple[TranscriptLine, ...]] = OrderedDict()
    _CACHE_LIMIT = 64

    @staticmethod
    def build_lines(
            *,
            tool_name: str,
            metadata: dict[str, object] | None,
            width: int,
            max_lines: int,
    ) -> list[TranscriptLine] | None:
        normalized_tool = (tool_name or "").strip().lower()
        if normalized_tool not in {Constants.ToolNames.WRITE.lower(), Constants.ToolNames.EDIT.lower()}:
            return None
        file_metadata = ToolResultPreviewFormatter.parse_file_tool_metadata(metadata)
        if file_metadata is None or file_metadata.old_text is not None:
            return None

        cache_key = (
            "create",
            (tool_name or "").strip().lower(),
            file_metadata.filepath,
            file_metadata.new_text,
            width,
            max_lines,
            TuiThemeCatalog.current_setting(),
            TuiThemeCatalog.syntax_highlighting_disabled(),
        )
        cached = FileCreateToolRenderer._cache_get(cache_key)
        if cached is not None:
            return list(cached)

        summary = ToolResultPreviewFormatter.create_summary_text(
            filepath=file_metadata.filepath,
            line_count=ToolResultPreviewFormatter.count_content_lines(file_metadata.new_text),
        )
        summary_lines = [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=True),
                TranscriptChunk(summary, "class:transcript.tool.meta"),
            )
        ]
        body_limit = max(max_lines - len(summary_lines), 0)
        if body_limit <= 0:
            return summary_lines

        rendered_body = FileCreateToolRenderer._render_file_body_lines(
            file_metadata.new_text,
            file_path=file_metadata.filepath,
            width=max(width, 1),
        )
        visible_body = rendered_body[:body_limit]
        prefixed_body = [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=False),
                *line.chunks,
            )
            for line in visible_body
        ]
        overflow_count = max(len(rendered_body) - len(visible_body), 0)
        if overflow_count > 0 and len(summary_lines) + len(prefixed_body) < max_lines:
            prefixed_body.append(
                TranscriptLineFactory.line(
                    ToolChromeFormatter.body_prefix(first_line=False),
                    TranscriptChunk(
                        f"… +{overflow_count} more lines",
                        "class:transcript.tool.meta",
                    ),
                )
            )
        result = tuple([*summary_lines, *prefixed_body][:max_lines])
        FileCreateToolRenderer._cache_put(cache_key, result)
        return list(result)

    @staticmethod
    def _cache_get(key: tuple[object, ...]) -> tuple[TranscriptLine, ...] | None:
        cached = FileCreateToolRenderer._CACHE.get(key)
        if cached is None:
            return None
        FileCreateToolRenderer._CACHE.move_to_end(key)
        return cached

    @staticmethod
    def _cache_put(key: tuple[object, ...], value: tuple[TranscriptLine, ...]) -> None:
        FileCreateToolRenderer._CACHE[key] = value
        FileCreateToolRenderer._CACHE.move_to_end(key)
        while len(FileCreateToolRenderer._CACHE) > FileCreateToolRenderer._CACHE_LIMIT:
            FileCreateToolRenderer._CACHE.popitem(last=False)

    @staticmethod
    def _render_file_body_lines(
            text: str,
            *,
            file_path: str,
            width: int,
    ) -> list[TranscriptLine]:
        if not text:
            return [TranscriptLineFactory.single_style_line("", "class:transcript.tool.body")]
        if TuiThemeCatalog.syntax_highlighting_disabled():
            return RichStyleAdapter.renderable_to_transcript_lines(
                render_markdown(text),
                width=max(width, 1),
                fallback_style="class:transcript.tool.body",
            )
        normalized_path = file_path.strip() or "file.txt"
        try:
            lexer_name = Syntax.guess_lexer(normalized_path, text) or "text"
        except Exception:
            lexer_name = "text"
        return RichStyleAdapter.renderable_to_transcript_lines(
            Syntax(
                text.rstrip("\n"),
                lexer_name,
                theme=TuiThemeCatalog.syntax_theme_name(),
                word_wrap=True,
                background_color="default",
                padding=0,
            ),
            width=max(width, 1),
            fallback_style="class:transcript.tool.body",
        )


class FileUpdateToolRenderer:
    _CACHE: OrderedDict[tuple[object, ...], tuple[TranscriptLine, ...]] = OrderedDict()
    _CACHE_LIMIT = 64
    _CHANGE_LINE_RE = re.compile(
        r"^(?P<sign>[+-])\s+(?P<line>\d+)\s+\|\s(?P<content>.*)$"
    )
    _CONTEXT_LINE_RE = re.compile(
        r"^\s+(?P<old>\d+)\s+(?P<new>\d+)\s+\|\s(?P<content>.*)$"
    )
    _WORD_DIFF_MAX_CHANGED_RATIO = 0.4

    @staticmethod
    def _content_style(*, added: bool, word: bool = False) -> str:
        if added and word:
            return "class:transcript.tool.preview.green.word"
        if added:
            return "class:transcript.tool.preview.green"
        if word:
            return "class:transcript.tool.preview.red.word"
        return "class:transcript.tool.preview.red"

    @staticmethod
    def _decoration_style(*, added: bool) -> str:
        if added:
            return "class:transcript.tool.preview.green.decoration"
        return "class:transcript.tool.preview.red.decoration"

    @staticmethod
    def _add_style() -> str:
        return FileUpdateToolRenderer._content_style(added=True)

    @staticmethod
    def _remove_style() -> str:
        return FileUpdateToolRenderer._content_style(added=False)

    @staticmethod
    def _add_word_style() -> str:
        return FileUpdateToolRenderer._content_style(added=True, word=True)

    @staticmethod
    def _remove_word_style() -> str:
        return FileUpdateToolRenderer._content_style(added=False, word=True)

    @staticmethod
    def build_lines(
            *,
            tool_name: str,
            metadata: dict[str, object] | None,
            max_width: int,
            max_lines: int,
    ) -> list[TranscriptLine] | None:
        normalized_tool = (tool_name or "").strip().lower()
        if normalized_tool not in {Constants.ToolNames.WRITE.lower(), Constants.ToolNames.EDIT.lower()}:
            return None
        file_metadata = ToolResultPreviewFormatter.parse_file_tool_metadata(metadata)
        if file_metadata is None or file_metadata.old_text is None:
            return None
        if not file_metadata.diff.strip():
            return None

        cache_key = (
            "update",
            (tool_name or "").strip().lower(),
            file_metadata.filepath,
            file_metadata.diff,
            max_width,
            max_lines,
            TuiThemeCatalog.current_setting(),
            TuiThemeCatalog.syntax_highlighting_disabled(),
        )
        cached = FileUpdateToolRenderer._cache_get(cache_key)
        if cached is not None:
            return list(cached)

        additions, removals = ToolResultPreviewFormatter._diff_stats(file_metadata.diff)
        summary = ToolResultPreviewFormatter.update_summary_text(
            additions=additions,
            removals=removals,
        )
        file_path = file_metadata.filepath.strip()
        diff_lines = ToolResultPreviewFormatter.build_structured_diff_lines(
            diff=file_metadata.diff,
            max_width=None,
        )
        if not diff_lines:
            return [
                TranscriptLineFactory.line(
                    ToolChromeFormatter.body_prefix(first_line=True),
                    TranscriptChunk(summary, "class:transcript.tool.meta"),
                )
            ]

        visible_body_count = max(max_lines - 1, 0)
        visible_body, shown_diff_line_count = ToolResultPreviewFormatter.prioritize_diff_preview_lines(
            diff_lines,
            max_lines=visible_body_count,
        )
        rendered: list[TranscriptLine] = [
            TranscriptLineFactory.line(
                ToolChromeFormatter.body_prefix(first_line=True),
                TranscriptChunk(summary, "class:transcript.tool.body"),
            )
        ]
        rendered.extend(
            FileUpdateToolRenderer._render_diff_lines(
                visible_body,
                row_width=max_width,
                file_path=file_path,
            )
        )
        overflow_count = max(len(diff_lines) - shown_diff_line_count, 0)
        if overflow_count > 0 and len(rendered) < max_lines:
            rendered.append(
                TranscriptLineFactory.line(
                    ToolChromeFormatter.body_prefix(first_line=False),
                    TranscriptChunk(
                        f"… +{overflow_count} more lines",
                        "class:transcript.tool.meta",
                    ),
                )
            )
        result = tuple(rendered[:max_lines])
        FileUpdateToolRenderer._cache_put(cache_key, result)
        return list(result)

    @staticmethod
    def _cache_get(key: tuple[object, ...]) -> tuple[TranscriptLine, ...] | None:
        cached = FileUpdateToolRenderer._CACHE.get(key)
        if cached is None:
            return None
        FileUpdateToolRenderer._CACHE.move_to_end(key)
        return cached

    @staticmethod
    def _cache_put(key: tuple[object, ...], value: tuple[TranscriptLine, ...]) -> None:
        FileUpdateToolRenderer._CACHE[key] = value
        FileUpdateToolRenderer._CACHE.move_to_end(key)
        while len(FileUpdateToolRenderer._CACHE) > FileUpdateToolRenderer._CACHE_LIMIT:
            FileUpdateToolRenderer._CACHE.popitem(last=False)

    @staticmethod
    def _render_diff_lines(
            lines: list[ToolResultPreviewLine],
            *,
            row_width: int,
            file_path: str,
    ) -> list[TranscriptLine]:
        rendered: list[TranscriptLine] = []
        line_number_width = FileUpdateToolRenderer._line_number_width(lines)
        index = 0
        while index < len(lines):
            current = lines[index]
            change_run = FileUpdateToolRenderer._collect_change_run(
                lines,
                start_index=index,
            )
            if change_run is not None:
                remove_lines, add_lines, next_index = change_run
                rendered.extend(
                    FileUpdateToolRenderer._render_change_run(
                        remove_lines,
                        add_lines,
                        row_width=row_width,
                        line_number_width=line_number_width,
                        file_path=file_path,
                    )
                )
                index = next_index
                continue
            rendered.extend(
                FileUpdateToolRenderer._render_diff_line(
                    current,
                    row_width=row_width,
                    line_number_width=line_number_width,
                    file_path=file_path,
                )
            )
            index += 1
        return rendered

    @staticmethod
    def _render_diff_line(
            line: ToolResultPreviewLine,
            *,
            row_width: int,
            line_number_width: int,
            file_path: str,
            line_number_override: str | None = None,
    ) -> list[TranscriptLine]:
        body_prefix = ToolChromeFormatter.body_prefix(first_line=False)
        if line.text == "...":
            return [
                TranscriptLineFactory.line(
                    body_prefix,
                    TranscriptChunk(line.text, "class:transcript.tool.preview.subtle"),
                )
            ]

        change_match = FileUpdateToolRenderer._CHANGE_LINE_RE.match(line.text)
        if change_match is not None:
            is_add = line.style == "green"
            line_style = FileUpdateToolRenderer._changed_line_style(line.style)
            content = change_match.group("content")
            content_chunks = FileUpdateToolRenderer._syntax_chunks_for_line(
                content,
                file_path=file_path,
                fallback_style=line_style,
            )
            return FileUpdateToolRenderer._render_wrapped_diff_row(
                line_number=line_number_override or change_match.group("line"),
                sigil=change_match.group("sign"),
                content_chunks=content_chunks,
                row_width=row_width,
                line_number_width=line_number_width,
                line_style=line_style,
                number_style=FileUpdateToolRenderer._decoration_style(added=is_add),
                sigil_style=FileUpdateToolRenderer._decoration_style(added=is_add),
            )

        context_match = FileUpdateToolRenderer._CONTEXT_LINE_RE.match(line.text)
        if context_match is not None:
            content = context_match.group("content")
            content_style = (
                "class:transcript.tool.preview.muted"
                if not content.strip()
                else "class:transcript.tool.body"
            )
            content_chunks = FileUpdateToolRenderer._syntax_chunks_for_line(
                content,
                file_path=file_path,
                fallback_style=content_style,
            )
            return FileUpdateToolRenderer._render_wrapped_diff_row(
                line_number=context_match.group("old"),
                sigil=" ",
                content_chunks=content_chunks,
                row_width=row_width,
                line_number_width=line_number_width,
                line_style=None,
                number_style="class:transcript.tool.preview.muted",
                sigil_style="class:transcript.tool.preview.muted",
            )

        return [
            TranscriptLineFactory.line(
                body_prefix,
                TranscriptChunk(
                    line.text,
                    ToolPreviewStyleMapper.body_style(line.style),
                ),
            )
        ]

    @staticmethod
    def _render_word_diff_pair(
            current: ToolResultPreviewLine,
            following: ToolResultPreviewLine | None,
            *,
            row_width: int,
            line_number_width: int,
            file_path: str,
            add_display_line_number: str | None = None,
    ) -> tuple[list[TranscriptLine], list[TranscriptLine]] | None:
        if following is None:
            return None
        current_match = FileUpdateToolRenderer._CHANGE_LINE_RE.match(current.text)
        following_match = FileUpdateToolRenderer._CHANGE_LINE_RE.match(following.text)
        if current_match is None or following_match is None:
            return None
        if current.style != "red" or following.style != "green":
            return None

        old_text = current_match.group("content")
        new_text = following_match.group("content")
        old_chunks, new_chunks = FileUpdateToolRenderer._word_diff_chunks(
            old_text,
            new_text,
            file_path=file_path,
        )
        if old_chunks is None or new_chunks is None:
            return None

        display_remove_line_number = current_match.group("line")
        display_add_line_number = add_display_line_number or display_remove_line_number
        return (
            FileUpdateToolRenderer._render_wrapped_diff_row(
                line_number=display_remove_line_number,
                sigil="-",
                content_chunks=old_chunks,
                row_width=row_width,
                line_number_width=line_number_width,
                line_style=FileUpdateToolRenderer._remove_style(),
                number_style=FileUpdateToolRenderer._decoration_style(added=False),
                sigil_style=FileUpdateToolRenderer._decoration_style(added=False),
            ),
            FileUpdateToolRenderer._render_wrapped_diff_row(
                line_number=display_add_line_number,
                sigil="+",
                content_chunks=new_chunks,
                row_width=row_width,
                line_number_width=line_number_width,
                line_style=FileUpdateToolRenderer._add_style(),
                number_style=FileUpdateToolRenderer._decoration_style(added=True),
                sigil_style=FileUpdateToolRenderer._decoration_style(added=True),
            ),
        )

    @staticmethod
    def _word_diff_chunks(
            old_text: str,
            new_text: str,
            *,
            file_path: str,
    ) -> tuple[list[TranscriptChunk], list[TranscriptChunk]] | tuple[None, None]:
        old_tokens, new_tokens, opcodes = _word_diff_opcodes(old_text, new_text)
        total_length = len(old_text) + len(new_text)
        changed_length = 0
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == "equal":
                continue
            changed_length += sum(len(token) for token in old_tokens[i1:i2])
            changed_length += sum(len(token) for token in new_tokens[j1:j2])
        if total_length <= 0:
            return None, None
        if changed_length / total_length > FileUpdateToolRenderer._WORD_DIFF_MAX_CHANGED_RATIO:
            return None, None

        old_chunks = FileUpdateToolRenderer._syntax_chunks_for_line(
            old_text,
            file_path=file_path,
            fallback_style=FileUpdateToolRenderer._remove_style(),
        )
        new_chunks = FileUpdateToolRenderer._syntax_chunks_for_line(
            new_text,
            file_path=file_path,
            fallback_style=FileUpdateToolRenderer._add_style(),
        )
        old_chunks = FileUpdateToolRenderer._apply_overlay_ranges(
            old_chunks,
            FileUpdateToolRenderer._changed_ranges_for_tokens(
                tokens=old_tokens,
                opcodes=opcodes,
                include_tags={"replace", "delete"},
                use_old_indexes=True,
            ),
            overlay_style=FileUpdateToolRenderer._word_overlay_style(added=False),
        )
        new_chunks = FileUpdateToolRenderer._apply_overlay_ranges(
            new_chunks,
            FileUpdateToolRenderer._changed_ranges_for_tokens(
                tokens=new_tokens,
                opcodes=opcodes,
                include_tags={"replace", "insert"},
                use_old_indexes=False,
            ),
            overlay_style=FileUpdateToolRenderer._word_overlay_style(added=True),
        )
        return old_chunks, new_chunks

    @staticmethod
    def _line_number_width(lines: Sequence[ToolResultPreviewLine]) -> int:
        max_digits = 0
        for line in lines:
            change_match = FileUpdateToolRenderer._CHANGE_LINE_RE.match(line.text)
            if change_match is not None:
                max_digits = max(max_digits, len(change_match.group("line")))
                continue
            context_match = FileUpdateToolRenderer._CONTEXT_LINE_RE.match(line.text)
            if context_match is not None:
                max_digits = max(
                    max_digits,
                    len(context_match.group("old")),
                    len(context_match.group("new")),
                )
        return max(max_digits, 1)

    @staticmethod
    def _collect_change_run(
            lines: Sequence[ToolResultPreviewLine],
            *,
            start_index: int,
    ) -> tuple[list[ToolResultPreviewLine], list[ToolResultPreviewLine], int] | None:
        if start_index >= len(lines) or lines[start_index].style != "red":
            return None
        index = start_index
        remove_lines: list[ToolResultPreviewLine] = []
        while index < len(lines) and lines[index].style == "red":
            remove_lines.append(lines[index])
            index += 1
        add_lines: list[ToolResultPreviewLine] = []
        while index < len(lines) and lines[index].style == "green":
            add_lines.append(lines[index])
            index += 1
        if not remove_lines or not add_lines:
            return None
        return remove_lines, add_lines, index

    @staticmethod
    def _render_change_run(
            remove_lines: Sequence[ToolResultPreviewLine],
            add_lines: Sequence[ToolResultPreviewLine],
            *,
            row_width: int,
            line_number_width: int,
            file_path: str,
    ) -> list[TranscriptLine]:
        rendered_remove_lines: list[TranscriptLine] = []
        rendered_add_lines: list[TranscriptLine] = []
        pair_count = min(len(remove_lines), len(add_lines))

        for index, remove_line in enumerate(remove_lines):
            add_line = add_lines[index] if index < pair_count else None
            paired_lines = FileUpdateToolRenderer._render_word_diff_pair(
                remove_line,
                add_line,
                row_width=row_width,
                line_number_width=line_number_width,
                file_path=file_path,
                add_display_line_number=FileUpdateToolRenderer._change_line_number(remove_line),
            ) if add_line is not None else None
            if paired_lines is not None:
                remove_rows, add_rows = paired_lines
                rendered_remove_lines.extend(remove_rows)
                rendered_add_lines.extend(add_rows)
                continue
            rendered_remove_lines.extend(
                FileUpdateToolRenderer._render_diff_line(
                    remove_line,
                    row_width=row_width,
                    line_number_width=line_number_width,
                    file_path=file_path,
                )
            )
            if add_line is not None:
                rendered_add_lines.extend(
                    FileUpdateToolRenderer._render_diff_line(
                        add_line,
                        row_width=row_width,
                        line_number_width=line_number_width,
                        file_path=file_path,
                        line_number_override=FileUpdateToolRenderer._change_line_number(remove_line),
                    )
                )

        for add_line in add_lines[pair_count:]:
            rendered_add_lines.extend(
                FileUpdateToolRenderer._render_diff_line(
                    add_line,
                    row_width=row_width,
                    line_number_width=line_number_width,
                    file_path=file_path,
                )
            )
        return [*rendered_remove_lines, *rendered_add_lines]

    @staticmethod
    def _syntax_chunks_for_line(
            text: str,
            *,
            file_path: str,
            fallback_style: str,
    ) -> list[TranscriptChunk]:
        if not text:
            return [TranscriptChunk("", fallback_style)]
        if TuiThemeCatalog.syntax_highlighting_disabled():
            return [TranscriptChunk(text, fallback_style)]
        lexer_name = "text"
        normalized_path = file_path.strip() or "file.txt"
        try:
            lexer_name = Syntax.guess_lexer(normalized_path, text) or "text"
        except Exception:
            lexer_name = "text"
        rendered_lines = RichStyleAdapter.renderable_to_transcript_lines(
            Syntax(
                text,
                lexer_name,
                theme=TuiThemeCatalog.syntax_theme_name(),
                word_wrap=False,
                background_color="default",
                padding=0,
            ),
            width=max(get_cwidth(text) + 4, 8),
            fallback_style=fallback_style,
        )
        if rendered_lines and rendered_lines[0].chunks:
            return list(rendered_lines[0].chunks)
        return [TranscriptChunk(text, fallback_style)]

    @staticmethod
    def _changed_ranges_for_tokens(
            *,
            tokens: list[str],
            opcodes: list[tuple[str, int, int, int, int]],
            include_tags: set[str],
            use_old_indexes: bool,
    ) -> list[tuple[int, int]]:
        if not tokens:
            return []
        offsets: list[tuple[int, int]] = []
        cursor = 0
        for token in tokens:
            next_cursor = cursor + len(token)
            offsets.append((cursor, next_cursor))
            cursor = next_cursor
        ranges: list[tuple[int, int]] = []
        for tag, i1, i2, j1, j2 in opcodes:
            if tag not in include_tags:
                continue
            start_index = i1 if use_old_indexes else j1
            end_index = i2 if use_old_indexes else j2
            if start_index >= end_index or start_index >= len(offsets):
                continue
            end_lookup = min(end_index - 1, len(offsets) - 1)
            start = offsets[start_index][0]
            end = offsets[end_lookup][1]
            if end > start:
                ranges.append((start, end))
        return ranges

    @staticmethod
    def _word_overlay_style(*, added: bool) -> str:
        palette = TuiThemeCatalog.palette()
        if added:
            if palette.tool_diff_added_word_bg:
                return f"bg:{palette.tool_diff_added_word_bg}"
            return FileUpdateToolRenderer._add_word_style()
        if palette.tool_diff_removed_word_bg:
            parts = [f"bg:{palette.tool_diff_removed_word_bg}"]
            if palette.tool_diff_removed_dimmed:
                parts.append("dim")
            return " ".join(parts)
        return FileUpdateToolRenderer._remove_word_style()

    @staticmethod
    def _apply_overlay_ranges(
            chunks: list[TranscriptChunk],
            ranges: list[tuple[int, int]],
            *,
            overlay_style: str,
    ) -> list[TranscriptChunk]:
        if not chunks or not ranges or not overlay_style.strip():
            return chunks
        sorted_ranges = sorted((start, end) for start, end in ranges if end > start)
        if not sorted_ranges:
            return chunks
        rendered: list[TranscriptChunk] = []
        absolute_index = 0
        range_index = 0

        def append_chunk(text: str, style: str) -> None:
            if not text:
                return
            if rendered and rendered[-1].style == style:
                previous = rendered[-1]
                rendered[-1] = TranscriptChunk(previous.text + text, style)
                return
            rendered.append(TranscriptChunk(text, style))

        for chunk in chunks:
            for character in chunk.text:
                while range_index < len(sorted_ranges) and absolute_index >= sorted_ranges[range_index][1]:
                    range_index += 1
                in_range = (
                    range_index < len(sorted_ranges)
                    and sorted_ranges[range_index][0] <= absolute_index < sorted_ranges[range_index][1]
                )
                style = chunk.style
                if in_range:
                    style = FileUpdateToolRenderer._merge_styles(style, overlay_style)
                append_chunk(character, style)
                absolute_index += 1
        return rendered or chunks

    @staticmethod
    def _merge_styles(base: str, extra: str) -> str:
        if not base:
            return extra
        if not extra:
            return base
        return f"{base} {extra}"

    @staticmethod
    def _change_line_number(line: ToolResultPreviewLine) -> str:
        change_match = FileUpdateToolRenderer._CHANGE_LINE_RE.match(line.text)
        if change_match is None:
            return ""
        return change_match.group("line")

    @staticmethod
    def _changed_line_style(style: str) -> str:
        if style == "green":
            return FileUpdateToolRenderer._add_style()
        if style == "red":
            return FileUpdateToolRenderer._remove_style()
        return ToolPreviewStyleMapper.body_style(style)

    @staticmethod
    def _pad_chunks(
            chunks: list[TranscriptChunk],
            *,
            row_width: int,
            pad_style: str,
    ) -> list[TranscriptChunk]:
        used_width = sum(get_cwidth(chunk.text) for chunk in chunks)
        padding = max(row_width - used_width, 0)
        if padding <= 0:
            return chunks
        return [*chunks, TranscriptChunk(" " * padding, pad_style)]

    @staticmethod
    def _render_wrapped_diff_row(
            *,
            line_number: str,
            sigil: str,
            content_chunks: list[TranscriptChunk],
            row_width: int,
            line_number_width: int,
            line_style: str | None,
            number_style: str,
            sigil_style: str,
    ) -> list[TranscriptLine]:
        body_prefix = ToolChromeFormatter.body_prefix(first_line=False)
        total_row_width = row_width + get_cwidth(body_prefix.text)
        reserved_width = get_cwidth(body_prefix.text) + line_number_width + 1 + get_cwidth(sigil)
        content_width = max(total_row_width - reserved_width, 1)
        wrapped_chunks = FileUpdateToolRenderer._wrap_chunks(content_chunks, width=content_width)
        if not wrapped_chunks:
            wrapped_chunks = [[]]

        rendered: list[TranscriptLine] = []
        blank_number = " " * line_number_width
        for index, wrapped_line_chunks in enumerate(wrapped_chunks):
            display_number = line_number.rjust(line_number_width) if index == 0 else blank_number
            line_chunks = [
                TranscriptChunk(body_prefix.text, body_prefix.style),
                TranscriptChunk(f"{display_number} ", number_style),
                TranscriptChunk(sigil, sigil_style),
                *wrapped_line_chunks,
            ]
            if (
                    line_style is not None
                    and (
                        "bg:" in line_style
                        or line_style.startswith("class:transcript.tool.preview.")
                    )
            ):
                line_chunks = FileUpdateToolRenderer._pad_chunks(
                    line_chunks,
                    row_width=total_row_width,
                    pad_style=line_style,
                )
            rendered.append(TranscriptLine(chunks=tuple(line_chunks)))
        return rendered

    @staticmethod
    def _wrap_chunks(
            chunks: list[TranscriptChunk],
            *,
            width: int,
    ) -> list[list[TranscriptChunk]]:
        if width <= 0:
            return [[]]

        wrapped: list[list[TranscriptChunk]] = []
        current_line: list[TranscriptChunk] = []
        current_width = 0

        def append_chunk(text: str, style: str) -> None:
            if not text:
                return
            if current_line and current_line[-1].style == style:
                previous = current_line[-1]
                current_line[-1] = TranscriptChunk(previous.text + text, style)
                return
            current_line.append(TranscriptChunk(text, style))

        for chunk in chunks:
            if not chunk.text:
                continue
            for character in chunk.text:
                char_width = max(get_cwidth(character), 0)
                if current_width > 0 and current_width + char_width > width:
                    wrapped.append(current_line)
                    current_line = []
                    current_width = 0
                append_chunk(character, chunk.style)
                current_width += char_width

        if current_line or not wrapped:
            wrapped.append(current_line)
        return wrapped


class SearchReadTranscriptFormatter:
    _COLLAPSIBLE_TOOLS = frozenset({
        Constants.ToolNames.READ.lower(),
        Constants.ToolNames.GLOB.lower(),
        Constants.ToolNames.GREP.lower(),
        Constants.ToolNames.BASH.lower(),
        Constants.ToolNames.RECALL.lower(),
    })
    _ABSORBED_SILENT_TOOLS = frozenset({
        Constants.ToolNames.TOOL_SEARCH.lower(),
        "repl",
    })
    _BASH_SEARCH_COMMANDS = frozenset({"grep", "rg", "findstr", "ack", "ag"})
    _BASH_READ_COMMANDS = frozenset({"cat", "head", "tail"})
    _BASH_LIST_COMMANDS = frozenset({"ls", "tree", "du"})

    @classmethod
    def collect_group(
            cls,
            parts: list,
            *,
            start_index: int,
            tail_collapsed_group_active: bool = False,
    ) -> tuple[_CollapsedToolGroupRender | None, int]:
        group: list[ToolPart] = []
        counted_group: list[ToolPart] = []
        index = start_index
        while index < len(parts):
            part = parts[index]
            if not isinstance(part, ToolPart):
                break
            if cls._is_groupable_collapsible(part):
                counted_group.append(part)
                group.append(part)
                index += 1
                continue
            if cls._is_absorbed_silent(part):
                group.append(part)
                index += 1
                continue
            break
        if not counted_group and group:
            return _CollapsedToolGroupRender(summary_lines=(), expanded_lines=()), index
        if not counted_group:
            return None, start_index
        return cls._build_group(
            group,
            counted_group,
            force_active=tail_collapsed_group_active and index == len(parts),
        ), index

    @classmethod
    def collect_message_group(
            cls,
            messages: list[MessageWithParts],
            *,
            start_index: int,
            tail_collapsed_group_active: bool = False,
    ) -> tuple[_CollapsedToolGroupRender | None, int]:
        group: list[ToolPart] = []
        counted_group: list[ToolPart] = []
        index = start_index
        while index < len(messages):
            tool_parts = cls._tool_only_collapsible_parts(messages[index])
            if tool_parts is None:
                break
            all_parts, counted_parts = tool_parts
            group.extend(all_parts)
            counted_group.extend(counted_parts)
            index += 1
        if not counted_group and group:
            return _CollapsedToolGroupRender(summary_lines=(), expanded_lines=()), index
        if not counted_group:
            return None, start_index
        return cls._build_group(
            group,
            counted_group,
            force_active=tail_collapsed_group_active and index == len(messages),
        ), index

    @classmethod
    def _tool_only_collapsible_parts(
            cls,
            message: MessageWithParts,
    ) -> tuple[list[ToolPart], list[ToolPart]] | None:
        if not isinstance(message.info, AssistantMessage):
            return None
        if message.info.error is not None:
            return None

        group: list[ToolPart] = []
        counted_group: list[ToolPart] = []
        for part in message.parts:
            if isinstance(part, ToolPart):
                if cls._is_groupable_collapsible(part):
                    group.append(part)
                    counted_group.append(part)
                    continue
                if cls._is_absorbed_silent(part):
                    group.append(part)
                    continue
                return None
            if isinstance(part, ReasoningPart) and part.text.strip():
                return None
            if isinstance(part, TextPart) and part.text.strip():
                return None
            if isinstance(part, FilePart):
                return None
        if not group:
            return None
        return group, counted_group

    @classmethod
    def _is_groupable_collapsible(cls, part: ToolPart) -> bool:
        tool_name = (part.tool or "").strip().lower()
        if not isinstance(part.state, (ToolStateCompleted, ToolStateRunning)):
            return False
        return tool_name in cls._COLLAPSIBLE_TOOLS

    @classmethod
    def _is_absorbed_silent(cls, part: ToolPart) -> bool:
        tool_name = (part.tool or "").strip().lower()
        return tool_name in cls._ABSORBED_SILENT_TOOLS

    @classmethod
    def _build_group(
            cls,
            group: list[ToolPart],
            counted_group: list[ToolPart],
            *,
            force_active: bool = False,
    ) -> _CollapsedToolGroupRender:
        is_active_group = force_active or any(
            isinstance(part.state, ToolStateRunning) for part in counted_group
        )
        single_tool_lines = cls._single_tool_lines(group, counted_group)
        if single_tool_lines is not None:
            return _CollapsedToolGroupRender(
                summary_lines=tuple(single_tool_lines),
                expanded_lines=tuple(cls._expanded_lines(group)),
            )
        if not is_active_group:
            expanded_lines = tuple(cls._expanded_lines(group))
            return _CollapsedToolGroupRender(
                summary_lines=expanded_lines,
                expanded_lines=expanded_lines,
            )

        counts: dict[str, int] = {
            "read": 0,
            "search": 0,
            "memory": 0,
            "list": 0,
            "bash": 0,
        }
        latest_hint = ""
        for part in counted_group:
            if (
                isinstance(part.state, ToolStateRunning)
                and not ToolCallFormatter.running_input_ready(part.tool, part.state)
            ):
                continue
            tool_name = (part.tool or "").strip().lower()
            label = cls._hint_for_part(part)
            if label:
                latest_hint = label
            if tool_name == Constants.ToolNames.READ.lower():
                counts["read"] += 1
            elif tool_name == Constants.ToolNames.GLOB.lower():
                counts["list"] += 1
            elif tool_name == Constants.ToolNames.GREP.lower():
                counts["search"] += 1
            elif tool_name == Constants.ToolNames.RECALL.lower():
                counts["memory"] += 1
            elif tool_name == Constants.ToolNames.BASH.lower():
                bucket = cls._bash_bucket(part)
                if bucket is not None:
                    counts[bucket] += 1

        summary_parts = cls._summary_parts(counts)
        if not summary_parts:
            return _CollapsedToolGroupRender(summary_lines=(), expanded_lines=())

        summary_lines = [
            cls._summary_line(summary_parts, is_active_group=is_active_group),
        ]
        if is_active_group and latest_hint:
            summary_lines.append(
                TranscriptLineFactory.line(
                    ToolChromeFormatter.hint_prefix(),
                    TranscriptChunk(latest_hint, "class:transcript.tool.hint"),
                )
            )
        return _CollapsedToolGroupRender(
            summary_lines=tuple(summary_lines),
            expanded_lines=tuple(cls._expanded_lines(group)),
        )

    @classmethod
    def _single_tool_lines(
            cls,
            group: list[ToolPart],
            counted_group: list[ToolPart],
    ) -> list[TranscriptLine] | None:
        if len(counted_group) != 1:
            return None
        part = counted_group[0]
        return TranscriptBlockBuilder._build_tool_lines(part)

    @classmethod
    def _prefer_real_rows_for_small_completed_group(
            cls,
            counted_group: list[ToolPart],
    ) -> bool:
        if len(counted_group) > 3:
            return False
        allowed_tools = {
            Constants.ToolNames.READ.lower(),
            Constants.ToolNames.GLOB.lower(),
            Constants.ToolNames.GREP.lower(),
        }
        for part in counted_group:
            if not isinstance(part.state, ToolStateCompleted):
                return False
            tool_name = (part.tool or "").strip().lower()
            if tool_name not in allowed_tools:
                return False
        return len(counted_group) >= 2

    @staticmethod
    def _expanded_lines(group: list[ToolPart]) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        visible_parts = [
            part for part in group if not SearchReadTranscriptFormatter._is_absorbed_silent(part)
        ]
        for index, part in enumerate(visible_parts):
            if index > 0 and lines:
                lines.append(TranscriptLineFactory.line())
            lines.extend(TranscriptBlockBuilder._build_tool_lines(part))
        return lines

    @classmethod
    def _summary_parts(cls, counts: dict[str, int]) -> list[_CollapsedSummaryPart]:
        parts: list[_CollapsedSummaryPart] = []
        for kind in ("memory", "search", "read", "list", "bash"):
            part = cls._summary_part(kind=kind, count=counts.get(kind, 0))
            if part:
                parts.append(part)
        return parts

    @staticmethod
    def _summary_part(*, kind: str, count: int) -> _CollapsedSummaryPart | None:
        if count <= 0:
            return None
        return _CollapsedSummaryPart(kind=kind, count=count)

    @classmethod
    def _summary_line(
            cls,
            parts: list[_CollapsedSummaryPart],
            *,
            is_active_group: bool,
    ) -> TranscriptLine:
        text_style = (
            "class:transcript.tool.summary.text.running"
            if is_active_group
            else "class:transcript.tool.summary.text"
        )
        count_style = (
            "class:transcript.tool.count.running"
            if is_active_group
            else "class:transcript.tool.count"
        )
        chunks: list[TranscriptChunk] = [
            ToolChromeFormatter.summary_prefix(active=is_active_group),
        ]
        for index, part in enumerate(parts):
            if index > 0:
                chunks.append(TranscriptChunk(", ", "class:transcript.tool.meta"))
            leading_text, count_text, trailing_text = cls._summary_text(
                part,
                is_active_group=is_active_group,
                is_first=index == 0,
            )
            chunks.append(TranscriptChunk(leading_text, text_style))
            chunks.append(TranscriptChunk(count_text, count_style))
            chunks.append(TranscriptChunk(trailing_text, text_style))
        if is_active_group:
            chunks.append(TranscriptChunk("…", text_style))
        return TranscriptLineFactory.line(*chunks)

    @staticmethod
    def _summary_text(
            part: _CollapsedSummaryPart,
            *,
            is_active_group: bool,
            is_first: bool,
    ) -> tuple[str, str, str]:
        count = part.count
        if part.kind == "search":
            noun = "pattern" if count == 1 else "patterns"
            if is_active_group:
                return (
                    "Searching for " if is_first else "searching for ",
                    str(count),
                    f" {noun}",
                )
            return (
                "Searched for " if is_first else "searched for ",
                str(count),
                f" {noun}",
            )
        if part.kind == "read":
            noun = "file" if count == 1 else "files"
            if is_active_group:
                return (
                    "Reading " if is_first else "reading ",
                    str(count),
                    f" {noun}",
                )
            return (
                "Read " if is_first else "read ",
                str(count),
                f" {noun}",
            )
        if part.kind == "list":
            noun = "directory" if count == 1 else "directories"
            if is_active_group:
                return (
                    "Listing " if is_first else "listing ",
                    str(count),
                    f" {noun}",
                )
            return (
                "Listed " if is_first else "listed ",
                str(count),
                f" {noun}",
            )
        if part.kind == "bash":
            noun = "command" if count == 1 else "commands"
            if is_active_group:
                return (
                    "Running " if is_first else "running ",
                    str(count),
                    f" bash {noun}",
                )
            return (
                "Ran " if is_first else "ran ",
                str(count),
                f" bash {noun}",
            )
        noun = "memory" if count == 1 else "memories"
        if is_active_group:
            return (
                "Recalling " if is_first else "recalling ",
                str(count),
                f" {noun}",
            )
        return (
            "Recalled " if is_first else "recalled ",
            str(count),
            f" {noun}",
        )

    @classmethod
    def _hint_for_part(cls, part: ToolPart) -> str:
        return ToolCallFormatter.hint_text(part.tool, part.state.input)

    @classmethod
    def _bash_bucket(cls, part: ToolPart) -> str | None:
        command = str(part.state.input.get("command") or "").strip()
        if not command:
            return None
        command_name = first_command_line(command, max_length=120).split(" ", 1)[0].lower()
        if command_name in cls._BASH_SEARCH_COMMANDS:
            return "search"
        if command_name in cls._BASH_READ_COMMANDS:
            return "read"
        if command_name in cls._BASH_LIST_COMMANDS:
            return "list"
        return "bash"


class TeammateTranscriptFormatter:
    @classmethod
    def build_lines(
            cls,
            raw_text: str,
            *,
            width: int | None,
    ) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        for match in _TEAM_MESSAGE_BLOCK_RE.finditer(raw_text):
            attrs = {
                key: unescape(value)
                for key, value in _TEAM_MESSAGE_ATTR_RE.findall(match.group("attrs") or "")
            }
            teammate_id = attrs.get("teammate_id", "").strip() or "teammate"
            teammate_color = attrs.get("color", "").strip() or None
            normalized_markup = cls._normalize_markup(
                teammate_id=teammate_id,
                summary=attrs.get("summary", "").strip(),
                color=teammate_color,
                body=(match.group("body") or "").strip("\n"),
            )
            if normalized_markup is None:
                continue
            rendered_lines = RichStyleAdapter.renderable_to_transcript_lines(
                    render_teammate_messages(normalized_markup),
                    width=max(width or 120, 20),
                    fallback_style="class:transcript.team.body.text",
                )
            lines.extend(
                cls._restore_header_color(
                    rendered_lines,
                    teammate_id=teammate_id,
                    teammate_color=teammate_color,
                )
            )
        return lines

    @classmethod
    def _restore_header_color(
            cls,
            lines: list[TranscriptLine],
            *,
            teammate_id: str,
            teammate_color: str | None,
    ) -> list[TranscriptLine]:
        if not lines:
            return lines
        header_color = _resolve_member_color(
            teammate_id,
            color=teammate_color,
            is_lead=teammate_id == "team-lead",
        )
        if not header_color:
            return lines
        header_labels = {f"@{_display_teammate_name(teammate_id)}", "❯"}
        updated_chunks: list[TranscriptChunk] = []
        changed = False
        for chunk in lines[0].chunks:
            if chunk.text in header_labels:
                updated_chunks.append(
                    TranscriptChunk(chunk.text, cls._replace_foreground(chunk.style, header_color))
                )
                changed = True
                continue
            updated_chunks.append(chunk)
        if not changed:
            return lines
        return [TranscriptLine(tuple(updated_chunks)), *lines[1:]]

    @staticmethod
    def _replace_foreground(style: str, color: str) -> str:
        parts = [part for part in style.split() if not part.startswith("fg:")]
        parts.append(f"fg:{color}")
        return " ".join(parts).strip()

    @classmethod
    def _normalize_markup(
            cls,
            *,
            teammate_id: str,
            summary: str,
            color: str | None,
            body: str,
    ) -> str | None:
        normalized_summary = summary.strip()

        parsed_json = cls._parse_json_message(body)
        if parsed_json is not None:
            message_type = str(parsed_json.get("type") or "").strip()
            if message_type in {"teammate_terminated"}:
                return None

        inbox_message = InboxMessage(
            from_agent=teammate_id,
            text=body,
            color=color,
            summary=normalized_summary or None,
        )
        rendered_protocol = TeamMailbox.render_protocol_message(inbox_message)
        normalized_body = body
        if rendered_protocol is not None:
            normalized_body, rendered_summary = rendered_protocol
            if rendered_summary and not normalized_summary:
                normalized_summary = rendered_summary
        if not normalized_body.strip():
            return None

        attrs = [f'teammate_id="{escape(teammate_id, quote=True)}"']
        if color:
            attrs.append(f'color="{escape(color, quote=True)}"')
        if normalized_summary:
            attrs.append(f'summary="{escape(normalized_summary, quote=True)}"')
        safe_body = normalized_body.strip("\n")
        return f"<teammate-message {' '.join(attrs)}>\n{safe_body}\n</teammate-message>"

    @staticmethod
    def _parse_json_message(text: str) -> dict[str, object] | None:
        try:
            payload = json.loads(text)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        return payload


class ToolPreviewStyleMapper:
    _RUNNING_BLINK_INTERVAL_SECONDS = 0.6
    _BODY_STYLE_MAP = {
        "green": "class:transcript.tool.preview.green",
        "red": "class:transcript.tool.preview.red",
        "cyan": "class:transcript.tool.preview.cyan",
        "grey50": "class:transcript.tool.preview.muted",
        "grey70": "class:transcript.tool.preview.subtle",
    }

    @staticmethod
    def prefix_text(state: ToolState) -> str:
        if not isinstance(state, ToolStateRunning):
            return TranscriptGlyphs.ASSISTANT_PREFIX
        phase = int(
            time.monotonic() / ToolPreviewStyleMapper._RUNNING_BLINK_INTERVAL_SECONDS
        ) % 2
        return "⏺ " if phase == 0 else "  "

    @staticmethod
    def prefix_style(state: ToolState) -> str:
        if isinstance(state, ToolStateError):
            return "class:transcript.tool.prefix.error"
        if isinstance(state, ToolStateRunning):
            return "class:transcript.tool.prefix.running.dynamic"
        return "class:transcript.tool.prefix.completed"

    @staticmethod
    def header_style(state: ToolState) -> str:
        del state
        return "class:transcript.tool.header"

    @staticmethod
    def header_detail_style(state: ToolState) -> str:
        del state
        return "class:transcript.tool.header.detail"

    @staticmethod
    def status_label(state: ToolState) -> str:
        if isinstance(state, ToolStateRunning):
            return "running"
        if isinstance(state, ToolStateError):
            return "failed"
        return ""

    @staticmethod
    def status_style(state: ToolState) -> str:
        if isinstance(state, ToolStateRunning):
            return "class:transcript.tool.status.running"
        if isinstance(state, ToolStateError):
            return "class:transcript.tool.status.error"
        return "class:transcript.tool.status.completed"

    @staticmethod
    def body_style(style: str) -> str:
        return ToolPreviewStyleMapper._BODY_STYLE_MAP.get(style, "class:transcript.tool.body")


class RichStyleAdapter:
    @staticmethod
    def renderable_to_transcript_lines(
            renderable,
            *,
            width: int,
            fallback_style: str,
    ) -> list[TranscriptLine]:
        rendered_lines = console.render_lines(
            renderable,
            console.options.update(width=width),
            pad=False,
            new_lines=False,
        )
        return [
            RichStyleAdapter.render_segments_to_transcript_line(
                segments,
                fallback_style=fallback_style,
            )
            for segments in rendered_lines
        ]

    @staticmethod
    def render_segments_to_transcript_line(
            segments: list[Segment],
            *,
            fallback_style: str,
    ) -> TranscriptLine:
        chunks: list[TranscriptChunk] = []
        for segment in segments:
            text = segment.text
            if not text:
                continue
            chunks.append(
                TranscriptChunk(
                    text,
                    RichStyleAdapter.to_prompt_toolkit_style(
                        segment.style,
                        fallback_style=fallback_style,
                    ),
                )
            )
        trimmed = RichStyleAdapter._trim_trailing_whitespace(chunks)
        if trimmed:
            return TranscriptLineFactory.line(*trimmed)
        return TranscriptLineFactory.single_style_line("", fallback_style)

    @staticmethod
    def to_transcript_line(
            segments: list[Segment],
            *,
            fallback_style: str,
            first_prefix_style: str,
    ) -> TranscriptLine:
        line = RichStyleAdapter.render_segments_to_transcript_line(
            segments,
            fallback_style=fallback_style,
        )
        chunks = list(line.chunks)
        if chunks and chunks[0].text == TranscriptGlyphs.ASSISTANT_PREFIX:
            chunks[0] = TranscriptChunk(chunks[0].text, first_prefix_style)
        trimmed = RichStyleAdapter._trim_trailing_whitespace(chunks)
        if trimmed:
            return TranscriptLineFactory.line(*trimmed)
        return TranscriptLineFactory.single_style_line("", fallback_style)

    @staticmethod
    def to_prompt_toolkit_style(
            style: RichStyle | None,
            *,
            fallback_style: str,
    ) -> str:
        style_parts: list[str] = [fallback_style]
        if style is None:
            return fallback_style

        foreground = RichStyleAdapter._color_token(style.color, prefix="fg")
        if foreground:
            style_parts.append(foreground)

        background = RichStyleAdapter._color_token(style.bgcolor, prefix="bg")
        if background:
            style_parts.append(background)

        if style.bold:
            style_parts.append("bold")
        if style.italic:
            style_parts.append("italic")
        if style.underline:
            style_parts.append("underline")
        if style.strike:
            style_parts.append("strike")
        if style.dim:
            style_parts.append("dim")
        if style.reverse:
            style_parts.append("reverse")

        return " ".join(style_parts)

    @staticmethod
    def _color_token(color: object | None, *, prefix: str) -> str:
        if color is None:
            return ""
        name = getattr(color, "name", None)
        if not isinstance(name, str) or not name or name == "default":
            return ""
        return f"{prefix}:{remap_rich_color_name(name)}"

    @staticmethod
    def _trim_trailing_whitespace(chunks: list[TranscriptChunk]) -> list[TranscriptChunk]:
        trimmed = list(chunks)
        while trimmed:
            last = trimmed[-1]
            stripped = last.text.rstrip()
            if stripped == last.text:
                break
            if stripped:
                trimmed[-1] = TranscriptChunk(stripped, last.style)
                break
            trimmed.pop()
        return trimmed


def build_transcript_blocks(
        messages: list[MessageWithParts],
        *,
        revert: SessionRevert | None = None,
        session_id: str | None = None,
        width: int | None = None,
        tail_collapsed_group_active: bool = False,
) -> list[TranscriptBlock]:
    return TranscriptBlockBuilder.build(
        messages,
        revert=revert,
        session_id=session_id,
        width=width,
        tail_collapsed_group_active=tail_collapsed_group_active,
    )


def build_transcript_text(
        messages: list[MessageWithParts],
        *,
        revert: SessionRevert | None = None,
        session_id: str | None = None,
        width: int | None = None,
        tail_collapsed_group_active: bool = False,
) -> str:
    return TranscriptBlockBuilder.flatten_text(
        TranscriptBlockBuilder.build(
            messages,
            revert=revert,
            session_id=session_id,
            width=width,
            tail_collapsed_group_active=tail_collapsed_group_active,
        )
    )
