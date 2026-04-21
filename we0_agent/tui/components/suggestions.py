from __future__ import annotations

from dataclasses import dataclass
import shutil

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.tui.models import CompletionSuggestion, ReplViewState

_OVERLAY_MAX_ITEMS = 5
_UNIFIED_SUGGESTION_KINDS = frozenset({"file", "directory", "agent", "mcp_resource"})


def render_suggestions(
        state: ReplViewState,
        *,
        columns: int | None = None,
) -> FormattedText:
    suggestions = state.composer.suggestions
    if not suggestions:
        return FormattedText([])

    selected_index, start_index, end_index = SuggestionFormatter.visible_window(
        suggestions=suggestions,
        selected_index=state.composer.selected_suggestion_index,
        max_items=_OVERLAY_MAX_ITEMS,
    )
    visible_suggestions = suggestions[start_index:end_index]
    render_columns = columns or SuggestionFormatter.terminal_columns()
    command_column_width = SuggestionFormatter.command_column_width(
        suggestions=suggestions,
        columns=render_columns,
    )
    fragments: list[tuple[str, str]] = []
    for index, suggestion in enumerate(visible_suggestions):
        if index > 0:
            fragments.append(("", "\n"))
        absolute_index = start_index + index
        selected = absolute_index == selected_index
        prefix_style = "class:suggestion.selected.prefix" if selected else "class:suggestion.prefix"
        label_style = "class:suggestion.selected.label" if selected else "class:suggestion.label"
        meta_style = "class:suggestion.selected.meta" if selected else "class:suggestion.meta"
        rendered = SuggestionFormatter.format_row(
            suggestion,
            columns=render_columns,
            command_column_width=command_column_width,
        )
        if rendered.prefix:
            fragments.append((prefix_style, rendered.prefix))
        fragments.append((label_style, rendered.label))
        if rendered.separator:
            fragments.append((meta_style, rendered.separator))
        if rendered.meta:
            fragments.append((meta_style, rendered.meta))
    return FormattedText(fragments)


def _suggestion_icon(kind: str) -> str:
    if kind in {"file", "directory"}:
        return "+"
    if kind == "mcp_resource":
        return "◇"
    return ""


