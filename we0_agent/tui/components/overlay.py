from __future__ import annotations

from dataclasses import dataclass
import re
from typing import TypeGuard, cast

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth

from we0_agent.common.settings.ui_theme import ThemeSetting
from we0_agent.tui.components.transcript_lines import _word_diff_opcodes
from we0_agent.tui.models import OverlayItem, OverlayState, TranscriptChunk, TranscriptLine
from we0_agent.tui.panel_search import (
    SEARCH_BOX_LINE_COUNT,
    PanelSearchRenderer,
    PanelSearchState,
)
from we0_agent.tui.prompt_local_panel import (
    PromptLocalPanelFormatter,
    PromptLocalPanelLine,
    PromptLocalPanelSpec,
)
from we0_agent.tui.theme import ThemePalette, TuiThemeCatalog
from we0_agent.tui.theme_tokens import style as themed_style


_MODEL_PICKER_HEADER_LINE_COUNT = 3
_MODEL_PICKER_MAX_VISIBLE_ITEMS = 10
_PROMPT_LOCAL_MODEL_PICKER_MAX_VISIBLE_ITEMS = 6
_THEME_PICKER_PREVIEW_SAMPLE = (
    "function greet() {",
    '  console.log("Hello, World!");',
    '  console.log("Hello, we0!");',
    "}",
)
_THEME_PICKER_WORD_DIFF_MAX_CHANGED_RATIO = 0.4


@dataclass(slots=True, frozen=True)
class _ThemePickerRenderLine:
    style: str = ""
    text: str = ""
    transcript_line: TranscriptLine | None = None

    @property
    def plain_text(self) -> str:
        if self.transcript_line is not None:
            return self.transcript_line.plain_text
        return self.text


class OverlayChromeFormatter:
    @staticmethod
    def title(overlay: OverlayState, *, queued_count: int = 0) -> str:
        if overlay.kind == "permission" and overlay.permission_dialog is not None:
            title = overlay.permission_dialog.title.strip() or "Permission"
            worker = overlay.permission_dialog.worker_badge
            worker_text = f"  ·  @{worker.name}" if worker is not None and worker.name.strip() else ""
            return f" {title}{worker_text} "
        title = overlay.title.strip() or "Overlay"
        if overlay.kind == "command_palette":
            return f" {title} "
        if overlay.kind == "model_picker":
            return f" {title} "
        if overlay.kind == "theme_picker":
            return f" {title} "
        if overlay.kind == "history_search":
            return f" {title}  ·  recent prompts "
        if overlay.kind == "rewind_mode":
            return f" {title} "
        if overlay.kind == "permission":
            return f" {title}  ·  select approval policy{OverlayChromeFormatter._queue_suffix(queued_count)} "
        if overlay.kind == "question":
            return f" {title} "
        if overlay.kind == "shell_result":
            return f" {title}  ·  captured shell output "
        return f" {title} "

    @staticmethod
    def body_text(overlay: OverlayState) -> str:
        if overlay.kind == "permission" and overlay.permission_dialog is not None:
            subtitle = overlay.permission_dialog.subtitle.strip()
            question = overlay.permission_dialog.question.strip()
            parts = [part for part in (subtitle, question) if part]
            return "\n\n".join(parts)
        return overlay.body.strip()

    @staticmethod
    def hint_text(overlay: OverlayState) -> str:
        if overlay.kind == "model_picker":
            return " Enter to select · Esc to cancel "
        if overlay.kind == "theme_picker":
            return ""
        if overlay.kind == "rewind_mode":
            return " Enter restore  ↑↓ navigate  Esc cancel "
        if overlay.kind == "permission":
            selected = _selected_permission_option(overlay)
            show_tab_hint = (
                selected is not None
                and selected.amend_target is not None
                and overlay.permission_input_mode != selected.amend_target
            )
            suffix = " · Tab to amend" if show_tab_hint else ""
            return f" Esc to cancel{suffix} "
        if overlay.kind == "question":
            return " Enter to select  1-4 to jump  ↑/↓ to navigate  Esc to cancel "
        return ""

    @staticmethod
    def _queue_suffix(queued_count: int) -> str:
        if queued_count <= 0:
            return ""
        return f"  ·  +{queued_count} queued"


def render_overlay(overlay: OverlayState) -> str:
    if not overlay.visible:
        return ""

    lines: list[str] = []
    body = overlay.body.rstrip()
    if body:
        lines.extend(body.splitlines())

    if overlay.items:
        if lines:
            lines.append("")
        lines.append("Options")
        lines.extend(_render_items(overlay))

    if overlay.detail_lines:
        if lines:
            lines.append("")
        lines.append("Preview")
        for line in overlay.detail_lines:
            plain_text = line.plain_text
            lines.append(f"  {plain_text}" if plain_text else "")

    actions = _render_action_hint(overlay)
    if actions:
        if lines:
            lines.append("")
        lines.append(actions)

    return "\n".join(lines).rstrip()


def render_overlay_formatted_text(overlay: OverlayState) -> FormattedText:
    if not overlay.visible:
        return FormattedText([])

    fragments: list[tuple[str, str]] = []
    body = overlay.body.rstrip()
    if body:
        _append_block_lines(
            fragments,
            body.splitlines(),
            style="class:overlay.body",
        )

    if overlay.items:
        _append_blank_line(fragments)
        _append_line(fragments, "Options", "class:overlay.section")
        for index, item in enumerate(overlay.items):
            _append_blank_line(fragments)
            fragments.extend(
                _render_item_fragments(
                    overlay,
                    item,
                    selected=index == overlay.selected_index,
                    include_description=overlay.kind != "question",
                )
            )

    if overlay.detail_lines:
        _append_blank_line(fragments)
        _append_line(fragments, "Preview", "class:overlay.section")
        for line in overlay.detail_lines:
            _append_blank_line(fragments)
            _append_detail_line(fragments, line)

    actions = _render_action_hint(overlay)
    if actions:
        _append_blank_line(fragments)
        _append_line(fragments, actions, "class:overlay.hint")

    return FormattedText(fragments)

