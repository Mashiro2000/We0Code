from __future__ import annotations

from html import unescape
import re

from rich.console import Group, RenderableType
from rich.text import Text

from we0_agent.common.domain.entities.bus_message import SessionRevert
from we0_agent.core.session.message import (
    AssistantMessage,
    FilePart,
    ReasoningPart,
    StepFinishPart,
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.ui.console import console, render_markdown
from we0_agent.ui.layout import render_brand_mark
from we0_agent.ui.tool_labels import fallback_tool_label
from we0_agent.ui.welcome import print_welcome_card


def reset_terminal_view() -> None:
    try:
        console.file.write("\x1b[3J")
        flush = getattr(console.file, "flush", None)
        if callable(flush):
            flush()
    except Exception:
        pass
    console.clear(home=True)


def _render_tool_part(part: ToolPart) -> RenderableType | None:
    state = part.state
    title = state.title if isinstance(state, (ToolStateRunning, ToolStateCompleted)) else ""
    label = title or fallback_tool_label(part.tool, state.input)

    header = Text()
    dot_style = "red" if isinstance(state, ToolStateError) else "green"
    header.append("⏺ ", style=dot_style)
    header.append(part.tool, style="bold white")
    if label:
        header.append(f"({label})", style="grey50")

    if isinstance(state, ToolStateCompleted):
        output = (state.output or "").strip()
        if not output or output == "(no output)":
            return Group(header, Text("  ⎿ Done", style="grey50"))
        lines = [line for line in output.splitlines() if line.strip()]
        if not lines:
            return Group(header, Text("  ⎿ Done", style="grey50"))
        rendered: list[RenderableType] = [header]
        for line in lines[:4]:
            short = line if len(line) <= 120 else f"{line[:119]}…"
            rendered.append(Text(f"  ⎿ {short}", style="grey50"))
        if len(lines) > 4:
            rendered.append(Text(f"  ⎿ … +{len(lines) - 4} more lines", style="grey50"))
        return Group(*rendered)

    if isinstance(state, ToolStateError):
        error = (state.error or "").strip() or "Tool execution failed"
        return Group(header, Text(f"  ⎿ {error}", style="red"))

    return None


def _extract_tokens_total(tokens: object | None) -> int:
    if tokens is None:
        return 0
    cache = getattr(tokens, "cache", None)
    cache_read = int(getattr(cache, "read", 0) or 0) if cache is not None else 0
    cache_write = int(getattr(cache, "write", 0) or 0) if cache is not None else 0
    input_tokens = int(getattr(tokens, "input", 0) or 0)
    output_tokens = int(getattr(tokens, "output", 0) or 0)
    reasoning_tokens = int(getattr(tokens, "reasoning", 0) or 0)

    total = getattr(tokens, "total", None)
    if isinstance(total, (int, float)) and total > 0:
        reduced = int(total) - cache_read
        if reduced > 0:
            return reduced
        return int(total)
    reduced = input_tokens + output_tokens + reasoning_tokens + cache_write
    if reduced > 0:
        return reduced
    return 0


def visible_messages(
        messages: list[MessageWithParts],
        revert: SessionRevert | None,
) -> list[MessageWithParts]:
    if revert is None:
        return list(messages)

    visible: list[MessageWithParts] = []
    found_boundary = False
    for msg in messages:
        if msg.info.id != revert.message_id:
            visible.append(msg)
            continue

        found_boundary = True
        if revert.part_id:
            keep_parts = []
            for part in msg.parts:
                if part.id == revert.part_id:
                    break
                keep_parts.append(part)
            if keep_parts:
                visible.append(MessageWithParts(info=msg.info, parts=keep_parts))
        break

    if not found_boundary:
        return list(messages)
    return visible


def visible_token_total(
        messages: list[MessageWithParts],
        revert: SessionRevert | None,
) -> int:
    total = 0
    for item in visible_messages(messages, revert):
        if not isinstance(item.info, AssistantMessage):
            continue
        step_finish = next(
            (part for part in reversed(item.parts) if isinstance(part, StepFinishPart)),
            None,
        )
        if step_finish is not None:
            total += _extract_tokens_total(step_finish.tokens)
            continue
        total += _extract_tokens_total(item.info.tokens)
    return total


async def load_session_visible_token_total(session_id: str) -> int:
    row = await Session.get(session_id)
    if row is None:
        return 0
    info = Session.from_row(row)
    messages = await Session.stream_messages(session_id)
    return visible_token_total(messages, revert=info.revert)


def _render_user_message(text: str) -> RenderableType:
    lines = text.splitlines() or [""]
    if len(lines) == 1:
        return Text(f"❯ {lines[0]}", style="bold white")
    rendered: list[RenderableType] = [Text(f"❯ {lines[0]}", style="bold white")]
    for line in lines[1:]:
        rendered.append(Text(f"  {line}", style="white"))
    return Group(*rendered)


_TEAM_MESSAGE_BLOCK_RE = re.compile(
    r"<teammate-message(?P<attrs>[^>]*)>\s*(?P<body>.*?)\s*</teammate-message>",
    re.DOTALL,
)
_TEAM_MESSAGE_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def _parse_teammate_message_attrs(raw: str) -> dict[str, str]:
    return {
        key: unescape(value)
        for key, value in _TEAM_MESSAGE_ATTR_RE.findall(raw)
    }


def _markdown_block_quote(text: str) -> str:
    lines = text.splitlines() or [""]
    return "\n".join(
        f"> {line}" if line else ">"
        for line in lines
    )


def _render_teammate_messages(raw_text: str) -> RenderableType:
    matches = list(_TEAM_MESSAGE_BLOCK_RE.finditer(raw_text))
    if not matches:
        return render_markdown(raw_text, prefix="⎿ ")

    rendered: list[RenderableType] = []
    for index, match in enumerate(matches):
        attrs = _parse_teammate_message_attrs(match.group("attrs"))
        teammate_id = attrs.get("teammate_id", "teammate").strip() or "teammate"
        summary = attrs.get("summary", "").strip()
        color = attrs.get("color", "").strip() or "#60a5fa"
        header = Text()
        header.append(f"@{teammate_id}", style=f"bold {color}")
        header.append("❯", style="bold white")
        if summary:
            header.append(f" {summary}", style="white")
        rendered.append(header)

        body = match.group("body").strip("\n")
        if body:
            rendered.append(render_markdown(_markdown_block_quote(body)))
        if index != len(matches) - 1:
            rendered.append(Text(""))

    return Group(*rendered)


def _user_image_label(part: FilePart, index: int) -> str:
    filename = (part.filename or "").strip()
    match = re.fullmatch(r"pasted-image-(\d+)(?:\.[^.]+)?", filename)
    if match is not None:
        return f"[Image #{match.group(1)}]"
    return f"[Image #{index}]"


def _render_user_message_with_images(text: str, image_labels: list[str]) -> RenderableType:
    lines = text.splitlines() if text else []
    first_line = lines[0] if lines else ""
    rendered: list[RenderableType] = [Text(f"❯ {first_line}" if first_line else "❯", style="bold white")]
    for line in lines[1:]:
        rendered.append(Text(f"  {line}", style="white"))
    for label in image_labels:
        rendered.append(Text(f"  ⎿  {label}", style="grey70"))
    if len(rendered) == 1:
        return rendered[0]
    return Group(*rendered)


def render_session_transcript(
        messages: list[MessageWithParts],
        *,
        revert: SessionRevert | None = None,
) -> RenderableType:
    visible = visible_messages(messages, revert)
    blocks: list[RenderableType] = []

    def _append(block: RenderableType) -> None:
        if blocks:
            blocks.append(Text(""))
        blocks.append(block)

    for mwp in visible:
        if isinstance(mwp.info, UserMessage):
            teammate_parts = [
                part
                for part in mwp.parts
                if (
                    isinstance(part, TextPart)
                    and part.synthetic
                    and not part.ignored
                    and part.text.strip()
                    and (part.metadata or {}).get("source") == "team_message"
                )
            ]
            for teammate_part in teammate_parts:
                _append(_render_teammate_messages(teammate_part.text.strip()))

            texts = [
                part.text.strip()
                for part in mwp.parts
                if isinstance(part, TextPart) and not part.synthetic and not part.ignored and part.text.strip()
            ]
            image_parts = [
                part
                for part in mwp.parts
                if isinstance(part, FilePart) and part.mime.startswith("image/")
            ]
            if texts or image_parts:
                _append(
                    _render_user_message_with_images(
                        "\n".join(texts),
                        [_user_image_label(part, index) for index, part in enumerate(image_parts, start=1)],
                    )
                )
            continue

        if not isinstance(mwp.info, AssistantMessage):
            continue

        for part in mwp.parts:
            if isinstance(part, ReasoningPart) and part.text.strip():
                _append(Text(part.text, style="italic red"))
            elif isinstance(part, TextPart) and part.text.strip():
                _append(render_markdown(part.text, prefix="⏺ "))
            elif isinstance(part, ToolPart):
                rendered = _render_tool_part(part)
                if rendered is not None:
                    _append(rendered)

    if not blocks:
        return Text("")
    return Group(*blocks)


def render_repaint_view(rendered: RenderableType, *, include_brand: bool = True) -> RenderableType:
    if not include_brand:
        return rendered
    if isinstance(rendered, Text) and not rendered.plain:
        return render_brand_mark()
    return Group(render_brand_mark(), Text(""), rendered)


async def repaint_session_transcript(
        session_id: str,
        *,
        show_welcome: bool = False,
        app_name: str = "we0",
) -> None:
    row = await Session.get(session_id)
    if row is None:
        return
    info = Session.from_row(row)
    messages = await Session.stream_messages(session_id)
    reset_terminal_view()
    if show_welcome:
        print_welcome_card(name=app_name, session_id=session_id)
        console.print()
    rendered = render_session_transcript(messages, revert=info.revert)
    console.print(render_repaint_view(rendered, include_brand=not show_welcome))
