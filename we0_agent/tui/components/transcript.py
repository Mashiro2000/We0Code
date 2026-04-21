from __future__ import annotations

from collections.abc import Callable
import importlib.metadata
from pathlib import Path
import re
import shutil
import time

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.mouse_events import MouseEvent
from prompt_toolkit.utils import get_cwidth

from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.components.sidebar import TaskSidebarFormatter
from we0_agent.tui.components.transcript_lines import TranscriptBlockBuilder
from we0_agent.tui.models import ReplViewState, TranscriptBlock, TranscriptChunk, TranscriptLine
from we0_agent.tui.activity_status import format_activity_duration
from we0_agent.tui.layout import DEFAULT_LOGO_LINES
from we0_agent.tui.spinner_verbs import spinner_verb_for_started_at
from we0_agent.tui.tasks.models import TaskItem
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.theme_tokens import resolve_teammate_color


MouseHandler = Callable[[MouseEvent], None]
_TRANSCRIPT_LEFT_PADDING = " "
_RUNNING_TOOL_PREFIX_BLINK_INTERVAL_SECONDS = 0.6
_RUNNING_TOOL_PREFIX_STYLES = frozenset(
    {
        "class:transcript.tool.prefix.running.dynamic",
        "class:transcript.tool.summary.prefix.running.dynamic",
    }
)
_DETAIL_READER = TaskStore(
    shells_provider=lambda: [],
    agents_provider=lambda: [],
)


def _trim_common_logo_indent(lines: tuple[str, ...]) -> tuple[str, ...]:
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return lines
    common_indent = min(
        len(line) - len(line.lstrip(" "))
        for line in non_empty
    )
    if common_indent <= 0:
        return lines
    return tuple(
        line[common_indent:] if len(line) >= common_indent else line
        for line in lines
    )


def render_transcript_body(state: ReplViewState) -> str:
    body, _cursor = render_transcript_with_cursor(state)
    return body


def displayed_transcript_blocks(
        state: ReplViewState,
        *,
        include_intro: bool = True,
        include_viewer: bool = True,
) -> list[TranscriptBlock]:
    return _blocks_with_pending_echo(
        state,
        include_intro=include_intro,
        include_viewer=include_viewer,
    )


def render_transcript_search_text(state: ReplViewState) -> str:
    return _flatten_blocks_text(
        _filter_reasoning_blocks_for_screen(
            _blocks_with_pending_echo(state, include_intro=False, include_viewer=False),
            screen_mode=state.screen_mode,
        ),
        screen_mode=state.screen_mode,
        expanded_index=(
            state.message_actions_block_index
            if state.message_actions_expanded
            else None
        ),
    )


def render_transcript_formatted_text(state: ReplViewState) -> FormattedText:
    blocks = _filter_reasoning_blocks_for_screen(
        _blocks_with_pending_echo(state),
        screen_mode=state.screen_mode,
    )
    if not blocks:
        fragments: list[tuple[str, str]] = []
        for index, line in enumerate(_empty_transcript_lines(state)):
            if index > 0:
                fragments.append(("", "\n"))
            fragments.extend(_line_to_fragments(line))
        return FormattedText(fragments)

    fragments = _flatten_blocks(
        blocks,
        screen_mode=state.screen_mode,
        selected_index=state.message_actions_block_index,
        expanded_index=(
            state.message_actions_block_index
            if state.message_actions_expanded
            else None
        ),
        show_display_meta=state.screen_mode == "transcript",
    )
    return FormattedText(
        _highlight_search_fragments(
            fragments,
            query=state.search.query,
            current_index=state.search.current_index,
        )
    )


def render_prompt_logo_formatted_text(state: ReplViewState) -> FormattedText:
    if not _show_prompt_logo_header(state, viewer_block=None):
        return FormattedText([])
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(EmptyTranscriptFormatter.render_lines(state)):
        if index > 0:
            fragments.append(("", "\n"))
        fragments.extend(_line_to_fragments(line))
    return FormattedText(fragments)


def render_transcript_with_cursor(state: ReplViewState) -> tuple[str, int]:
    blocks = _filter_reasoning_blocks_for_screen(
        _blocks_with_pending_echo(state),
        screen_mode=state.screen_mode,
    )
    body = _flatten_blocks_text(
        blocks,
        screen_mode=state.screen_mode,
        expanded_index=(
            state.message_actions_block_index
            if state.message_actions_expanded
            else None
        ),
    )
    if body:
        return _highlight_search_match(
            body,
            query=state.search.query,
            current_index=state.search.current_index,
        )
    return ("\n".join(line.plain_text for line in _empty_transcript_lines(state)), 0)