def render_model_picker_panel_formatted_text(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
        include_search_box: bool = True,
        pinned_top_line_count: int | None = None,
) -> FormattedText:
    if not overlay.visible or overlay.kind != "model_picker":
        return FormattedText([])

    lines, focus_line = _render_model_picker_lines(
        overlay,
        width=width,
        include_search_box=include_search_box,
    )
    visible_lines = _scroll_picker_lines(
        lines=lines,
        max_lines=max(height, 1),
        focus_line=focus_line,
        pinned_top_line_count=(
            pinned_top_line_count
            if pinned_top_line_count is not None
            else min(
                (SEARCH_BOX_LINE_COUNT if include_search_box else 0)
                + _MODEL_PICKER_HEADER_LINE_COUNT,
                max(height, 1),
            )
        ),
    )
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(visible_lines):
        if index > 0:
            fragments.append(("", "\n"))
        fragments.extend(_model_picker_line_fragments(line, width))
    return FormattedText(fragments)


def model_picker_body_line_count(
        overlay: OverlayState,
        *,
        width: int,
        include_search_box: bool = True,
) -> int:
    lines, _focus_line = _render_model_picker_lines(
        overlay,
        width=width,
        include_search_box=include_search_box,
    )
    return len(lines)


def render_prompt_local_model_picker_formatted_text(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
) -> FormattedText:
    if not overlay.visible or overlay.kind != "model_picker":
        return FormattedText([])

    compact_search = height <= 11
    lines, focus_line = _render_prompt_local_model_picker_lines(
        overlay,
        width=width,
        compact_search=compact_search,
    )
    return PromptLocalPanelFormatter.compose(
        spec=PromptLocalPanelSpec(
            width=max(width, 1),
            height=max(height, 1),
            lines=lines,
            hint="Enter to select · / to search · Esc to cancel",
            focus_line=focus_line,
            pinned_top_line_count=4 if compact_search else SEARCH_BOX_LINE_COUNT,
        ),
    )


def prompt_local_model_picker_preferred_height(
        overlay: OverlayState,
        *,
        width: int,
        max_height: int,
) -> int:
    if not overlay.visible or overlay.kind != "model_picker":
        return 0
    rendered = render_prompt_local_model_picker_formatted_text(
        overlay,
        width=width,
        height=max(max_height, 1),
    )
    return max(1, min(_formatted_text_line_count(rendered), max(max_height, 1)))


def render_theme_picker_panel_formatted_text(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
        pinned_top_line_count: int | None = None,
) -> FormattedText:
    if not overlay.visible or overlay.kind != "theme_picker":
        return FormattedText([])

    lines, focus_line = _render_theme_picker_lines(overlay, width=width)
    visible_lines = _scroll_theme_picker_lines(
        lines=lines,
        max_lines=max(height, 1),
        focus_line=focus_line,
        pinned_top_line_count=(
            pinned_top_line_count
            if pinned_top_line_count is not None
            else min(3, max(height, 1))
        ),
    )
    fragments: list[tuple[str, str]] = []
    for index, line in enumerate(visible_lines):
        if index > 0:
            _append_blank_line(fragments)
        if line.transcript_line is not None:
            _append_transcript_line(fragments, line.transcript_line)
        else:
            _append_line(fragments, _truncate_overlay_line(line.text, width), line.style)
    return FormattedText(fragments)


def theme_picker_body_line_count(
        overlay: OverlayState,
        *,
        width: int,
) -> int:
    lines, _focus_line = _render_theme_picker_lines(overlay, width=width)
    return len(lines)


def render_prompt_local_theme_picker_formatted_text(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
) -> FormattedText:
    if not overlay.visible or overlay.kind != "theme_picker":
        return FormattedText([])

    lines, focus_line = _render_prompt_local_theme_picker_lines(
        overlay,
        width=width,
        height=height,
    )
    return PromptLocalPanelFormatter.compose(
        spec=PromptLocalPanelSpec(
            width=max(width, 1),
            height=max(height, 1),
            lines=lines,
            hint="Enter to select · Esc to cancel",
            focus_line=focus_line,
            pinned_top_line_count=4,
        ),
    )


def prompt_local_theme_picker_preferred_height(
        overlay: OverlayState,
        *,
        width: int,
        max_height: int,
) -> int:
    if not overlay.visible or overlay.kind != "theme_picker":
        return 0
    rendered = render_prompt_local_theme_picker_formatted_text(
        overlay,
        width=width,
        height=max(max_height, 1),
    )
    return max(1, min(_formatted_text_line_count(rendered), max(max_height, 1)))


def render_prompt_local_picker_formatted_text(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
) -> FormattedText:
    if overlay.kind == "model_picker":
        return render_prompt_local_model_picker_formatted_text(
            overlay,
            width=width,
            height=height,
        )
    if overlay.kind == "theme_picker":
        return render_prompt_local_theme_picker_formatted_text(
            overlay,
            width=width,
            height=height,
        )
    return render_overlay_formatted_text(overlay)


def prompt_local_picker_preferred_height(
        overlay: OverlayState,
        *,
        width: int,
        max_height: int,
) -> int:
    if overlay.kind == "model_picker":
        return prompt_local_model_picker_preferred_height(
            overlay,
            width=width,
            max_height=max_height,
        )
    if overlay.kind == "theme_picker":
        return prompt_local_theme_picker_preferred_height(
            overlay,
            width=width,
            max_height=max_height,
        )
    return 0


