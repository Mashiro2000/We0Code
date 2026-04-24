from __future__ import annotations

from dataclasses import dataclass
import shutil
import sys
from typing import Literal

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.core.session.status import SessionStatus
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.models import QueuedCommandPreview, ReplViewState
from we0_agent.tui.components.sidebar import TaskSidebarFormatter
from we0_agent.tui.tasks.models import TaskItem
from we0_agent.tui.teammate_colors import resolve_teammate_display_color
from we0_agent.tui.theme_tokens import resolve_teammate_color


@dataclass(slots=True, frozen=True)
class PromptFooterRow:
    left_fragments: tuple[tuple[str, str], ...]
    right_fragments: tuple[tuple[str, str], ...] = ()
    kind: Literal["main", "pills"] = "main"


def render_screen_header(
        *,
        title: str,
        meta: str = "",
        focus_label: str = "",
        status: str = "",
) -> FormattedText:
    return FormattedText([
        ("class:header.brand", f" {title} "),
        ("class:header.status", f"[{status}] " if status else ""),
        ("class:header.meta", meta),
        ("class:header.focus", f"  ·  focus:{focus_label}" if focus_label else ""),
    ])


def render_header_bar(state: ReplViewState) -> FormattedText:
    left = f" {state.title} "
    meta_parts = [part for part in [state.session_label, state.model_label] if part]
    right = "  ".join(meta_parts) if meta_parts else "No session"
    status = f"{state.spinner_frame} {state.status_label}" if state.busy else state.status_label
    return FormattedText([
        ("class:header.brand", left),
        ("class:header.status", f"[{status}] "),
        ("class:header.meta", right),
    ])


def render_search_bar(state: ReplViewState) -> FormattedText:
    if not state.search.open:
        return FormattedText([])

    suffix = ""
    if state.search.match_count > 0:
        suffix = f"  {state.search.current_index}/{state.search.match_count}"
    return FormattedText([
        ("class:search.label", " Search "),
        ("class:search.query", state.search.query or ""),
        ("class:search.meta", suffix),
    ])


def render_footer_bar(state: ReplViewState) -> FormattedText:
    row = PromptFooterFormatter.main_row(state)
    return FooterBarFormatter.render_row(
        left_fragments=list(row.left_fragments),
        right_fragments=list(row.right_fragments),
    )


def render_footer_pills_row(state: ReplViewState) -> FormattedText:
    row = PromptFooterFormatter.pills_row(state)
    if row is None:
        return FormattedText([])
    return FormattedText(list(row.left_fragments))


def footer_bar_has_pills_row(state: ReplViewState) -> bool:
    return PromptFooterFormatter.pills_row(state) is not None


def render_footer_bar_left(state: ReplViewState) -> FormattedText:
    row = PromptFooterFormatter.main_row(state)
    return FooterBarFormatter.render_fragments(
        fragments=list(row.left_fragments),
        reserved_width=footer_bar_right_width(state),
    )


def render_footer_bar_right(state: ReplViewState) -> FormattedText:
    row = PromptFooterFormatter.main_row(state)
    return FormattedText(list(row.right_fragments))


def footer_bar_has_right_section(state: ReplViewState) -> bool:
    return bool(PromptFooterFormatter.main_row(state).right_fragments)


def footer_bar_right_width(state: ReplViewState) -> int:
    right_fragments = list(PromptFooterFormatter.main_row(state).right_fragments)
    if not right_fragments:
        return 0
    return min(max(FooterBarFormatter._fragments_width(right_fragments), 8), 40)


def prompt_footer_row_count(state: ReplViewState) -> int:
    return len(PromptFooterFormatter.prompt_rows(state))


def render_prompt_footer_row_left(state: ReplViewState, row_index: int) -> FormattedText:
    row = PromptFooterFormatter.prompt_row(state, row_index)
    reserved_width = 0 if not row.right_fragments else prompt_footer_row_right_width(state, row_index)
    return FooterBarFormatter.render_fragments(
        fragments=list(row.left_fragments),
        reserved_width=reserved_width,
    )


def render_prompt_footer_row_right(state: ReplViewState, row_index: int) -> FormattedText:
    row = PromptFooterFormatter.prompt_row(state, row_index)
    return FormattedText(list(row.right_fragments))


def prompt_footer_row_has_right_section(state: ReplViewState, row_index: int) -> bool:
    return bool(PromptFooterFormatter.prompt_row(state, row_index).right_fragments)


def prompt_footer_row_right_width(state: ReplViewState, row_index: int) -> int:
    right_fragments = list(PromptFooterFormatter.prompt_row(state, row_index).right_fragments)
    if not right_fragments:
        return 0
    return min(max(FooterBarFormatter._fragments_width(right_fragments), 8), 40)


class PromptFooterFormatter:
    @staticmethod
    def prompt_rows(state: ReplViewState) -> tuple[PromptFooterRow, ...]:
        message_fragments = FooterContextFormatter.prompt_message_fragments(state)
        if message_fragments:
            return PromptFooterFormatter._with_right_fragments(
                (PromptFooterRow(tuple(message_fragments)),),
                state,
            )
        bash_mode_fragments = FooterContextFormatter.bash_mode_fragments(state)
        if bash_mode_fragments:
            return PromptFooterFormatter._with_right_fragments(
                (PromptFooterRow(tuple(bash_mode_fragments)),),
                state,
            )
        left_rows = PromptFooterFormatter._normalized_left_rows(state)
        return PromptFooterFormatter._with_right_fragments(left_rows, state)

    @staticmethod
    def _with_right_fragments(
            rows: tuple[PromptFooterRow, ...],
            state: ReplViewState,
    ) -> tuple[PromptFooterRow, ...]:
        right_fragments = tuple(PromptFooterRightSideFormatter.fragments(state))
        if not right_fragments:
            return rows
        if not rows:
            return (PromptFooterRow((), right_fragments=right_fragments),)
        rendered_rows: list[PromptFooterRow] = []
        for index, row in enumerate(rows):
            rendered_rows.append(PromptFooterRow(
                row.left_fragments,
                right_fragments=right_fragments if index == len(rows) - 1 else (),
                kind=row.kind,
            ))
        return tuple(rendered_rows)

    @staticmethod
    def prompt_row(state: ReplViewState, row_index: int) -> PromptFooterRow:
        rows = PromptFooterFormatter.prompt_rows(state)
        if not rows:
            return PromptFooterRow(())
        normalized_index = row_index
        if row_index < 0:
            normalized_index = len(rows) + row_index
        if normalized_index < 0 or normalized_index >= len(rows):
            return PromptFooterRow(())
        return rows[normalized_index]

    @staticmethod
    def rows(state: ReplViewState) -> tuple[PromptFooterRow, ...]:
        if state.search.open:
            return (PromptHistorySearchRowFormatter.row(state),)
        message_fragments = FooterContextFormatter.message_fragments(state)
        if message_fragments:
            return (PromptFooterRow(tuple(message_fragments)),)
        bash_mode_fragments = FooterContextFormatter.bash_mode_fragments(state)
        if bash_mode_fragments:
            return (PromptFooterRow(tuple(bash_mode_fragments)),)
        left_rows = PromptFooterFormatter._normalized_left_rows(state)
        if not left_rows:
            return (PromptFooterRow(()),)
        right_fragments = tuple(PromptFooterRightSideFormatter.fragments(state))
        if not right_fragments:
            return left_rows
        rows: list[PromptFooterRow] = []
        for index, row in enumerate(left_rows):
            rows.append(PromptFooterRow(
                row.left_fragments,
                right_fragments=right_fragments if index == len(left_rows) - 1 else (),
                kind=row.kind,
            ))
        return tuple(rows)

    @staticmethod
    def row(state: ReplViewState, row_index: int) -> PromptFooterRow:
        rows = PromptFooterFormatter.rows(state)
        if not rows:
            return PromptFooterRow(())
        normalized_index = row_index
        if row_index < 0:
            normalized_index = len(rows) + row_index
        if normalized_index < 0 or normalized_index >= len(rows):
            return PromptFooterRow(())
        return rows[normalized_index]

    @staticmethod
    def main_row(state: ReplViewState) -> PromptFooterRow:
        rows = PromptFooterFormatter.rows(state)
        for row in reversed(rows):
            if row.kind == "main":
                return row
        return rows[-1]

    @staticmethod
    def pills_row(state: ReplViewState) -> PromptFooterRow | None:
        for row in PromptFooterFormatter.rows(state):
            if row.kind == "pills":
                return row
        return None

    @staticmethod
    def _normalized_left_rows(state: ReplViewState) -> tuple[PromptFooterRow, ...]:
        return PromptFooterLeftSideFormatter.rows(state)