class BusyTranscriptFormatter:
    _FALLBACK_MESSAGE = "Responding…"
    _GENERIC_ACTIVITY_LABELS = frozenset({"busy", "idle", "default", "processing", "responding"})

    @staticmethod
    def _message(state: ReplViewState) -> str:
        current_task = BusyTranscriptFormatter._current_session_task(state)
        if current_task is not None:
            task_message = current_task.active_form or current_task.subject
            if task_message.strip():
                return BusyTranscriptFormatter._ensure_ellipsis(task_message)
        label = (state.status_label or "").strip()
        if label and label.lower() not in BusyTranscriptFormatter._GENERIC_ACTIVITY_LABELS:
            return BusyTranscriptFormatter._ensure_ellipsis(BusyTranscriptFormatter._humanize(label))
        return BusyTranscriptFormatter._ensure_ellipsis(
            spinner_verb_for_started_at(state.busy_started_at)
        )

    @staticmethod
    def _current_session_task(state: ReplViewState):
        for item in state.session_tasks:
            if item.status == "in_progress":
                return item
        return None

    @staticmethod
    def _detail(state: ReplViewState, *, message: str) -> str:
        del state
        del message
        return ""

    @staticmethod
    def _ensure_ellipsis(text: str) -> str:
        normalized = BusyTranscriptFormatter._normalize(text)
        if not normalized:
            return BusyTranscriptFormatter._FALLBACK_MESSAGE
        trimmed = normalized.rstrip(".")
        if trimmed.endswith("…"):
            return trimmed
        return f"{trimmed}…"

    @staticmethod
    def _normalize(text: str) -> str:
        return " ".join(text.split()).strip()

    @staticmethod
    def _humanize(label: str) -> str:
        return label.replace("_", " ").replace("-", " ").strip().title()


class BusySpinnerAnimationFormatter:
    _GLIMMER_PADDING = 10
    _GLIMMER_WINDOW_RADIUS = 1
    _RESPONDING_GLYPH_STEP_SECONDS = 0.05

    @staticmethod
    def message_fragments(
            message: str,
            *,
            base_style: str = "class:transcript.spinner.text",
            shimmer_style: str = "class:transcript.spinner.text.shimmer",
            now: float | None = None,
    ) -> list[tuple[str, str]]:
        normalized = BusyTranscriptFormatter._normalize(message)
        if not normalized:
            return []

        message_width = get_cwidth(normalized)
        if message_width <= 0:
            return [(base_style, normalized)]

        current = time.monotonic() if now is None else now
        cycle_length = message_width + (BusySpinnerAnimationFormatter._GLIMMER_PADDING * 2)
        cycle_position = int(current / BusySpinnerAnimationFormatter._RESPONDING_GLYPH_STEP_SECONDS)
        glimmer_index = (
            cycle_position % cycle_length
        ) - BusySpinnerAnimationFormatter._GLIMMER_PADDING
        shimmer_start = glimmer_index - BusySpinnerAnimationFormatter._GLIMMER_WINDOW_RADIUS
        shimmer_end = glimmer_index + BusySpinnerAnimationFormatter._GLIMMER_WINDOW_RADIUS
        if shimmer_start >= message_width or shimmer_end < 0:
            return [(base_style, normalized)]

        clamped_start = max(shimmer_start, 0)
        column = 0
        before = ""
        shimmer = ""
        after = ""
        for character in normalized:
            char_width = max(get_cwidth(character), 0)
            next_column = column + char_width
            if next_column <= clamped_start:
                before += character
            elif column > shimmer_end:
                after += character
            else:
                shimmer += character
            column = next_column

        fragments: list[tuple[str, str]] = []
        if before:
            fragments.append((base_style, before))
        if shimmer:
            fragments.append((shimmer_style, shimmer))
        if after:
            fragments.append((base_style, after))
        return fragments or [(base_style, normalized)]

    @staticmethod
    def elapsed_text(
            started_at: float | None,
            *,
            now: float | None = None,
    ) -> str:
        if started_at is None:
            return "0s"
        current = time.monotonic() if now is None else now
        elapsed = max(current - started_at, 0.0)
        return format_activity_duration(elapsed)


class ViewerIntroFormatter:
    _RUNTIME_LABEL = "Opus 4.6 with high effort · API Usage Billing"
    _LOGO_GAP = 3
    _CONDENSED_CLAWD_ROWS: tuple[tuple[tuple[str, str], ...], ...] = (
        (
            (" ▐▛", "class:transcript.empty.logo"),
            ("███", "class:transcript.empty.logo.fill"),
            ("▜▌", "class:transcript.empty.logo"),
        ),
        (
            ("▝▜", "class:transcript.empty.logo"),
            ("█████", "class:transcript.empty.logo.fill"),
            ("▛▘", "class:transcript.empty.logo"),
        ),
        (
            ("  ▘▘ ▝▝  ", "class:transcript.empty.logo.body"),
        ),
    )

    @staticmethod
    def lines(state: ReplViewState) -> list[TranscriptLine]:
        lines: list[TranscriptLine] = []
        info_rows = [
            ViewerIntroFormatter._brand_chunks(state),
            ViewerIntroFormatter._runtime_chunks(),
            ViewerIntroFormatter._cwd_chunks(),
        ]
        for index, info_chunks in enumerate(info_rows):
            lines.append(ViewerIntroFormatter._logo_info_line(index, info_chunks))
        lines.append(TranscriptLine(chunks=(TranscriptChunk("", "class:transcript.team.summary"),)))
        return lines

    @staticmethod
    def _brand_chunks(state: ReplViewState) -> tuple[TranscriptChunk, ...]:
        brand = state.title.strip() or "We0 TUI"
        version = EmptyTranscriptFormatter._project_version()
        return (
            TranscriptChunk(brand, "class:transcript.empty.brand"),
            TranscriptChunk(" ", "class:transcript.empty.brand"),
            TranscriptChunk(f"v{version}", "class:transcript.empty.version"),
        )

    @staticmethod
    def _runtime_chunks() -> tuple[TranscriptChunk, ...]:
        return (
            TranscriptChunk(ViewerIntroFormatter._RUNTIME_LABEL, "class:transcript.empty.meta"),
        )

    @staticmethod
    def _cwd_chunks() -> tuple[TranscriptChunk, ...]:
        return (
            TranscriptChunk(
                EmptyTranscriptFormatter._display_path(
                    Path.cwd().as_posix(),
                    width=max(shutil.get_terminal_size((120, 40)).columns - 6, 20),
                ),
                "class:transcript.empty.meta",
            ),
        )

    @staticmethod
    def _logo_info_line(
            index: int,
            info_chunks: tuple[TranscriptChunk, ...],
    ) -> TranscriptLine:
        logo_chunks = ViewerIntroFormatter._logo_chunks(index)
        if not logo_chunks:
            return TranscriptLine(chunks=info_chunks)
        gap = (TranscriptChunk(" " * ViewerIntroFormatter._LOGO_GAP, "class:transcript.empty"),)
        return TranscriptLine(chunks=(*logo_chunks, *gap, *info_chunks))

    @staticmethod
    def _logo_chunks(index: int) -> tuple[TranscriptChunk, ...]:
        if index >= len(ViewerIntroFormatter._CONDENSED_CLAWD_ROWS):
            return ()
        return tuple(
            TranscriptChunk(text, style)
            for text, style in ViewerIntroFormatter._CONDENSED_CLAWD_ROWS[index]
        )


