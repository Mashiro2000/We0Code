"""File-backed Telegram group log storage aligned with We0's group history model."""
from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock
from we0_agent.core.we0.im.models import IMInboundMessage, IMConversationRef


class GroupLogEntry(BaseModel):
    chat_id: str
    date: str
    time: str
    sender_name: str
    text: str
    path: str

    def render(self) -> str:
        return f"[{self.time}] [{self.sender_name}]: {self.text}"

    def render_with_date(self) -> str:
        return f"[{self.date} {self.time}] [{self.sender_name}] {self.text}"


class GroupMember(BaseModel):
    display_name: str
    username: str | None = None
    user_id: str | None = None
    is_bot: bool = False

    @property
    def key(self) -> str:
        if self.user_id:
            return f"id:{self.user_id}"
        if self.username:
            return f"username:{self.username.lower()}"
        return f"name:{self.display_name.strip().lower()}"

    def merge(self, other: "GroupMember") -> "GroupMember":
        return GroupMember(
            display_name=other.display_name or self.display_name,
            username=other.username or self.username,
            user_id=other.user_id or self.user_id,
            is_bot=self.is_bot or other.is_bot,
        )

    def render(self) -> str:
        username = f"@{self.username}" if self.username else ""
        bot_suffix = " 🤖" if self.is_bot else ""
        user_id = f" [id:{self.user_id}]" if self.user_id else ""
        if username:
            return f"{self.display_name} ({username}{user_id}{bot_suffix})"
        return f"{self.display_name}{user_id}{bot_suffix}"


class GroupDirectoryEntry(BaseModel):
    chat_id: str
    title: str = "Unknown Group"
    chat_type: str | None = None
    member_count: int | None = None
    members: list[GroupMember] = Field(default_factory=list)
    last_active_ts: float = 0.0

    @property
    def known_members(self) -> list[str]:
        return [member.render() for member in self.members[:20]]

    @property
    def known_member_count(self) -> int:
        return len(self.members)

    def merge(self, other: "GroupDirectoryEntry") -> "GroupDirectoryEntry":
        other_title = other.title
        if other_title and other_title.startswith("Group ") and self.title and self.title != "Unknown Group":
            other_title = self.title
        merged = GroupDirectoryEntry(
            chat_id=self.chat_id,
            title=other_title if other_title and other_title != "Unknown Group" else self.title,
            chat_type=other.chat_type or self.chat_type,
            member_count=other.member_count if other.member_count is not None else self.member_count,
            members=list(self.members),
            last_active_ts=max(self.last_active_ts, other.last_active_ts),
        )
        existing: OrderedDict[str, GroupMember] = OrderedDict((member.key, member) for member in merged.members)
        for member in other.members:
            current = existing.get(member.key)
            existing[member.key] = member if current is None else current.merge(member)
        merged.members = list(existing.values())
        return merged


class GroupDirectoryDocument(BaseModel):
    entries: list[GroupDirectoryEntry] = Field(default_factory=list)
    notes: str = ""

    def upsert(self, entry: GroupDirectoryEntry) -> None:
        for index, current in enumerate(self.entries):
            if current.chat_id != entry.chat_id:
                continue
            self.entries[index] = current.merge(entry)
            return
        self.entries.append(entry)

    def ordered_entries(self) -> list[GroupDirectoryEntry]:
        return sorted(
            self.entries,
            key=lambda entry: (entry.last_active_ts, entry.chat_id),
            reverse=True,
        )


class GroupSearchMatch(BaseModel):
    chat_id: str
    date: str
    time: str
    sender_name: str
    text: str

    def render(self) -> str:
        return f"chat_id={self.chat_id} date={self.date} time={self.time} [{self.sender_name}] {self.text}"


class GroupRecentStateMessage(BaseModel):
    sender_name: str
    text: str
    is_bot: bool = False
    timestamp: float = 0.0

    def to_recent_message_payload(self) -> dict[str, object]:
        return {
            "from": self.sender_name,
            "text": self.text,
            "isBot": self.is_bot,
        }