def render_question_overlay_options_formatted_text(overlay: OverlayState) -> FormattedText:
    if not overlay.visible or overlay.kind != "question":
        return FormattedText([])

    fragments: list[tuple[str, str]] = []
    for index, item in enumerate(overlay.items):
        if index > 0:
            _append_blank_line(fragments)
            _append_blank_line(fragments)
        selected = index == overlay.selected_index
        pointer_style = (
            "class:overlay.question.selected.pointer"
            if selected
            else "class:overlay.question.pointer"
        )
        number_style = (
            "class:overlay.question.selected.number"
            if selected
            else "class:overlay.question.number"
        )
        label_style = (
            "class:overlay.question.selected.label"
            if selected
            else "class:overlay.question.label"
        )
        description_style = (
            "class:overlay.question.selected.description"
            if selected
            else "class:overlay.question.description"
        )
        pointer = "›" if selected else " "
        number = item.key_hint.strip() if item.key_hint.strip() else str(index + 1)
        fragments.append((pointer_style, f"{pointer} "))
        fragments.append((number_style, f"{number}. "))
        fragments.append((label_style, item.label))
        description = item.description.strip()
        if description:
            _append_blank_line(fragments)
            fragments.append((description_style, f"   {description}"))
    return FormattedText(fragments)


def render_permission_overlay_options_formatted_text(overlay: OverlayState) -> FormattedText:
    if not overlay.visible or overlay.kind != "permission":
        return FormattedText([])

    if overlay.permission_dialog is not None:
        return _render_permission_dialog_options_formatted_text(overlay)

    fragments: list[tuple[str, str]] = []
    for index, item in enumerate(overlay.items):
        if index > 0:
            _append_blank_line(fragments)
        selected = index == overlay.selected_index
        pointer_style = (
            "class:overlay.permission.selected.pointer"
            if selected
            else "class:overlay.permission.pointer"
        )
        key_style = (
            "class:overlay.permission.selected.key"
            if selected
            else "class:overlay.permission.key"
        )
        label_style = (
            "class:overlay.permission.selected.label"
            if selected
            else "class:overlay.permission.label"
        )
        description_style = (
            "class:overlay.permission.selected.description"
            if selected
            else "class:overlay.permission.description"
        )
        pointer = "›" if selected else " "
        key_hint = item.key_hint.strip() or str(index + 1)
        fragments.append((pointer_style, f"{pointer} "))
        fragments.append((key_style, f"[{key_hint}] "))
        fragments.append((label_style, item.label))
        if item.description:
            _append_blank_line(fragments)
            fragments.append((description_style, f"    {item.description}"))
    return FormattedText(fragments)


def _render_permission_dialog_options_formatted_text(overlay: OverlayState) -> FormattedText:
    dialog = overlay.permission_dialog
    if dialog is None:
        return FormattedText([])
    fragments: list[tuple[str, str]] = []
    for index, item in enumerate(dialog.options):
        if index > 0:
            _append_blank_line(fragments)
        selected = index == overlay.selected_index
        pointer_style = (
            "class:overlay.permission.selected.pointer"
            if selected
            else "class:overlay.permission.pointer"
        )
        number_style = (
            "class:overlay.permission.selected.number"
            if selected
            else "class:overlay.permission.number"
        )
        label_style = (
            "class:overlay.permission.selected.label"
            if selected
            else "class:overlay.permission.label"
        )
        input_style = (
            "class:overlay.permission.selected.input"
            if selected
            else "class:overlay.permission.input"
        )
        placeholder_style = (
            "class:overlay.permission.selected.placeholder"
            if selected
            else "class:overlay.permission.placeholder"
        )
        cursor_style = (
            "class:overlay.permission.selected.cursor"
            if selected
            else "class:overlay.permission.cursor"
        )
        pointer = "❯" if selected else " "
        fragments.append((pointer_style, f"{pointer} "))
        fragments.append((number_style, f"{index + 1}. "))
        fragments.append((label_style, item.label))
        if item.amend_target and overlay.permission_input_mode == item.amend_target:
            fragments.append((label_style, ", "))
            feedback = _permission_feedback_text(overlay, item.amend_target)
            if feedback:
                fragments.append((input_style, feedback))
            else:
                fragments.append((placeholder_style, item.placeholder))
            if selected:
                fragments.append((cursor_style, "█"))
    return FormattedText(fragments)


def render_question_overlay_preview_formatted_text(overlay: OverlayState) -> FormattedText:
    if not overlay.visible or overlay.kind != "question":
        return FormattedText([])

    return _render_detail_lines_formatted_text(
        overlay.detail_lines,
        empty_message="No preview available.",
    )


def render_permission_overlay_preview_formatted_text(overlay: OverlayState) -> FormattedText:
    if not overlay.visible or overlay.kind != "permission":
        return FormattedText([])

    return _render_detail_lines_formatted_text(
        overlay.detail_lines,
        empty_message="Select an action to review its effect.",
    )


def _render_detail_lines_formatted_text(
        detail_lines: list[TranscriptLine],
        *,
        empty_message: str,
) -> FormattedText:
    fragments: list[tuple[str, str]] = []
    if not detail_lines:
        _append_line(fragments, empty_message, "class:overlay.preview")
        return FormattedText(fragments)

    for index, line in enumerate(detail_lines):
        if index > 0:
            _append_blank_line(fragments)
        _append_transcript_line(fragments, line)
    return FormattedText(fragments)


def _render_items(overlay: OverlayState) -> list[str]:
    lines: list[str] = []
    include_description = overlay.kind != "question"
    selected_prefix = _selected_item_prefix(overlay)
    for index, item in enumerate(overlay.items):
        prefix = selected_prefix if index == overlay.selected_index else "  "
        lines.append(f"{prefix}{_render_item(item, include_description=include_description)}")
    return lines