def _blocks_with_pending_echo(
        state: ReplViewState,
        *,
        include_intro: bool = True,
        include_viewer: bool = True,
) -> list[TranscriptBlock]:
    blocks = list(state.transcript_blocks)
    if not blocks and state.transcript.strip():
        blocks.append(_fallback_raw_block(state.transcript))
    viewer_block = _viewer_header_block(state) if include_viewer else None
    if (
        viewer_block is not None
        and _viewer_header_moves_to_logo(state)
        and state.show_transcript_intro
    ):
        viewer_block = None
    if viewer_block is not None:
        blocks = [viewer_block, *blocks]
    viewer_intro_block = _viewer_intro_block(state) if include_viewer else None
    if viewer_intro_block is not None:
        insert_at = 1 if viewer_block is not None else 0
        blocks = [*blocks[:insert_at], viewer_intro_block, *blocks[insert_at:]]
    if (
        include_intro
        and _show_prompt_logo_header(state, viewer_block=viewer_block)
        and state.screen_mode == "prompt"
    ):
        intro_block = TranscriptBlock(kind="intro", lines=tuple(EmptyTranscriptFormatter.render_lines(state)))
        blocks = [intro_block, *blocks]
    return blocks


def _filter_reasoning_blocks_for_screen(
        blocks: list[TranscriptBlock],
        *,
        screen_mode: str,
) -> list[TranscriptBlock]:
    if screen_mode != "transcript":
        return blocks
    latest_reasoning_index = _latest_reasoning_block_index(blocks)
    return [
        block
        for index, block in enumerate(blocks)
        if block.kind != "reasoning" or latest_reasoning_index == index
    ]


def _latest_reasoning_block_index(blocks: list[TranscriptBlock]) -> int | None:
    for index in range(len(blocks) - 1, -1, -1):
        block = blocks[index]
        if block.kind == "reasoning":
            return index
        if block.source_role == "user" and block.kind == "content":
            return None
    return None


def _show_prompt_logo_header(
        state: ReplViewState,
        *,
        viewer_block: TranscriptBlock | None,
) -> bool:
    del viewer_block
    if not state.show_transcript_intro or state.screen_mode != "prompt":
        return False
    if state.sidebar.viewer_active:
        return _viewer_header_moves_to_logo(state)
    return True


def _viewer_header_moves_to_logo(state: ReplViewState) -> bool:
    item = _viewed_task_item(state)
    if item is None or item.kind != "agent":
        return False
    if TaskSidebarFormatter._is_synthetic_leader(item):
        return False
    return True


def _fallback_raw_block(text: str) -> TranscriptBlock:
    lines = tuple(
        TranscriptLine(chunks=(TranscriptChunk(line, "class:transcript.raw"),))
        for line in text.splitlines()
    )
    return TranscriptBlock(kind="content", lines=lines)


def _pending_echo_already_materialized(
        blocks: list[TranscriptBlock],
        *,
        pending_text: str,
) -> bool:
    normalized_pending = pending_text.strip()
    if not normalized_pending:
        return False
    for block in reversed(blocks):
        if block.source_role != "user":
            continue
        prompt_preview = block.prompt_preview.strip()
        if prompt_preview:
            return prompt_preview == normalized_pending
        plain_text = TranscriptBlockBuilder.flatten_text([block]).strip()
        if not plain_text:
            return False
        if plain_text.startswith("❯ "):
            plain_text = plain_text[2:].strip()
        return plain_text == normalized_pending
    return False


def _viewed_task_item(state: ReplViewState):
    snapshot = state.sidebar.task_snapshot
    if snapshot is None or not state.sidebar.viewer_active:
        return None
    viewed_session_id = state.sidebar.viewed_transcript_session_id.strip()
    if viewed_session_id:
        for item in snapshot.items:
            if item.session_id.strip() == viewed_session_id:
                return item
    return TaskSidebarFormatter.viewed_item_for_index(
        snapshot,
        index=state.sidebar.viewed_index,
        limit=state.sidebar.item_limit,
    )


