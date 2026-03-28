from __future__ import annotations

import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List

from we0_agent.common.domain.entities.permission import PermissionAskedPayload, Reply
from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.core.im.models import IMAction, IMAttachment, IMPendingQuestion
from we0_agent.core.session.message import (
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
)
from we0_agent.core.session.session import MessageWithParts

_ABSOLUTE_PATH_RE = re.compile(r"(?P<path>/[^\s<>()\[\]{}\"']+)")


@dataclass(slots=True)
class IMMessageContext:
    platform: str
    chat_id: str
    sender_id: str
    thread_id: str | None = None
    sender_name: str | None = None
    sender_username: str | None = None
    message_id: str | None = None
    chat_type: str | None = None
    mentions_bot: bool = False
    reply_to_bot: bool = False
    command_name: str | None = None
    sticker_emoji: str | None = None
    attachment_count: int = 0

    def render(self) -> str:
        lines = [
            "[IM Context]",
            f"Platform: {self.platform}",
            f"Chat ID: {self.chat_id}",
            f"Sender ID: {self.sender_id}",
        ]
        if self.thread_id:
            lines.append(f"Thread ID: {self.thread_id}")
        if self.chat_type:
            lines.append(f"Chat Type: {self.chat_type}")
            lines.append(
                "Conversation Style: group"
                if self.chat_type in {"group", "supergroup"}
                else "Conversation Style: private"
            )
        if self.sender_name:
            lines.append(f"Sender Name: {self.sender_name}")
        if self.sender_username:
            normalized = (
                self.sender_username
                if self.sender_username.startswith("@")
                else f"@{self.sender_username}"
            )
            lines.append(f"Sender Username: {normalized}")
        if self.chat_type in {"group", "supergroup"}:
            lines.append(f"Bot Mentioned: {'yes' if self.mentions_bot else 'no'}")
            lines.append(f"Replying To You: {'yes' if self.reply_to_bot else 'no'}")
        if self.command_name:
            lines.append(f"Telegram Command: {self.command_name}")
        if self.sticker_emoji:
            lines.append(f"Sticker Emoji: {self.sticker_emoji}")
        if self.attachment_count > 0:
            lines.append(f"Attachment Count: {self.attachment_count}")
        if self.message_id:
            lines.append(f"Message ID: {self.message_id}")
            lines.append(f"Message Tag: [msg:{self.message_id}]")
        return "\n".join(lines)


def render_assistant_text(message: MessageWithParts) -> str:
    texts = [
        part.text.strip()
        for part in message.parts
        if isinstance(part, TextPart) and part.text.strip()
    ]
    if texts:
        return "\n\n".join(texts).strip()

    tool_lines: List[str] = []
    for part in message.parts:
        if not isinstance(part, ToolPart):
            continue
        if isinstance(part.state, ToolStateCompleted):
            title = part.state.title or part.tool
            tool_lines.append(f"{title}: completed")
        elif isinstance(part.state, ToolStateError):
            title = part.tool
            error = (part.state.error or "").strip() or "unknown error"
            tool_lines.append(f"{title}: {error}")
    return "\n".join(tool_lines).strip()


def extract_outbound_attachments(text: str) -> tuple[str, list[IMAttachment]]:
    """Extract existing absolute file paths from model text replies."""

    raw_text = text or ""
    cleaned = raw_text
    attachments: list[IMAttachment] = []
    seen: set[str] = set()

    for match in _ABSOLUTE_PATH_RE.finditer(raw_text):
        raw_path = match.group("path").strip()
        candidate = Path(raw_path)
        if not candidate.is_absolute() or not candidate.is_file():
            continue

        resolved = candidate.resolve().as_posix()
        if resolved in seen:
            cleaned = cleaned.replace(raw_path, "")
            continue

        attachments.append(_attachment_from_path(Path(resolved)))
        seen.add(resolved)
        cleaned = cleaned.replace(f"`{raw_path}`", "")
        cleaned = cleaned.replace(raw_path, "")

    cleaned = "\n".join(line.rstrip() for line in cleaned.splitlines())
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, attachments