def _render_item(item: OverlayItem, *, include_description: bool) -> str:
    head: list[str] = []
    if item.symbol:
        head.append(item.symbol)
    if item.key_hint:
        head.append(f"[{item.key_hint}]")
    head.append(item.label)
    rendered = " ".join(head)
    if include_description and item.description:
        return f"{rendered}  {item.description}"
    return rendered


def _render_item_fragments(
        overlay: OverlayState,
        item: OverlayItem,
        *,
        selected: bool,
        include_description: bool,
) -> list[tuple[str, str]]:
    prefix_style = "class:overlay.item.selected.prefix" if selected else "class:overlay.item.prefix"
    label_style = "class:overlay.item.selected.label" if selected else "class:overlay.item.label"
    meta_style = "class:overlay.item.selected.meta" if selected else "class:overlay.item.meta"

    selected_prefix = _selected_item_prefix(overlay)
    fragments: list[tuple[str, str]] = [(prefix_style, selected_prefix if selected else "  ")]
    if item.symbol:
        fragments.append((meta_style, f"{item.symbol} "))
    if item.key_hint:
        fragments.append((meta_style, f"[{item.key_hint}] "))
    fragments.append((label_style, item.label))
    if include_description and item.description:
        fragments.append((meta_style, f"  {item.description}"))
    return fragments


def _selected_item_prefix(overlay: OverlayState) -> str:
    if overlay.kind == "rewind_mode":
        return "❯ "
    return "› "


def _render_model_picker_lines(
        overlay: OverlayState,
        *,
        width: int,
        include_search_box: bool = True,
        max_visible_items: int = _MODEL_PICKER_MAX_VISIBLE_ITEMS,
) -> tuple[list[PromptLocalPanelLine], int | None]:
    lines: list[PromptLocalPanelLine] = []
    if include_search_box:
        search_state = PanelSearchState(
            query=overlay.query,
            active=overlay.search_active,
        )
        PanelSearchRenderer.append_search_box(
            lines,
            width=max(width, 24),
            state=search_state,
            placeholder="models",
        )
    lines.append((themed_style("text", bold=True), "  Enabled chat models"))
    lines.append((themed_style("inactive"), f"  {len(overlay.items)} shown"))

    focus_line: int | None = None
    number_width = max(len(str(len(overlay.items))), 1) if overlay.items else 1
    if overlay.items:
        scrollable = len(overlay.items) > max_visible_items
        windowed_items, has_above, has_below = _windowed_picker_items(
            list(overlay.items),
            overlay.selected_index,
            max_visible=max_visible_items,
        )
        if scrollable:
            lines.append((themed_style("subtle"), "  ↑") if has_above else ("", ""))
        for index, item in windowed_items:
            selected = index == overlay.selected_index
            num = str(index + 1).rjust(number_width)
            prefix_style = themed_style("accent", bold=True) if selected else themed_style("inactive")
            number_style = themed_style("accent", bold=True) if selected else themed_style("inactive")
            label_style = (
                themed_style("accent", bold=True)
                if selected
                else (themed_style("success") if item.symbol else themed_style("text"))
            )
            row: list[tuple[str, str]] = [
                ("", "  "),
                (prefix_style, "❯ " if selected else "  "),
                (number_style, f"{num}. "),
                (label_style, item.label),
            ]
            if item.description:
                row.extend([
                    (themed_style("subtle"), f" · {item.description}"),
                ])
            lines.append(row)
            if selected:
                focus_line = len(lines) - 1
        if scrollable:
            lines.append((themed_style("subtle"), "  ↓") if has_below else ("", ""))
    else:
        lines.append(("", ""))
        empty_message = overlay.body.strip() or "No enabled models available."
        lines.append((themed_style("subtle"), f"  {empty_message}"))
    return lines, focus_line


def _render_prompt_local_model_picker_lines(
        overlay: OverlayState,
        *,
        width: int,
        compact_search: bool = False,
) -> tuple[list[PromptLocalPanelLine], int | None]:
    lines: list[PromptLocalPanelLine] = []
    search_state = PanelSearchState(
        query=overlay.query,
        active=overlay.search_active,
    )
    if compact_search:
        _append_compact_search_box(
            lines,
            width=max(width, 24),
            state=search_state,
            placeholder="models",
        )
    else:
        PanelSearchRenderer.append_search_box(
            lines,
            width=max(width, 24),
            state=search_state,
            placeholder="models",
        )
    lines.append(
        (
            themed_style("text", bold=True),
            f"  {(overlay.title.strip() or 'Select model')}",
        )
    )
    body_lines, focus_line = _render_model_picker_lines(
        overlay,
        width=width,
        include_search_box=False,
        max_visible_items=_PROMPT_LOCAL_MODEL_PICKER_MAX_VISIBLE_ITEMS,
    )
    if len(body_lines) >= 2:
        lines.append(body_lines[1])
        lines.extend(body_lines[2:])
    else:
        lines.extend(body_lines)
    adjusted_focus_line = (
        focus_line + (4 if compact_search else SEARCH_BOX_LINE_COUNT)
        if focus_line is not None
        else None
    )
    return lines, adjusted_focus_line