def _viewer_header_block(state: ReplViewState) -> TranscriptBlock | None:
    item = _viewed_task_item(state)
    if item is None:
        return None
    lines: list[TranscriptLine] = [_viewer_header_line(item)]
    if _viewer_item_is_teammate(item):
        return TranscriptBlock(kind="viewer_header", lines=tuple(lines))
    for prompt_line in _DETAIL_READER.read_agent_prompt_lines(item):
        normalized = prompt_line.strip()
        if not normalized:
            continue
        lines.append(
            TranscriptLine(
                chunks=(TranscriptChunk(normalized, "class:transcript.team.summary"),)
            )
        )
    return TranscriptBlock(kind="viewer_header", lines=tuple(lines))


def _viewer_header_line(item: TaskItem) -> TranscriptLine:
    owner = _viewer_owner_label(item)
    header_chunks = [TranscriptChunk("Viewing ", "class:transcript.team.label")]
    if owner:
        header_chunks.append(
            TranscriptChunk(f"@{owner}", _viewer_owner_style(item))
        )
    else:
        header_chunks.append(TranscriptChunk("task", "class:transcript.team.label"))
    header_chunks.append(
        TranscriptChunk(" · esc to return", "class:transcript.team.summary")
    )
    return TranscriptLine(chunks=tuple(header_chunks))


def _viewer_intro_block(state: ReplViewState) -> TranscriptBlock | None:
    del state
    return None


def _viewer_owner_label(item: TaskItem) -> str:
    owner = item.owner_name.strip()
    if owner:
        return owner
    return item.team_name.strip()


def _viewer_owner_style(item: TaskItem) -> str:
    base_style = "class:transcript.team.owner"
    color = _viewer_teammate_color(item)
    if not color:
        return base_style
    return f"{base_style} fg:{color}"


def _viewer_teammate_color(item: TaskItem) -> str:
    session_id = item.session_id.strip()
    if session_id:
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is not None and (teammate.color or "").strip():
            return resolve_teammate_color((teammate.color or "").strip())
    team_name = item.team_name.strip()
    owner_name = item.owner_name.strip().lstrip("@")
    if team_name and owner_name:
        teammate = teammate_manager.get_by_name(team_name, owner_name)
        if teammate is not None and (teammate.color or "").strip():
            return resolve_teammate_color((teammate.color or "").strip())
    if _viewer_item_is_teammate(item):
        return resolve_teammate_color("cyan")
    return ""


def _viewer_item_is_teammate(item: TaskItem) -> bool:
    if item.agent_type == "teammate":
        return True
    session_id = item.session_id.strip()
    if session_id and teammate_manager.get_teammate(session_id) is not None:
        return True
    team_name = item.team_name.strip()
    owner_name = item.owner_name.strip().lstrip("@")
    if not team_name or not owner_name:
        return False
    return teammate_manager.get_by_name(team_name, owner_name) is not None


def _empty_transcript_lines(state: ReplViewState) -> list[TranscriptLine]:
    if not _show_prompt_logo_header(state, viewer_block=None):
        return []
    return EmptyTranscriptFormatter.render_lines(state)