class PromptFooterLeftSideFormatter:
    @staticmethod
    def rows(state: ReplViewState) -> tuple[PromptFooterRow, ...]:
        mode_item = ModeIndicatorFormatter.leading_item(state)
        feature_items = FooterFeatureFormatter.items(state)
        context_items = FooterContextFormatter.byline_items(state, has_mode_item=bool(mode_item))
        task_item = BackgroundTaskStatusFormatter.inline_item(
            state,
            condensed=bool(mode_item) or bool(feature_items) or bool(context_items),
        )
        byline_fragments = PromptFooterBylineFormatter.join_items([
            mode_item,
            task_item,
            *feature_items,
            *context_items,
        ])
        pills_fragments = BackgroundTaskStatusFormatter.pills_row(state)
        stacked_task_owner = PromptFooterLeftSideFormatter._stack_task_owner(state)
        rows: list[PromptFooterRow] = []
        if pills_fragments:
            rows.append(PromptFooterRow(tuple(pills_fragments), kind="pills"))
        elif stacked_task_owner and task_item:
            rows.append(PromptFooterRow(tuple(task_item)))
            secondary_fragments = PromptFooterBylineFormatter.join_items([
                mode_item,
                *feature_items,
                *context_items,
            ])
            if secondary_fragments:
                rows.append(PromptFooterRow(tuple(secondary_fragments)))
        if (byline_fragments or not rows) and not (stacked_task_owner and task_item and not pills_fragments):
            rows.append(PromptFooterRow(tuple(byline_fragments)))
        return tuple(rows)

    @staticmethod
    def _stack_task_owner(state: ReplViewState) -> bool:
        if FooterPillsFormatter._viewed_agent(state) is not None:
            return True
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return False
        return bool(FooterPillsFormatter._running_teammates(snapshot.agents))


class PromptFooterBylineFormatter:
    @staticmethod
    def join_items(items: list[list[tuple[str, str]]]) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        for item in items:
            if not item:
                continue
            if fragments:
                fragments.append(("class:footer.separator", " · "))
            fragments.extend(item)
        return fragments