def _append_compact_search_box(
        lines: list[PromptLocalPanelLine],
        *,
        width: int,
        state: PanelSearchState,
        placeholder: str,
) -> None:
    inner_width = max(width - 6, 16)
    content, is_placeholder = PanelSearchRenderer.search_content(
        state,
        placeholder=placeholder,
    )
    visible = PanelSearchRenderer._fit(content, inner_width - 4)
    padding = max(inner_width - 4 - len(visible), 0)
    border_style = themed_style("subtle")
    content_style = themed_style("subtle") if is_placeholder else themed_style("inactive")
    instruction_style = themed_style("subtle")

    lines.append((border_style, f"  ╭{'─' * inner_width}╮"))
    lines.append(
        [
            (border_style, "  │ "),
            (content_style, "⌕ "),
            (content_style, visible),
            (content_style, " " * padding),
            (border_style, " │"),
        ]
    )
    lines.append((border_style, f"  ╰{'─' * inner_width}╯"))
    lines.append(
        (
            instruction_style,
            f"  {PanelSearchRenderer.instruction_text(state)}",
        )
    )


def _render_theme_picker_lines(
        overlay: OverlayState,
        *,
        width: int,
) -> tuple[list[_ThemePickerRenderLine], int | None]:
    preview_setting = _selected_theme_setting(overlay)
    preview_palette = TuiThemeCatalog.palette(preview_setting)
    current_setting = _current_theme_picker_setting(overlay)
    content_width = max(width - 2, 24)
    divider = "┄" * content_width
    number_width = max(len(str(len(overlay.items))), 1)

    lines: list[_ThemePickerRenderLine] = [
        _ThemePickerRenderLine(),
        _ThemePickerRenderLine(
            style=_theme_line_style(preview_palette, role="headline"),
            text="  Choose the text style that looks best with your terminal",
        ),
        _ThemePickerRenderLine(),
    ]
    focus_line: int | None = None

    for index, item in enumerate(overlay.items):
        selected = index == overlay.selected_index
        is_current = item.value == current_setting
        pointer = "›" if selected else " "
        number = f"{index + 1}.".rjust(number_width + 1)
        suffix = " ✓" if is_current else ""
        label_role = "option"
        if selected:
            label_role = "selected_option"
        elif is_current:
            label_role = "current_option"
        lines.append(
            _ThemePickerRenderLine(
                transcript_line=TranscriptLine(
                    chunks=(
                        TranscriptChunk("  ", ""),
                        TranscriptChunk(f"{pointer} ", _theme_line_style(preview_palette, role="selected_pointer" if selected else "option")),
                        TranscriptChunk(f"{number} ", _theme_line_style(preview_palette, role="selected_number" if selected else "option")),
                        TranscriptChunk(
                            item.label,
                            _theme_line_style(preview_palette, role=label_role),
                        ),
                        TranscriptChunk(
                            suffix,
                            _theme_line_style(preview_palette, role="current_option"),
                        ) if suffix else TranscriptChunk("", ""),
                    ),
                ),
            )
        )
        if selected:
            focus_line = len(lines) - 1

    preview_lines = _build_theme_picker_preview_lines(
        preview_palette,
        width=max(width - 2, 24),
    )
    lines.extend([
        _ThemePickerRenderLine(),
        _ThemePickerRenderLine(
            style=_theme_line_style(preview_palette, role="divider"),
            text=f"  {divider}",
        ),
        *[_ThemePickerRenderLine(transcript_line=line) for line in preview_lines],
        _ThemePickerRenderLine(
            style=_theme_line_style(preview_palette, role="divider"),
            text=f"  {divider}",
        ),
        _ThemePickerRenderLine(
            style=_theme_line_style(preview_palette, role="meta"),
            text=f"  Syntax theme: {TuiThemeCatalog.syntax_theme_label(preview_setting)}",
        ),
        _ThemePickerRenderLine(),
        _ThemePickerRenderLine(
            style=_theme_line_style(preview_palette, role="footer"),
            text="  Enter to select · Esc to cancel",
        ),
    ])
    return lines, focus_line


def _render_prompt_local_theme_picker_lines(
        overlay: OverlayState,
        *,
        width: int,
        height: int,
) -> tuple[list[PromptLocalPanelLine], int | None]:
    del height
    theme_lines, focus_line = _render_theme_picker_lines(overlay, width=width)
    lines: list[PromptLocalPanelLine] = [
        (
            themed_style("accent", bold=True),
            f"  {(overlay.title.strip() or 'Theme')}",
        ),
        ("", ""),
    ]
    for index, line in enumerate(theme_lines):
        if index == 0:
            continue
        if index >= len(theme_lines) - 2:
            continue
        lines.append(_theme_picker_prompt_local_line(line))
    adjusted_focus_line = focus_line + 2 if focus_line is not None else None
    return lines, adjusted_focus_line


def _theme_picker_prompt_local_line(line: _ThemePickerRenderLine) -> PromptLocalPanelLine:
    if line.transcript_line is not None:
        return [
            (chunk.style or "", chunk.text)
            for chunk in line.transcript_line.chunks
        ]
    return (line.style, line.text)


def _formatted_text_line_count(text: FormattedText) -> int:
    plain = "".join(fragment for _style, fragment, *_rest in text)
    if not plain:
        return 1
    return plain.count("\n") + 1


def _selected_theme_setting(overlay: OverlayState) -> ThemeSetting:
    if overlay.items and 0 <= overlay.selected_index < len(overlay.items):
        value = overlay.items[overlay.selected_index].value
        return cast(ThemeSetting, value)
    return TuiThemeCatalog.current_setting()


def _current_theme_picker_setting(overlay: OverlayState) -> ThemeSetting:
    for item in overlay.items:
        if item.symbol.strip():
            return cast(ThemeSetting, item.value)
    return TuiThemeCatalog.current_setting()


