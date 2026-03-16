from __future__ import annotations

import re
from typing import Iterable, List

from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.core.im.models import IMAction, IMPendingPermission, IMPendingQuestion
from we0_agent.core.session.message import (
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
)
from we0_agent.core.session.session import MessageWithParts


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


def build_im_context_text(
    *,
    platform: str,
    chat_id: str,
    thread_id: str | None,
    sender_id: str,
    sender_name: str | None,
    message_id: str | None,
) -> str:
    lines = [
        "[IM Context]",
        f"Platform: {platform}",
        f"Chat ID: {chat_id}",
        f"Sender ID: {sender_id}",
    ]
    if thread_id:
        lines.append(f"Thread ID: {thread_id}")
    if sender_name:
        lines.append(f"Sender Name: {sender_name}")
    if message_id:
        lines.append(f"Message ID: {message_id}")
    return "\n".join(lines)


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


def format_permission_prompt(payload: PermissionAskedPayload) -> str:
    patterns = ", ".join(payload.patterns) if payload.patterns else "*"
    lines = [
        "Permission is required before I can continue.",
        f"Permission: {payload.permission}",
        f"Patterns: {patterns}",
    ]
    if payload.message:
        lines.extend(["", payload.message])
    lines.extend([
        "",
        "Tap a button below, or reply with one of:",
        "- once / 同意 / 允许",
        "- always / 总是允许 / 永久允许",
        "- reject / 拒绝 / 不允许",
        "",
        "Reply with one of:",
        "- once",
        "- always",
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
            label="Always allow",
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


def parse_permission_reply(raw_text: str) -> tuple[str, str | None]:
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
    if _matches_permission_alias(normalized, ("always", "总是允许", "永久允许", "一直允许", "始终允许")):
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