def build_im_context_text(
        *,
        platform: str,
        chat_id: str,
        thread_id: str | None,
        sender_id: str,
        sender_name: str | None,
        sender_username: str | None,
        message_id: str | None,
        chat_type: str | None = None,
        mentions_bot: bool = False,
        reply_to_bot: bool = False,
        command_name: str | None = None,
        sticker_emoji: str | None = None,
        attachment_count: int = 0,
) -> str:
    return IMMessageContext(
        platform=platform,
        chat_id=chat_id,
        thread_id=thread_id,
        sender_id=sender_id,
        sender_name=sender_name,
        sender_username=sender_username,
        message_id=message_id,
        chat_type=chat_type,
        mentions_bot=mentions_bot,
        reply_to_bot=reply_to_bot,
        command_name=command_name,
        sticker_emoji=sticker_emoji,
        attachment_count=attachment_count,
    ).render()


def _attachment_from_path(path: Path) -> IMAttachment:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if mime.startswith("image/"):
        kind = "image"
    elif mime.startswith("audio/"):
        kind = "audio"
    elif mime.startswith("video/"):
        kind = "video"
    else:
        kind = "file"
    return IMAttachment(
        kind=kind,
        mime=mime,
        path=path.as_posix(),
        filename=path.name,
    )


def format_question_prompt(payload: QuestionAskedPayload) -> str:
    lines = ["I need your input before I can continue.", ""]
    for index, question in enumerate(payload.questions, start=1):
        lines.append(f"{index}. {question.header}: {question.question}")
        for option_index, option in enumerate(question.options, start=1):
            desc = f" - {option.description}" if option.description else ""
            lines.append(f"   {option_index}. {option.label}{desc}")
        if question.multiSelect:
            lines.append("   Reply with comma-separated choices or custom text.")
        else:
            lines.append("   Reply with the option number, option label, or custom text.")
        lines.append("")

    if len(payload.questions) > 1:
        lines.append("Reply with one line per question, in order.")
    lines.extend([
        "",
        "Reply with reject / cancel to stop this question.",
    ])
    return "\n".join(lines).strip()


def build_question_actions(payload: QuestionAskedPayload) -> list[IMAction]:
    actions: list[IMAction] = []
    if len(payload.questions) == 1:
        question = payload.questions[0]
        if not question.multiSelect:
            for index, option in enumerate(question.options, start=1):
                actions.append(IMAction(
                    id=f"question:{index}",
                    label=option.label,
                    value=option.label,
                    style="primary" if index == 1 else "default",
                    metadata={"question_header": question.header},
                ))
    actions.append(IMAction(
        id="question:reject",
        label="Cancel",
        value="__reject__",
        style="danger",
    ))
    return actions


def parse_question_reply(
        pending: IMPendingQuestion,
        raw_text: str,
) -> list[list[str]]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty reply. Please send an option number, label, or custom text.")

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(pending.questions) == 1 and not lines:
        lines = [text]
    if len(pending.questions) == 1 and len(lines) == 1:
        return [_parse_question_line(pending.questions[0], lines[0])]
    if len(lines) < len(pending.questions):
        raise ValueError(
            f"Expected {len(pending.questions)} line(s), but only received {len(lines)}."
        )

    answers: list[list[str]] = []
    for index, question in enumerate(pending.questions):
        answers.append(_parse_question_line(question, lines[index]))
    return answers


def should_reject_question_reply(raw_text: str) -> bool:
    normalized = _normalize_permission_reply_text(raw_text)
    return _matches_permission_alias(
        normalized,
        ("__reject__", "reject", "cancel", "拒绝", "取消", "算了", "不用了"),
    )


def _format_permission_scope(patterns: list[str]) -> list[str]:
    if not patterns:
        return ["- *"]
    return [f"- {pattern}" for pattern in patterns]