def _theme_line_style(
        palette: ThemePalette,
        *,
        role: str,
) -> str:
    if role == "headline":
        return "bold fg:default"
    if role == "option":
        return "fg:default"
    if role == "selected_option":
        return f"bold fg:{palette.suggestion}"
    if role == "current_option":
        return f"bold fg:{palette.success}"
    if role == "selected_pointer":
        return f"bold fg:{palette.suggestion}"
    if role == "selected_number":
        return "fg:default"
    if role == "divider":
        return f"fg:{palette.subtle}"
    if role == "code":
        return f"fg:{palette.inactive}"
    if role == "removed":
        return f"bg:{palette.diff_removed} fg:{palette.text} bold"
    if role == "added":
        return f"bg:{palette.diff_added} fg:{palette.text} bold"
    if role == "meta":
        return "fg:default dim"
    if role == "footer":
        return "italic fg:default dim"
    return "fg:default"


def _pad_theme_preview_line(text: str, width: int) -> str:
    return text.ljust(max(width, len(text)))


def _scroll_theme_picker_lines(
        *,
        lines: list[_ThemePickerRenderLine],
        max_lines: int,
        focus_line: int | None,
        pinned_top_line_count: int = 0,
) -> list[_ThemePickerRenderLine]:
    if len(lines) <= max_lines:
        return lines

    effective_pinned_top_line_count = min(
        max(pinned_top_line_count, 0),
        max(max_lines - 1, 0),
    )

    if 0 < effective_pinned_top_line_count < max_lines:
        pinned = lines[:effective_pinned_top_line_count]
        body_lines = lines[effective_pinned_top_line_count:]
        if not body_lines:
            return pinned[:max_lines]
        body_window = max_lines - effective_pinned_top_line_count
        body_focus = None
        if focus_line is not None and focus_line >= effective_pinned_top_line_count:
            body_focus = focus_line - effective_pinned_top_line_count
        body_visible = _scroll_theme_picker_lines(
            lines=body_lines,
            max_lines=body_window,
            focus_line=body_focus,
            pinned_top_line_count=0,
        )
        return list(pinned) + body_visible

    target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
    start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
    end = start + max_lines
    visible = list(lines[start:end])
    if start > 0 and visible:
        visible[0] = _ThemePickerRenderLine(style=themed_style("subtle"), text="  ↑")
    if end < len(lines) and visible:
        visible[-1] = _ThemePickerRenderLine(style=themed_style("subtle"), text="  ↓")
    return visible


def _build_theme_picker_preview_lines(
        palette: ThemePalette,
        *,
        width: int,
) -> list[TranscriptLine]:
    removed_ranges, added_ranges = _theme_picker_word_diff_ranges(
        _THEME_PICKER_PREVIEW_SAMPLE[1],
        _THEME_PICKER_PREVIEW_SAMPLE[2],
    )
    return [
        _render_theme_picker_code_line(
            _THEME_PICKER_PREVIEW_SAMPLE[0],
            palette=palette,
            row_width=width,
            kind="context",
        ),
        _render_theme_picker_code_line(
            _THEME_PICKER_PREVIEW_SAMPLE[1],
            palette=palette,
            row_width=width,
            kind="removed",
            changed_ranges=removed_ranges,
        ),
        _render_theme_picker_code_line(
            _THEME_PICKER_PREVIEW_SAMPLE[2],
            palette=palette,
            row_width=width,
            kind="added",
            changed_ranges=added_ranges,
        ),
        _render_theme_picker_code_line(
            _THEME_PICKER_PREVIEW_SAMPLE[3],
            palette=palette,
            row_width=width,
            kind="context",
        ),
    ]