class SuggestionFormatter:
    @staticmethod
    def terminal_columns() -> int:
        return shutil.get_terminal_size((120, 40)).columns

    @staticmethod
    def visible_window(
            *,
            suggestions: list[CompletionSuggestion],
            selected_index: int,
            max_items: int,
    ) -> tuple[int, int, int]:
        clamped_index = min(max(selected_index, 0), len(suggestions) - 1)
        start_index = max(
            0,
            min(
                clamped_index - (max_items // 2),
                len(suggestions) - max_items,
            ),
        )
        end_index = min(start_index + max_items, len(suggestions))
        return clamped_index, start_index, end_index

    @staticmethod
    def command_column_width(
            *,
            suggestions: list[CompletionSuggestion],
            columns: int,
    ) -> int:
        command_labels = [
            SuggestionFormatter._clean_text(suggestion.label)
            for suggestion in suggestions
            if suggestion.kind not in _UNIFIED_SUGGESTION_KINDS
        ]
        widest_label = max((get_cwidth(label) for label in command_labels), default=0) + 5
        return max(12, min(widest_label, max(12, int(columns * 0.4))))

    @staticmethod
    def overlay_window_width(
            *,
            suggestions: list[CompletionSuggestion],
            selected_index: int,
            max_items: int = _OVERLAY_MAX_ITEMS,
            columns: int | None = None,
    ) -> int:
        if not suggestions:
            return 24
        render_columns = columns or SuggestionFormatter.terminal_columns()
        selected_index, start_index, end_index = SuggestionFormatter.visible_window(
            suggestions=suggestions,
            selected_index=selected_index,
            max_items=max_items,
        )
        command_column_width = SuggestionFormatter.command_column_width(
            suggestions=suggestions,
            columns=render_columns,
        )
        visible_suggestions = suggestions[start_index:end_index]
        row_width = max(
            (
                SuggestionFormatter.row_width(
                    SuggestionFormatter.format_row(
                        suggestion,
                        columns=render_columns,
                        command_column_width=command_column_width,
                    )
                )
                for suggestion in visible_suggestions
            ),
            default=0,
        )
        return max(18, min(row_width, render_columns))

    @staticmethod
    def row_width(row: "_RenderedSuggestionRow") -> int:
        return get_cwidth(f"{row.prefix}{row.label}{row.separator}{row.meta}")

    @staticmethod
    def format_row(
            suggestion: CompletionSuggestion,
            *,
            columns: int,
            command_column_width: int,
    ) -> "_RenderedSuggestionRow":
        if suggestion.kind == "agent":
            available = max(columns - 6, 16)
            label = SuggestionFormatter._format_unified_label(
                suggestion=suggestion,
                width=max(12, available),
            )
            meta = SuggestionFormatter._clean_text(suggestion.meta)
            meta_width = min(max(get_cwidth(meta), 0), 20)
            label_width = max(12, available - (meta_width + 2 if meta else 0))
            padded_label = SuggestionFormatter._pad_to_width(
                SuggestionFormatter._truncate_to_width(label, label_width),
                label_width,
            )
            rendered_meta = SuggestionFormatter._truncate_to_width(meta, max(available - label_width, 0))
            return _RenderedSuggestionRow(
                prefix="",
                label=padded_label,
                meta=rendered_meta,
                separator="" if rendered_meta else "",
            )
        icon = SuggestionFormatter._display_icon(suggestion)
        treat_as_unified = (
            suggestion.kind in _UNIFIED_SUGGESTION_KINDS
            or SuggestionFormatter._looks_like_file_suggestion(suggestion)
        )
        if treat_as_unified:
            icon_prefix = f"{icon} " if icon else ""
            icon_width = get_cwidth(icon_prefix)
            available = max(columns - 6, 16)
            meta_reserve = min(20, get_cwidth(SuggestionFormatter._clean_text(suggestion.meta)))
            separator_width = get_cwidth(" – ") if suggestion.meta.strip() else 0
            label_width = max(12, available - separator_width - meta_reserve - icon_width)
            label = SuggestionFormatter._format_unified_label(
                suggestion=suggestion,
                width=label_width,
            )
            full_label = f"{icon_prefix}{label}"
            meta_width = max(0, available - get_cwidth(full_label) - separator_width)
            meta = SuggestionFormatter._truncate_to_width(suggestion.meta, meta_width)
            separator = " – " if meta else ""
            return _RenderedSuggestionRow(
                prefix="",
                label=full_label,
                meta=meta,
                separator=separator,
            )

        max_name_width = max(12, int(columns * 0.4))
        display_text_width = min(max(command_column_width, 12), max_name_width)
        normalized_label = SuggestionFormatter._command_label(suggestion)
        if get_cwidth(normalized_label) > max(display_text_width - 2, 1):
            display_text = SuggestionFormatter._truncate_to_width(
                normalized_label,
                max(display_text_width - 2, 1),
            )
        else:
            display_text = normalized_label
        padded_display_text = SuggestionFormatter._pad_to_width(display_text, display_text_width)
        meta_width = max(0, columns - display_text_width - 4)
        meta = SuggestionFormatter._truncate_to_width(suggestion.meta, meta_width)
        return _RenderedSuggestionRow(label=padded_display_text, meta=meta)

    @staticmethod
    def _display_icon(suggestion: CompletionSuggestion) -> str:
        explicit = _suggestion_icon(suggestion.kind)
        if explicit:
            return explicit
        if SuggestionFormatter._looks_like_file_suggestion(suggestion):
            return "+"
        return ""

    @staticmethod
    def _looks_like_file_suggestion(suggestion: CompletionSuggestion) -> bool:
        if suggestion.kind != "generic":
            return False
        label = SuggestionFormatter._clean_text(suggestion.label)
        meta = SuggestionFormatter._clean_text(suggestion.meta).lower()
        if not label or label.startswith("/"):
            return False
        basename = label.rstrip("/").rsplit("/", 1)[-1]
        if "/" in label:
            return True
        if "." in basename and not basename.startswith("."):
            return True
        return "file" in meta or "directory" in meta or "workspace" in meta

    @staticmethod
    def _command_label(suggestion: CompletionSuggestion) -> str:
        return SuggestionFormatter._normalize_label(
            suggestion=suggestion,
            text=suggestion.label,
        )

    @staticmethod
    def _format_unified_label(*, suggestion: CompletionSuggestion, width: int) -> str:
        normalized_label = SuggestionFormatter._normalize_label(
            suggestion=suggestion,
            text=suggestion.label,
        )
        if suggestion.kind in {"file", "directory"}:
            return SuggestionFormatter._truncate_middle(normalized_label, width)
        if suggestion.kind == "mcp_resource":
            return SuggestionFormatter._truncate_to_width(normalized_label, min(width, 30))
        return SuggestionFormatter._truncate_to_width(normalized_label, width)

    @staticmethod
    def _normalize_label(*, suggestion: CompletionSuggestion, text: str) -> str:
        clean = SuggestionFormatter._clean_text(text)
        if not clean:
            return ""
        if suggestion.kind in {"file", "directory"}:
            return SuggestionFormatter._strip_known_prefix(clean, "+")
        if suggestion.kind == "agent":
            return SuggestionFormatter._strip_known_prefix(clean, "*")
        if suggestion.kind == "mcp_resource":
            return SuggestionFormatter._strip_known_prefix(clean, "◇")
        if suggestion.kind == "command":
            return SuggestionFormatter._strip_known_prefix(clean, "+")
        return clean

    @staticmethod
    def _strip_known_prefix(text: str, prefix: str) -> str:
        token = f"{prefix} "
        if text.startswith(token):
            return text[len(token):].lstrip()
        return text

    @staticmethod
    def _clean_text(text: str) -> str:
        return " ".join((text or "").split())

    @staticmethod
    def _truncate_to_width(text: str, width: int) -> str:
        clean = SuggestionFormatter._clean_text(text)
        if width <= 0:
            return ""
        if get_cwidth(clean) <= width:
            return clean
        if width <= 1:
            return "…"
        return f"{SuggestionFormatter._slice_to_width(clean, width - 1)}…"

    @staticmethod
    def _truncate_middle(text: str, width: int) -> str:
        clean = SuggestionFormatter._clean_text(text)
        if width <= 0:
            return ""
        if get_cwidth(clean) <= width:
            return clean
        if width <= 1:
            return "…"
        if width == 2:
            return SuggestionFormatter._slice_to_width(clean, 1) + "…"
        head = (width - 1) // 2
        tail = width - head - 1
        return (
            f"{SuggestionFormatter._slice_to_width(clean, head)}"
            f"…{SuggestionFormatter._slice_tail_to_width(clean, tail)}"
        )

    @staticmethod
    def _pad_to_width(text: str, width: int) -> str:
        padding = max(width - get_cwidth(text), 0)
        return text + (" " * padding)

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
    def _slice_tail_to_width(text: str, width: int) -> str:
        if width <= 0:
            return ""
        result = ""
        consumed = 0
        for character in reversed(text):
            char_width = get_cwidth(character)
            if consumed + char_width > width:
                break
            result = character + result
            consumed += char_width
        return result


@dataclass(frozen=True)
class _RenderedSuggestionRow:
    label: str
    prefix: str = ""
    meta: str = ""
    separator: str = ""