class GroupRecentStateBootstrap(BaseModel):
    recent_messages: list[GroupRecentStateMessage] = Field(default_factory=list)
    last_message_at: float = 0.0
    last_bot_reply_at: float = 0.0

    @property
    def has_history(self) -> bool:
        return bool(self.recent_messages)


class GroupLogStorage:
    """Persist Telegram group history under the we0 group-log directory."""

    ROOT: Path | None = None
    README_NAME = "README.md"
    README_DEBOUNCE_SECONDS = 10.0
    _DIRECTORY_LOCK: asyncio.Lock | None = None
    _DIRECTORY_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
    _DOCUMENT_CACHE: GroupDirectoryDocument | None = None
    _ACTIVE_ROOT: Path | None = None
    _README_WRITE_TASK: asyncio.Task[None] | None = None
    _LOG_FILE_RE = re.compile(r"^(?P<chat_id>.+)_(?P<date>\d{4}-\d{2}-\d{2})\.log$")
    _LOG_LINE_RE = re.compile(r"^\[(?P<time>\d{2}:\d{2}:\d{2})\] \[(?P<sender>[^\]]+)\]: (?P<text>.*)$")
    _ENTRY_RE = re.compile(r"^### (?P<title>.+?)\n(?P<body>.*?)(?=^### |\Z|^## File Format)", re.MULTILINE | re.DOTALL)
    _CHAT_ID_RE = re.compile(r"^- \*\*Chat ID:\*\* `(?P<chat_id>[^`]+)`$", re.MULTILINE)
    _TYPE_RE = re.compile(r"^- \*\*Type:\*\* (?P<chat_type>.+)$", re.MULTILINE)
    _MEMBERS_RE = re.compile(r"^- \*\*Known members:\*\* (?P<members>.+)$", re.MULTILINE)
    _LAST_ACTIVE_RE = re.compile(r"^- \*\*Last active:\*\* (?P<last_active>.+)$", re.MULTILINE)
    _NOTES_RE = re.compile(r"^## Notes\n(?P<notes>[\s\S]*?)\s*$", re.MULTILINE)
    _MEMBER_RE = re.compile(
        r"^(?P<name>.+?)"
        r"(?: \(@(?P<username>[^)\s]+)(?: \[id:(?P<user_id_inline>[^\]]+)])?(?P<bot_inline> 🤖)?\))?"
        r"(?: \[id:(?P<user_id>[^\]]+)])?"
        r"(?P<bot> 🤖)?$"
    )

    @classmethod
    async def record_inbound(cls, message: IMInboundMessage) -> None:
        if not cls._is_group_message(message):
            return
        timestamp = datetime.now().astimezone()
        await cls._record(
            chat_id=message.conversation.chat_id,
            timestamp=timestamp,
            sender_name=cls._inbound_sender_name(message),
            text=cls._normalize_text(message.text) or "[attachment]",
            directory_entry=cls._build_directory_entry(message, timestamp),
        )

    @classmethod
    async def record_outbound(
            cls,
            conversation: IMConversationRef,
            text: str,
    ) -> None:
        if not cls._is_group_conversation(conversation):
            return
        timestamp = datetime.now().astimezone()
        await cls._record(
            chat_id=conversation.chat_id,
            timestamp=timestamp,
            sender_name="We0",
            text=cls._normalize_text(text) or "[attachment]",
            directory_entry=GroupDirectoryEntry(
                chat_id=conversation.chat_id,
                last_active_ts=timestamp.timestamp(),
            ),
        )

    @classmethod
    async def record_synthetic(
            cls,
            chat_id: str,
            text: str,
            *,
            sender_name: str = "System",
    ) -> None:
        timestamp = datetime.now().astimezone()
        await cls._record(
            chat_id=str(chat_id),
            timestamp=timestamp,
            sender_name=cls._normalize_text(sender_name) or "System",
            text=cls._normalize_text(text) or "[attachment]",
            directory_entry=GroupDirectoryEntry(
                chat_id=str(chat_id),
                last_active_ts=timestamp.timestamp(),
            ),
        )

    @classmethod
    async def list_groups(cls) -> list[GroupDirectoryEntry]:
        async with cls._directory_lock():
            document = await cls._load_directory_document()
            cls._merge_log_only_groups(document, await cls._log_bootstrap_entries())
            if document.entries and not cls._readme_path().exists():
                await cls._write_directory_document(document)
            return document.ordered_entries()

    @classmethod
    async def describe(cls, chat_id: str) -> GroupDirectoryEntry | None:
        async with cls._directory_lock():
            document = await cls._load_directory_document()
            cls._merge_log_only_groups(document, await cls._log_bootstrap_entries())
            for entry in document.entries:
                if entry.chat_id == str(chat_id):
                    return entry
            return None

    @classmethod
    async def history(cls, chat_id: str, *, limit: int = 20) -> list[GroupLogEntry]:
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
    ) -> list[GroupLogEntry]:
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
    ) -> list[GroupSearchMatch]:
        needle = cls._normalize_text(query).lower()
        if not needle:
            return []

        matches: list[GroupSearchMatch] = []
        for entry in reversed(await cls._read_log_entries(chat_id)):
            if needle not in entry.text.lower():
                continue
            matches.append(GroupSearchMatch(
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
    async def bootstrap_recent_state(
            cls,
            chat_id: str,
            *,
            limit: int = 20,
    ) -> GroupRecentStateBootstrap:
        history = await cls.history(chat_id, limit=max(limit, 0))
        bootstrap = GroupRecentStateBootstrap()
        for entry in history:
            timestamp = cls._entry_timestamp(entry)
            is_bot = entry.sender_name == "We0"
            bootstrap.recent_messages.append(GroupRecentStateMessage(
                sender_name=entry.sender_name,
                text=entry.text,
                is_bot=is_bot,
                timestamp=timestamp,
            ))
            bootstrap.last_message_at = max(bootstrap.last_message_at, timestamp)
            if is_bot:
                bootstrap.last_bot_reply_at = max(bootstrap.last_bot_reply_at, timestamp)
        return bootstrap

    @classmethod
    async def rebuild_readme(cls) -> None:
        cls._cancel_pending_directory_write()
        async with cls._directory_lock():
            document = await cls._load_directory_document(force_disk=True)
            cls._merge_log_only_groups(document, await cls._log_bootstrap_entries())
            await cls._write_directory_document(document)

    @classmethod
    async def flush_pending_directory_write(cls) -> None:
        task = cls._README_WRITE_TASK
        if task is None:
            return
        try:
            await task
        except asyncio.CancelledError:
            return

    @classmethod
    async def _record(
            cls,
            *,
            chat_id: str,
            timestamp: datetime,
            sender_name: str,
            text: str,
            directory_entry: GroupDirectoryEntry,
    ) -> None:
        async with cls._directory_lock():
            await cls._append_log_entry(
                chat_id=chat_id,
                timestamp=timestamp,
                sender_name=sender_name,
                text=text,
            )
            document = await cls._load_directory_document()
            document.upsert(directory_entry)
            cls._merge_log_only_groups(document, await cls._log_bootstrap_entries())
            cls._schedule_directory_write(document)

    @classmethod
    async def _append_log_entry(
            cls,
            *,
            chat_id: str,
            timestamp: datetime,
            sender_name: str,
            text: str,
    ) -> None:
        path = cls._log_path(chat_id, timestamp)
        line = f"[{timestamp.strftime('%H:%M:%S')}] [{sender_name}]: {text}\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "a", encoding="utf-8") as handle:
                await handle.write(line)

    @classmethod
    async def _load_directory_document(
            cls,
            *,
            force_disk: bool = False,
    ) -> GroupDirectoryDocument:
        cls._sync_runtime_state()
        if cls._DOCUMENT_CACHE is not None and not force_disk:
            return cls._DOCUMENT_CACHE
        path = cls._readme_path()
        raw = await cls._read_text(path) or ""
        if not raw:
            document = GroupDirectoryDocument()
            cls._DOCUMENT_CACHE = document
            return document

        notes_match = cls._NOTES_RE.search(raw)
        document = GroupDirectoryDocument(notes=(notes_match.group("notes").strip() if notes_match else ""))
        for match in cls._ENTRY_RE.finditer(raw):
            title = match.group("title").strip() or "Unknown Group"
            body = match.group("body")
            chat_id_match = cls._CHAT_ID_RE.search(body)
            if chat_id_match is None:
                continue
            chat_id = chat_id_match.group("chat_id").strip()
            chat_type_match = cls._TYPE_RE.search(body)
            members_match = cls._MEMBERS_RE.search(body)
            last_active_match = cls._LAST_ACTIVE_RE.search(body)
            members = cls._parse_members(members_match.group("members").strip() if members_match else "")
            last_active_ts = cls._parse_last_active(
                last_active_match.group("last_active").strip()) if last_active_match else 0.0
            document.entries.append(GroupDirectoryEntry(
                chat_id=chat_id,
                title=title,
                chat_type=(chat_type_match.group("chat_type").strip() if chat_type_match else None),
                members=members,
                last_active_ts=last_active_ts,
            ))
        cls._DOCUMENT_CACHE = document
        return document

    @classmethod
    async def _write_directory_document(cls, document: GroupDirectoryDocument) -> None:
        cls._sync_runtime_state()
        lines = [
            "# Telegram Groups",
            "",
            "Auto-generated directory of We0's Telegram group chats.",
            "",
            "## Groups",
            "",
        ]
        counts = await cls._log_file_counts()
        for entry in document.ordered_entries():
            log_count = counts.get(entry.chat_id, 0)
            last_active = cls._format_last_active(entry.last_active_ts)
            lines.append(f"### {entry.title or 'Unknown Group'}")
            lines.append(f"- **Chat ID:** `{entry.chat_id}`")
            if entry.chat_type:
                lines.append(f"- **Type:** {entry.chat_type}")
            lines.append(f"- **Known members:** {', '.join(entry.known_members) or 'none yet'}")
            lines.append(f"- **Log files:** {log_count} day(s)")
            if last_active:
                lines.append(f"- **Last active:** {last_active}")
            lines.append(f"- **View history:** `we0 group history {entry.chat_id}`")
            lines.append("- **Search:** `we0 group search <keyword>`")
            lines.append("")

        lines.extend([
            "## File Format",
            "",
            "Log files: `<chatId>_<YYYY-MM-DD>.log`",
            "Each line: `[HH:MM:SS] [SenderName]: message text`",
            "Bot messages: `[HH:MM:SS] [We0]: message text`",
            "",
        ])
        if document.notes:
            lines.extend(["## Notes", document.notes.rstrip(), ""])

        cls._DOCUMENT_CACHE = document
        await cls._write_text(cls._readme_path(), "\n".join(lines).rstrip() + "\n")

    @classmethod
    def _schedule_directory_write(cls, document: GroupDirectoryDocument) -> None:
        cls._sync_runtime_state()
        cls._DOCUMENT_CACHE = document
        if cls._README_WRITE_TASK is not None and not cls._README_WRITE_TASK.done():
            return
        cls._README_WRITE_TASK = asyncio.create_task(cls._delayed_directory_write())

    @classmethod
    async def _delayed_directory_write(cls) -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(max(0.0, float(cls.README_DEBOUNCE_SECONDS)))
            async with cls._directory_lock():
                cls._sync_runtime_state()
                document = cls._DOCUMENT_CACHE
                if document is None:
                    return
                await cls._write_directory_document(document)
        except asyncio.CancelledError:
            raise
        finally:
            if cls._README_WRITE_TASK is current_task:
                cls._README_WRITE_TASK = None

    @classmethod
    def _cancel_pending_directory_write(cls) -> None:
        task = cls._README_WRITE_TASK
        if task is None or task.done():
            cls._README_WRITE_TASK = None
            return
        task.cancel()
        cls._README_WRITE_TASK = None

    @classmethod
    def _sync_runtime_state(cls) -> None:
        root = cls._root()
        if cls._ACTIVE_ROOT == root:
            cls._sync_loop_runtime_state()
            return
        cls._cancel_pending_directory_write()
        cls._ACTIVE_ROOT = root
        cls._DOCUMENT_CACHE = None
        cls._sync_loop_runtime_state()

    @classmethod
    def _sync_loop_runtime_state(cls) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if cls._DIRECTORY_LOCK_LOOP is not current_loop:
            cls._DIRECTORY_LOCK = None
            cls._DIRECTORY_LOCK_LOOP = current_loop
        task = cls._README_WRITE_TASK
        if task is not None and task.get_loop() is not current_loop:
            cls._README_WRITE_TASK = None

    @classmethod
    def _directory_lock(cls) -> asyncio.Lock:
        cls._sync_loop_runtime_state()
        if cls._DIRECTORY_LOCK is None:
            cls._DIRECTORY_LOCK = asyncio.Lock()
            try:
                cls._DIRECTORY_LOCK_LOOP = asyncio.get_running_loop()
            except RuntimeError:
                cls._DIRECTORY_LOCK_LOOP = None
        return cls._DIRECTORY_LOCK

    @classmethod
    async def _read_log_entries(cls, chat_id: str | None) -> list[GroupLogEntry]:
        entries: list[GroupLogEntry] = []
        for path in cls._log_paths(chat_id):
            file_match = cls._LOG_FILE_RE.match(path.name)
            if file_match is None:
                continue
            date = file_match.group("date")
            raw = await cls._read_text(path) or ""
            for line in raw.splitlines():
                line_match = cls._LOG_LINE_RE.match(line.strip())
                if line_match is None:
                    continue
                entries.append(GroupLogEntry(
                    chat_id=file_match.group("chat_id"),
                    date=date,
                    time=line_match.group("time"),
                    sender_name=line_match.group("sender"),
                    text=line_match.group("text"),
                    path=path.as_posix(),
                ))
        return entries

    @classmethod
    async def _log_bootstrap_entries(cls) -> dict[str, GroupDirectoryEntry]:
        entries: dict[str, GroupDirectoryEntry] = {}
        for path in cls._log_paths():
            match = cls._LOG_FILE_RE.match(path.name)
            if match is None:
                continue
            chat_id = match.group("chat_id")
            entry = entries.get(chat_id)
            if entry is None:
                entry = GroupDirectoryEntry(
                    chat_id=chat_id,
                    title=f"Group {chat_id}",
                )
                entries[chat_id] = entry
            entry.last_active_ts = max(entry.last_active_ts, path.stat().st_mtime)

            raw = await cls._read_text(path) or ""
            for line in raw.splitlines():
                line_match = cls._LOG_LINE_RE.match(line.strip())
                if line_match is None:
                    continue
                sender = line_match.group("sender").strip()
                if not sender or sender in {"We0", "System"}:
                    continue
                key = GroupMember(display_name=sender).key
                existing_members = {member.key for member in entry.members}
                if key in existing_members:
                    continue
                entry.members.append(GroupMember(display_name=sender))
        return entries

    @classmethod
    async def _log_file_counts(cls) -> dict[str, int]:
        counts: dict[str, int] = {}
        for path in cls._log_paths():
            match = cls._LOG_FILE_RE.match(path.name)
            if match is None:
                continue
            chat_id = match.group("chat_id")
            counts[chat_id] = counts.get(chat_id, 0) + 1
        return counts

    @classmethod
    def _merge_log_only_groups(
            cls,
            document: GroupDirectoryDocument,
            bootstrap_entries: dict[str, GroupDirectoryEntry],
    ) -> None:
        index_by_chat_id = {
            entry.chat_id: idx
            for idx, entry in enumerate(document.entries)
        }
        for chat_id, bootstrap_entry in bootstrap_entries.items():
            if chat_id in index_by_chat_id:
                idx = index_by_chat_id[chat_id]
                document.entries[idx] = document.entries[idx].merge(bootstrap_entry)
                continue
            document.entries.append(bootstrap_entry)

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
    def _readme_path(cls) -> Path:
        return cls._root() / cls.README_NAME

    @classmethod
    def _root(cls) -> Path:
        if cls.ROOT is not None:
            return cls.ROOT
        return Path(Constants.PathConstants.we0_groups_path)

    @classmethod
    def _build_directory_entry(
            cls,
            message: IMInboundMessage,
            timestamp: datetime,
    ) -> GroupDirectoryEntry:
        raw_update = message.metadata.get("raw_update")
        raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None
        chat = raw_message.get("chat") if isinstance(raw_message, dict) else None
        user = raw_message.get("from") if isinstance(raw_message, dict) else None

        title = cls._normalize_text(str((chat or {}).get("title") or "")) or f"Group {message.conversation.chat_id}"
        chat_type = cls._normalize_text(str((chat or {}).get("type") or "")) or None

        member = GroupMember(
            display_name=cls._member_display_name(user, fallback=message.sender_name or message.sender_id),
            username=cls._normalize_username((user or {}).get("username")),
            user_id=cls._normalize_text(str((user or {}).get("id") or "")) or (message.sender_id or None),
            is_bot=bool((user or {}).get("is_bot")),
        )
        return GroupDirectoryEntry(
            chat_id=message.conversation.chat_id,
            title=title,
            chat_type=chat_type,
            members=[member],
            last_active_ts=timestamp.timestamp(),
        )

    @classmethod
    def _inbound_sender_name(cls, message: IMInboundMessage) -> str:
        raw_update = message.metadata.get("raw_update")
        raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None
        user = raw_message.get("from") if isinstance(raw_message, dict) else None
        return cls._member_display_name(user, fallback=message.sender_name or message.sender_id or "Unknown")

    @classmethod
    def _member_display_name(cls, user: dict | None, *, fallback: str | None) -> str:
        if isinstance(user, dict):
            first = cls._normalize_text(str(user.get("first_name") or ""))
            last = cls._normalize_text(str(user.get("last_name") or ""))
            full_name = " ".join(part for part in [first, last] if part).strip()
            if full_name:
                return full_name
            username = cls._normalize_username(user.get("username"))
            if username:
                return username
        return cls._normalize_text(fallback) or "Unknown"

    @classmethod
    def _parse_members(cls, raw: str) -> list[GroupMember]:
        text = raw.strip()
        if not text or text == "none yet":
            return []
        members: list[GroupMember] = []
        for chunk in [item.strip() for item in text.split(",") if item.strip()]:
            match = cls._MEMBER_RE.match(chunk)
            if match is None:
                members.append(GroupMember(display_name=chunk))
                continue
            members.append(GroupMember(
                display_name=match.group("name").strip(),
                username=cls._normalize_username(match.group("username")),
                user_id=(match.group("user_id_inline") or match.group("user_id") or None),
                is_bot=bool(match.group("bot_inline") or match.group("bot")),
            ))
        deduped: OrderedDict[str, GroupMember] = OrderedDict()
        for member in members:
            current = deduped.get(member.key)
            deduped[member.key] = member if current is None else current.merge(member)
        return list(deduped.values())

    @staticmethod
    def _parse_last_active(raw: str) -> float:
        try:
            return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            return 0.0

    @staticmethod
    def _entry_timestamp(entry: GroupLogEntry) -> float:
        try:
            return datetime.strptime(
                f"{entry.date} {entry.time}",
                "%Y-%m-%d %H:%M:%S",
            ).timestamp()
        except ValueError:
            return 0.0

    @staticmethod
    def _format_last_active(timestamp: float) -> str:
        if timestamp <= 0:
            return ""
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _normalize_text(value: str | None) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        text = text.replace("[", "(").replace("]", ")")
        return text

    @staticmethod
    def _normalize_target_date(target_date: date | str) -> str:
        if isinstance(target_date, date):
            return target_date.isoformat()
        return str(target_date).strip()

    @staticmethod
    def _normalize_username(value: object) -> str | None:
        username = str(value or "").strip().lstrip("@")
        return username or None

    @staticmethod
    def _is_group_conversation(conversation: IMConversationRef) -> bool:
        return conversation.platform == "telegram" and conversation.chat_id.startswith("-")

    @classmethod
    def _is_group_message(cls, message: IMInboundMessage) -> bool:
        return cls._is_group_conversation(message.conversation)

    @staticmethod
    async def _read_text(path: Path) -> str | None:
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                text = await handle.read()
        return text or None

    @staticmethod
    async def _write_text(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(content)