def _theme_picker_word_diff_ranges(
        old_text: str,
        new_text: str,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    old_tokens, new_tokens, opcodes = _word_diff_opcodes(old_text, new_text)
    total_length = len(old_text) + len(new_text)
    changed_length = sum(
        sum(len(token) for token in old_tokens[i1:i2])
        + sum(len(token) for token in new_tokens[j1:j2])
        for tag, i1, i2, j1, j2 in opcodes
        if tag != "equal"
    )
    if total_length <= 0 or changed_length / total_length > _THEME_PICKER_WORD_DIFF_MAX_CHANGED_RATIO:
        return [], []

    old_ranges: list[tuple[int, int]] = []
    new_ranges: list[tuple[int, int]] = []
    old_offset = 0
    new_offset = 0
    for tag, i1, i2, j1, j2 in opcodes:
        old_part = "".join(old_tokens[i1:i2])
        new_part = "".join(new_tokens[j1:j2])
        if tag != "equal":
            if old_part:
                old_ranges.append((old_offset, old_offset + len(old_part)))
            if new_part:
                new_ranges.append((new_offset, new_offset + len(new_part)))
        old_offset += len(old_part)
        new_offset += len(new_part)
    return old_ranges, new_ranges


def _render_theme_picker_code_line(
        text: str,
        *,
        palette: ThemePalette,
        row_width: int,
        kind: str,
        changed_ranges: list[tuple[int, int]] | None = None,
) -> TranscriptLine:
    is_ansi_diff = palette.tool_diff_added_bg == ""
    if kind == "removed":
        segments = (
            [(text, palette.tool_diff_removed_fg)]
            if is_ansi_diff
            else _theme_picker_javascript_segments(text, palette)
        )
        line_bg = palette.picker_diff_removed_bg
        word_bg = palette.picker_diff_removed_word_bg
        dim = palette.picker_diff_removed_dimmed
    elif kind == "added":
        segments = (
            [(text, palette.diff_added)]
            if is_ansi_diff
            else _theme_picker_javascript_segments(text, palette)
        )
        line_bg = palette.picker_diff_added_bg
        word_bg = palette.picker_diff_added_word_bg
        dim = False
    else:
        segments = _theme_picker_javascript_segments(text, palette)
        line_bg = None
        word_bg = None
        dim = False

    chunks = [
        TranscriptChunk(" ", ""),
        *_theme_picker_segment_chunks(
            segments,
            line_bg=line_bg,
            word_bg=word_bg,
            changed_ranges=changed_ranges or [],
            dim=dim,
        ),
    ]
    pad_style = _theme_picker_code_style(
        palette.picker_diff_foreground,
        background=line_bg,
        dim=dim,
    ) if line_bg else None
    return _render_theme_picker_padded_line(
        chunks,
        row_width=row_width,
        pad_style=pad_style,
    )


def _theme_picker_javascript_segments(
        text: str,
        palette: ThemePalette,
) -> list[tuple[str, str]]:
    structured = palette.structured_diff
    if text == "function greet() {":
        return [
            ("function", structured.storage),
            (" ", structured.foreground),
            ("greet", structured.title),
            ("()", structured.punctuation),
            (" ", structured.foreground),
            ("{", structured.punctuation),
        ]
    console_match = re.fullmatch(
        r'(?P<indent>\s*)(?P<object>console)(?P<dot>\.)(?P<method>log)(?P<open>\()(?P<string>".*")(?P<close>\);)',
        text,
    )
    if console_match is not None:
        return [
            (console_match.group("indent"), structured.foreground),
            (console_match.group("object"), structured.built_in),
            (console_match.group("dot"), structured.punctuation),
            (console_match.group("method"), structured.variable),
            (console_match.group("open"), structured.punctuation),
            (console_match.group("string"), structured.string),
            (console_match.group("close"), structured.punctuation),
        ]
    if text == "}":
        return [("}", structured.punctuation)]
    return [(text, structured.foreground)]


def _theme_picker_segment_chunks(
        segments: list[tuple[str, str]],
        *,
        line_bg: str | None,
        word_bg: str | None,
        changed_ranges: list[tuple[int, int]],
        dim: bool,
) -> list[TranscriptChunk]:
    chunks: list[TranscriptChunk] = []
    offset = 0
    for text, foreground in segments:
        if not text:
            continue
        segment_start = offset
        segment_end = offset + len(text)
        boundaries = {segment_start, segment_end}
        for range_start, range_end in changed_ranges:
            if range_end <= segment_start or range_start >= segment_end:
                continue
            boundaries.add(max(segment_start, range_start))
            boundaries.add(min(segment_end, range_end))
        sorted_boundaries = sorted(boundaries)
        for start, end in zip(sorted_boundaries, sorted_boundaries[1:]):
            if end <= start:
                continue
            local_start = start - segment_start
            local_end = end - segment_start
            part = text[local_start:local_end]
            in_changed_range = any(
                range_start <= start and end <= range_end
                for range_start, range_end in changed_ranges
            )
            background = word_bg if in_changed_range and word_bg else line_bg
            chunks.append(
                TranscriptChunk(
                    part,
                    _theme_picker_code_style(
                        foreground,
                        background=background,
                        dim=dim,
                    ),
                )
            )
        offset = segment_end
    return chunks


def _theme_picker_code_style(
        foreground: str,
        *,
        background: str | None = None,
        dim: bool = False,
) -> str:
    parts = [f"fg:{foreground}"]
    if background:
        parts.append(f"bg:{background}")
    if dim:
        parts.append("dim")
    return " ".join(parts)


def _render_theme_picker_padded_line(
        chunks: list[TranscriptChunk],
        *,
        row_width: int,
        pad_style: str | None,
) -> TranscriptLine:
    used_width = sum(get_cwidth(chunk.text) for chunk in chunks)
    padding = max(row_width - used_width, 0)
    if padding > 0 and pad_style:
        chunks = [*chunks, TranscriptChunk(" " * padding, pad_style)]
    return TranscriptLine(chunks=tuple(chunks))


def _append_block_lines(
        fragments: list[tuple[str, str]],
        lines: list[str],
        *,
        style: str,
) -> None:
    for index, line in enumerate(lines):
        if index > 0:
            _append_blank_line(fragments)
        _append_line(fragments, line, style)


def _append_line(fragments: list[tuple[str, str]], text: str, style: str) -> None:
    fragments.append((style, text))


def _append_blank_line(fragments: list[tuple[str, str]]) -> None:
    fragments.append(("", "\n"))


def _append_detail_line(
        fragments: list[tuple[str, str]],
        line: TranscriptLine,
) -> None:
    if not line.plain_text:
        return
    fragments.append(("class:overlay.preview", "  "))
    _append_transcript_line(fragments, line)


def _append_transcript_line(
        fragments: list[tuple[str, str]],
        line: TranscriptLine,
) -> None:
    if not line.chunks:
        return
    if not line.plain_text:
        fragments.append(("class:overlay.preview", ""))
        return
    for chunk in line.chunks:
        fragments.append((chunk.style or "class:overlay.preview", chunk.text))


def _render_action_hint(overlay: OverlayState) -> str:
    if overlay.kind == "command_palette":
        return "Enter open  Esc close  ↑↓ move"
    if overlay.kind == "model_picker":
        return ""
    if overlay.kind == "rewind_mode":
        return ""
    if overlay.kind == "permission":
        return OverlayChromeFormatter.hint_text(overlay).strip()
    if overlay.kind == "question":
        return "Enter select  1-4 jump  ↑↓ navigate  Esc cancel"
    if overlay.kind == "help":
        return "Esc close"
    if overlay.kind == "shell_result":
        return "Enter close  Esc close"
    return "Esc close"


def _selected_permission_option(overlay: OverlayState):
    dialog = overlay.permission_dialog
    if dialog is None or not dialog.options:
        return None
    index = max(0, min(overlay.selected_index, len(dialog.options) - 1))
    return dialog.options[index]


def _permission_feedback_text(
        overlay: OverlayState,
        target,
) -> str:
    if target == "once":
        return overlay.permission_once_feedback
    if target == "reject":
        return overlay.permission_reject_feedback
    return ""


def _scroll_picker_lines(
        *,
        lines: list[PromptLocalPanelLine],
        max_lines: int,
        focus_line: int | None,
        pinned_top_line_count: int = 0,
) -> list[PromptLocalPanelLine]:
    if len(lines) <= max_lines:
        return lines

    effective_pinned_top_line_count = min(
        max(pinned_top_line_count, 0),
        max(max_lines - 1, 0),
    )

    if 0 < effective_pinned_top_line_count < max_lines:
        pinned = lines[:effective_pinned_top_line_count]
        body_lines = lines[effective_pinned_top_line_count:]
        if not body_lines:
            return pinned[:max_lines]
        body_window = max_lines - effective_pinned_top_line_count
        body_focus = None
        if focus_line is not None and focus_line >= effective_pinned_top_line_count:
            body_focus = focus_line - effective_pinned_top_line_count
        body_visible = _scroll_picker_lines(
            lines=body_lines,
            max_lines=body_window,
            focus_line=body_focus,
            pinned_top_line_count=0,
        )
        return list(pinned) + body_visible

    target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
    start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
    end = start + max_lines
    visible = list(lines[start:end])
    if start > 0 and visible:
        visible[0] = (themed_style("subtle"), "  ↑")
    if end < len(lines) and visible:
        visible[-1] = (themed_style("subtle"), "  ↓")
    return visible


def _windowed_picker_items[T](
        items: list[T],
        focus_index: int,
        *,
        max_visible: int,
) -> tuple[list[tuple[int, T]], bool, bool]:
    if len(items) <= max_visible:
        return list(enumerate(items)), False, False
    bounded_focus = max(0, min(focus_index, len(items) - 1))
    start = min(max(bounded_focus - max_visible + 1, 0), len(items) - max_visible)
    end = start + max_visible
    return list(enumerate(items[start:end], start=start)), start > 0, end < len(items)


def _model_picker_line_fragments(
        line: PromptLocalPanelLine,
        width: int,
) -> list[tuple[str, str]]:
    if _is_simple_overlay_fragment(line):
        style, text = line
        truncated = _truncate_overlay_line(text, width)
        check_pos = truncated.find(" ✓")
        if check_pos >= 0:
            fragments: list[tuple[str, str]] = []
            if check_pos > 0:
                fragments.append((style, truncated[:check_pos]))
            fragments.append((themed_style("success"), " ✓"))
            rest = truncated[check_pos + 2:]
            if rest:
                fragments.append((style, rest))
            return fragments
        return [(style, truncated)]
    fragment_line = cast(list[tuple[str, str]] | tuple[tuple[str, str], ...], line)
    return _truncate_overlay_fragments(list(fragment_line), width)


def _is_simple_overlay_fragment(line: PromptLocalPanelLine) -> TypeGuard[tuple[str, str]]:
    return (
        isinstance(line, tuple)
        and len(line) == 2
        and isinstance(line[0], str)
        and isinstance(line[1], str)
    )


def _scroll_rewind_overlay_fragment_lines(
        *,
        lines: list[list[tuple[str, str]]],
        max_lines: int,
        focus_line: int | None,
        pinned_top_line_count: int = 0,
) -> list[list[tuple[str, str]]]:
    if len(lines) <= max_lines:
        return lines

    if 0 < pinned_top_line_count < max_lines:
        pinned = lines[:pinned_top_line_count]
        body_lines = lines[pinned_top_line_count:]
        if not body_lines:
            return pinned[:max_lines]
        body_window = max_lines - pinned_top_line_count
        body_focus = None
        if focus_line is not None and focus_line >= pinned_top_line_count:
            body_focus = focus_line - pinned_top_line_count
        body_visible = _scroll_rewind_overlay_fragment_lines(
            lines=body_lines,
            max_lines=body_window,
            focus_line=body_focus,
            pinned_top_line_count=0,
        )
        return list(pinned) + body_visible

    target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
    start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
    end = start + max_lines
    return list(lines[start:end])


def _truncate_overlay_line(text: str, width: int) -> str:
    limit = max(width, 1)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:1]
    return text[: limit - 1] + "…"