class EmptyTranscriptFormatter:
    _DEFAULT_VERSION = "0.1.0"
    _LOGO_LINES: tuple[str, ...] = _trim_common_logo_indent(DEFAULT_LOGO_LINES)
    _LOGO_WIDTH = max((get_cwidth(line) for line in _LOGO_LINES), default=0)
    _TEXT_GAP = 3
    _CARD_HORIZONTAL_PADDING = 0
    _TOP_MARGIN_LINES = 1
    _INFO_LAYOUT_MIN_WIDTH = 60

    @staticmethod
    def render_lines(state: ReplViewState) -> list[TranscriptLine]:
        info_rows = [
            chunks
            for chunks in [
                EmptyTranscriptFormatter._brand_chunks(state),
                *EmptyTranscriptFormatter._model_chunks(state),
                EmptyTranscriptFormatter._log_chunks(state),
            ]
            if chunks
        ]
        if _viewer_header_moves_to_logo(state):
            item = _viewed_task_item(state)
            if item is not None:
                info_rows.append(_viewer_header_line(item).chunks)
        available_inner_width = max(EmptyTranscriptFormatter._available_inner_width(state), 1)
        if not EmptyTranscriptFormatter._logo_fits(available_inner_width=available_inner_width):
            return []
        inner_width = EmptyTranscriptFormatter._full_inner_width(info_rows)
        if info_rows and available_inner_width <= max(
            inner_width,
            EmptyTranscriptFormatter._INFO_LAYOUT_MIN_WIDTH,
        ):
            return EmptyTranscriptFormatter._render_logo_only_lines()
        row_count = max(len(info_rows), len(EmptyTranscriptFormatter._LOGO_LINES))
        lines: list[TranscriptLine] = [TranscriptLine(chunks=()) for _ in range(EmptyTranscriptFormatter._TOP_MARGIN_LINES)]
        for index in range(row_count):
            info_chunks = info_rows[index] if index < len(info_rows) else ()
            logo_chunks = EmptyTranscriptFormatter._logo_chunks(index)
            lines.append(
                TranscriptLine(
                    chunks=(
                        TranscriptChunk(" " * EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING, "class:transcript.empty"),
                        *logo_chunks,
                        TranscriptChunk(" " * EmptyTranscriptFormatter._TEXT_GAP, "class:transcript.empty"),
                        *info_chunks,
                        TranscriptChunk(
                            " " * EmptyTranscriptFormatter._trailing_space_count(
                                inner_width=inner_width,
                                logo_chunks=logo_chunks,
                                info_chunks=info_chunks,
                            ),
                            "class:transcript.empty",
                        ),
                        TranscriptChunk(" " * EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING, "class:transcript.empty"),
                    )
                )
            )
        return lines

    @staticmethod
    def _render_logo_only_lines() -> list[TranscriptLine]:
        inner_width = EmptyTranscriptFormatter._logo_only_inner_width()
        lines: list[TranscriptLine] = [TranscriptLine(chunks=()) for _ in range(EmptyTranscriptFormatter._TOP_MARGIN_LINES)]
        for logo_line in EmptyTranscriptFormatter._LOGO_LINES:
            logo_width = get_cwidth(logo_line)
            right_padding = max(inner_width - logo_width, 0)
            lines.append(
                TranscriptLine(chunks=(
                    TranscriptChunk(logo_line, "class:transcript.empty.logo"),
                    TranscriptChunk(" " * right_padding, "class:transcript.empty"),
                ))
            )
        return lines

    @staticmethod
    def _logo_only_inner_width() -> int:
        return (
            EmptyTranscriptFormatter._LOGO_WIDTH
            + (EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING * 2)
        )

    @staticmethod
    def _logo_fits(*, available_inner_width: int) -> bool:
        return EmptyTranscriptFormatter._logo_only_inner_width() <= available_inner_width

    @staticmethod
    def _available_columns(state: ReplViewState) -> int:
        if state.transcript_render_width > 0:
            return state.transcript_render_width
        return shutil.get_terminal_size((120, 40)).columns

    @staticmethod
    def _available_inner_width(state: ReplViewState) -> int:
        return max(EmptyTranscriptFormatter._available_columns(state), 0)

    @staticmethod
    def _brand_chunks(state: ReplViewState) -> tuple[TranscriptChunk, ...]:
        brand = state.title.strip() or "We0 TUI"
        version = EmptyTranscriptFormatter._project_version()
        return (
            TranscriptChunk(brand, "class:transcript.empty.brand"),
            TranscriptChunk(" ", "class:transcript.empty.brand"),
            TranscriptChunk(f"v{version}", "class:transcript.empty.version"),
        )

    @staticmethod
    def _model_chunks(state: ReplViewState) -> list[tuple[TranscriptChunk, ...]]:
        model_label = state.model_label or "No model selected"
        return [
            (TranscriptChunk(model_label, "class:transcript.empty.meta"),),
            EmptyTranscriptFormatter._cwd_chunks(state),
        ]

    @staticmethod
    def _cwd_chunks(state: ReplViewState) -> tuple[TranscriptChunk, ...]:
        return (
            TranscriptChunk(
                EmptyTranscriptFormatter._display_path(
                    Path.cwd().as_posix(),
                    width=max(EmptyTranscriptFormatter._available_columns(state), 1),
                ),
                "class:transcript.empty.meta",
            ),
        )

    @staticmethod
    def _log_chunks(state: ReplViewState) -> tuple[TranscriptChunk, ...]:
        path = state.log_path.strip()
        if not path:
            return ()
        return (
            TranscriptChunk(
                "Log",
                "class:transcript.empty.meta",
            ),
            TranscriptChunk(": ", "class:transcript.empty.meta"),
            TranscriptChunk(
                EmptyTranscriptFormatter._display_path(
                    path,
                    width=max(EmptyTranscriptFormatter._available_columns(state), 1),
                ),
                "class:transcript.empty.meta",
            ),
        )

    @staticmethod
    def _logo_chunks(index: int) -> tuple[TranscriptChunk, ...]:
        if index < len(EmptyTranscriptFormatter._LOGO_LINES):
            line = EmptyTranscriptFormatter._LOGO_LINES[index]
            trailing = max(EmptyTranscriptFormatter._LOGO_WIDTH - get_cwidth(line), 0)
            return (
                TranscriptChunk(line, "class:transcript.empty.logo"),
                TranscriptChunk(" " * trailing, "class:transcript.empty"),
            )
        return (TranscriptChunk(" " * EmptyTranscriptFormatter._LOGO_WIDTH, "class:transcript.empty"),)

    @staticmethod
    def _full_inner_width(info_rows: list[tuple[TranscriptChunk, ...]]) -> int:
        return (
            EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING
            + EmptyTranscriptFormatter._LOGO_WIDTH
            + EmptyTranscriptFormatter._TEXT_GAP
            + max(
                (EmptyTranscriptFormatter._chunks_width(chunks) for chunks in info_rows),
                default=0,
            )
            + EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING
        )

    @staticmethod
    def _chunks_width(chunks: tuple[TranscriptChunk, ...]) -> int:
        return sum(get_cwidth(chunk.text) for chunk in chunks)

    @staticmethod
    def _trailing_space_count(
            *,
            inner_width: int,
            logo_chunks: tuple[TranscriptChunk, ...],
            info_chunks: tuple[TranscriptChunk, ...],
    ) -> int:
        used = (
            EmptyTranscriptFormatter._CARD_HORIZONTAL_PADDING
            + EmptyTranscriptFormatter._chunks_width(logo_chunks)
            + EmptyTranscriptFormatter._TEXT_GAP
            + EmptyTranscriptFormatter._chunks_width(info_chunks)
        )
        return max(inner_width - used, 0)

    @staticmethod
    def _truncate_text(text: str, *, width: int) -> str:
        clean_text = text.strip()
        if width <= 0:
            return ""
        if get_cwidth(clean_text) <= width:
            return clean_text
        if width == 1:
            return "…"
        result = ""
        consumed = 0
        for character in clean_text:
            char_width = get_cwidth(character)
            if consumed + char_width >= width:
                break
            result += character
            consumed += char_width
        return f"{result}…"

    @staticmethod
    def _display_path(path: str, *, width: int) -> str:
        normalized = EmptyTranscriptFormatter._collapse_home(path.strip())
        return EmptyTranscriptFormatter._truncate_path(normalized, width=width)

    @staticmethod
    def _collapse_home(path: str) -> str:
        home = Path.home().as_posix().rstrip("/")
        if not home:
            return path
        if path == home:
            return "~"
        if path.startswith(f"{home}/"):
            return f"~{path[len(home):]}"
        return path

    @staticmethod
    def _truncate_path(path: str, *, width: int) -> str:
        if get_cwidth(path) <= width:
            return path
        separator = "/"
        ellipsis = "…"
        parts = path.split(separator)
        first = parts[0]
        last = parts[-1] if parts[-1] else separator
        if first:
            candidate = f"{first}{separator}{ellipsis}{separator}{last}"
        else:
            candidate = f"{separator}{ellipsis}{separator}{last}"
        if get_cwidth(candidate) <= width:
            return candidate
        suffix_width = max(width - get_cwidth(ellipsis) - 1, 1)
        truncated_suffix = EmptyTranscriptFormatter._truncate_text(last, width=suffix_width)
        return f"{ellipsis}{separator}{truncated_suffix}"

    @staticmethod
    def _project_version() -> str:
        try:
            return importlib.metadata.version("agent-loop")
        except importlib.metadata.PackageNotFoundError:
            return EmptyTranscriptFormatter._DEFAULT_VERSION


