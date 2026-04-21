from __future__ import annotations

import re

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.tui.models import TranscriptBlock, TranscriptLine


_TRANSCRIPT_PREFIX_RE = re.compile(r"^(?:❯ |● |⋯ |↪ |  ⎿  |  ⎿ |     |  )")
_NON_COPYABLE_KINDS = frozenset({"intro", "divider", "pending"})
_COPYABLE_KINDS = frozenset({"content", "tool", "team_notice", "queued"})


def _render_message_actions_bar(
        block: TranscriptBlock | None,
        *,
        expanded: bool,
) -> FormattedText:
    if block is None:
        return FormattedText([])

    fragments: list[tuple[str, str]] = []
    actions: list[tuple[str, str]] = []

    if can_toggle_message_actions_block(block):
        actions.append(("enter", "collapse" if expanded else "expand"))
    elif can_edit_message_actions_block(block):
        actions.append(("enter", "edit"))
    if copy_text_for_block(block):
        actions.append(("c", "copy"))
    primary_label = copy_primary_label_for_block(block)
    if primary_label:
        actions.append(("p", f"copy {primary_label}"))

    for index, (key, label) in enumerate(actions):
        if index > 0:
            fragments.append(("class:message_actions.separator", " · "))
        fragments.append(("class:message_actions.key", key))
        fragments.append(("class:message_actions.text", f" {label}"))
    return FormattedText(fragments)


def render_message_actions_bar(
        block: TranscriptBlock | None,
        *,
        expanded: bool = False,
) -> FormattedText:
    return _render_message_actions_bar(block, expanded=expanded)


def is_message_actions_navigable_block(block: TranscriptBlock) -> bool:
    return bool(
        can_edit_message_actions_block(block)
        or copy_text_for_block(block)
        or copy_primary_text_for_block(block)
    )


def is_message_actions_user_block(block: TranscriptBlock) -> bool:
    return (
        bool(block.prompt_preview.strip())
        and block.source_role == "user"
        and block.kind == "content"
        and block.action_kind in {"none", "user"}
    )


def can_edit_message_actions_block(block: TranscriptBlock) -> bool:
    return is_message_actions_user_block(block)


def can_toggle_message_actions_block(block: TranscriptBlock) -> bool:
    return block.action_kind == "collapsed_tool" and bool(block.expanded_lines)


def copy_primary_label_for_block(block: TranscriptBlock) -> str:
    if block.action_kind not in {"none", "tool"}:
        return ""
    if block.kind != "tool":
        return ""
    if not block.primary_action_text.strip():
        return ""
    return block.primary_action_label.strip() or "input"


def copy_primary_text_for_block(block: TranscriptBlock) -> str:
    if not copy_primary_label_for_block(block):
        return ""
    return block.primary_action_text.strip()


def copy_text_for_block(block: TranscriptBlock) -> str:
    if is_message_actions_user_block(block):
        return block.prompt_preview.strip()
    if not _is_copyable_block(block):
        return ""
    if can_toggle_message_actions_block(block):
        return _normalized_lines(block.expanded_lines) or _normalized_block_text(block)

    return _normalized_block_text(block)


def _is_copyable_block(block: TranscriptBlock) -> bool:
    if block.kind in _NON_COPYABLE_KINDS:
        return False
    return block.kind in _COPYABLE_KINDS


def _normalized_block_text(block: TranscriptBlock) -> str:
    return _normalized_lines(block.lines)


def _normalized_lines(lines_input: tuple[TranscriptLine, ...]) -> str:
    lines: list[str] = []
    for line in lines_input:
        normalized = _normalized_copy_line(line.plain_text)
        if normalized:
            lines.append(normalized)
    return "\n".join(lines).strip()


def _normalized_copy_line(text: str) -> str:
    normalized = text.rstrip()
    if not normalized:
        return ""
    while True:
        stripped = _TRANSCRIPT_PREFIX_RE.sub("", normalized, count=1)
        if stripped == normalized:
            break
        normalized = stripped
    return normalized.rstrip()
