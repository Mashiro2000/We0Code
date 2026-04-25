"""File-backed private chat log storage for We0-style diary/reflection."""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import aiofiles
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.im.models import IMConversationRef, IMInboundMessage
from we0_agent.core.utils.lock import Lock


class ChatLogEntry(BaseModel):
    chat_id: str
    date: str
    time: str
    sender_name: str
    text: str
    path: str
    message_id: str | None = None
    sender_id: str | None = None
    sender_username: str | None = None

    def render(self) -> str:
        return f"[{self.time}] [{self.sender_name}]: {self.text}"

    def render_with_date(self) -> str:
        return f"[{self.date} {self.time}] [{self.sender_name}] {self.text}"


class ChatSearchMatch(BaseModel):
    chat_id: str
    date: str
    time: str
    sender_name: str
    text: str

    def render(self) -> str:
        return f"chat_id={self.chat_id} date={self.date} time={self.time} [{self.sender_name}] {self.text}"


class ChatDirectoryEntry(BaseModel):
    chat_id: str
    message_count: int
    last_date: str
    last_time: str
    last_sender_name: str
    last_text: str


class _ChatLogLinePayload(BaseModel):
    time: str
    sender_name: str
    text: str
    message_id: str | None = None
    sender_id: str | None = None
    sender_username: str | None = None


class _ChatLogLineCodec:
    _SENDER_ID_RE = re.compile(r"\s*\[id:(?P<sender_id>[^\]]+)\]\s*$")
    _SENDER_USERNAME_RE = re.compile(r"\s*\(@(?P<sender_username>[^)]+)\)\s*$")

    @staticmethod
    def encode(payload: _ChatLogLinePayload) -> str:
        sender_block = _ChatLogLineCodec._render_sender_block(payload)
        parts = [f"[{payload.time}]"]
        if payload.message_id:
            parts.append(f"[msg:{payload.message_id}]")
        parts.append(f"[{sender_block}]")
        return f"{' '.join(parts)}: {payload.text}"

    @staticmethod
    def decode(line: str) -> _ChatLogLinePayload | None:
        stripped = line.strip()
        if not stripped:
            return None

        time_token = _ChatLogLineCodec._consume_bracket(stripped, 0)
        if time_token is None:
            return None
        time_text, index = time_token
        index = _ChatLogLineCodec._skip_spaces(stripped, index)

        message_id: str | None = None
        if stripped.startswith("[msg:", index):
            message_token = _ChatLogLineCodec._consume_bracket(stripped, index)
            if message_token is None:
                return None
            message_text, index = message_token
            message_id = message_text.removeprefix("msg:").strip() or None
            index = _ChatLogLineCodec._skip_spaces(stripped, index)

        sender_token = _ChatLogLineCodec._consume_bracket(stripped, index)
        if sender_token is None:
            return None
        sender_text, index = sender_token
        if index >= len(stripped) or stripped[index] != ":":
            return None
        text = stripped[index + 1 :].strip()
        sender_name, sender_id, sender_username = _ChatLogLineCodec._parse_sender_block(sender_text)
        if not sender_name:
            return None
        return _ChatLogLinePayload(
            time=time_text.strip(),
            sender_name=sender_name,
            text=text,
            message_id=message_id,
            sender_id=sender_id,
            sender_username=sender_username,
        )

    @staticmethod
    def _render_sender_block(payload: _ChatLogLinePayload) -> str:
        block = payload.sender_name
        if payload.sender_username:
            block = f"{block} (@{payload.sender_username})"
        if payload.sender_id:
            block = f"{block} [id:{payload.sender_id}]"
        return block

    @staticmethod
    def _parse_sender_block(raw: str) -> tuple[str, str | None, str | None]:
        sender_text = raw.strip()
        sender_id: str | None = None
        sender_username: str | None = None

        sender_id_match = _ChatLogLineCodec._SENDER_ID_RE.search(sender_text)
        if sender_id_match is not None:
            sender_id = sender_id_match.group("sender_id").strip() or None
            sender_text = sender_text[: sender_id_match.start()].rstrip()

        sender_username_match = _ChatLogLineCodec._SENDER_USERNAME_RE.search(sender_text)
        if sender_username_match is not None:
            sender_username = sender_username_match.group("sender_username").strip() or None
            sender_text = sender_text[: sender_username_match.start()].rstrip()

        return sender_text.strip(), sender_id, sender_username

    @staticmethod
    def _consume_bracket(text: str, start: int) -> tuple[str, int] | None:
        if start >= len(text) or text[start] != "[":
            return None
        depth = 0
        for index in range(start, len(text)):
            char = text[index]
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    return text[start + 1 : index], index + 1
        return None

    @staticmethod
    def _skip_spaces(text: str, index: int) -> int:
        current = index
        while current < len(text) and text[current] == " ":
            current += 1
        return current