class TranscriptChromeFormatter:
    _SCROLL_HEADROOM = 3
    _STICKY_PROMPT_TEXT_CAP = 500

    @staticmethod
    def sticky_prompt_text(prompt_text: str, *, max_content_width: int | None = None) -> str:
        text = prompt_text.strip()
        if not text:
            return ""
        if max_content_width is not None:
            text = TranscriptChromeFormatter._truncate_to_width(text, width=max_content_width)
        return f"❯ {text}"

    @staticmethod
    def sticky_prompt_formatted_text(
            prompt_text: str,
            click_handler: MouseHandler,
            *,
            max_content_width: int | None = None,
    ) -> FormattedText:
        content = prompt_text.strip()
        if not content:
            return FormattedText([])
        if max_content_width is not None:
            content = TranscriptChromeFormatter._truncate_to_width(
                content,
                width=max_content_width,
            )
        return FormattedText([
            ("class:transcript.sticky_prompt.pointer", "❯ ", click_handler),
            ("class:transcript.sticky_prompt.text", content, click_handler),
        ])

    @staticmethod
    def jump_notice_text(unseen_message_count: int) -> str:
        if unseen_message_count > 0:
            noun = "message" if unseen_message_count == 1 else "messages"
            return f"{unseen_message_count} new {noun}"
        return "Jump to bottom"

    @staticmethod
    def jump_notice_formatted_text(
            text: str,
            click_handler: MouseHandler,
            *,
            max_text_width: int | None = None,
    ) -> FormattedText:
        if not text:
            return FormattedText([])
        if max_text_width is not None:
            text = TranscriptChromeFormatter._truncate_to_width(text, width=max_text_width)
        return FormattedText([
            ("class:transcript.jump_pill", f" {text} ↓ ", click_handler)
        ])

    @staticmethod
    def sticky_prompt_preview(
            *,
            blocks: list[TranscriptBlock],
            pending_user_echo: str,
            anchor_index: int | None,
    ) -> str:
        pending = pending_user_echo.strip()
        if pending:
            return TranscriptChromeFormatter._truncate_prompt_preview(pending)
        visible_blocks = blocks[:anchor_index] if anchor_index is not None else blocks
        for block in reversed(visible_blocks):
            prompt_preview = block.prompt_preview.strip()
            if prompt_preview:
                return TranscriptChromeFormatter._truncate_prompt_preview(prompt_preview)
            for line in block.lines:
                plain_text = line.plain_text.strip()
                if plain_text.startswith("❯ ") or plain_text.startswith("› "):
                    candidate = plain_text[2:].strip()
                    if candidate:
                        return TranscriptChromeFormatter._truncate_prompt_preview(candidate)
        return ""

    @staticmethod
    def sticky_prompt_target_block_index(
            *,
            blocks: list[TranscriptBlock],
            anchor_index: int | None,
    ) -> int | None:
        visible_blocks = blocks[:anchor_index] if anchor_index is not None else blocks
        for index in range(len(visible_blocks) - 1, -1, -1):
            if TranscriptChromeFormatter._block_contains_user_prompt(visible_blocks[index]):
                return index
        return None

    @staticmethod
    def scroll_line_for_block_index(
            blocks: list[TranscriptBlock],
            target_index: int,
    ) -> int:
        offset = 0
        previous_block: TranscriptBlock | None = None
        for index, block in enumerate(blocks):
            if index == target_index:
                return offset
            if previous_block is not None:
                offset += TranscriptBlockBuilder.block_gap_lines(previous_block, block)
            offset += len(block.lines)
            previous_block = block
        return offset

    @staticmethod
    def scroll_target_for_block_index(
            blocks: list[TranscriptBlock],
            target_index: int,
    ) -> int:
        return max(
            TranscriptChromeFormatter.scroll_line_for_block_index(blocks, target_index)
            - TranscriptChromeFormatter._SCROLL_HEADROOM,
            0,
        )

    @staticmethod
    def _block_contains_user_prompt(block: TranscriptBlock) -> bool:
        if block.prompt_preview.strip():
            return True
        for line in block.lines:
            plain_text = line.plain_text.strip()
            if plain_text.startswith("❯ ") or plain_text.startswith("› "):
                return True
        return False

    @staticmethod
    def _truncate_prompt_preview(text: str, *, limit: int = 120) -> str:
        normalized = TranscriptChromeFormatter._normalize_sticky_prompt_preview(text)
        return TranscriptChromeFormatter._truncate_to_width(normalized, width=limit)

    @staticmethod
    def _normalize_sticky_prompt_preview(text: str) -> str:
        trimmed = text.lstrip()
        if not trimmed:
            return ""
        paragraph_break = re.search(r"\n\s*\n", trimmed)
        collapsed = trimmed if paragraph_break is None else trimmed[:paragraph_break.start()]
        collapsed = " ".join(collapsed.split()).strip()
        if not collapsed:
            return ""
        return collapsed[: TranscriptChromeFormatter._STICKY_PROMPT_TEXT_CAP]

    @staticmethod
    def _truncate_to_width(text: str, *, width: int) -> str:
        if width <= 0:
            return ""
        if get_cwidth(text) <= width:
            return text
        if width == 1:
            return "…"
        result = ""
        consumed = 0
        for character in text:
            char_width = get_cwidth(character)
            if consumed + char_width >= width:
                break
            result += character
            consumed += char_width
        return f"{result}…"


