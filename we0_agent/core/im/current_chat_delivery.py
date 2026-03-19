from __future__ import annotations

import shlex
from dataclasses import dataclass

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.models import IMInboundMessage
from we0_agent.core.session.message import ToolPart, ToolStateCompleted, UserMessage
from we0_agent.core.session.session import MessageWithParts


@dataclass(slots=True)
class CurrentChatToolDelivery:
    suppress_direct_reply: bool = False
    group_log_text: str | None = None


def collect_current_chat_tool_delivery(
        messages: list[MessageWithParts],
        inbound: IMInboundMessage,
) -> CurrentChatToolDelivery:
    last_user_idx = -1
    for index, message in enumerate(messages):
        if isinstance(message.info, UserMessage):
            last_user_idx = index

    if last_user_idx < 0:
        return CurrentChatToolDelivery()

    for message in messages[last_user_idx + 1:]:
        delivery = _message_tool_delivery_for_current_chat(message, inbound)
        if delivery.suppress_direct_reply:
            return delivery
    return CurrentChatToolDelivery()


def _message_tool_delivery_for_current_chat(
        message: MessageWithParts,
        inbound: IMInboundMessage,
) -> CurrentChatToolDelivery:
    for part in message.parts:
        if not isinstance(part, ToolPart):
            continue
        if part.tool != Constants.ToolNames.BASH:
            continue
        if not isinstance(part.state, ToolStateCompleted):
            continue
        command = str(part.state.input.get("command") or "").strip()
        if not command:
            continue
        delivery = _bash_delivery_for_current_chat(command, inbound)
        if delivery.suppress_direct_reply:
            return delivery
    return CurrentChatToolDelivery()


def _bash_delivery_for_current_chat(
        command: str,
        inbound: IMInboundMessage,
) -> CurrentChatToolDelivery:
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return CurrentChatToolDelivery()

    for index, token in enumerate(tokens):
        if token != "alma":
            continue
        remainder = tokens[index + 1:]
        if len(remainder) >= 2 and remainder[0] == "dm":
            args = _extract_alma_args(remainder[1:], limit=2)
            if len(args) >= 2 and _is_current_private_chat_target(args[0], inbound):
                return CurrentChatToolDelivery(suppress_direct_reply=True)
        if len(remainder) >= 3 and remainder[:2] == ["group", "send"]:
            args = _extract_alma_args(remainder[2:], limit=2)
            if len(args) >= 2 and _is_current_group_chat_target(args[0], inbound):
                return CurrentChatToolDelivery(
                    suppress_direct_reply=True,
                    group_log_text=args[1],
                )
        if len(remainder) >= 3 and remainder[:2] == ["msg", "sticker"]:
            args = _extract_alma_args(remainder[2:], limit=2)
            if args and _is_current_chat_target(args[0], inbound):
                return CurrentChatToolDelivery(
                    suppress_direct_reply=True,
                    group_log_text="[sticker]" if _is_group_message(inbound) else None,
                )
    return CurrentChatToolDelivery()


def _extract_alma_args(tokens: list[str], *, limit: int) -> list[str]:
    args: list[str] = []
    index = 0
    while index < len(tokens) and len(args) < limit:
        token = tokens[index]
        if token in {"&&", "||", ";", "|", "&"}:
            break
        if token.startswith("--"):
            index += 1
            if index < len(tokens) and not tokens[index].startswith("--"):
                index += 1
            continue
        args.append(token)
        index += 1
    return args


def _is_current_group_chat_target(target: str, inbound: IMInboundMessage) -> bool:
    return _is_group_message(inbound) and str(target).strip() == inbound.conversation.chat_id


def _is_current_private_chat_target(target: str, inbound: IMInboundMessage) -> bool:
    if _is_group_message(inbound):
        return False
    normalized = str(target).strip()
    return normalized in {
        inbound.conversation.chat_id,
        inbound.sender_id,
    }


def _is_current_chat_target(target: str, inbound: IMInboundMessage) -> bool:
    if _is_group_message(inbound):
        return _is_current_group_chat_target(target, inbound)
    return _is_current_private_chat_target(target, inbound)


def _is_group_message(message: IMInboundMessage) -> bool:
    chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
    return chat_type in {"group", "supergroup"}