class FooterFeatureFormatter:
    @staticmethod
    def items(state: ReplViewState) -> tuple[list[tuple[str, str]], ...]:
        return tuple(
            item
            for item in (
                FooterFeatureFormatter._remote_item(
                    state.footer_features.remote_label,
                ),
                FooterFeatureFormatter._bridge_item(
                    state.footer_features.bridge_label,
                ),
                FooterFeatureFormatter._tmux_item(state),
                FooterFeatureFormatter._pr_item(
                    state.footer_features.pr_status_label,
                ),
                FooterFeatureFormatter._text_item(
                    state.footer_features.voice_status_label,
                    style="class:footer.feature.voice",
                ),
                FooterFeatureFormatter._selection_item(
                    state.footer_features.selection_hint,
                ),
            )
            if item
        )

    @staticmethod
    def has_items(state: ReplViewState) -> bool:
        return bool(FooterFeatureFormatter.items(state))

    @staticmethod
    def _tmux_item(state: ReplViewState) -> list[tuple[str, str]]:
        if not state.footer_features.tmux_control_mode:
            return []
        return [("class:footer.badge.tmux", FooterBarFormatter._pill_text("tmux -CC"))]

    @staticmethod
    def _remote_item(text: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [("class:footer.feature.remote", value)]

    @staticmethod
    def _bridge_item(text: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [(FooterFeatureFormatter._bridge_style(value), value)]

    @staticmethod
    def _pill_item(text: str, *, style: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [(style, FooterBarFormatter._pill_text(value))]

    @staticmethod
    def _text_item(text: str, *, style: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [(style, value)]

    @staticmethod
    def _pr_item(text: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [(FooterFeatureFormatter._pr_style(value), value)]

    @staticmethod
    def _selection_item(text: str) -> list[tuple[str, str]]:
        value = text.strip()
        if not value:
            return []
        return [(FooterFeatureFormatter._selection_style(value), value)]

    @staticmethod
    def _bridge_style(text: str) -> str:
        normalized = text.strip().lower().replace("_", " ")
        if "failed" in normalized:
            return "class:footer.feature.bridge.error"
        if "reconnecting" in normalized or "connecting" in normalized:
            return "class:footer.feature.bridge.warning"
        if "active" in normalized:
            return "class:footer.feature.bridge.success"
        return "class:footer.feature.bridge"

    @staticmethod
    def _pr_style(text: str) -> str:
        normalized = text.strip().lower().replace("_", " ")
        if "merged" in normalized:
            return "class:footer.feature.pr.merged"
        if "approved" in normalized:
            return "class:footer.feature.pr.success"
        if "changes requested" in normalized or "request changes" in normalized:
            return "class:footer.feature.pr.error"
        if "pending" in normalized or "waiting" in normalized:
            return "class:footer.feature.pr.warning"
        return "class:footer.feature.pr"

    @staticmethod
    def _selection_style(text: str) -> str:
        normalized = text.strip().lower()
        if text.strip().startswith("⧉") or " selected" in normalized:
            return "class:footer.feature.selection.ide"
        return "class:footer.feature.selection"


class PromptHistorySearchRowFormatter:
    @staticmethod
    def row(state: ReplViewState) -> PromptFooterRow:
        fragments: list[tuple[str, str]] = [
            ("class:footer.hint", HistorySearchFormatter.label(state)),
        ]
        query = state.search.query.strip()
        if query:
            fragments.append(("class:footer.separator", " "))
            fragments.append(("class:footer.hint", query))
        return PromptFooterRow(tuple(fragments))


class PromptFooterRightSideFormatter:
    @staticmethod
    def fragments(state: ReplViewState) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = [
            ("class:prompt.footer.meta", f"think {'on' if state.thinking_enabled else 'off'}"),
        ]
        count = max(int(state.context_tokens or 0), 0)
        if count > 0:
            fragments.append(("class:prompt.footer.meta", f"  {count} tokens"))
        return fragments


class ModeIndicatorFormatter:
    @staticmethod
    def leading_item(state: ReplViewState) -> list[tuple[str, str]]:
        should_show_cycle_hint = ModeIndicatorFormatter._should_show_cycle_hint(state)
        accept_edits_item = ModeIndicatorFormatter._accept_edits_mode_item(
            state,
            show_cycle_hint=should_show_cycle_hint,
        )
        if accept_edits_item:
            return accept_edits_item
        plan_item = ModeIndicatorFormatter._plan_mode_item(state, show_cycle_hint=should_show_cycle_hint)
        if plan_item:
            return plan_item
        return ModeIndicatorFormatter._permission_mode_item(state, show_cycle_hint=should_show_cycle_hint)

    @staticmethod
    def trailing_item(state: ReplViewState) -> list[tuple[str, str]]:
        del state
        return []

    @staticmethod
    def _plan_mode_item(
            state: ReplViewState,
            *,
            show_cycle_hint: bool,
    ) -> list[tuple[str, str]]:
        if (state.composer.status_label or "").strip().lower() != "plan":
            return []
        fragments: list[tuple[str, str]] = [("class:footer.mode.plan", "⏸ plan mode on")]
        if show_cycle_hint:
            fragments.append(("class:footer.hint", " (Shift-Tab to cycle)"))
        return fragments

    @staticmethod
    def _accept_edits_mode_item(
            state: ReplViewState,
            *,
            show_cycle_hint: bool,
    ) -> list[tuple[str, str]]:
        if (state.composer.status_label or "").strip().lower() != "accept_edits":
            return []
        fragments: list[tuple[str, str]] = [
            ("class:footer.mode.accept_edits", "⏵⏵ accept edits on")
        ]
        if show_cycle_hint:
            fragments.append(("class:footer.hint", " (Shift-Tab to cycle)"))
        return fragments

    @staticmethod
    def _permission_mode_item(
            state: ReplViewState,
            *,
            show_cycle_hint: bool,
    ) -> list[tuple[str, str]]:
        normalized = (state.permission_mode or "").strip().lower()
        if normalized in {"", "ask", "allow_once", "reject"}:
            return []
        label = {
            "bypass": "⏵⏵ bypass on",
        }.get(normalized)
        if not label:
            return []
        style = {
            "bypass": "class:footer.mode.bypass",
        }.get(normalized, "class:footer.mode")
        fragments: list[tuple[str, str]] = [(style, label)]
        if show_cycle_hint:
            fragments.append(("class:footer.hint", " (Shift-Tab to cycle)"))
        return fragments

    @staticmethod
    def _should_show_cycle_hint(state: ReplViewState) -> bool:
        return PromptFooterPrimaryItemCounter.count(state) < 2


class BackgroundTaskStatusFormatter:
    @staticmethod
    def inline_item(
            state: ReplViewState,
            *,
            condensed: bool = False,
    ) -> list[tuple[str, str]]:
        return FooterStatusFormatter.primary_fragments(state, condensed=condensed)

    @staticmethod
    def pills_row(state: ReplViewState) -> list[tuple[str, str]]:
        return FooterPillsFormatter.fragments(state)


class PromptFooterPrimaryItemCounter:
    @staticmethod
    def count(state: ReplViewState) -> int:
        count = 0
        if PromptFooterPrimaryItemCounter._has_mode_item(state):
            count += 1
        if (
                FooterStatusFormatter.has_inline_task_owner(state)
                or FooterPillsFormatter.visible(state)
        ):
            count += 1
        return count

    @staticmethod
    def _has_mode_item(state: ReplViewState) -> bool:
        normalized_status = (state.composer.status_label or "").strip().lower()
        if normalized_status in {"plan", "accept_edits"}:
            return True
        normalized_permission = (state.permission_mode or "").strip().lower()
        return normalized_permission not in {"", "ask"}


class HistorySearchFormatter:
    _SEARCH_LABEL = "search prompts:"
    _NO_MATCH_LABEL = "no matching prompt:"

    @staticmethod
    def label(state: ReplViewState) -> str:
        if HistorySearchFormatter.failed_match(state):
            return HistorySearchFormatter._NO_MATCH_LABEL
        return HistorySearchFormatter._SEARCH_LABEL

    @staticmethod
    def failed_match(state: ReplViewState) -> bool:
        return (
            state.search.open
            and bool(state.search.query.strip())
            and not state.overlay.items
        )


class PromptHelpMenuFormatter:
    _FIXED_COLUMN_WIDTHS: tuple[int, int] = (24, 35)

    @staticmethod
    def columns() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        return (
            PromptHelpMenuFormatter._first_column(),
            PromptHelpMenuFormatter._second_column(),
            PromptHelpMenuFormatter._third_column(),
        )

    @staticmethod
    def height() -> int:
        return max(len(column) for column in PromptHelpMenuFormatter.columns())

    @staticmethod
    def fixed_column_widths() -> tuple[int, int]:
        return PromptHelpMenuFormatter._FIXED_COLUMN_WIDTHS

    @staticmethod
    def line_fragments(text: str, *, width: int | None = None) -> FormattedText:
        line = text
        if width is not None and width > 0:
            line = FooterBarFormatter._truncate_to_width(text, width)
        return FormattedText([("class:prompt.footer", line)])

    @staticmethod
    def _first_column() -> tuple[str, ...]:
        return (
            "! for bash mode",
            "/ for commands",
            "@ for file paths",
            "& for background",
            "/btw for side question",
        )

    @staticmethod
    def _second_column() -> tuple[str, ...]:
        return (
            "double tap Esc to clear input",
            "Shift-Tab to auto-accept edits",
            "Shift-Enter / Opt-Enter for newline",
        )

    @staticmethod
    def _third_column() -> tuple[str, ...]:
        items = [
            "Ctrl-_ to undo",
            "Ctrl-V to paste images",
            "Ctrl-S to stash prompt",
            "Ctrl-T to toggle thinking",
        ]
        if sys.platform != "win32":
            items.insert(1, "Ctrl-Z to suspend")
        return tuple(items)


def render_queued_commands(
        previews: list[QueuedCommandPreview],
        *,
        fill_to_width: int | None = None,
) -> FormattedText:
    if not previews:
        return FormattedText([])
    width = (
        max(fill_to_width, 1)
        if fill_to_width is not None
        else max(shutil.get_terminal_size((120, 40)).columns - 6, 16)
    )
    fragments: list[tuple[str, str]] = []
    for index, preview in enumerate(previews):
        if index > 0:
            fragments.append(("", "\n"))
        prefix, prefix_style, text_style = QueuedCommandFormatter.styles(preview)
        prefix_width = max(get_cwidth(prefix), 0)
        available = max(width - prefix_width, 1)
        label = QueuedCommandFormatter.truncate(preview.label.strip(), width=available)
        fragments.append((prefix_style, prefix))
        fragments.append((text_style, label))
        fill_style = QueuedCommandFormatter.fill_style(preview)
        if fill_to_width is not None and fill_style:
            consumed = prefix_width + max(get_cwidth(label), 0)
            filler_width = max(width - consumed, 0)
            if filler_width > 0:
                fragments.append((fill_style, " " * filler_width))
    return FormattedText(fragments)


class QueuedCommandFormatter:
    @staticmethod
    def styles(preview: QueuedCommandPreview) -> tuple[str, str, str]:
        if preview.kind == "shell":
            return ("$ ", "class:queued.shell.prefix", "class:queued.shell.text")
        if preview.kind == "task_notification":
            return (
                f"{QueuedCommandFormatter.status_token(preview.status)} ",
                QueuedCommandFormatter.notification_prefix_style(preview.status),
                QueuedCommandFormatter.notification_text_style(preview.status),
            )
        if preview.kind == "summary":
            return ("… ", "class:queued.summary.prefix", "class:queued.summary.text")
        return ("❯ ", "class:queued.user.prefix", "class:queued.user.text")

    @staticmethod
    def fill_style(preview: QueuedCommandPreview) -> str:
        if preview.kind == "shell":
            return "class:queued.shell.text"
        if preview.kind == "task_notification":
            return QueuedCommandFormatter.notification_text_style(preview.status)
        if preview.kind == "summary":
            return "class:queued.summary.text"
        return "class:queued.user.text"

    @staticmethod
    def status_token(status: str) -> str:
        if status == "completed":
            return "●"
        if status == "failed":
            return "✕"
        if status == "cancelled":
            return "◌"
        return "•"

    @staticmethod
    def notification_prefix_style(status: str) -> str:
        if status == "completed":
            return "class:queued.notification.prefix.completed"
        if status == "failed":
            return "class:queued.notification.prefix.failed"
        if status == "cancelled":
            return "class:queued.notification.prefix.cancelled"
        return "class:queued.notification.prefix"

    @staticmethod
    def notification_text_style(status: str) -> str:
        if status == "completed":
            return "class:queued.notification.text.completed"
        if status == "failed":
            return "class:queued.notification.text.failed"
        if status == "cancelled":
            return "class:queued.notification.text.cancelled"
        return "class:queued.notification.text"

    @staticmethod
    def truncate(text: str, *, width: int) -> str:
        if width <= 0:
            return ""
        if len(text) <= width:
            return text
        if width == 1:
            return "…"
        return f"{text[:width - 1]}…"


class FooterBarFormatter:
    @staticmethod
    def sections(
            state: ReplViewState,
    ) -> tuple[list[tuple[str, str]], str, list[tuple[str, str]]]:
        if state.search.open:
            return (
                FooterBarFormatter._dotted_joined([
                    (
                        "class:footer.badge.search",
                        FooterBarFormatter._pill_text("Search"),
                    ),
                    ("class:footer.text", state.search.query or "transcript"),
                ]),
                "n/N move · Esc close",
                [
                    (
                        "class:footer.meta",
                        (
                            f"{state.search.current_index}/{state.search.match_count}"
                            if state.search.match_count > 0
                            else "0 matches"
                        ),
                    ),
                ],
            )
        message_fragments = FooterContextFormatter.message_fragments(state)
        if message_fragments:
            return (message_fragments, "", [])
        bash_mode_fragments = FooterContextFormatter.bash_mode_fragments(state)
        if bash_mode_fragments:
            return (bash_mode_fragments, "", [])

        return (
            FooterBarFormatter.merge_sections(
                FooterContextFormatter.left_fragments(state),
                FooterStatusFormatter.primary_fragments(state),
            ),
            FooterContextFormatter.hint_text(state),
            FooterStatusFormatter.secondary_fragments(state),
        )

    @staticmethod
    def render_search(state: ReplViewState) -> FormattedText:
        left_fragments, hint_text, right_fragments = FooterBarFormatter.sections(state)
        return FooterBarFormatter.render_default(
            left_fragments=left_fragments,
            hint_text=hint_text,
            right_fragments=right_fragments,
        )

    @staticmethod
    def render_row(
            *,
            left_fragments: list[tuple[str, str]],
            right_fragments: list[tuple[str, str]],
    ) -> FormattedText:
        columns = shutil.get_terminal_size((120, 40)).columns
        left_section = FooterBarFormatter._truncate_fragments(
            left_fragments,
            FooterBarFormatter._left_available_width(
                total_columns=columns,
                right_fragments=right_fragments,
            ),
        )
        fragments = list(left_section)
        if right_fragments:
            if fragments:
                fragments.append(("class:footer.separator", " · "))
            fragments.extend(right_fragments)
        return FormattedText(fragments)

    @staticmethod
    def render_fragments(
            *,
            fragments: list[tuple[str, str]],
            reserved_width: int = 0,
    ) -> FormattedText:
        columns = max(shutil.get_terminal_size((120, 40)).columns - max(reserved_width, 0), 1)
        return FormattedText(FooterBarFormatter._truncate_fragments(fragments, columns))

    @staticmethod
    def render_default(
            *,
            left_fragments: list[tuple[str, str]],
            hint_text: str,
            right_fragments: list[tuple[str, str]],
    ) -> FormattedText:
        columns = shutil.get_terminal_size((120, 40)).columns
        left_section = FooterBarFormatter._left_section_fragments(
            left_fragments=left_fragments,
            hint_text=hint_text,
            available_width=FooterBarFormatter._left_available_width(
                total_columns=columns,
                right_fragments=right_fragments,
            ),
        )
        fragments = list(left_section)
        if right_fragments:
            if fragments:
                fragments.append(("class:footer.separator", " · "))
            fragments.extend(right_fragments)
        return FormattedText(fragments)

    @staticmethod
    def render_left(
            *,
            left_fragments: list[tuple[str, str]],
            hint_text: str,
            reserved_width: int = 0,
    ) -> FormattedText:
        columns = max(shutil.get_terminal_size((120, 40)).columns - max(reserved_width, 0), 1)
        return FormattedText(FooterBarFormatter._left_section_fragments(
            left_fragments=left_fragments,
            hint_text=hint_text,
            available_width=columns,
        ))

    @staticmethod
    def merge_sections(*sections: list[tuple[str, str]]) -> list[tuple[str, str]]:
        merged: list[tuple[str, str]] = []
        for section in sections:
            if not section:
                continue
            if merged:
                merged.append(("class:footer.separator", " · "))
            merged.extend(section)
        return merged

    @staticmethod
    def _left_available_width(
            *,
            total_columns: int,
            right_fragments: list[tuple[str, str]],
    ) -> int:
        if not right_fragments:
            return total_columns
        return max(
            total_columns
            - FooterBarFormatter._fragments_width(right_fragments)
            - 3,
            0,
        )

    @staticmethod
    def _left_section_fragments(
            *,
            left_fragments: list[tuple[str, str]],
            hint_text: str,
            available_width: int,
    ) -> list[tuple[str, str]]:
        if available_width <= 0:
            return []
        truncated_left = FooterBarFormatter._truncate_fragments(left_fragments, available_width)
        hint = hint_text.strip()
        if not hint:
            return truncated_left
        left_width = FooterBarFormatter._fragments_width(truncated_left)
        separator_width = 3 if truncated_left else 0
        hint_width = available_width - left_width - separator_width
        if hint_width <= 0:
            return truncated_left
        truncated_hint = FooterBarFormatter._truncate_to_width(hint, hint_width)
        if not truncated_hint:
            return truncated_left
        fragments = list(truncated_left)
        if fragments:
            fragments.append(("class:footer.separator", " · "))
        fragments.append(("class:footer.hint", truncated_hint))
        return fragments

    @staticmethod
    def _truncate_fragments(
            fragments: list[tuple[str, str]],
            width: int,
    ) -> list[tuple[str, str]]:
        if width <= 0:
            return []
        if FooterBarFormatter._fragments_width(fragments) <= width:
            return list(fragments)
        if width == 1:
            style = fragments[0][0] if fragments else "class:footer.hint"
            return [(style, "…")]
        reserved_for_ellipsis = width - 1
        consumed = 0
        truncated: list[tuple[str, str]] = []
        for style, text in fragments:
            if not text:
                continue
            text_width = get_cwidth(text)
            if consumed + text_width <= reserved_for_ellipsis:
                truncated.append((style, text))
                consumed += text_width
                continue
            remaining = max(reserved_for_ellipsis - consumed, 0)
            if remaining > 0:
                sliced = FooterBarFormatter._slice_to_width(text, remaining)
                if sliced:
                    truncated.append((style, sliced))
            truncated.append((style, "…"))
            return truncated
        if truncated:
            last_style, last_text = truncated[-1]
            if last_text:
                shortened = FooterBarFormatter._slice_to_width(last_text, max(get_cwidth(last_text) - 1, 0))
                truncated[-1] = (last_style, shortened)
            truncated.append((last_style, "…"))
            return truncated
        return [("class:footer.hint", "…")]

    @staticmethod
    def _slice_to_width(text: str, width: int) -> str:
        if width <= 0:
            return ""
        result = ""
        consumed = 0
        for character in text:
            char_width = get_cwidth(character)
            if consumed + char_width > width:
                break
            result += character
            consumed += char_width
        return result

    @staticmethod
    def _hint_fragments(
            *,
            left_fragments: list[tuple[str, str]],
            right_fragments: list[tuple[str, str]],
            hint_text: str,
            columns: int,
    ) -> list[tuple[str, str]]:
        if not hint_text.strip():
            return []
        separator_width = 3 if left_fragments else 0
        right_separator_width = 3 if right_fragments else 0
        reserved = (
            FooterBarFormatter._fragments_width(left_fragments)
            + FooterBarFormatter._fragments_width(right_fragments)
            + separator_width
            + right_separator_width
        )
        available = columns - reserved
        if available <= 0:
            return []
        truncated = FooterBarFormatter._truncate_to_width(hint_text, available)
        if not truncated.strip():
            return []
        fragments: list[tuple[str, str]] = []
        if left_fragments:
            fragments.append(("class:footer.separator", " · "))
        fragments.append(("class:footer.hint", truncated))
        return fragments

    @staticmethod
    def _fragments_width(fragments: list[tuple[str, str]]) -> int:
        return sum(get_cwidth(text) for _style, text in fragments)

    @staticmethod
    def _truncate_to_width(text: str, width: int) -> str:
        if width <= 0:
            return ""
        if get_cwidth(text) <= width:
            return text
        if width == 1:
            return "…"
        return f"{FooterBarFormatter._slice_to_width(text, width - 1)}…"

    @staticmethod
    def _dotted_joined(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        for style, text in items:
            if not text:
                continue
            if fragments:
                fragments.append(("class:footer.separator", " · "))
            fragments.append((style, text))
        return fragments

    @staticmethod
    def _pill_text(text: str) -> str:
        value = text.strip()
        if not value:
            return ""
        return f" {value} "


class FooterPillsFormatter:
    _WINDOW_RESERVED_WIDTH = 24
    _EXPAND_HINT = "shift+\u2193 to expand"

    @staticmethod
    def visible(state: ReplViewState) -> bool:
        return FooterPillsFormatter._teammate_pills_active(state) and bool(
            FooterPillsFormatter.fragments(state)
        )

    @staticmethod
    def tree_available(state: ReplViewState) -> bool:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return False
        return bool(FooterPillsFormatter._running_teammates(snapshot.agents))

    @staticmethod
    def fragments(state: ReplViewState) -> list[tuple[str, str]]:
        if FooterContextFormatter.message_fragments(state):
            return []
        if state.teammate_tree_mode != "hidden":
            return []
        if not FooterPillsFormatter._teammate_pills_active(state):
            return []
        entries = FooterPillsFormatter._pill_entries(state)
        if not entries:
            return []
        visible_entries, show_left_arrow, show_right_arrow = FooterPillsFormatter._visible_entries(
            state,
            entries,
        )
        fragments: list[tuple[str, str]] = []
        if show_left_arrow:
            fragments.append(("class:footer.hint", "\u2190 "))
        for index, (_key, pill) in enumerate(visible_entries):
            if index > 0:
                fragments.append(("class:prompt.footer", " "))
            fragments.extend(pill)
        if show_right_arrow:
            fragments.append(("class:footer.hint", " \u2192"))
        if len(entries) > 1:
            fragments.append(("class:footer.hint", " \u00b7 "))
            fragments.append(("class:footer.hint", FooterPillsFormatter._EXPAND_HINT))
        return fragments

    @staticmethod
    def _pill_entries(state: ReplViewState) -> list[tuple[str, list[tuple[str, str]]]]:
        snapshot = state.sidebar.task_snapshot
        running_agents = FooterPillsFormatter._running_teammates(snapshot.agents) if snapshot is not None else []
        pending_notices = FooterPillsFormatter._pending_teammate_entries(state)
        viewed_item = FooterPillsFormatter._viewed_agent(state)
        if not running_agents and viewed_item is None and not pending_notices:
            return []
        viewed_key = viewed_item.key if viewed_item is not None else ""
        agent_items = list(running_agents)
        if viewed_item is not None and all(item.key != viewed_item.key for item in agent_items):
            agent_items.append(viewed_item)
            agent_items.sort(
                key=FooterPillsFormatter._alphabetical_teammate_sort_key,
            )
        entries: list[tuple[str, list[tuple[str, str]]]] = []
        selected_entry_index = state.footer_teammate_index if state.footer_selection == "tasks" else -1
        if selected_entry_index < 0:
            agent_items.sort(
                key=lambda item: (
                    FooterPillsFormatter._teammate_is_idle(item),
                    *FooterPillsFormatter._alphabetical_teammate_sort_key(item),
                ),
            )
        entries.append(("main", FooterPillsFormatter._main_pill(state, selected=selected_entry_index == 0)))
        for item in agent_items:
            label = FooterPillsFormatter._pill_label(item)
            if not label:
                continue
            teammate_index = len(entries)
            style = FooterPillsFormatter._teammate_pill_style(
                state,
                item,
                selected=selected_entry_index == teammate_index,
                viewed=item.key == viewed_key,
            )
            entries.append((item.key, [(style, FooterPillsFormatter._pill_text(label))]))
        seen_pending_senders = {
            (item.owner_name.strip() or item.team_name.strip()).lstrip("@")
            for item in agent_items
            if (item.owner_name.strip() or item.team_name.strip())
        }
        for key, pill in pending_notices:
            sender = key.split(":", 1)[-1]
            if sender in seen_pending_senders:
                continue
            teammate_index = len(entries)
            if selected_entry_index == teammate_index:
                entries.append((
                    key,
                    [(
                        FooterPillsFormatter._selected_pill_style(viewed=False),
                        text,
                    ) for _style, text in pill],
                ))
            else:
                entries.append((key, pill))
        if entries:
            return entries
        if viewed_item is None:
            return []
        label = FooterPillsFormatter._pill_label(viewed_item)
        if not label:
            return []
        return [(
            viewed_item.key,
            [(
                FooterPillsFormatter._teammate_pill_style(
                    state,
                    viewed_item,
                    selected=False,
                    viewed=True,
                ),
                FooterBarFormatter._pill_text(label),
            )],
        )]

    @staticmethod
    def _teammate_pills_active(state: ReplViewState) -> bool:
        if FooterPillsFormatter._viewed_agent(state) is not None:
            return True
        snapshot = state.sidebar.task_snapshot
        if state.pending_teammate_notices:
            return True
        if snapshot is None:
            return False
        if FooterPillsFormatter._has_running_non_teammate_items(snapshot):
            return False
        return bool(FooterPillsFormatter._running_teammates(snapshot.agents))

    @staticmethod
    def _pending_teammate_entries(
            state: ReplViewState,
    ) -> list[tuple[str, list[tuple[str, str]]]]:
        entries: list[tuple[str, list[tuple[str, str]]]] = []
        for notice in state.pending_teammate_notices:
            sender = notice.sender.strip().lstrip("@")
            if sender in {"multiple teammates", "multiple agents"}:
                continue
            if not sender or sender == "team-lead":
                continue
            suffix = f" +{notice.count}" if notice.count > 1 else ""
            color = FooterPillsFormatter._teammate_notice_color(notice.session_id, sender)
            style = f"class:footer.badge.agent fg:{color}" if color else "class:footer.badge.agent"
            entries.append((
                f"pending:{sender}",
                [(style, FooterPillsFormatter._pill_text(f"@{sender}{suffix}"))],
            ))
        return entries

    @staticmethod
    def _viewed_agent(state: ReplViewState) -> TaskItem | None:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None or not state.sidebar.viewer_active:
            return None
        viewed_session_id = state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            for item in snapshot.items:
                if item.session_id.strip() == viewed_session_id:
                    if item.kind != "agent" or not FooterPillsFormatter._is_teammate_item(item):
                        return None
                    if FooterPillsFormatter._is_hidden_item(item):
                        return None
                    return item
        item = TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=state.sidebar.viewed_index,
            limit=state.sidebar.item_limit,
        )
        if item is None or item.kind != "agent" or not FooterPillsFormatter._is_teammate_item(item):
            return None
        if FooterPillsFormatter._is_hidden_item(item):
            return None
        return item

    @staticmethod
    def _running_teammates(items: tuple[TaskItem, ...]) -> list[TaskItem]:
        teammates = [
            item for item in items
            if item.status == "running"
            and FooterPillsFormatter._is_teammate_item(item)
            and not FooterPillsFormatter._is_hidden_item(item)
        ]
        return sorted(
            teammates,
            key=FooterPillsFormatter._alphabetical_teammate_sort_key,
        )

    @staticmethod
    def _has_running_non_teammate_items(snapshot) -> bool:
        if any(item.status == "running" for item in snapshot.shells):
            return True
        return any(
            item.status == "running" and not FooterPillsFormatter._is_teammate_item(item)
            for item in snapshot.agents
        )

    @staticmethod
    def _alphabetical_teammate_sort_key(item: TaskItem) -> tuple[str, str]:
        return (
            (item.owner_name.strip() or item.team_name.strip() or item.id.strip()).lstrip("@").casefold(),
            item.id,
        )

    @staticmethod
    def _teammate_is_idle(item: TaskItem) -> bool:
        if item.status != "running":
            return True
        session_id = item.session_id.strip()
        if not session_id:
            return False
        try:
            return SessionStatus.get(session_id).type != "busy"
        except LookupError:
            return False

    @staticmethod
    def _is_teammate_item(item: TaskItem) -> bool:
        if item.agent_type == "teammate":
            return True
        if TaskSidebarFormatter._is_synthetic_leader(item):
            return True
        session_id = item.session_id.strip()
        if session_id and teammate_manager.get_teammate(session_id) is not None:
            return True
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            info = teammate_manager.get_by_name(team_name, owner_name)
            if info is not None and not info.is_lead:
                return True
        return False

    @staticmethod
    def _main_pill(state: ReplViewState, *, selected: bool = False) -> list[tuple[str, str]]:
        main_is_viewed = FooterPillsFormatter._viewed_agent(state) is None
        main_is_idle = not state.busy
        if selected:
            style = FooterPillsFormatter._selected_pill_style(viewed=main_is_viewed)
        elif main_is_idle:
            style = FooterPillsFormatter._idle_pill_style(viewed=main_is_viewed)
        elif main_is_viewed:
            style = "class:footer.badge.agent.viewed.main"
        else:
            style = FooterPillsFormatter._dim_unviewed_pill_style()
        return [(style, FooterPillsFormatter._pill_text("main"))]

    @staticmethod
    def _teammate_pill_style(
            state: ReplViewState,
            item: TaskItem,
            *,
            selected: bool,
            viewed: bool,
    ) -> str:
        color = FooterPillsFormatter._teammate_color(item)
        if selected:
            return FooterPillsFormatter._selected_pill_style(viewed=viewed, color=color)
        if FooterPillsFormatter._teammate_is_idle(item):
            return FooterPillsFormatter._idle_pill_style(viewed=viewed, color=color)
        if viewed:
            base_style = "class:footer.badge.agent.viewed.teammate"
            return f"{base_style} fg:{color}" if color else base_style
        if not color:
            return FooterPillsFormatter._dim_unviewed_pill_style()
        return f"class:footer.badge.agent fg:{color}"

    @staticmethod
    def _selected_pill_style(*, viewed: bool, color: str = "") -> str:
        style = "class:footer.badge.agent.selected"
        if color:
            style = f"{style} bg:{color}"
        if not viewed:
            style = f"{style} nobold"
        return style

    @staticmethod
    def _idle_pill_style(*, viewed: bool, color: str = "") -> str:
        style = "class:footer.badge.agent.viewed.idle"
        if color:
            style = f"{style} fg:{color}"
        if not viewed:
            style = f"{style} nobold"
        return style

    @staticmethod
    def _dim_unviewed_pill_style() -> str:
        return "class:footer.badge.agent.viewed.idle nobold"

    @staticmethod
    def _teammate_color(item: TaskItem) -> str:
        return resolve_teammate_display_color(
            session_id=item.session_id,
            team_name=item.team_name,
            agent_name=item.owner_name,
        )

    @staticmethod
    def _teammate_notice_color(session_id: str, sender: str) -> str:
        return resolve_teammate_display_color(
            session_id=session_id,
            agent_name=sender,
        )

    @staticmethod
    def _is_hidden_item(item: TaskItem) -> bool:
        session_id = item.session_id.strip()
        if session_id and teammate_manager.is_hidden_session(session_id):
            return True
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            return teammate_manager.is_hidden_identity(team_name, owner_name)
        return False

    @staticmethod
    def _pill_label(item: TaskItem) -> str:
        label = item.owner_name.strip() or item.team_name.strip() or item.id.strip()
        if not label:
            label = TaskSidebarFormatter.item_title(item, width=14)
        return FooterBarFormatter._truncate_to_width(label.lstrip("@"), width=13)

    @staticmethod
    def _pill_text(label: str) -> str:
        clean_label = label.strip().lstrip("@")
        if not clean_label:
            return ""
        return FooterBarFormatter._pill_text(f"@{clean_label}")

    @staticmethod
    def _visible_entries(
            state: ReplViewState,
            entries: list[tuple[str, list[tuple[str, str]]]],
    ) -> tuple[list[tuple[str, list[tuple[str, str]]]], bool, bool]:
        if not entries:
            return [], False, False
        available_width = max(
            shutil.get_terminal_size((120, 40)).columns - FooterPillsFormatter._WINDOW_RESERVED_WIDTH,
            12,
        )
        widths = [
            FooterPillsFormatter._pill_width(pill)
            for _key, pill in entries
        ]
        anchor_index = 0
        if state.footer_selection == "tasks":
            anchor_index = max(0, min(state.footer_teammate_index, len(entries) - 1))
        else:
            anchor_key = FooterPillsFormatter._anchor_key(state)
            for index, (key, _pill) in enumerate(entries):
                if key == anchor_key:
                    anchor_index = index
                    break
        start, end = FooterPillsFormatter._window_bounds(
            widths,
            available_width=available_width,
            anchor_index=anchor_index,
        )
        return entries[start:end], start > 0, end < len(entries)

    @staticmethod
    def _anchor_key(state: ReplViewState) -> str:
        viewed_item = FooterPillsFormatter._viewed_agent(state)
        if viewed_item is not None:
            return viewed_item.key
        return "main"

    @staticmethod
    def _window_bounds(
            widths: list[int],
            *,
            available_width: int,
            anchor_index: int,
    ) -> tuple[int, int]:
        if not widths:
            return 0, 0
        start = max(0, min(anchor_index, len(widths) - 1))
        end = start + 1
        used_width = widths[start]
        left_index = start - 1
        right_index = end
        while True:
            appended = False
            if right_index < len(widths):
                next_width = used_width + 1 + widths[right_index]
                if next_width <= available_width:
                    used_width = next_width
                    end = right_index + 1
                    right_index += 1
                    appended = True
            if left_index >= 0:
                next_width = used_width + 1 + widths[left_index]
                if next_width <= available_width:
                    used_width = next_width
                    start = left_index
                    left_index -= 1
                    appended = True
            if not appended:
                break
        return start, end

    @staticmethod
    def _pill_width(fragments: list[tuple[str, str]]) -> int:
        return sum(get_cwidth(text) for _style, text in fragments)


class FooterContextFormatter:
    _DEFAULT_SHORTCUTS_HINT = "? for shortcuts"
    _PROMPT_LOCAL_MESSAGE_ALLOWLIST = frozenset({
        "press ctrl-c again to exit",
    })

    @staticmethod
    def message_fragments(state: ReplViewState) -> list[tuple[str, str]]:
        message = FooterContextFormatter._message_text(state)
        if not message:
            return []
        return [(FooterContextFormatter._message_style(message), message)]

    @staticmethod
    def prompt_message_fragments(state: ReplViewState) -> list[tuple[str, str]]:
        message = FooterContextFormatter._message_text(state)
        if not message:
            return []
        if message.strip().lower() not in FooterContextFormatter._PROMPT_LOCAL_MESSAGE_ALLOWLIST:
            return []
        return [(FooterContextFormatter._message_style(message), message)]

    @staticmethod
    def bash_mode_fragments(state: ReplViewState) -> list[tuple[str, str]]:
        normalized = (state.composer.mode_label or "").strip().lower()
        if normalized != "shell":
            return []
        return [("class:footer.mode.bash", "! for bash mode")]

    @staticmethod
    def _viewer_active(state: ReplViewState) -> bool:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None or not state.sidebar.viewer_active:
            return False
        viewed_session_id = state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            return any(item.session_id.strip() == viewed_session_id for item in snapshot.items)
        return TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=state.sidebar.viewed_index,
            limit=state.sidebar.item_limit,
        ) is not None

    @staticmethod
    def _viewed_item(state: ReplViewState) -> TaskItem | None:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None or not state.sidebar.viewer_active:
            return None
        viewed_session_id = state.sidebar.viewed_session_id.strip()
        if viewed_session_id:
            for item in snapshot.items:
                if item.session_id.strip() == viewed_session_id:
                    return item
        return TaskSidebarFormatter.viewed_item_for_index(
            snapshot,
            index=state.sidebar.viewed_index,
            limit=state.sidebar.item_limit,
        )

    @staticmethod
    def _viewing_running_teammate_with_pills(state: ReplViewState) -> bool:
        item = FooterContextFormatter._viewed_item(state)
        if item is None or item.kind != "agent":
            return False
        if item.status != "running":
            return False
        if not FooterPillsFormatter._is_teammate_item(item):
            return False
        return FooterPillsFormatter._teammate_pills_active(state)

    @staticmethod
    def left_fragments(state: ReplViewState) -> list[tuple[str, str]]:
        del state
        return []

    @staticmethod
    def byline_items(
            state: ReplViewState,
            *,
            has_mode_item: bool = False,
    ) -> tuple[list[tuple[str, str]], ...]:
        if FooterContextFormatter._message_text(state):
            return ()
        if (
                FooterContextFormatter._viewer_active(state)
                and not FooterContextFormatter._viewing_running_teammate_with_pills(state)
        ):
            viewed_item = FooterContextFormatter._viewed_item(state)
            if (
                    viewed_item is not None
                    and viewed_item.kind == "agent"
                    and FooterPillsFormatter._is_teammate_item(viewed_item)
            ):
                return (FooterContextFormatter._hint_item("Esc return to team lead"),)
            return (FooterContextFormatter._hint_item("Esc return"),)
        if state.teammate_parent_session_available:
            return (FooterContextFormatter._hint_item("Esc return to team lead"),)

        items: list[list[tuple[str, str]]] = []
        interrupt_hint = FooterContextFormatter._interrupt_hint(state)
        if interrupt_hint:
            items.append(FooterContextFormatter._hint_item(interrupt_hint))
        kill_agents_hint = FooterContextFormatter._kill_agents_hint(state)
        if kill_agents_hint:
            items.append(FooterContextFormatter._hint_item(kill_agents_hint))
        teams_hint = FooterContextFormatter._teams_hint(state)
        if teams_hint:
            items.append(FooterContextFormatter._hint_item(teams_hint))
        task_toggle_hint = FooterContextFormatter._task_toggle_hint(state)
        if task_toggle_hint:
            items.append(FooterContextFormatter._hint_item(task_toggle_hint))
        task_hint = FooterContextFormatter._task_hint(state)
        if task_hint:
            items.append(FooterContextFormatter._hint_item(task_hint))
        elif FooterContextFormatter._should_show_footer_hint(state, has_mode_item=has_mode_item):
            items.append(FooterContextFormatter._hint_item(state.footer_hint))
        return tuple(items)

    @staticmethod
    def hint_text(state: ReplViewState) -> str:
        parts = [
            "".join(text for _style, text in item).strip()
            for item in FooterContextFormatter.byline_items(
                state,
                has_mode_item=bool(ModeIndicatorFormatter.leading_item(state)),
            )
        ]
        return " · ".join(part for part in parts if part)

    @staticmethod
    def _should_show_footer_hint(
            state: ReplViewState,
            *,
            has_mode_item: bool = False,
    ) -> bool:
        hint = (state.footer_hint or "").strip()
        if not hint:
            return False
        if hint == FooterContextFormatter._DEFAULT_SHORTCUTS_HINT:
            return False
        if has_mode_item:
            return False
        if FooterFeatureFormatter.has_items(state):
            return False
        if FooterStatusFormatter.has_inline_task_owner(state):
            return False
        if state.busy:
            return False
        if state.suppressed_dialog_count > 0:
            return False
        if state.composer.queued_command_total > 0:
            return False
        return True

    @staticmethod
    def _message_text(state: ReplViewState) -> str:
        if state.footer_display_mode != "message":
            return ""
        return (state.footer_status or "").strip()

    @staticmethod
    def _message_style(message: str) -> str:
        normalized = message.strip().lower()
        if normalized == "press ctrl-c again to exit":
            return "class:footer.hint"
        if normalized.startswith("pasting text"):
            return "class:footer.hint"
        return "class:footer.message"

    @staticmethod
    def _mode_title(state: ReplViewState) -> str:
        normalized = (state.composer.mode_label or "").strip().lower()
        if normalized == "shell":
            return "Shell"
        return ""

    @staticmethod
    def _interrupt_hint(state: ReplViewState) -> str:
        del state
        return ""

    @staticmethod
    def _task_toggle_hint(state: ReplViewState) -> str:
        del state
        return ""

    @staticmethod
    def _teams_hint(state: ReplViewState) -> str:
        del state
        return ""

    @staticmethod
    def _expanded_view(
            state: ReplViewState,
            *,
            has_teammates: bool = False,
    ) -> Literal["none", "tasks", "teammates"]:
        if has_teammates and state.teammate_tree_mode != "hidden":
            return "teammates"
        if state.sidebar.visible:
            return "tasks"
        return "none"

    @staticmethod
    def _kill_agents_hint(state: ReplViewState) -> str:
        if state.busy:
            return ""
        if state.local_agent_count <= 0:
            return ""
        return "Ctrl-X Ctrl-K stop agents"

    @staticmethod
    def _task_hint(state: ReplViewState) -> str:
        del state
        return ""

    @staticmethod
    def _hint_item(text: str) -> list[tuple[str, str]]:
        hint = text.strip()
        if not hint:
            return []
        return [("class:footer.hint", hint)]


class FooterStatusFormatter:
    @staticmethod
    def has_inline_task_owner(state: ReplViewState) -> bool:
        return (
            state.task_count > 0
            and not FooterStatusFormatter._defer_task_summary_to_pills_row(state)
            and not FooterStatusFormatter._hide_task_summary_for_teammate_tree(state)
        )

    @staticmethod
    def primary_fragments(
            state: ReplViewState,
            *,
            condensed: bool = False,
    ) -> list[tuple[str, str]]:
        del condensed
        items: list[tuple[str, str]] = []
        show_task_badge = FooterStatusFormatter.has_inline_task_owner(state)
        if show_task_badge:
            task_style = (
                "class:footer.badge.tasks.selected"
                if state.footer_selection == "tasks"
                else "class:footer.badge.tasks"
            )
            items.append((
                task_style,
                FooterBarFormatter._pill_text(FooterStatusFormatter.task_pill_label(state)),
            ))
        return FooterBarFormatter._dotted_joined(items)

    @staticmethod
    def _defer_task_summary_to_pills_row(state: ReplViewState) -> bool:
        return FooterPillsFormatter.visible(state)

    @staticmethod
    def _hide_task_summary_for_teammate_tree(state: ReplViewState) -> bool:
        if state.teammate_tree_mode == "hidden":
            return False
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return False
        has_visible_task = False
        for item in snapshot.shells:
            if item.status != "running":
                continue
            has_visible_task = True
            return False
        for item in snapshot.agents:
            if item.status != "running":
                continue
            has_visible_task = True
            if not FooterPillsFormatter._is_teammate_item(item):
                return False
        return has_visible_task

    @staticmethod
    def task_pill_label(state: ReplViewState) -> str:
        dream_count = FooterStatusFormatter._dream_only_task_count(state)
        if dream_count > 0:
            return "dream" if dream_count == 1 else f"{dream_count} dreams"
        count = max(state.task_count, 0)
        noun = "background task" if count == 1 else "background tasks"
        return f"{count} {noun}"

    @staticmethod
    def _dream_only_task_count(state: ReplViewState) -> int:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return 0
        running_shells = sum(1 for item in snapshot.shells if item.status == "running")
        running_local_agents = sum(
            1
            for item in snapshot.agents
            if item.status == "running" and item.agent_type not in {"teammate", "dream"}
        )
        if running_shells > 0 or running_local_agents > 0:
            return 0
        return sum(
            1
            for item in snapshot.agents
            if item.status == "running" and item.agent_type == "dream"
        )

    @staticmethod
    def secondary_fragments(state: ReplViewState) -> list[tuple[str, str]]:
        del state
        return []

    @staticmethod
    def compact_task_preview_fragments(
            state: ReplViewState,
            *,
            condensed: bool = False,
    ) -> list[tuple[str, str]]:
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return []
        if state.task_count <= 0 or state.sidebar.visible:
            return []
        if FooterStatusFormatter._defer_task_summary_to_pills_row(state):
            return []
        item = FooterStatusFormatter._preview_item(state)
        if item is None:
            return []
        columns = shutil.get_terminal_size((120, 40)).columns
        line_width = (
            TaskSidebarFormatter.compact_preview_line_width_for_terminal_columns(columns)
            if condensed
            else TaskSidebarFormatter.line_width_for_terminal_columns(columns)
        )
        detail = TaskSidebarFormatter.compact_item_detail(item, width=line_width)
        owner = TaskSidebarFormatter.item_owner(item, compact=True)
        title_width = (
            TaskSidebarFormatter.compact_preview_title_width_for_terminal_columns(
                columns,
                meta=detail,
                owner=owner,
            )
            if condensed
            else TaskSidebarFormatter.title_width_for_terminal_columns(
                columns,
                meta=detail,
                owner=owner,
            )
        )
        title = TaskSidebarFormatter.item_title(item, width=title_width)
        if not title:
            return []
        title_style, owner_style, detail_style = FooterStatusFormatter._task_preview_styles(
            state,
            item,
        )
        fragments: list[tuple[str, str]] = [
            (FooterStatusFormatter._task_preview_prefix_style(state, item), f"{FooterStatusFormatter._task_preview_symbol(item)} "),
            (title_style, title),
        ]
        if owner:
            fragments.append((owner_style, f" {owner}"))
        if detail:
            fragments.append(("class:footer.separator", " · "))
            fragments.append((detail_style, detail))
        return fragments

    @staticmethod
    def _preview_item(state: ReplViewState):
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return None
        if state.sidebar.viewer_active:
            viewed_item = TaskSidebarFormatter.viewed_item_for_index(
                snapshot,
                index=state.sidebar.viewed_index,
                limit=state.sidebar.item_limit,
            )
            if viewed_item is not None:
                return viewed_item
        return TaskSidebarFormatter.compact_preview_item(snapshot, limit=state.sidebar.item_limit)

    @staticmethod
    def _task_preview_styles(
            state: ReplViewState,
            item: TaskItem,
    ) -> tuple[str, str, str]:
        if state.sidebar.viewer_active:
            viewed_item = FooterStatusFormatter._preview_item(state)
            if viewed_item is not None and viewed_item.key == item.key:
                return FooterStatusFormatter._status_preview_styles(item, variant="viewed")
        if state.footer_selection == "tasks":
            return FooterStatusFormatter._status_preview_styles(item, variant="selected")
        return FooterStatusFormatter._status_preview_styles(item, variant="base")

    @staticmethod
    def _status_preview_styles(
            item: TaskItem,
            *,
            variant: str,
    ) -> tuple[str, str, str]:
        title_style = FooterStatusFormatter._status_preview_style(
            item,
            base=f"class:footer.task.title{'' if variant == 'base' else f'.{variant}'}",
        )
        owner_style = FooterStatusFormatter._status_preview_style(
            item,
            base=f"class:footer.task.owner{'' if variant == 'base' else f'.{variant}'}",
        )
        detail_style = FooterStatusFormatter._status_preview_style(
            item,
            base=f"class:footer.task.detail{'' if variant == 'base' else f'.{variant}'}",
        )
        return title_style, owner_style, detail_style

    @staticmethod
    def _status_preview_style(item: TaskItem, *, base: str) -> str:
        status_suffix = FooterStatusFormatter._status_variant_suffix(item.status)
        if not status_suffix:
            return base
        return f"{base} {status_suffix}"

    @staticmethod
    def _task_preview_symbol(item: TaskItem) -> str:
        if item.status == "completed":
            return "✓"
        if item.status in {"failed", "error"}:
            return "✕"
        if item.status in {"cancelled", "killed"}:
            return "◌"
        if item.status == "running":
            return "■"
        return "□"

    @staticmethod
    def _task_preview_prefix_style(state: ReplViewState, item: TaskItem) -> str:
        if state.sidebar.viewer_active:
            viewed_item = FooterStatusFormatter._preview_item(state)
            if viewed_item is not None and viewed_item.key == item.key:
                return FooterStatusFormatter._status_preview_style(
                    item,
                    base="class:footer.task.prefix.viewed",
                )
        if state.footer_selection == "tasks":
            return FooterStatusFormatter._status_preview_style(
                item,
                base="class:footer.task.prefix.selected",
            )
        return FooterStatusFormatter._status_preview_style(
            item,
            base="class:footer.task.prefix",
        )

    @staticmethod
    def _status_variant_suffix(status: str) -> str:
        if status == "running":
            return "class:footer.task.running"
        if status == "completed":
            return "class:footer.task.completed"
        if status in {"failed", "error"}:
            return "class:footer.task.failed"
        if status in {"cancelled", "killed"}:
            return "class:footer.task.cancelled"
        return ""