class ChatLogStorage:
    """Persist private chat history under the we0 private-chat log directory."""

    ROOT: Path | None = None
    _LOG_FILE_RE = re.compile(r"^(?P<chat_id>.+)_(?P<date>\d{4}-\d{2}-\d{2})\.log$")

    @classmethod
    async def record_inbound(cls, message: IMInboundMessage) -> None:
        if not cls._is_private_message(message):
            return
        await cls._append_log_entry(
            chat_id=message.conversation.chat_id,
            timestamp=datetime.now().astimezone(),
            sender_name=cls._normalize_sender_name(message.sender_name or message.sender_id),
            text=cls._normalize_text(message.text) or "[attachment]",
            message_id=cls._normalize_text(message.message_id) or None,
            sender_id=cls._normalize_text(message.sender_id) or None,
            sender_username=cls._normalize_text(
                str(message.metadata.get("telegram_sender_username") or "")
            ) or None,
        )

    @classmethod
    async def record_outbound(
            cls,
            conversation: IMConversationRef,
            text: str,
    ) -> None:
        if not cls._is_private_conversation(conversation):
            return
        await cls._append_log_entry(
            chat_id=conversation.chat_id,
            timestamp=datetime.now().astimezone(),
            sender_name="We0",
            text=cls._normalize_text(text) or "[attachment]",
        )

    @classmethod
    async def history(cls, chat_id: str, *, limit: int = 20) -> list[ChatLogEntry]:
        entries = await cls._read_log_entries(chat_id)
        if limit <= 0:
            return entries
        return entries[-limit:]

    @classmethod
    async def entries_for_date(
            cls,
            target_date: date | str,
            *,
            chat_id: str | None = None,
    ) -> list[ChatLogEntry]:
        normalized = cls._normalize_target_date(target_date)
        return [
            entry
            for entry in await cls._read_log_entries(chat_id)
            if entry.date == normalized
        ]

    @classmethod
    async def search(
            cls,
            query: str,
            *,
            limit: int = 20,
            chat_id: str | None = None,
    ) -> list[ChatSearchMatch]:
        needle = cls._normalize_text(query).lower()
        if not needle:
            return []

        matches: list[ChatSearchMatch] = []
        for entry in reversed(await cls._read_log_entries(chat_id)):
            if needle not in entry.text.lower():
                continue
            matches.append(ChatSearchMatch(
                chat_id=entry.chat_id,
                date=entry.date,
                time=entry.time,
                sender_name=entry.sender_name,
                text=entry.text,
            ))
            if limit > 0 and len(matches) >= limit:
                break
        return matches

    @classmethod
    async def list_chat_ids(cls) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for path in cls._log_paths():
            match = cls._LOG_FILE_RE.match(path.name)
            if match is None:
                continue
            chat_id = match.group("chat_id")
            if chat_id in seen:
                continue
            seen.add(chat_id)
            ordered.append(chat_id)
        return ordered

    @classmethod
    async def list_chats(cls) -> list[ChatDirectoryEntry]:
        grouped: dict[str, list[ChatLogEntry]] = {}
        for entry in await cls._read_log_entries(None):
            grouped.setdefault(entry.chat_id, []).append(entry)

        chats: list[ChatDirectoryEntry] = []
        for chat_id, entries in grouped.items():
            if not entries:
                continue
            last = entries[-1]
            chats.append(ChatDirectoryEntry(
                chat_id=chat_id,
                message_count=len(entries),
                last_date=last.date,
                last_time=last.time,
                last_sender_name=last.sender_name,
                last_text=last.text,
            ))
        chats.sort(
            key=lambda entry: (entry.last_date, entry.last_time, entry.chat_id),
            reverse=True,
        )
        return chats

    @classmethod
    async def _append_log_entry(
            cls,
            *,
            chat_id: str,
            timestamp: datetime,
            sender_name: str,
            text: str,
            message_id: str | None = None,
            sender_id: str | None = None,
            sender_username: str | None = None,
    ) -> None:
        path = cls._log_path(chat_id, timestamp)
        line = _ChatLogLineCodec.encode(_ChatLogLinePayload(
            time=timestamp.strftime("%H:%M:%S"),
            sender_name=sender_name,
            text=text,
            message_id=message_id,
            sender_id=sender_id,
            sender_username=sender_username,
        )) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "a", encoding="utf-8") as handle:
                await handle.write(line)

    @classmethod
    async def _read_log_entries(cls, chat_id: str | None) -> list[ChatLogEntry]:
        entries: list[ChatLogEntry] = []
        for path in cls._log_paths(chat_id):
            file_match = cls._LOG_FILE_RE.match(path.name)
            if file_match is None:
                continue
            date = file_match.group("date")
            raw = await cls._read_text(path) or ""
            for line in raw.splitlines():
                payload = _ChatLogLineCodec.decode(line)
                if payload is None:
                    continue
                entries.append(ChatLogEntry(
                    chat_id=file_match.group("chat_id"),
                    date=date,
                    time=payload.time,
                    sender_name=payload.sender_name,
                    text=payload.text,
                    path=path.as_posix(),
                    message_id=payload.message_id,
                    sender_id=payload.sender_id,
                    sender_username=payload.sender_username,
                ))
        return entries

    @classmethod
    def _log_paths(cls, chat_id: str | None = None) -> list[Path]:
        root = cls._root()
        if not root.exists():
            return []
        pattern = f"{chat_id}_*.log" if chat_id else "*_*.log"
        return sorted(
            (path for path in root.glob(pattern) if cls._LOG_FILE_RE.match(path.name)),
            key=lambda path: path.name,
        )

    @classmethod
    def _log_path(cls, chat_id: str, timestamp: datetime) -> Path:
        return cls._root() / f"{chat_id}_{timestamp.strftime('%Y-%m-%d')}.log"

    @classmethod
    def _root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.we0_chats_path)

    @staticmethod
    async def _read_text(path: Path) -> str | None:
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                text = (await handle.read()).strip()
        return text or None

    @staticmethod
    def _normalize_text(value: str | None) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @staticmethod
    def _normalize_sender_name(value: str | None) -> str:
        return ChatLogStorage._normalize_text(value) or "Unknown"

    @staticmethod
    def _normalize_target_date(target_date: date | str) -> str:
        if isinstance(target_date, date):
            return target_date.isoformat()
        return str(target_date).strip()

    @staticmethod
    def _is_private_message(message: IMInboundMessage) -> bool:
        return (
            message.conversation.platform == "telegram"
            and not str(message.metadata.get("telegram_chat_type") or "").strip().lower() in {"group", "supergroup"}
            and not message.conversation.chat_id.startswith("-")
        )

    @staticmethod
    def _is_private_conversation(conversation: IMConversationRef) -> bool:
        return conversation.platform == "telegram" and not conversation.chat_id.startswith("-")
