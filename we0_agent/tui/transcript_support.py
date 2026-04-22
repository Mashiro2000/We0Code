from __future__ import annotations

import json
import re
from hashlib import md5
from html import unescape
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from we0_agent.common.domain.entities.bus_message import SessionRevert
from we0_agent.core.session.message import AssistantMessage, StepFinishPart, Tokens
from we0_agent.core.session.message_access import TokenUsageReader
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.tui.rich_console import render_markdown
from we0_agent.tui.theme import TuiThemeCatalog
from we0_agent.tui.theme_tokens import resolve_teammate_color, resolve_teammate_rich_color

_TEAM_LEAD_NAME = "team-lead"

_TEAM_MESSAGE_BLOCK_RE = re.compile(
    r"<teammate-message(?P<attrs>[^>]*)>\s*(?P<body>.*?)\s*</teammate-message>",
    re.DOTALL,
)
_TEAM_MESSAGE_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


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
                info = msg.info
                if (
                        isinstance(info, AssistantMessage)
                        and not any(isinstance(part, StepFinishPart) for part in keep_parts)
                ):
                    info = info.model_copy(update={
                        "finish": None,
                        "tokens": Tokens(),
                        "cost": 0.0,
                    })
                visible.append(MessageWithParts(info=info, parts=keep_parts))
        break

    if not found_boundary:
        return list(messages)
    return visible


class SessionContextTokenCounter:
    @staticmethod
    def visible_total(
            messages: list[MessageWithParts],
            revert: SessionRevert | None,
    ) -> int:
        return SessionContextTokenCounter.count(
            SessionContextTokenCounter._visible_context_messages(messages, revert)
        )

    @staticmethod
    def count(messages: list[MessageWithParts]) -> int:
        usage_index = SessionContextTokenCounter._last_tracked_usage_index(
            messages,
            floor_index=SessionContextTokenCounter._baseline_floor_index(messages),
        )
        if usage_index < 0:
            return SessionContextTokenCounter._estimate_message_payload(messages)

        assistant_info = messages[usage_index].info
        if not isinstance(assistant_info, AssistantMessage):
            return SessionContextTokenCounter._estimate_message_payload(messages)

        baseline = TokenUsageReader.score(assistant_info.tokens)
        if baseline <= 0:
            return SessionContextTokenCounter._estimate_message_payload(messages)

        return baseline + SessionContextTokenCounter._estimate_message_payload(
            messages[usage_index + 1:]
        )

    @staticmethod
    def _visible_context_messages(
            messages: list[MessageWithParts],
            revert: SessionRevert | None,
    ) -> list[MessageWithParts]:
        visible = visible_messages(messages, revert)

        from we0_agent.core.session.helper.loop_helper import filter_compacted

        return filter_compacted(visible)

    @staticmethod
    def _baseline_floor_index(messages: list[MessageWithParts]) -> int:
        from we0_agent.core.session.helper.loop_helper import CompactionModelHistoryBuilder

        boundary = CompactionModelHistoryBuilder._latest_boundary(messages)
        if boundary is None:
            return 0
        return boundary.summary_index + 1

    @staticmethod
    def _last_tracked_usage_index(
            messages: list[MessageWithParts],
            *,
            floor_index: int = 0,
    ) -> int:
        for index in range(len(messages) - 1, floor_index - 1, -1):
            if SessionContextTokenCounter._has_visible_tracked_usage(messages[index]):
                return index
        return -1

    @staticmethod
    def _has_visible_tracked_usage(message: MessageWithParts) -> bool:
        info = message.info
        if not isinstance(info, AssistantMessage):
            return False
        if info.error is not None or not info.finish:
            return False
        if int(info.tokens.input or 0) <= 0 and TokenUsageReader.score(info.tokens) <= 0:
            return False
        return any(isinstance(part, StepFinishPart) for part in message.parts)

    @staticmethod
    def _estimate_message_payload(messages: list[MessageWithParts]) -> int:
        if not messages:
            return 0

        from we0_agent.core.session.helper.loop_helper import messages_to_model

        model_messages = messages_to_model(messages)
        return sum(
            SessionContextTokenCounter._estimate_payload_tokens(item)
            for item in model_messages
        )

    @staticmethod
    def _estimate_payload_tokens(payload: Any) -> int:
        if payload is None:
            return 0
        if isinstance(payload, str):
            return SessionContextTokenCounter._estimate_tokens(payload)
        try:
            serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        except TypeError:
            serialized = str(payload)
        return SessionContextTokenCounter._estimate_tokens(serialized)

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len(text) // 4)