def _truncate_overlay_fragments(
        fragments: list[tuple[str, str]],
        width: int,
) -> list[tuple[str, str]]:
    limit = max(width, 1)
    if not fragments:
        return []

    consumed = 0
    output: list[tuple[str, str]] = []
    for style, text in fragments:
        if consumed >= limit:
            break
        kept_chars: list[str] = []
        for character in text:
            char_width = max(get_cwidth(character), 0)
            if consumed + char_width > limit:
                break
            kept_chars.append(character)
            consumed += char_width
        if kept_chars:
            output.append((style, "".join(kept_chars)))
        if len(kept_chars) != len(text):
            break

    plain_text = "".join(text for _style, text in fragments)
    if sum(max(get_cwidth(character), 0) for character in plain_text) <= limit:
        return output
    if limit <= 1:
        ellipsis_style = output[-1][0] if output else fragments[0][0]
        return [(ellipsis_style, "…")]

    current_width = sum(
        max(get_cwidth(character), 0)
        for _style, text in output
        for character in text
    )
    while output and current_width >= limit:
        style, text = output[-1]
        if not text:
            output.pop()
            continue
        trimmed = text[:-1]
        current_width -= max(get_cwidth(text[-1]), 0)
        if trimmed:
            output[-1] = (style, trimmed)
        else:
            output.pop()
    ellipsis_style = output[-1][0] if output else fragments[0][0]
    output.append((ellipsis_style, "…"))
    return output