def _unseen_insert_index(state: ReplViewState, blocks: list[TranscriptBlock]) -> int:
    anchor_message_id = state.transcript_unseen_anchor_message_id.strip()
    if anchor_message_id:
        for index, block in enumerate(blocks):
            if block.source_message_id == anchor_message_id:
                return index
    anchor_index = state.transcript_unseen_block_index
    if anchor_index is None:
        return len(blocks)
    return max(0, min(anchor_index, len(blocks)))


def _effective_unseen_message_count(state: ReplViewState, blocks: list[TranscriptBlock]) -> int:
    if state.transcript_unseen_message_count > 0:
        return state.transcript_unseen_message_count
    if _has_unseen_content(state, blocks):
        return 1
    return 0


def _has_unseen_content(state: ReplViewState, blocks: list[TranscriptBlock]) -> bool:
    anchor_message_id = state.transcript_unseen_anchor_message_id.strip()
    if anchor_message_id:
        return any(block.source_message_id == anchor_message_id for block in blocks)
    anchor_index = state.transcript_unseen_block_index
    return anchor_index is not None and anchor_index < len(blocks)


def _flatten_blocks(
        blocks: list[TranscriptBlock],
        *,
        screen_mode: str = "prompt",
        selected_index: int | None = None,
        expanded_index: int | None = None,
        show_display_meta: bool = True,
) -> list[tuple[str, str]]:
    fragments: list[tuple[str, str]] = []
    previous_block: TranscriptBlock | None = None
    for block_index, block in enumerate(blocks):
        expanded_style = (
            "class:transcript.message_actions.expanded"
            if expanded_index is not None and expanded_index == block_index
            else ""
        )
        extra_style = expanded_style
        if selected_index is not None and selected_index == block_index:
            extra_style = _join_styles(expanded_style, "class:transcript.message_actions.selected")
        if previous_block is not None:
            fragments.append(("", "\n"))
            for _ in range(TranscriptBlockBuilder.block_gap_lines(previous_block, block)):
                fragments.append(("", "\n"))
        if show_display_meta and block.display_meta.strip():
            fragments.extend(
                _meta_line_fragments(
                    block.display_meta.strip(),
                    extra_style=extra_style,
                )
            )
            if block.lines:
                fragments.append(("", "\n"))
        display_lines = _display_lines_for_block(
            block,
            screen_mode=screen_mode,
            expanded=expanded_index is not None and expanded_index == block_index,
        )
        for line_index, line in enumerate(display_lines):
            if line_index > 0:
                fragments.append(("", "\n"))
            fragments.extend(_line_to_fragments(line, extra_style=extra_style))
        previous_block = block
    return fragments


def _flatten_blocks_text(
        blocks: list[TranscriptBlock],
        *,
        screen_mode: str = "prompt",
        expanded_index: int | None = None,
) -> str:
    if not blocks:
        return ""

    rendered: list[str] = []
    previous_block: TranscriptBlock | None = None
    for block_index, block in enumerate(blocks):
        if previous_block is not None:
            rendered.extend([""] * TranscriptBlockBuilder.block_gap_lines(previous_block, block))
        rendered.extend(
            line.plain_text
            for line in _display_lines_for_block(
                block,
                screen_mode=screen_mode,
                expanded=expanded_index is not None and expanded_index == block_index,
            )
        )
        previous_block = block
    return "\n".join(rendered).rstrip()


def _display_lines_for_block(
        block: TranscriptBlock,
        *,
        screen_mode: str,
        expanded: bool,
) -> tuple[TranscriptLine, ...]:
    lines: tuple[TranscriptLine, ...]
    if expanded and block.expanded_lines:
        lines = block.expanded_lines
    elif screen_mode != "transcript" and block.kind == "reasoning" and block.lines:
        lines = (block.lines[0],)
    else:
        lines = block.lines
    return tuple(_materialize_dynamic_line(line) for line in lines)