def visible_token_total(
        messages: list[MessageWithParts],
        revert: SessionRevert | None,
) -> int:
    return SessionContextTokenCounter.visible_total(messages, revert)


async def load_session_visible_token_total(session_id: str) -> int:
    row = await Session.get(session_id)
    if row is None:
        return 0
    info = Session.from_row(row)
    messages = await Session.stream_messages(session_id)
    return SessionContextTokenCounter.visible_total(messages, revert=info.revert)


def render_user_message_with_images(text: str, image_labels: list[str]) -> RenderableType:
    palette = TuiThemeCatalog.palette()
    user_style = f"{palette.user_message_text_color} on {palette.user_message_background}"
    user_meta_style = palette.inactive
    lines = text.splitlines() if text else []
    first_line = lines[0] if lines else ""
    rendered: list[RenderableType] = [Text(f"❯ {first_line}" if first_line else "❯", style=user_style)]
    for line in lines[1:]:
        rendered.append(Text(f"  {line}", style=user_style))
    for label in image_labels:
        rendered.append(Text(f"  ⎿  {label}", style=user_meta_style))
    if len(rendered) == 1:
        return rendered[0]
    return Group(*rendered)


def render_teammate_messages(raw_text: str) -> RenderableType:
    palette = TuiThemeCatalog.palette()
    matches = list(_TEAM_MESSAGE_BLOCK_RE.finditer(raw_text))
    if not matches:
        return render_markdown(raw_text, prefix="⎿ ")

    rendered: list[RenderableType] = []
    for index, match in enumerate(matches):
        attrs = _parse_teammate_message_attrs(match.group("attrs"))
        teammate_id = attrs.get("teammate_id", "teammate").strip() or "teammate"
        display_name = _display_teammate_name(teammate_id)
        summary = attrs.get("summary", "").strip()
        header_color = _resolve_member_color(
            teammate_id,
            color=(attrs.get("color") or "").strip() or None,
            is_lead=teammate_id == _TEAM_LEAD_NAME,
        )
        rich_header_color = resolve_teammate_rich_color(header_color)
        header = Text()
        header.append(f"@{display_name}", style=rich_header_color)
        header.append("❯", style=rich_header_color)
        if summary:
            header.append(f" {summary}", style=palette.text)
        rendered.append(header)

        body = match.group("body").strip("\n")
        if body:
            for line in body.splitlines() or [""]:
                body_line = Text()
                body_line.append("│ ", style=rich_header_color)
                body_line.append(line, style=palette.text)
                rendered.append(body_line)
        if index != len(matches) - 1:
            rendered.append(Text(""))

    return Group(*rendered)


def _parse_teammate_message_attrs(raw: str) -> dict[str, str]:
    return {
        key: unescape(value)
        for key, value in _TEAM_MESSAGE_ATTR_RE.findall(raw)
    }


def _resolve_member_color(
        agent_name: str,
        *,
        color: str | None = None,
        is_lead: bool = False,
) -> str:
    palette = TuiThemeCatalog.palette()
    if color and color.strip():
        return resolve_teammate_color(color.strip())
    if is_lead or agent_name == _TEAM_LEAD_NAME:
        return palette.team_lead
    digest = md5(agent_name.encode("utf-8")).digest()
    return palette.teammate_palette[digest[0] % len(palette.teammate_palette)]


def _display_teammate_name(agent_name: str) -> str:
    normalized = agent_name.strip()
    return normalized or "teammate"