def format_permission_prompt(payload: PermissionAskedPayload) -> str:
    permission_label = str(payload.permission).replace("_", " ")
    lines = [
        "Permission is required before I can continue.",
        f"Permission: {permission_label}",
        "",
        "This request applies to:",
        *_format_permission_scope(payload.patterns),
        "",
        "If you choose always, this project will remember:",
        *_format_permission_scope(payload.always),
    ]
    if payload.message:
        lines.extend(["", payload.message])
    lines.extend([
        "",
        "Tap a button below, or reply with one of:",
        "- once / 同意一次 / 允许一次",
        "- always / 总是允许 / 永久允许（当前项目）",
        "- reject / 拒绝 / 不允许",
        "",
        "Reply with one of:",
        "- once",
        "- always (persist for this project)",
        "- reject",
        "",
        "You can append a message after the choice, for example:",
        "once proceed with this command",
    ])
    return "\n".join(lines).strip()


def build_permission_actions(payload: PermissionAskedPayload) -> list[IMAction]:
    return [
        IMAction(
            id="permission:once",
            label="Allow once",
            value="once",
            style="primary",
            metadata={"permission": payload.permission},
        ),
        IMAction(
            id="permission:always",
            label="Always allow in this project",
            value="always",
            metadata={"permission": payload.permission},
        ),
        IMAction(
            id="permission:reject",
            label="Reject",
            value="reject",
            style="danger",
            metadata={"permission": payload.permission},
        ),
    ]


def parse_permission_reply(raw_text: str) -> tuple[Reply, str | None]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty reply. Use once, always, or reject.")

    tokens = text.split(maxsplit=1)
    choice = tokens[0].lower()
    message = tokens[1].strip() if len(tokens) > 1 else None

    if choice in {"once", "yes", "y", "allow"}:
        return "once", message
    if choice in {"always", "a"}:
        return "always", message
    if choice in {"reject", "deny", "no", "n"}:
        return "reject", message
    normalized = _normalize_permission_reply_text(text)
    if _matches_permission_alias(
            normalized,
            (
                    "always",
                    "总是允许",
                    "永久允许",
                    "一直允许",
                    "始终允许",
                    "本项目总是允许",
                    "本项目永久允许",
                    "项目内总是允许",
                    "项目内永久允许",
            ),
    ):
        return "always", message
    if _matches_permission_alias(normalized, ("reject", "deny", "拒绝", "不同意", "不允许", "不要", "不行")):
        return "reject", message
    if _matches_permission_alias(normalized, ("once", "allow", "同意", "我同意", "允许", "可以", "好", "好的", "行")):
        return "once", message
    raise ValueError("Invalid reply. Use once, always, or reject.")


def _normalize_permission_reply_text(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text.strip().lower(), flags=re.UNICODE)


def _matches_permission_alias(text: str, aliases: tuple[str, ...]) -> bool:
    return any(text == alias or text.startswith(alias) for alias in aliases if alias)


def _parse_question_line(question: dict, line: str) -> list[str]:
    options = question.get("options") or []
    multi_select = bool(question.get("multiSelect"))
    tokens = [line] if not multi_select else [t.strip() for t in line.split(",") if t.strip()]
    if not tokens:
        raise ValueError("Empty answer. Please reply with a valid choice or custom text.")

    answers: list[str] = []
    for token in tokens:
        answers.append(_resolve_option_label(options, token))
    return answers


def _resolve_option_label(options: Iterable[dict], token: str) -> str:
    stripped = token.strip()
    if not stripped:
        raise ValueError("Reply contained an empty choice.")

    if stripped.isdigit():
        index = int(stripped) - 1
        option_list = list(options)
        if 0 <= index < len(option_list):
            label = str(option_list[index].get("label") or "").strip()
            if label:
                return label

    lowered = stripped.lower()
    for option in options:
        label = str(option.get("label") or "").strip()
        if label and label.lower() == lowered:
            return label
    return stripped
