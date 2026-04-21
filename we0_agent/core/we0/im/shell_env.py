from __future__ import annotations

import re

from we0_agent.core.session.message import TextPart, UserMessage
from we0_agent.core.session.session import Session

_CHAT_ID_RE = re.compile(r"^Chat ID:\s*(.+)$", re.MULTILINE)
_THREAD_ID_RE = re.compile(r"^Thread ID:\s*(.+)$", re.MULTILINE)
_SENDER_ID_RE = re.compile(r"^Sender ID:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)
_MESSAGE_ID_RE = re.compile(r"^Message ID:\s*(.+)$", re.MULTILINE)
_PLATFORM_RE = re.compile(r"^Platform:\s*(.+)$", re.MULTILINE)
_CHAT_TYPE_RE = re.compile(r"^Chat Type:\s*(.+)$", re.MULTILINE)


class We0IMShellEnvService:
    """Build current IM chat environment variables from the latest IM context block."""

    @classmethod
    async def build(cls, session_id: str) -> dict[str, str]:
        messages = await Session.stream_messages(session_id)
        for message in reversed(messages):
            if not isinstance(message.info, UserMessage):
                continue
            for part in message.parts:
                if not isinstance(part, TextPart) or not part.synthetic:
                    continue
                text = (part.text or "").strip()
                if not text.startswith("[IM Context]"):
                    continue
                return cls._parse_context_block(text)
        return {}

    @classmethod
    def _parse_context_block(cls, text: str) -> dict[str, str]:
        env: dict[str, str] = {}
        if match := _PLATFORM_RE.search(text):
            env["WE0_PLATFORM"] = match.group(1).strip()
        if match := _CHAT_ID_RE.search(text):
            env["WE0_CHAT_ID"] = match.group(1).strip()
        if match := _THREAD_ID_RE.search(text):
            env["WE0_THREAD_ID"] = match.group(1).strip()
        if match := _SENDER_ID_RE.search(text):
            env["WE0_SENDER_ID"] = match.group(1).strip()
        if match := _SENDER_USERNAME_RE.search(text):
            env["WE0_SENDER_USERNAME"] = match.group(1).strip().lstrip("@")
        if match := _MESSAGE_ID_RE.search(text):
            env["WE0_MESSAGE_ID"] = match.group(1).strip()
        if match := _CHAT_TYPE_RE.search(text):
            env["WE0_CHAT_TYPE"] = match.group(1).strip()
        return env