def _materialize_dynamic_line(line: TranscriptLine) -> TranscriptLine:
    updated_chunks: list[TranscriptChunk] = []
    changed = False
    for chunk in line.chunks:
        if chunk.style in _RUNNING_TOOL_PREFIX_STYLES:
            next_text = _running_tool_prefix_text()
            if chunk.text != next_text:
                changed = True
            updated_chunks.append(TranscriptChunk(next_text, chunk.style))
            continue
        updated_chunks.append(chunk)
    if not changed:
        return line
    return TranscriptLine(chunks=tuple(updated_chunks))


def _running_tool_prefix_text(*, now: float | None = None) -> str:
    current = time.monotonic() if now is None else now
    phase = int(current / _RUNNING_TOOL_PREFIX_BLINK_INTERVAL_SECONDS) % 2
    return "⏺ " if phase == 0 else "  "


def _line_to_fragments(
        line: TranscriptLine,
        extra_style: str = "",
) -> list[tuple[str, str]]:
    fragments: list[tuple[str, str]] = [
        ("class:transcript.gutter", _TRANSCRIPT_LEFT_PADDING),
        *[
            (_join_styles(chunk.style, extra_style), chunk.text)
            for chunk in line.chunks
        ],
    ]
    fill_style = _line_fill_style(line, extra_style=extra_style)
    if fill_style:
        available_width = max(
            shutil.get_terminal_size((120, 40)).columns - get_cwidth(_TRANSCRIPT_LEFT_PADDING),
            0,
        )
        content_width = sum(get_cwidth(chunk.text) for chunk in line.chunks)
        padding_width = max(available_width - content_width, 0)
        if padding_width > 0:
            fragments.append((fill_style, " " * padding_width))
    return fragments


def _line_fill_style(
        line: TranscriptLine,
        *,
        extra_style: str = "",
) -> str:
    for chunk in reversed(line.chunks):
        style = chunk.style
        if style.startswith("class:transcript.user."):
            return _join_styles("class:transcript.user.text", extra_style)
        if style.startswith("class:transcript.image."):
            return ""
        if style.startswith("class:transcript.output."):
            return ""
        if style.startswith("class:transcript.bash_input."):
            return _join_styles("class:transcript.bash_input.text", extra_style)
    return ""


def _meta_line_fragments(
        text: str,
        *,
        extra_style: str = "",
) -> list[tuple[str, str]]:
    style = _join_styles("class:transcript.assistant.meta_line", extra_style)
    available_width = max(
        shutil.get_terminal_size((120, 40)).columns - 4 - get_cwidth(_TRANSCRIPT_LEFT_PADDING),
        20,
    )
    content = TranscriptChromeFormatter._truncate_to_width(text, width=available_width)
    padding_width = max(available_width - get_cwidth(content), 0)
    if padding_width <= 0:
        return [("class:transcript.gutter", _TRANSCRIPT_LEFT_PADDING), (style, content)]
    return [
        ("class:transcript.gutter", _TRANSCRIPT_LEFT_PADDING),
        (style, (" " * padding_width) + content),
    ]


def _highlight_search_fragments(
        fragments: list[tuple[str, str]],
        *,
        query: str,
        current_index: int,
) -> list[tuple[str, str]]:
    needle = (query or "").strip()
    if not needle:
        return fragments

    plain_text = "".join(text for _style, text in fragments)
    positions = _find_positions(plain_text, needle)
    if not positions:
        return fragments

    selected = positions[min(max(current_index, 1), len(positions)) - 1]
    return _highlight_range(
        fragments,
        start=selected,
        end=selected + len(needle),
    )


def _highlight_range(
        fragments: list[tuple[str, str]],
        *,
        start: int,
        end: int,
) -> list[tuple[str, str]]:
    highlighted: list[tuple[str, str]] = []
    offset = 0
    for style, text in fragments:
        text_end = offset + len(text)
        if end <= offset or start >= text_end:
            highlighted.append((style, text))
            offset = text_end
            continue

        overlap_start = max(start, offset)
        overlap_end = min(end, text_end)
        before_count = overlap_start - offset
        middle_count = overlap_end - overlap_start
        after_count = text_end - overlap_end

        if before_count > 0:
            highlighted.append((style, text[:before_count]))

        middle_text = text[before_count:before_count + middle_count]
        highlighted.append((_join_styles(style, "class:transcript.search_match"), middle_text))

        if after_count > 0:
            highlighted.append((style, text[-after_count:]))

        offset = text_end
    return highlighted


def _join_styles(base: str, extra: str) -> str:
    if not base:
        return extra
    return f"{base} {extra}"


def _highlight_search_match(
        text: str,
        *,
        query: str,
        current_index: int,
) -> tuple[str, int]:
    needle = (query or "").strip()
    if not needle:
        return text, 0

    positions = _find_positions(text, needle)
    if not positions:
        return text, 0

    selected = positions[min(max(current_index, 1), len(positions)) - 1]
    end = selected + len(needle)
    rendered = text[:selected] + "«" + text[selected:end] + "»" + text[end:]
    return rendered, selected + 1


def _find_positions(text: str, query: str) -> list[int]:
    lowered_text = text.lower()
    lowered_query = query.lower()
    positions: list[int] = []
    start = 0
    while True:
        found = lowered_text.find(lowered_query, start)
        if found < 0:
            break
        positions.append(found)
        start = found + len(lowered_query)
    return positions
