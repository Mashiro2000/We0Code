from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import md5
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from loguru import logger
from prompt_toolkit import PromptSession
from prompt_toolkit.application.current import get_app_or_none
from prompt_toolkit.auto_suggest import AutoSuggest, Suggestion
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    FuzzyCompleter,
    WordCompleter,
    merge_completers,
)
from prompt_toolkit.document import Document
from prompt_toolkit.enums import EditingMode
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.key_binding.vi_state import InputMode
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.containers import ConditionalContainer, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.shortcuts import CompleteStyle
from prompt_toolkit.styles import Style
from pydantic import BaseModel, Field, ValidationError
from rich.console import Group, RenderableType
from rich.text import Text

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRequest, PermissionRule
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompt_suggestion import (
    clear_prompt_suggestion,
    get_prompt_suggestion,
    init_prompt_suggestion_enabled,
    mark_prompt_suggestion_accepted,
    mark_prompt_suggestion_shown,
)
from we0_agent.core.session.session import Session
from we0_agent.core.session.thinking_state import (
    get_thinking_enabled as _get_thinking_enabled,
    set_thinking_enabled as _set_thinking_enabled,
    toggle_thinking_enabled as _toggle_thinking_enabled,
)
from we0_agent.core.storage.inbox_storage import InboxMessage, InboxStorage
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.activity_animation import scan_activity_formatted_text
from we0_agent.ui.activity_status import (
    ACTIVITY_STATUS_INTERRUPT_HINT,
    ActivityStatus,
    ActivityTokenDirection,
    activity_status_label,
    activity_status_frame,
    format_activity_status_head,
    format_activity_status_suffix,
    task_aware_activity_status,
)
from we0_agent.ui.clipboard import (
    ClipboardDependencyError,
    ImagePayload,
    read_clipboard_image,
    read_image_file,
    split_pasted_paths,
)
from we0_agent.ui.console import console
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot, SessionTaskSummaryStore
from we0_agent.ui.tasks.session_summary_render import render_session_task_summary_formatted
from we0_agent.ui.tasks_panel import TaskPanel, TaskPanelController
from we0_agent.ui.team_panel import TeamPanel, TeamPanelSnapshot, TeamPanelStore

PROMPT_SYMBOL = "❯"
PROMPT_SYMBOL_SHELL = "$"
TIP_PREFIX = "⎿  "

from we0_agent.ui.slash import (
    SlashCommand,
    apply_rewind_request,
    pick_rewind_request,
)  # noqa: E402
from we0_agent.ui.transcript import load_session_visible_token_total, repaint_session_transcript  # noqa: E402


# ---------------------------------------------------------------------------
# SlashCommandCompleter
# ---------------------------------------------------------------------------


class SlashCommandCompleter(Completer):
    """
    补全 slash 命令（/name）。
    - 仅在当前 token 以 '/' 开头时激活
    - 支持模糊匹配 primary name 及 alias，插入 canonical /name
    """

    def __init__(self, available_commands: Sequence[SlashCommand]) -> None:
        super().__init__()
        self._available_commands = list(available_commands)
        self._command_lookup: dict[str, list[SlashCommand]] = {}
        words: list[str] = []

        for cmd in sorted(self._available_commands, key=lambda c: c.name):
            if cmd.name not in self._command_lookup:
                self._command_lookup[cmd.name] = []
                words.append(cmd.name)
            self._command_lookup[cmd.name].append(cmd)
            for alias in cmd.aliases:
                if alias in self._command_lookup:
                    self._command_lookup[alias].append(cmd)
                else:
                    self._command_lookup[alias] = [cmd]
                    words.append(alias)

        self._word_pattern = re.compile(r"[^\s]+")
        self._fuzzy_pattern = r"^[^\s]*"
        self._word_completer = WordCompleter(words, WORD=False, pattern=self._word_pattern)
        self._fuzzy = FuzzyCompleter(self._word_completer, WORD=False, pattern=self._fuzzy_pattern)

    def get_completions(
            self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text_before_cursor

        if document.text_after_cursor.strip():
            return

        last_space = text.rfind(" ")
        token = text[last_space + 1:]
        prefix = text[: last_space + 1] if last_space != -1 else ""

        if prefix.strip():
            return
        if not token.startswith("/"):
            return

        typed = token[1:]
        if typed and typed in self._command_lookup:
            return
        mention_doc = Document(text=typed, cursor_position=len(typed))
        candidates = list(self._fuzzy.get_completions(mention_doc, complete_event))

        seen: set[str] = set()
        for candidate in candidates:
            commands = self._command_lookup.get(candidate.text)
            if not commands:
                continue
            for cmd in commands:
                if cmd.name in seen:
                    continue
                seen.add(cmd.name)
                insert_name = self._completion_name(cmd, typed, candidate.text)
                yield Completion(
                    text=f"/{insert_name} ",
                    start_position=-len(token),
                    display=FormattedText([
                        ("fg:#555555", "+ "),
                        ("", f"/{insert_name}"),
                    ]),
                    display_meta=cmd.description,
                )

    @staticmethod
    def _completion_name(cmd: SlashCommand, typed: str, matched_name: str) -> str:
        typed_lower = typed.lower()
        command_name = cmd.name
        if not typed_lower:
            return command_name
        if command_name.lower().startswith(typed_lower):
            return command_name
        matched_lower = matched_name.lower()
        if matched_lower.startswith(typed_lower):
            return matched_name
        for alias in cmd.aliases:
            if alias.lower().startswith(typed_lower):
                return alias
        return command_name


# ---------------------------------------------------------------------------
# LocalFileMentionCompleter
# ---------------------------------------------------------------------------


class LocalFileMentionCompleter(Completer):
    """@ 文件路径模糊补全，索引工作区文件。"""

    _FRAGMENT_PATTERN = re.compile(r"[^\s@]+")
    _LINE_SELECTOR_SUFFIX = re.compile(r"(?:#|:)(?:L)?\d*(?:-(?:L)?\d*)?$")
    _IGNORED_NAMES = frozenset((
        ".DS_Store", ".bzr", ".git", ".hg", ".svn",
        ".build", ".cache", ".coverage", ".fleet", ".gradle", ".idea",
        ".ipynb_checkpoints", ".pnpm-store", ".pytest_cache", ".pub-cache",
        ".ruff_cache", ".swiftpm", ".tox", ".venv", ".vs", ".vscode", ".yarn",
        ".next", ".nuxt", ".parcel-cache", ".svelte-kit", ".turbo", ".vercel",
        "node_modules", "__pycache__", "build", "coverage", "dist", "htmlcov",
        "pip-wheel-metadata", "venv", ".mvn", "out", "target", "bin",
        "cmake-build-debug", "cmake-build-release", "obj", "bazel-bin",
        "bazel-out", "bazel-testlogs", "buck-out", ".dart_tool", ".serverless",
        ".stack-work", ".terraform", ".terragrunt-cache", "DerivedData", "Pods",
        "deps", "tmp", "vendor",
    ))
    _IGNORED_PATTERNS = re.compile(
        r"(?:.*_cache$|.*-cache$|.*\.egg-info$|.*\.dist-info$"
        r"|.*\.py[co]$|.*\.class$|.*\.sw[po]$|.*~$|.*\.(?:tmp|bak)$)",
        re.IGNORECASE,
    )

    def __init__(self, root: Path, *, refresh_interval: float = 2.0, limit: int = 1000) -> None:
        self._root = root
        self._refresh_interval = refresh_interval
        self._limit = limit
        self._cache_time: float = 0.0
        self._cached_paths: list[str] = []
        self._top_cache_time: float = 0.0
        self._top_cached_paths: list[str] = []
        self._fragment_hint: str | None = None

        self._word_completer = WordCompleter(
            self._get_paths,
            WORD=False,
            pattern=self._FRAGMENT_PATTERN,
        )
        self._fuzzy = FuzzyCompleter(
            self._word_completer,
            WORD=False,
            pattern=r"^[^\s@]*",
        )

    @classmethod
    def _is_ignored(cls, name: str) -> bool:
        if not name:
            return True
        if name.startswith("."):
            return True
        if name in cls._IGNORED_NAMES:
            return True
        return bool(cls._IGNORED_PATTERNS.fullmatch(name))

    @classmethod
    def _is_visible_path(cls, relative_path: str) -> bool:
        candidate = relative_path.rstrip("/")
        if not candidate:
            return False
        return not any(cls._is_ignored(part) for part in PurePosixPath(candidate).parts)

    @staticmethod
    def _sort_key(path: str) -> tuple[str, int]:
        return (path.rstrip("/"), 0 if path.endswith("/") else 1)

    @staticmethod
    def _decode_indexed_path(raw_path: bytes) -> str:
        return raw_path.decode("utf-8", errors="replace").rstrip("\r").replace("\\", "/")

    def _build_visible_index(self, paths: Iterable[str]) -> tuple[set[str], set[str]]:
        visible_files: set[str] = set()
        visible_dirs: set[str] = set()

        for relative_path in paths:
            if not relative_path or not self._is_visible_path(relative_path):
                continue
            visible_files.add(relative_path)

            parent = PurePosixPath(relative_path).parent
            while parent != PurePosixPath("."):
                dir_path = parent.as_posix() + "/"
                if not self._is_visible_path(dir_path):
                    break
                visible_dirs.add(dir_path)
                parent = parent.parent

        return visible_files, visible_dirs

    def _build_index_with_ripgrep(self) -> tuple[set[str], set[str]] | None:
        ripgrep_path = Constants.PathConstants.RipgrepPath
        if not ripgrep_path:
            return None

        try:
            result = subprocess.run(
                [ripgrep_path, "--files", "-0"],
                cwd=self._root,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except (FileNotFoundError, OSError):
            return None

        if result.returncode not in (0, 1):
            return None

        return self._build_visible_index(
            self._decode_indexed_path(raw_path)
            for raw_path in result.stdout.split(b"\0")
            if raw_path
        )

    def _build_index_with_git(self) -> tuple[set[str], set[str]] | None:
        try:
            top_level = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"],
                cwd=self._root,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            prefix = subprocess.run(
                ["git", "rev-parse", "--show-prefix"],
                cwd=self._root,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except (FileNotFoundError, OSError):
            return None

        if top_level.returncode != 0 or prefix.returncode != 0:
            return None

        repo_root = top_level.stdout.decode("utf-8", errors="replace").strip()
        if not repo_root:
            return None

        repo_prefix = prefix.stdout.decode("utf-8", errors="replace").strip()
        prefix_marker = repo_prefix.rstrip("/")

        args = [
            "git",
            "-C",
            repo_root,
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "-z",
        ]
        if repo_prefix:
            args.extend(["--", repo_prefix])

        try:
            result = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except (FileNotFoundError, OSError):
            return None

        if result.returncode != 0:
            return None

        relative_paths: list[str] = []
        for raw_path in result.stdout.split(b"\0"):
            if not raw_path:
                continue
            relative_path = self._decode_indexed_path(raw_path)
            if prefix_marker:
                if not relative_path.startswith(prefix_marker + "/"):
                    continue
                relative_path = relative_path[len(prefix_marker) + 1:]
            relative_paths.append(relative_path)

        return self._build_visible_index(relative_paths)

    def _paths_from_index(
            self,
            visible_files: set[str],
            visible_dirs: set[str],
    ) -> tuple[list[str], list[str]]:
        top_paths: set[str] = set()

        for dir_path in visible_dirs:
            top_paths.add(dir_path.split("/", 1)[0] + "/")
        for file_path in visible_files:
            if "/" not in file_path:
                top_paths.add(file_path)

        return (
            sorted(top_paths, key=self._sort_key)[: self._limit],
            sorted(visible_dirs | visible_files, key=self._sort_key)[: self._limit],
        )

    def _scan_paths_with_walk(self) -> tuple[list[str], list[str]]:
        top_entries: list[str] = []
        try:
            for entry in sorted(self._root.iterdir(), key=lambda p: p.name):
                if self._is_ignored(entry.name):
                    continue
                top_entries.append(f"{entry.name}/" if entry.is_dir() else entry.name)
                if len(top_entries) >= self._limit:
                    break
        except OSError:
            top_entries = self._top_cached_paths

        paths: list[str] = []
        try:
            for current_root, dirs, files in os.walk(self._root):
                relative_root = Path(current_root).relative_to(self._root)
                dirs[:] = sorted(d for d in dirs if not self._is_ignored(d))
                if relative_root.parts and any(self._is_ignored(part) for part in relative_root.parts):
                    dirs[:] = []
                    continue
                if relative_root.parts:
                    paths.append(relative_root.as_posix() + "/")
                    if len(paths) >= self._limit:
                        break
                for file_name in sorted(files):
                    if self._is_ignored(file_name):
                        continue
                    relative = (relative_root / file_name).as_posix()
                    if not relative:
                        continue
                    paths.append(relative)
                    if len(paths) >= self._limit:
                        break
                if len(paths) >= self._limit:
                    break
        except OSError:
            paths = self._cached_paths

        return top_entries, paths

    def _scan_paths(self) -> tuple[list[str], list[str]]:
        indexed_paths = self._build_index_with_ripgrep()
        if indexed_paths is None:
            indexed_paths = self._build_index_with_git()
        if indexed_paths is not None:
            return self._paths_from_index(*indexed_paths)
        return self._scan_paths_with_walk()

    def _refresh_paths(self) -> None:
        now = time.monotonic()
        if (
                now - self._cache_time <= self._refresh_interval
                and now - self._top_cache_time <= self._refresh_interval
        ):
            return

        top_paths, deep_paths = self._scan_paths()
        self._top_cached_paths = top_paths
        self._top_cache_time = now
        self._cached_paths = deep_paths
        self._cache_time = now

    def _get_paths(self) -> list[str]:
        fragment = self._fragment_hint or ""
        if "/" not in fragment and len(fragment) < 3:
            return self._get_top_level_paths()
        return self._get_deep_paths()

    def _get_top_level_paths(self) -> list[str]:
        self._refresh_paths()
        return self._top_cached_paths

    def _get_deep_paths(self) -> list[str]:
        self._refresh_paths()
        return self._cached_paths

    @staticmethod
    def _extract_fragment(text: str) -> str | None:
        index = text.rfind("@")
        if index == -1:
            return None
        if index > 0:
            # @ mention must be at the beginning of a token:
            # start-of-line or preceded by whitespace.
            prev = text[index - 1]
            if not prev.isspace():
                return None
        fragment = text[index + 1:]
        if not fragment:
            return ""
        if any(ch.isspace() for ch in fragment):
            return None
        return fragment

    def _is_completed_file(self, fragment: str) -> bool:
        candidate = self._LINE_SELECTOR_SUFFIX.sub("", fragment).rstrip("/")
        if not candidate:
            return False
        try:
            return (self._root / candidate).is_file()
        except OSError:
            return False

    def get_completions(
            self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        fragment = self._extract_fragment(document.text_before_cursor)
        if fragment is None:
            return
        if self._is_completed_file(fragment):
            return

        mention_doc = Document(text=fragment, cursor_position=len(fragment))
        self._fragment_hint = fragment
        try:
            candidates = list(self._fuzzy.get_completions(mention_doc, complete_event))

            frag_lower = fragment.lower()

            def _rank(c: Completion) -> tuple[int, ...]:
                path = c.text
                base = path.rstrip("/").split("/")[-1].lower()
                if base.startswith(frag_lower):
                    return (0,)
                if frag_lower in base:
                    return (1,)
                return (2,)

            candidates.sort(key=_rank)
            for c in candidates:
                yield Completion(
                    # Keep @mention as an independent token block, e.g. "@foo.py "
                    # so subsequent natural language doesn't get glued to the path.
                    text=f"{c.text} ",
                    start_position=c.start_position,
                    display=FormattedText([
                        ("fg:#555555", "+ "),
                        ("", c.text),
                    ]),
                )
        finally:
            self._fragment_hint = None


class _InlinePromptAutoSuggest(AutoSuggest):
    def __init__(self, suggestion_provider: Callable[[Document], Suggestion | None]) -> None:
        self._suggestion_provider = suggestion_provider

    def get_suggestion(self, buffer: Buffer, document: Document) -> Suggestion | None:
        return self._suggestion_provider(document)


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


class _HistoryEntry(BaseModel):
    content: str


def _load_history_entries(history_file: Path) -> list[_HistoryEntry]:
    entries: list[_HistoryEntry] = []
    if not history_file.exists():
        return entries

    try:
        with history_file.open(encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                try:
                    entries.append(_HistoryEntry.model_validate(record))
                except ValidationError:
                    continue
    except OSError:
        pass

    return entries


# ---------------------------------------------------------------------------
# PromptMode
# ---------------------------------------------------------------------------


class PromptMode(Enum):
    AGENT = "agent"
    SHELL = "shell"

    def toggle(self) -> PromptMode:
        return PromptMode.SHELL if self == PromptMode.AGENT else PromptMode.AGENT

    def __str__(self) -> str:
        return self.value


class PromptStatus(Enum):
    DEFAULT = "default"
    ACCEPT_EDITS = "accept_edits"
    PLAN = "plan"

    def cycle(self) -> PromptStatus:
        if self == PromptStatus.DEFAULT:
            return PromptStatus.ACCEPT_EDITS
        if self == PromptStatus.ACCEPT_EDITS:
            return PromptStatus.PLAN
        return PromptStatus.DEFAULT


def format_prompt_badge(mode: PromptMode, status: PromptStatus) -> tuple[str, str]:
    if mode == PromptMode.SHELL:
        return "", ""
    if status == PromptStatus.ACCEPT_EDITS:
        return "fg:#c084fc", "⏵⏵ accept edits on (shift+tab to cycle)"
    if status == PromptStatus.PLAN:
        return "fg:#60a5fa", "⏸ plan mode on (shift+tab to cycle)"
    return "", ""


# ---------------------------------------------------------------------------
# UserInput
# ---------------------------------------------------------------------------


class UserInput(BaseModel):
    mode: PromptMode
    command: str
    status: PromptStatus = PromptStatus.DEFAULT
    override_agent: str | None = None
    switch_session_id: str | None = None
    images: list[dict[str, Any]] = Field(default_factory=list)
    system_reminders: list[str] = Field(default_factory=list)
    """The plain text representation of the user input."""

    def __str__(self) -> str:
        return self.command

    def __bool__(self) -> bool:
        return bool(self.command or self.images or self.switch_session_id)


_PLAN_EXIT_REMINDER = (
    "<system-reminder>"
    "Plan mode has been exited by the user. Continue outside planning mode and do not assume a plan "
    "was created unless one already exists in the session."
    "</system-reminder>"
)

_AGENT_PLACEHOLDER_HINTS = (
    "Did you know? Ctrl+G switches agent and shell mode.",
    "Did you know? Shift+Tab cycles default, accept-edits, and plan.",
    "Did you know? /vim toggles vim input mode.",
    "Did you know? Tab accepts the inline gray suggestion when one is visible.",
    "Did you know? Tab autocompletes slash commands and @file mentions.",
    "Did you know? Type @ and press Tab to autocomplete files.",
    "Did you know? Ctrl+X turns a completed @file into a #L line selector.",
    "Did you know? Ctrl+J inserts a newline without submitting.",
    "Did you know? Ctrl+V pastes text, and can attach clipboard images in agent mode.",
    "Did you know? Ctrl+T toggles thinking output.",
    "Did you know? Esc then Enter inserts a newline.",
    "Did you know? Press Esc twice to open rewind.",
    "Did you know? Ctrl+C clears the draft; press it again to exit.",
    "Did you know? Up selects image chips; Left and Right switch images; Delete removes one.",
    "Did you know? Enter or Down exits image selection mode.",
    "Did you know? In task panel, Up/Down or j/k move, Enter opens, Backspace goes back.",
    "Did you know? In task panel, x stops one task, Ctrl+F stops all agents, q closes.",
)

_VIM_PLACEHOLDER_HINTS = (
    "Did you know? In vim mode, Esc switches between INSERT and NORMAL.",
    "Did you know? Use /vim again to return to standard readline bindings.",
)

_SHELL_PLACEHOLDER_HINTS = (
    "Did you know? Ctrl+G switches agent and shell mode.",
    "Did you know? /vim toggles vim input mode.",
    "Did you know? Tab accepts the inline gray suggestion when one is visible.",
    "Did you know? Tab autocompletes shell slash commands.",
    "Did you know? Ctrl+J inserts a newline without submitting.",
    "Did you know? Ctrl+V pastes text into the shell prompt.",
    "Did you know? Ctrl+T toggles thinking output.",
    "Did you know? Ctrl+C clears the draft; press it again to exit.",
    "Did you know? Run a shell command here.",
)

# ---------------------------------------------------------------------------
# Toast
# ---------------------------------------------------------------------------

_REFRESH_INTERVAL = 0.2


class _ToastEntry(BaseModel):
    topic: str | None
    message: str
    duration: float


@dataclass(slots=True, frozen=True)
class _TipEntry:
    key: str
    text: str
    style: str
    priority: int
    order: int


class _TipRegistry:
    def __init__(self) -> None:
        self._seq = 0
        self._entries: dict[str, _TipEntry] = {}

    def set(self, key: str, text: str, *, style: str = "fg:#93c5fd", priority: int = 0) -> None:
        if not key:
            return
        self._seq += 1
        self._entries[key] = _TipEntry(
            key=key,
            text=text,
            style=style,
            priority=priority,
            order=self._seq,
        )

    def clear(self, key: str) -> None:
        if not key:
            return
        self._entries.pop(key, None)

    def resolve(self, runtime_entries: list[_TipEntry]) -> tuple[str, str] | None:
        candidates = [*runtime_entries, *self._entries.values()]
        if not candidates:
            return None
        best = max(candidates, key=lambda item: (item.priority, item.order))
        return best.style, best.text


_toast_queues: dict[Literal["left", "right"], deque[_ToastEntry]] = {
    "left": deque(),
    "right": deque(),
}


def toast(
        message: str,
        duration: float = 5.0,
        topic: str | None = None,
        immediate: bool = False,
        position: Literal["left", "right"] = "left",
) -> None:
    queue = _toast_queues[position]
    duration = max(duration, _REFRESH_INTERVAL)
    entry = _ToastEntry(topic=topic, message=message, duration=duration)
    if topic is not None:
        for existing in list(queue):
            if existing.topic == topic:
                queue.remove(existing)
    if immediate:
        queue.appendleft(entry)
    else:
        queue.append(entry)


def _current_toast(position: Literal["left", "right"] = "left") -> _ToastEntry | None:
    queue = _toast_queues[position]
    if not queue:
        return None
    return queue[0]


# ---------------------------------------------------------------------------
# Context token counter（由 LiveView 更新，toolbar 读取）
# ---------------------------------------------------------------------------

_context_tokens: int = 0
_processing_active: bool = False
_processing_started_at: float = 0.0
_processing_status: ActivityStatus | None = None
_processing_request_tokens: int = 0
_processing_response_tokens: int = 0
_processing_paused_at: float | None = None
_processing_paused_total: float = 0.0
_current_model_label: str = ""
_THINKING_STATUS_RESERVED_WIDTH = len("999999 tokens | think off")
_MAX_COMPLETION_ROWS = 8
_MAX_INPUT_ROWS = 6
_ESCAPE_TIMEOUT = 0.15
_TERMINAL_ESCAPE_TIMEOUT = 0.05
_DOUBLE_ESCAPE_WINDOW = 0.35
_CTRL_C_EXIT_WINDOW = 2.0
_EXIT_PROMPT = object()
_OPEN_REWIND_PICKER = object()
_CLOSE_TASK_PANEL = object()
_SWITCH_TEAM_SESSION = object()
_current_prompt_mode: PromptMode = PromptMode.AGENT
_current_prompt_status: PromptStatus = PromptStatus.DEFAULT
_PROMPT_HINT_BASE_COLOR = "#6b7280"
_PROMPT_HINT_FADE_COLOR = "#111827"


@dataclass
class _PromptHintState:
    text: str = ""
    color: str = _PROMPT_HINT_BASE_COLOR
    fade_start_at: float | None = None
    fade_duration: float = 0.0


@dataclass
class ProcessingSnapshot:
    active: bool = False
    started_at: float = 0.0
    status: ActivityStatus | None = None
    request_tokens: int = 0
    response_tokens: int = 0
    elapsed: float = 0.0
    paused: bool = False


_current_prompt_hint = _PromptHintState()


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    cleaned = value.lstrip("#")
    if len(cleaned) != 6:
        return (107, 114, 128)
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _formatted_fragments(value: FormattedText) -> list[tuple[str, str]]:
    return [(fragment[0], fragment[1]) for fragment in value]


def _formatted_text_length(value: FormattedText) -> int:
    return sum(len(fragment[1]) for fragment in value)


def _truncate_formatted_text(value: FormattedText, width: int) -> FormattedText:
    if width <= 0:
        return FormattedText([])
    remaining = width
    truncated: list[tuple[str, str]] = []
    fragments = _formatted_fragments(value)
    for style, text in fragments:
        if remaining <= 0:
            break
        if len(text) <= remaining:
            truncated.append((style, text))
            remaining -= len(text)
            continue
        if remaining == 1:
            truncated.append((style, "…"))
        else:
            truncated.append((style, text[: remaining - 1] + "…"))
        break
    return FormattedText(truncated)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"#{max(0, min(r, 255)):02x}{max(0, min(g, 255)):02x}{max(0, min(b, 255)):02x}"


def _interpolate_hex(start: str, end: str, progress: float) -> str:
    progress = max(0.0, min(progress, 1.0))
    start_rgb = _hex_to_rgb(start)
    end_rgb = _hex_to_rgb(end)
    blended = tuple(
        round(start_channel + (end_channel - start_channel) * progress)
        for start_channel, end_channel in zip(start_rgb, end_rgb, strict=False)
    )
    return _rgb_to_hex(blended)


def _resolve_current_prompt_hint() -> tuple[str, str]:
    state = _current_prompt_hint
    text = state.text.strip()
    if not text:
        return "", ""
    fade_start_at = state.fade_start_at
    if fade_start_at is None:
        return state.color, text
    now = time.monotonic()
    if now <= fade_start_at:
        return state.color, text
    fade_duration = max(state.fade_duration, 0.0)
    if fade_duration <= 0.0 or now >= fade_start_at + fade_duration:
        clear_current_prompt_hint()
        return "", ""
    progress = (now - fade_start_at) / fade_duration
    return _interpolate_hex(state.color, _PROMPT_HINT_FADE_COLOR, progress), text


def set_context_tokens(n: int) -> None:
    global _context_tokens
    _context_tokens = n


def get_context_tokens() -> int:
    return _context_tokens


def get_current_model_label() -> str:
    return _current_model_label


def set_thinking_stream_enabled(enabled: bool, *, persist: bool = False) -> None:
    _set_thinking_enabled(enabled, persist=persist)


def get_thinking_stream_enabled() -> bool:
    return _get_thinking_enabled()


def toggle_thinking_stream_enabled(*, persist: bool = False) -> bool:
    return _toggle_thinking_enabled(persist=persist)


def format_thinking_token_status() -> str:
    state = "on" if get_thinking_stream_enabled() else "off"
    status = f"{max(get_context_tokens(), 0)} tokens | think {state}"
    return status.rjust(_THINKING_STATUS_RESERVED_WIDTH)


def format_input_footer_status() -> str:
    token_text = f"{max(get_context_tokens(), 0)} tokens"
    model_text = f"model: {_current_model_label}" if _current_model_label else ""
    think_text = f"think {'on' if get_thinking_stream_enabled() else 'off'}"
    parts = [token_text]
    if model_text:
        parts.append(model_text)
    parts.append(think_text)
    return " | ".join(parts)


def _right_align_status_line(text: str, width: int) -> str:
    value = (text or "").strip()
    if not value:
        return ""
    if len(value) >= width:
        return value
    return (" " * (width - len(value))) + value


def _truncate_footer_box_text(text: str, width: int) -> str:
    value = (text or "").strip()
    if width <= 0:
        return ""
    if len(value) <= width:
        return value
    if width == 1:
        return value[:1]
    return value[: width - 1] + "…"


def _render_footer_box_row(
        *,
        width: int,
        left_text: str = "",
        right_text: str = "",
        left_fragments: FormattedText | None = None,
        right_fragments: FormattedText | None = None,
) -> FormattedText:
    left_value = (left_text or "").strip()
    right_value = (right_text or "").strip()
    left_content = left_fragments if left_fragments is not None else (
        FormattedText([("fg:#9ca3af", left_value)]) if left_value else FormattedText([])
    )
    right_content = right_fragments if right_fragments is not None else (
        FormattedText([("fg:#9ca3af", right_value)]) if right_value else FormattedText([])
    )
    if not _formatted_text_length(left_content) and not _formatted_text_length(right_content):
        return FormattedText([])

    has_left = _formatted_text_length(left_content) > 0
    has_right = _formatted_text_length(right_content) > 0
    left_prefix = "[ " if has_left else ""
    left_suffix = " ]" if has_left else ""
    right_prefix = "[ " if has_right else ""
    right_suffix = " ]" if has_right else ""
    gap = 2 if has_left and has_right else 0
    reserved = len(left_prefix) + len(left_suffix) + len(right_prefix) + len(right_suffix) + gap
    available = max(width - reserved, 1)

    if has_left and has_right:
        min_left = 16
        min_right = 24
        left_budget = max(min_left, available // 2)
        right_budget = max(min_right, available - left_budget)
        if left_budget + right_budget > available:
            overflow = left_budget + right_budget - available
            if right_budget > min_right:
                shrink = min(overflow, right_budget - min_right)
                right_budget -= shrink
                overflow -= shrink
            if overflow > 0:
                left_budget = max(left_budget - overflow, 1)
        left_content = _truncate_formatted_text(left_content, left_budget)
        right_content = _truncate_formatted_text(
            right_content,
            max(available - _formatted_text_length(left_content), 1),
        )
    elif has_left:
        left_content = _truncate_formatted_text(left_content, available)
    else:
        right_content = _truncate_formatted_text(right_content, available)

    left_box_len = len(left_prefix) + _formatted_text_length(left_content) + len(left_suffix) if has_left else 0
    right_box_len = len(right_prefix) + _formatted_text_length(right_content) + len(right_suffix) if has_right else 0

    fragments: list[tuple[str, str]] = []
    if has_left and has_right:
        spacer_width = max(width - left_box_len - right_box_len, gap)
        fragments.extend([
            ("fg:#6b7280", left_prefix),
            *_formatted_fragments(left_content),
            ("fg:#6b7280", left_suffix),
            ("", " " * spacer_width),
            ("fg:#6b7280", right_prefix),
            *_formatted_fragments(right_content),
            ("fg:#6b7280", right_suffix),
        ])
        return FormattedText(fragments)

    if has_left:
        return FormattedText([
            ("fg:#6b7280", left_prefix),
            *_formatted_fragments(left_content),
            ("fg:#6b7280", left_suffix),
        ])

    aligned_box = _right_align_status_line(
        f"{right_prefix}{''.join(fragment[1] for fragment in right_content)}{right_suffix}",
        width,
    )
    padding = len(aligned_box) - len(aligned_box.lstrip(" "))
    if padding > 0:
        fragments.append(("", " " * padding))
    fragments.extend([
        ("fg:#6b7280", right_prefix),
        *_formatted_fragments(right_content),
        ("fg:#6b7280", right_suffix),
    ])
    return FormattedText(fragments)


def _processing_elapsed(now: float | None = None) -> float:
    if not _processing_active:
        return 0.0
    current = time.monotonic() if now is None else now
    paused_total = _processing_paused_total
    if _processing_paused_at is not None:
        paused_total += max(current - _processing_paused_at, 0.0)
    return max(current - _processing_started_at - paused_total, 0.0)


def get_processing_snapshot() -> ProcessingSnapshot:
    paused = _processing_paused_at is not None
    return ProcessingSnapshot(
        active=_processing_active,
        started_at=_processing_started_at,
        status=_processing_status,
        request_tokens=max(_processing_request_tokens, 0),
        response_tokens=max(_processing_response_tokens, 0),
        elapsed=_processing_elapsed(),
        paused=paused,
    )


def set_processing_request_tokens(tokens: int | None) -> None:
    global _processing_request_tokens
    _processing_request_tokens = max(int(tokens or 0), 0)


def set_processing_response_tokens(tokens: int | None) -> None:
    global _processing_response_tokens
    _processing_response_tokens = max(int(tokens or 0), 0)


def bump_processing_response_tokens(step: int = 1) -> None:
    global _processing_response_tokens
    _processing_response_tokens = max(_processing_response_tokens + max(int(step), 0), 0)


def set_processing_paused(paused: bool) -> None:
    global _processing_paused_at, _processing_paused_total
    if not _processing_active:
        _processing_paused_at = None
        _processing_paused_total = 0.0
        return

    now = time.monotonic()
    if paused:
        if _processing_paused_at is None:
            _processing_paused_at = now
        return

    if _processing_paused_at is not None:
        _processing_paused_total += max(now - _processing_paused_at, 0.0)
        _processing_paused_at = None


def _processing_token_indicator(snapshot: ProcessingSnapshot) -> tuple[ActivityTokenDirection | None, int | None]:
    if snapshot.response_tokens > 0:
        return "output", snapshot.response_tokens
    if snapshot.request_tokens > 0:
        return "input", snapshot.request_tokens
    return None, None


def set_current_model_label(label: str) -> None:
    global _current_model_label
    _current_model_label = (label or "").strip()


def set_current_prompt_indicator(mode: PromptMode, status: PromptStatus) -> None:
    global _current_prompt_mode, _current_prompt_status
    _current_prompt_mode = mode
    _current_prompt_status = status


def get_current_prompt_indicator() -> tuple[PromptMode, PromptStatus]:
    return _current_prompt_mode, _current_prompt_status


def get_current_prompt_badge() -> tuple[str, str]:
    return format_prompt_badge(_current_prompt_mode, _current_prompt_status)


def set_current_prompt_hint(text: str, *, style: str = f"fg:{_PROMPT_HINT_BASE_COLOR}") -> None:
    value = (text or "").strip()
    color = style.split("fg:", 1)[1].split()[0] if style.startswith("fg:") else _PROMPT_HINT_BASE_COLOR
    _current_prompt_hint.text = value
    _current_prompt_hint.color = color if value else _PROMPT_HINT_BASE_COLOR
    _current_prompt_hint.fade_start_at = None
    _current_prompt_hint.fade_duration = 0.0


def clear_current_prompt_hint() -> None:
    _current_prompt_hint.text = ""
    _current_prompt_hint.color = _PROMPT_HINT_BASE_COLOR
    _current_prompt_hint.fade_start_at = None
    _current_prompt_hint.fade_duration = 0.0


def fade_current_prompt_hint(*, delay: float = 2.0, fade_duration: float = 1.0) -> None:
    if not _current_prompt_hint.text:
        return
    _current_prompt_hint.fade_start_at = time.monotonic() + max(delay, 0.0)
    _current_prompt_hint.fade_duration = max(fade_duration, 0.0)


def get_current_prompt_hint() -> tuple[str, str]:
    color, text = _resolve_current_prompt_hint()
    return (f"fg:{color}" if text else "", text)


def get_current_prompt_hint_rich() -> tuple[str, str]:
    color, text = _resolve_current_prompt_hint()
    return (color if text else "", text)


def build_waiting_prompt_hint(
        mode: PromptMode,
        editing_mode: EditingMode = EditingMode.EMACS,
) -> tuple[str, str]:
    if mode == PromptMode.SHELL:
        hints = _SHELL_PLACEHOLDER_HINTS + (_VIM_PLACEHOLDER_HINTS if editing_mode == EditingMode.VI else ())
    else:
        hints = _AGENT_PLACEHOLDER_HINTS + (_VIM_PLACEHOLDER_HINTS if editing_mode == EditingMode.VI else ())
    return "fg:#6b7280", random.choice(hints)


def set_processing_state(
        active: bool,
        status: ActivityStatus = "responding",
        *,
        request_tokens: int | None = None,
) -> None:
    global _processing_active, _processing_started_at, _processing_status, _processing_paused_at, _processing_paused_total
    if active and not _processing_active:
        _processing_started_at = time.monotonic()
        _processing_paused_at = None
        _processing_paused_total = 0.0
        set_processing_response_tokens(0)
    if active:
        _processing_status = status
        _processing_active = True
        if request_tokens is not None:
            set_processing_request_tokens(request_tokens)
        if status == "processing" and request_tokens is None and _processing_response_tokens > 0:
            set_processing_response_tokens(0)
        return

    _processing_active = False
    _processing_status = None
    _processing_paused_at = None
    _processing_paused_total = 0.0
    set_processing_request_tokens(0)
    set_processing_response_tokens(0)
    clear_current_prompt_hint()


def _processing_banner(
        *,
        has_task_summary: bool = False,
        has_incomplete_tasks: bool = False,
) -> tuple[str, str, str]:
    snapshot = get_processing_snapshot()
    if not snapshot.active:
        if has_task_summary and has_incomplete_tasks:
            return (
                "scan",
                format_activity_status_head(
                    "Working…",
                    frame=activity_status_frame(),
                ),
                " (tasks pending)",
            )
        return "", "", ""
    label = activity_status_label(
        task_aware_activity_status(snapshot.status, has_task_summary=has_task_summary)
    )
    if not label:
        return "", "", ""
    elapsed = snapshot.elapsed
    direction, token_count = _processing_token_indicator(snapshot)
    return (
        "scan",
        format_activity_status_head(
            label,
            frame=activity_status_frame(),
        ),
        format_activity_status_suffix(
            elapsed,
            token_direction=direction,
            token_count=token_count,
            interrupt_hint=ACTIVITY_STATUS_INTERRUPT_HINT,
        ),
    )


def _sanitize_surrogates(text: str) -> str:
    return text.encode("utf-8", errors="surrogatepass").decode("utf-8", errors="replace")


def _submitted_image_label(payload: dict[str, Any], index: int) -> str:
    filename = str(payload.get("filename") or "").strip()
    match = re.fullmatch(r"pasted-image-(\d+)(?:\.[^.]+)?", filename)
    if match is not None:
        return f"[Image #{match.group(1)}]"
    return f"[Image #{index}]"


def _render_submitted_user_message(
        *,
        symbol: str,
        style: str,
        command: str,
        images: list[dict[str, Any]],
) -> RenderableType:
    lines = command.splitlines() if command else []
    first_line = lines[0] if lines else ""
    rendered: list[RenderableType] = [Text(f"{symbol} {first_line}".rstrip(), style=f"bold {style}")]
    for line in lines[1:]:
        rendered.append(Text(f"  {line}", style=style))
    for index, payload in enumerate(images, start=1):
        rendered.append(Text(f"  ⎿  {_submitted_image_label(payload, index)}", style="grey70"))
    if len(rendered) == 1:
        return rendered[0]
    return Group(*rendered)


# ---------------------------------------------------------------------------
# CustomPromptSession
# ---------------------------------------------------------------------------

_SHARE_DIR = Path.home() / ".local" / "share" / "we0"


class CustomPromptSession:
    def __init__(
            self,
            *,
            agent_mode_slash_commands: Sequence[SlashCommand] = (),
            shell_mode_slash_commands: Sequence[SlashCommand] = (),
            editing_mode: EditingMode = EditingMode.EMACS,
            session_id_provider: Callable[[], str | None] = lambda: None,
            draft_provider: Callable[[], str] = lambda: "",
            draft_setter: Callable[[str], None] = lambda _text: None,
            task_panel_controller: TaskPanelController | None = None,
            task_summary_store: SessionTaskSummaryStore | None = None,
    ) -> None:
        history_dir = _SHARE_DIR / "user-history"
        history_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._root = Path(Instance.directory())
        except LookupError:
            # Fallback for isolated/local invocations outside Instance context.
            self._root = Path.cwd()
        work_dir_id = md5(str(Path.cwd()).encode()).hexdigest()
        self._history_file = (history_dir / work_dir_id).with_suffix(".jsonl")
        self._session_id_provider = session_id_provider
        self._draft_provider = draft_provider
        self._draft_setter = draft_setter
        self._editing_mode = editing_mode
        self._last_history_content: str | None = None
        self._mode: PromptMode = PromptMode.AGENT
        self._status: PromptStatus = PromptStatus.DEFAULT
        self._pending_status: PromptStatus | None = None
        self._pending_status_agent: str | None = None
        self._pending_outbound_agent: str | None = None
        self._pending_system_reminders: list[str] = []
        self._last_session_agent: str | None = None
        self._session_agent_synced = False
        self._plan_context_active = False
        self._input_frame: InputFrameRenderer = InputFrameRenderer()
        self._input_windows: list[Any] = []
        self._task_panel_controller = task_panel_controller or TaskPanelController()
        self._task_panel = TaskPanel(
            self._task_panel_controller,
            notify=lambda message: toast(message, topic="tasks-panel", immediate=True),
            input_frame=self._input_frame,
        )
        self._task_summary_store = task_summary_store or SessionTaskSummaryStore()
        self._task_summary_snapshot = SessionTaskSummarySnapshot()
        self._team_panel_store = TeamPanelStore()
        self._team_panel_snapshot = TeamPanelSnapshot()
        self._team_panel_selection_active = False
        self._team_panel_selected_name: str | None = None
        self._pending_team_switch_session_id: str | None = None
        self._prompt_permission_panel: PromptPermissionPanel | None = None
        self._tips = _TipRegistry()
        self._inline_suggestion_text: str = ""
        self._inline_suggestion_is_prompt_generated = False
        self._inline_auto_suggest = _InlinePromptAutoSuggest(self._build_inline_suggestion)
        self._manual_completions: list[Completion] = []
        self._manual_completion_index: int = 0
        self._manual_completion_sig: tuple[tuple[str, int], ...] = tuple()
        self._inline_completion_active = False
        self._publish_prompt_indicator()
        self._inline_completion_base_document: Document | None = None
        self._ctrl_c_exit_armed_until: float | None = None
        self._rewind_picker_open = False
        self._pending_escape_at: float | None = None
        self._pending_rewind_original_text: str | None = None
        self._pending_images: list[ImagePayload] = []
        self._image_strip_active = False
        self._selected_image_index = 0

        # clipboard support is optional
        try:
            from prompt_toolkit.clipboard.pyperclip import PyperclipClipboard
            clipboard: Any = PyperclipClipboard()
            clipboard_available = True
        except Exception:
            clipboard = None
            clipboard_available = False

        history_entries = _load_history_entries(self._history_file)
        history = InMemoryHistory()
        for entry in history_entries:
            history.append_string(entry.content)
        if history_entries:
            self._last_history_content = history_entries[-1].content

        self._agent_mode_completer = merge_completers(
            [
                SlashCommandCompleter(agent_mode_slash_commands),
                LocalFileMentionCompleter(self._root),
            ],
            deduplicate=True,
        )
        self._shell_mode_completer = SlashCommandCompleter(shell_mode_slash_commands)

        _kb = KeyBindings()

        @Condition
        def has_manual_completions() -> bool:
            return bool(self._manual_completions)

        @Condition
        def should_apply_manual_completion_on_enter() -> bool:
            return self._should_apply_manual_completion_on_enter()

        @Condition
        def agent_mode() -> bool:
            return self._mode == PromptMode.AGENT

        @Condition
        def has_pending_images() -> bool:
            return bool(self._pending_images)

        @Condition
        def image_strip_active() -> bool:
            return self._image_strip_active and bool(self._pending_images) and self._mode == PromptMode.AGENT

        @Condition
        def tasks_panel_open() -> bool:
            return self._task_panel.is_open

        @Condition
        def tasks_panel_list_open() -> bool:
            return self._task_panel.is_open and not self._task_panel.in_detail

        @Condition
        def tasks_panel_detail_open() -> bool:
            return self._task_panel.is_open and self._task_panel.in_detail

        @Condition
        def prompt_input_active() -> bool:
            return not self._task_panel.is_open

        @Condition
        def team_panel_available() -> bool:
            return self._team_panel_snapshot.available and self._mode == PromptMode.AGENT and not self._task_panel.is_open

        @Condition
        def team_panel_active() -> bool:
            return (
                    self._prompt_permission_panel is None
                    and self._team_panel_selection_active
                    and self._should_render_team_panel()
            )

        @Condition
        def permission_prompt_active() -> bool:
            return self._prompt_permission_panel is not None

        @Condition
        def vi_insert_mode() -> bool:
            return self._is_vi_insert_mode()

        @Condition
        def can_accept_prompt_suggestion() -> bool:
            app = get_app_or_none()
            buffer = getattr(app, "current_buffer", None) or self._session.default_buffer
            return self._can_accept_prompt_suggestion(buffer)

        _task_panel_kb = KeyBindings()

        @_task_panel_kb.add("enter", filter=tasks_panel_list_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._task_panel.open_detail()
            event.app.invalidate()

        @_task_panel_kb.add("left", filter=tasks_panel_detail_open, eager=True)
        @_task_panel_kb.add("backspace", filter=tasks_panel_detail_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._task_panel.go_back()
            event.app.invalidate()

        @_task_panel_kb.add("up", filter=tasks_panel_list_open, eager=True)
        @_task_panel_kb.add("k", filter=tasks_panel_list_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._task_panel.move(-1)
            event.app.invalidate()

        @_task_panel_kb.add("down", filter=tasks_panel_list_open, eager=True)
        @_task_panel_kb.add("j", filter=tasks_panel_list_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._task_panel.move(1)
            event.app.invalidate()

        @_task_panel_kb.add("x", filter=tasks_panel_open, eager=True)
        @_task_panel_kb.add("X", filter=tasks_panel_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._task_panel.stop_selected())
            event.app.invalidate()

        @_task_panel_kb.add("c-f", filter=tasks_panel_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._task_panel.stop_all_agents())
            event.app.invalidate()

        @_task_panel_kb.add("q", filter=tasks_panel_open, eager=True)
        @_task_panel_kb.add("escape", filter=tasks_panel_open, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._task_panel.close()
            self._focus_input_buffer()
            event.app.exit(result=_CLOSE_TASK_PANEL)

        @_kb.add("enter", filter=prompt_input_active & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._set_image_strip_active(False)
            event.app.invalidate()

        @_kb.add("enter", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._submit_prompt_permission())
            event.app.invalidate()

        @_kb.add("enter", filter=prompt_input_active & team_panel_active & (~image_strip_active), eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._activate_team_panel_selection():
                if self._pending_team_switch_session_id:
                    event.app.exit(result=_SWITCH_TEAM_SESSION)
                    return
                event.app.invalidate()
                return
            event.current_buffer.validate_and_handle()

        @_kb.add(
            "enter",
            filter=(
                    prompt_input_active
                    & (~team_panel_active)
                    & (~image_strip_active)
                    & (~should_apply_manual_completion_on_enter)
            ),
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            if self._consume_pending_escape():
                event.current_buffer.insert_text("\n")
                return
            self._disarm_ctrl_c_exit()
            event.current_buffer.validate_and_handle()

        @_kb.add(
            "enter",
            filter=(
                    prompt_input_active
                    & (~team_panel_active)
                    & (~image_strip_active)
                    & should_apply_manual_completion_on_enter
            ),
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            if self._consume_pending_escape():
                event.current_buffer.insert_text("\n")
                return
            self._disarm_ctrl_c_exit()
            self._apply_manual_completion(event.current_buffer)

        @_kb.add(
            "up",
            filter=(
                    prompt_input_active
                    & (~permission_prompt_active)
                    & (~team_panel_active)
                    & has_manual_completions
                    & (~image_strip_active)
            ),
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._advance_inline_manual_completion(event.current_buffer, -1):
                event.app.invalidate()
                return
            self._cycle_manual_completion(-1)
            event.app.invalidate()

        @_kb.add(
            "down",
            filter=(
                    prompt_input_active
                    & (~permission_prompt_active)
                    & (~team_panel_active)
                    & has_manual_completions
                    & (~image_strip_active)
            ),
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._advance_inline_manual_completion(event.current_buffer, 1):
                event.app.invalidate()
                return
            self._cycle_manual_completion(1)
            event.app.invalidate()

        @_kb.add("up", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._prompt_permission_panel is not None:
                self._prompt_permission_panel.move_up()
            event.app.invalidate()

        @_kb.add("down", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._prompt_permission_panel is not None:
                self._prompt_permission_panel.move_down()
            event.app.invalidate()

        @_kb.add("up", filter=prompt_input_active & team_panel_active & (~image_strip_active), eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._move_team_panel_selection(-1)
            event.app.invalidate()

        @_kb.add("down", filter=prompt_input_active & team_panel_active & (~image_strip_active), eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._move_team_panel_selection(1)
            event.app.invalidate()

        @_kb.add(
            "up",
            filter=prompt_input_active & (~permission_prompt_active) & agent_mode & has_pending_images & (
            ~has_manual_completions) & (~image_strip_active),
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._set_image_strip_active(True)
            event.app.invalidate()

        @_kb.add("down", filter=prompt_input_active & (~permission_prompt_active) & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._set_image_strip_active(False)
            event.app.invalidate()

        @_kb.add("left", filter=prompt_input_active & (~permission_prompt_active) & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._move_selected_image(-1)
            event.app.invalidate()

        @_kb.add("right", filter=prompt_input_active & (~permission_prompt_active) & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._move_selected_image(1)
            event.app.invalidate()

        @_kb.add(
            "right",
            filter=prompt_input_active & (~image_strip_active) & can_accept_prompt_suggestion,
            eager=True,
        )
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._accept_auto_suggestion(event.current_buffer):
                event.app.invalidate()

        @_kb.add("delete", filter=prompt_input_active & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._remove_selected_image()
            event.app.invalidate()

        @_kb.add("backspace", filter=prompt_input_active & image_strip_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            self._remove_selected_image()
            event.app.invalidate()

        @_kb.add("tab", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._advance_inline_manual_completion(event.current_buffer, 1):
                event.app.invalidate()
                return
            if self._handle_file_mention_tab_completion(event.current_buffer):
                event.app.invalidate()
                return
            if self._manual_completions:
                if self._apply_single_manual_completion(event.current_buffer):
                    event.app.invalidate()
                    return
                if self._begin_inline_manual_completion(event.current_buffer):
                    event.app.invalidate()
                    return
                self._cycle_manual_completion(1)
                event.app.invalidate()
                return
            if self._accept_auto_suggestion(event.current_buffer):
                event.app.invalidate()
                return
            event.current_buffer.start_completion()
            self._sync_manual_completions(event.current_buffer)
            if self._apply_single_manual_completion(event.current_buffer):
                event.app.invalidate()
                return
            if self._begin_inline_manual_completion(event.current_buffer):
                event.app.invalidate()
                return
            if self._accept_auto_suggestion(event.current_buffer):
                event.app.invalidate()
                return
            event.app.invalidate()

        @_kb.add("s-tab", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._mode == PromptMode.SHELL:
                event.app.invalidate()
                return
            previous_status = self._status
            next_status = self._status.cycle()
            if previous_status == PromptStatus.PLAN and next_status != PromptStatus.PLAN:
                if self._has_local_only_plan_status():
                    self._cancel_local_plan_status(next_status)
                else:
                    self._begin_plan_exit_transition(next_status)
                self._queue_prompt_status_apply(event.app)
            elif next_status == PromptStatus.PLAN:
                self._pending_status = PromptStatus.PLAN
                self._clear_pending_plan_exit_transition()
                self._status = PromptStatus.PLAN
                self._pending_status_agent = "plan"
                self._publish_prompt_indicator()
            elif self._has_pending_plan_exit_transition():
                self._status = next_status
                self._pending_status = next_status
                self._pending_status_agent = "build"
                self._queue_prompt_status_apply(event.app)
                self._publish_prompt_indicator()
            elif next_status != previous_status:
                self._pending_status = None
                self._pending_status_agent = None
                self._pending_outbound_agent = None
                self._status = next_status
                self._queue_prompt_status_apply(event.app)
                self._publish_prompt_indicator()
            else:
                self._pending_status = None
                self._pending_status_agent = None
                self._pending_outbound_agent = None
                self._status = next_status
                self._publish_prompt_indicator()
            event.app.invalidate()

        @_kb.add("c-g", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._mode == PromptMode.AGENT and self._status == PromptStatus.PLAN:
                if self._has_local_only_plan_status():
                    self._cancel_local_plan_status(PromptStatus.DEFAULT)
                else:
                    self._begin_plan_exit_transition(PromptStatus.DEFAULT)
                self._queue_prompt_status_apply(event.app)
            self._mode = self._mode.toggle()
            self._apply_mode(event)
            event.app.invalidate()

        @_kb.add("c-x", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._activate_line_selector(event.current_buffer):
                self._sync_manual_completions(event.current_buffer)
                event.app.invalidate()
            return

        @_kb.add("c-j", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.current_buffer.insert_text("\n")

        @_kb.add("c-t", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            toggle_thinking_stream_enabled(persist=True)
            event.app.invalidate()

        @_kb.add("escape", filter=prompt_input_active & (~vi_insert_mode), eager=True)
        def _(event: KeyPressEvent) -> None:
            if self._prompt_permission_panel is not None:
                self._clear_pending_escape(disarm_ctrl_c=True)
                event.app.create_background_task(self._submit_prompt_permission(2))
                event.app.invalidate()
                return
            if self._team_panel_selection_active:
                self._team_panel_selection_active = False
                event.app.invalidate()
                return
            if self._image_strip_active:
                self._set_image_strip_active(False)
                event.app.invalidate()
                return
            if self._queue_idle_teammate_return():
                self._clear_pending_escape(disarm_ctrl_c=True)
                event.app.exit(result=_SWITCH_TEAM_SESSION)
                return
            self._disarm_ctrl_c_exit()
            if self._consume_pending_escape():
                self._open_rewind_picker(event)
                return
            self._pending_escape_at = time.monotonic()

        @_kb.add("c-c", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape()
            if self._is_ctrl_c_exit_armed():
                self._request_prompt_exit(event)
                return
            self._apply_single_ctrl_c_action(event.current_buffer)
            event.app.invalidate()

        @_kb.add("c-v", filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._mode == PromptMode.AGENT and self._attach_clipboard_image():
                event.app.invalidate()
                return
            if clipboard_available:
                clipboard_data = event.app.clipboard.get_data()
                event.current_buffer.paste_clipboard_data(clipboard_data)

        @_kb.add(Keys.BracketedPaste, filter=prompt_input_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            pasted_text = (event.data or "").replace("\r\n", "\n").replace("\r", "\n")
            if self._mode == PromptMode.AGENT and self._attach_pasted_image_paths(pasted_text):
                event.app.invalidate()
                return
            event.current_buffer.insert_text(pasted_text)

        @_kb.add("s-down", filter=prompt_input_active & agent_mode & team_panel_available, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if not self._team_panel_selection_active:
                self._team_panel_selection_active = True
                self._team_panel_selected_name = TeamPanel.default_selection_key(
                    self._team_panel_snapshot,
                    active_session_id=self._session_id_provider(),
                )
            else:
                self._move_team_panel_selection(1)
            event.app.invalidate()

        @_kb.add("s-up", filter=prompt_input_active & agent_mode & team_panel_available, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if not self._team_panel_selection_active:
                return
            self._move_team_panel_selection(-1)
            event.app.invalidate()

        @_kb.add("1", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._submit_prompt_permission(0))
            event.app.invalidate()

        @_kb.add("2", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._submit_prompt_permission(1))
            event.app.invalidate()

        @_kb.add("3", filter=prompt_input_active & permission_prompt_active, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            event.app.create_background_task(self._submit_prompt_permission(2))
            event.app.invalidate()

        self._session = PromptSession[str](
            message=self._render_message,
            completer=self._agent_mode_completer,
            multiline=True,
            editing_mode=self._editing_mode,
            auto_suggest=self._inline_auto_suggest,
            complete_while_typing=True,
            key_bindings=_kb,
            clipboard=clipboard,
            history=history,
            bottom_toolbar=self._render_bottom_toolbar,
            rprompt=self._render_rprompt,
            # Disable floating completion popup; we render a fixed panel ourselves.
            complete_style=CompleteStyle.READLINE_LIKE,
            reserve_space_for_menu=0,
            erase_when_done=True,
            style=Style.from_dict({
                "bottom-toolbar": "noreverse",
                "rprompt": "noreverse fg:#555555",
                "completion-menu": "bg:default noreverse",
                "completion-menu.completion": "bg:default noreverse #ffffff",
                "completion-menu.completion.current": "bg:default noreverse bold #4fc3f7",
                "completion-menu.meta.completion": "bg:default noreverse #555555",
                "completion-menu.meta.completion.current": "bg:default noreverse #4fc3f7",
                "completion-menu.scrollbar": "bg:default",
                "completion-menu.scrollbar.background": "bg:default",
                "completion-menu.scrollbar.button": "bg:default",
                "auto-suggestion": "fg:#9ca3af",
            }),
        )
        self._task_panel_control = FormattedTextControl(
            text=self._render_task_panel,
            focusable=tasks_panel_open,
            key_bindings=_task_panel_kb,
            show_cursor=False,
            modal=True,
        )
        self._task_panel_window = Window(
            content=self._task_panel_control,
            dont_extend_height=True,
            wrap_lines=False,
            always_hide_cursor=True,
        )
        self._task_panel_container = ConditionalContainer(
            self._task_panel_window,
            filter=tasks_panel_open,
        )
        self._session.default_buffer.read_only = tasks_panel_open
        self._session.app.timeoutlen = _ESCAPE_TIMEOUT
        self._session.app.ttimeoutlen = _TERMINAL_ESCAPE_TIMEOUT
        self._install_task_panel_container()
        self._capture_input_windows()

        @self._session.default_buffer.on_text_insert.add_handler
        def _(_buffer: Buffer) -> None:
            if self._image_strip_active:
                self._set_image_strip_active(False)

        @self._session.default_buffer.on_text_changed.add_handler
        def _(buffer: Buffer) -> None:
            self._clear_pending_escape(disarm_ctrl_c=True)
            if self._mode == PromptMode.AGENT:
                self._draft_setter(buffer.text)
            if self._inline_completion_active:
                current_text = self._current_inline_completion_text()
                if current_text is not None and buffer.text == current_text:
                    return
                self._clear_inline_manual_completion()
            if buffer.complete_while_typing():
                buffer.start_completion()
            self._sync_manual_completions(buffer)

        self._status_refresh_task: asyncio.Task[None] | None = None
        self._mode_sync_task: asyncio.Task[None] | None = None

    def _render_message(self) -> FormattedText:
        if self._task_panel.is_open:
            return FormattedText([])
        frame_width = self._get_frame_width()
        fragments: list[tuple[str, str]] = []
        fragments.extend(_formatted_fragments(self._render_message_header(frame_width)))
        fragments.append(("", "\n"))
        if self._mode == PromptMode.SHELL:
            fragments.append(("bold fg:#f0c040", f"{PROMPT_SYMBOL_SHELL} "))
        else:
            fragments.append((self._current_prompt_symbol_style(), f"{PROMPT_SYMBOL} "))
        return FormattedText(fragments)

    def _current_team_session_badge(self) -> tuple[str, str] | None:
        session_id = self._session_id_provider()
        if not session_id:
            return None
        if self._team_panel_snapshot.available:
            badge = TeamPanel.active_session_badge(
                self._team_panel_snapshot,
                active_session_id=session_id,
            )
            if badge is not None:
                return badge
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return None
        return (
            f"@{'main' if info.is_lead else info.agent_name}",
            TeamPanel.identity_style(
                info.agent_name,
                color=info.color,
                is_lead=info.is_lead,
                bold=True,
            ),
        )

    def _current_prompt_symbol_style(self) -> str:
        badge = self._current_team_session_badge()
        if badge is not None:
            return badge[1]
        return "bold fg:#ffffff"

    def _input_frame_renderer(self) -> InputFrameRenderer:
        badge = self._current_team_session_badge()
        if badge is None:
            return self._input_frame
        accent_style = badge[1].replace("bold ", "")
        return InputFrameRenderer(
            border_style=accent_style,
            left_style=self._input_frame._left_style,
            right_style=accent_style,
        )

    def _render_message_header(self, frame_width: int) -> FormattedText:
        hint_style, hint_text = get_current_prompt_hint()
        show_task_summary = self._should_render_task_summary()
        has_incomplete_tasks = (
                self._task_summary_snapshot.total_count > self._task_summary_snapshot.completed_count
        )
        status_style, status_head, status_suffix = _processing_banner(
            has_task_summary=show_task_summary,
            has_incomplete_tasks=has_incomplete_tasks,
        )
        render_task_summary = show_task_summary
        render_hint = hint_text and not show_task_summary

        parts: list[tuple[str, str]] = []
        if status_head or render_task_summary or render_hint or (
                self._mode == PromptMode.AGENT and self._pending_images
        ):
            parts.append(("", "\n"))

        if status_head:
            if status_style == "scan":
                parts.extend(_formatted_fragments(scan_activity_formatted_text(status_head)))
            else:
                parts.append((status_style, status_head))
            if status_suffix:
                parts.append(("", status_suffix))
            parts.append(("", "\n"))
        if render_task_summary:
            parts.extend(
                _formatted_fragments(render_session_task_summary_formatted(
                    self._task_summary_snapshot,
                    width=frame_width,
                    input_frame=self._input_frame,
                ))
            )
            parts.append(("", "\n"))
        elif render_hint:
            parts.append((hint_style or "", f"{TIP_PREFIX}{hint_text}"))
            parts.append(("", "\n"))
        if self._mode == PromptMode.AGENT and self._pending_images:
            parts.extend(_formatted_fragments(self._render_image_strip()))
            parts.append(("", "\n"))

        parts.append(("", "\n"))
        input_top = self._render_input_top_block(frame_width)
        parts.extend(_formatted_fragments(input_top))
        return FormattedText(parts)

    def _render_input_top_block(self, frame_width: int) -> FormattedText:
        permission_panel = self._render_prompt_permission_panel()
        if permission_panel:
            return permission_panel

        team_panel = self._render_team_panel()
        if team_panel:
            parts: list[tuple[str, str]] = []
            parts.extend(_formatted_fragments(team_panel))
            parts.append(("", "\n"))
            parts.extend(_formatted_fragments(self._render_default_input_top_line(frame_width)))
            return FormattedText(parts)

        return self._render_default_input_top_line(frame_width)

    def _render_default_input_top_line(self, frame_width: int) -> FormattedText:
        badge = self._current_team_session_badge()
        input_frame = self._input_frame_renderer()
        if badge is not None:
            return input_frame.render_header_line(
                width=frame_width,
                right_text=badge[0],
                right_style=badge[1],
            )
        return input_frame.render_top_border_formatted(frame_width)

    def _render_team_compact_toolbar(self, frame_width: int) -> FormattedText:
        del frame_width
        if (
                self._mode != PromptMode.AGENT
                or self._task_panel.is_open
                or self._prompt_permission_panel is not None
                or not self._team_panel_snapshot.available
                or self._team_panel_selection_active
        ):
            return FormattedText([])
        return TeamPanel.render_compact_content(
            self._team_panel_snapshot,
            active_session_id=self._session_id_provider(),
        )

    async def _refresh_task_summary(self) -> None:
        if self._mode != PromptMode.AGENT:
            self._task_summary_snapshot = SessionTaskSummarySnapshot()
            return
        self._task_summary_snapshot = await self._task_summary_store.refresh(
            self._session_id_provider()
        )

    @staticmethod
    def _permission_prompt_target_session(request: PermissionRequest) -> str:
        teammate = teammate_manager.get_teammate(request.session_id)
        if teammate is not None and teammate.lead_session_id:
            return teammate.lead_session_id
        return request.session_id

    def _permission_overlay_session_id(self) -> str | None:
        session_id = self._session_id_provider()
        if not session_id:
            return None
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is not None and teammate.lead_session_id:
            return teammate.lead_session_id
        return session_id

    def _teammate_parent_session_id(self) -> str | None:
        if self._mode != PromptMode.AGENT:
            return None
        session_id = self._session_id_provider()
        if not session_id:
            return None
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None or not teammate.lead_session_id:
            return None
        if teammate.lead_session_id == session_id:
            return None
        return teammate.lead_session_id

    def _queue_idle_teammate_return(self) -> bool:
        target_session_id = self._teammate_parent_session_id()
        if not target_session_id:
            return False
        self._pending_team_switch_session_id = target_session_id
        return True

    async def _refresh_prompt_permission_panel(self) -> None:
        session_id = self._permission_overlay_session_id()
        if not session_id or self._mode != PromptMode.AGENT:
            self._prompt_permission_panel = None
            return

        relevant = [
            request
            for request in PermissionNext.list_pending()
            if self._permission_prompt_target_session(request) == session_id
        ]
        if not relevant:
            self._prompt_permission_panel = None
            return

        if self._prompt_permission_panel is not None:
            for request in relevant:
                if request.id == self._prompt_permission_panel.call_id:
                    return

        self._prompt_permission_panel = PromptPermissionPanel(relevant[0])

    async def _submit_prompt_permission(self, idx: int | None = None) -> None:
        panel = self._prompt_permission_panel
        if panel is None:
            return
        reply, message = panel.resolve(idx)
        await PermissionNext.reply(panel.call_id, reply, message)
        await self._refresh_prompt_permission_panel()
        app = get_app_or_none()
        if app is not None:
            app.invalidate()

    def _should_render_task_summary(self) -> bool:
        return (
                self._mode == PromptMode.AGENT
                and not self._task_panel.is_open
                and self._task_summary_snapshot.total_count > 0
        )

    async def _refresh_team_panel(self) -> None:
        if self._mode != PromptMode.AGENT:
            self._clear_team_panel()
            return
        previous_snapshot = self._team_panel_snapshot
        self._team_panel_snapshot = await self._team_panel_store.refresh(self._session_id_provider())
        fallback_session_id = await self._deleted_teammate_fallback_session_id(previous_snapshot)
        if fallback_session_id:
            self._queue_deleted_teammate_fallback(fallback_session_id)
            return
        if not self._team_panel_snapshot.available:
            self._clear_team_panel()
            return
        self._ensure_team_panel_selection()

    async def _deleted_teammate_fallback_session_id(
            self,
            previous_snapshot: TeamPanelSnapshot,
    ) -> str | None:
        session_id = (self._session_id_provider() or "").strip()
        if not session_id:
            return None
        if teammate_manager.get_by_session(session_id) is not None:
            return None

        previous_active = TeamPanel.active_member(previous_snapshot, session_id)
        if previous_active is None or previous_active.session_id != session_id or previous_active.is_lead:
            return None

        for member in previous_snapshot.members:
            if member.is_lead and member.session_id and member.session_id != session_id:
                return member.session_id

        row = await Session.get(session_id)
        parent_id = str(getattr(row, "parent_id", "") or "").strip() if row is not None else ""
        return parent_id or None

    def _queue_deleted_teammate_fallback(self, target_session_id: str) -> None:
        normalized_target = (target_session_id or "").strip()
        if not normalized_target:
            return
        self._team_panel_snapshot = TeamPanelSnapshot()
        self._team_panel_selection_active = False
        self._team_panel_selected_name = None
        self._pending_team_switch_session_id = normalized_target
        app = get_app_or_none()
        if app is not None:
            app.exit(result=_SWITCH_TEAM_SESSION)

    def _clear_team_panel(self) -> None:
        self._team_panel_snapshot = TeamPanelSnapshot()
        self._team_panel_selection_active = False
        self._team_panel_selected_name = None
        self._pending_team_switch_session_id = None

    def _should_render_team_panel(self) -> bool:
        return (
                self._mode == PromptMode.AGENT
                and not self._task_panel.is_open
                and self._prompt_permission_panel is None
                and self._team_panel_snapshot.available
                and self._team_panel_selection_active
        )

    def _ensure_team_panel_selection(self) -> None:
        if not self._team_panel_snapshot.available:
            self._team_panel_selected_name = None
            self._pending_team_switch_session_id = None
            return
        selection_keys = TeamPanel.selection_keys(
            self._team_panel_snapshot,
            active_session_id=self._session_id_provider(),
        )
        if self._team_panel_selected_name not in selection_keys:
            self._team_panel_selected_name = TeamPanel.default_selection_key(
                self._team_panel_snapshot,
                active_session_id=self._session_id_provider(),
            )

    def _selected_team_panel_member(self):
        return TeamPanel.selected_member(self._team_panel_snapshot, self._team_panel_selected_name)

    def _active_team_panel_member_name(self) -> str | None:
        session_id = self._session_id_provider()
        if not session_id:
            return None
        for member in self._team_panel_snapshot.members:
            if member.session_id == session_id:
                return member.agent_name
        return None

    def _move_team_panel_selection(self, delta: int) -> None:
        selection_keys = TeamPanel.selection_keys(
            self._team_panel_snapshot,
            active_session_id=self._session_id_provider(),
        )
        if not selection_keys:
            return
        current = self._team_panel_selected_name or selection_keys[0]
        try:
            current_index = selection_keys.index(current)
        except ValueError:
            current_index = 0
        next_index = max(0, min(len(selection_keys) - 1, current_index + delta))
        self._team_panel_selected_name = selection_keys[next_index]

    def _activate_team_panel_selection(self) -> bool:
        if self._team_panel_selected_name == TeamPanel.HIDE_SELECTION:
            self._team_panel_selection_active = False
            self._pending_team_switch_session_id = None
            self._team_panel_selected_name = None
            return True
        member = self._selected_team_panel_member()
        current_session_id = self._session_id_provider()
        if member is None or not member.session_id:
            return False
        if member.session_id == current_session_id:
            self._team_panel_selection_active = False
            self._pending_team_switch_session_id = None
            return True
        self._pending_team_switch_session_id = member.session_id
        return True

    def _perform_team_panel_action(self) -> bool:
        return self._activate_team_panel_selection()

    def _consume_pending_team_switch_input(self) -> UserInput | None:
        target_session_id = self._pending_team_switch_session_id
        if not target_session_id:
            return None
        self._pending_team_switch_session_id = None
        self._team_panel_selection_active = False
        self._set_buffer_text(self._session.default_buffer, "")
        self._sync_manual_completions(self._session.default_buffer)
        self._clear_pending_images()
        return UserInput(
            mode=self._mode,
            command="",
            status=self._status,
            switch_session_id=target_session_id,
        )

    async def _send_team_panel_plain_message(self, *, recipient: str, text: str, summary: str) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return
        await InboxStorage.append(
            recipient,
            info.team_name,
            InboxMessage(
                from_agent=info.agent_name,
                text=text,
                color=info.color,
                summary=summary,
            ),
        )

    async def _send_team_panel_mode_request(self, recipient: str, mode: str) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return
        payload = {
            "type": "mode_set_request",
            "from": info.agent_name,
            "mode": mode,
        }
        await InboxStorage.append(
            recipient,
            info.team_name,
            InboxMessage(
                from_agent=info.agent_name,
                text=json.dumps(payload, ensure_ascii=False),
                color=info.color,
                summary=f"Switch mode to {mode}",
            ),
        )

    async def _send_team_panel_shutdown_request(self, *, recipient: str, reason: str | None = None) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        info = teammate_manager.get_by_session(session_id)
        if info is None:
            return
        payload = {
            "type": "shutdown_request",
            "requestId": uuid.uuid4().hex,
            "from": info.agent_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if reason:
            payload["reason"] = reason
        await InboxStorage.append(
            recipient,
            info.team_name,
            InboxMessage(
                from_agent=info.agent_name,
                text=json.dumps(payload, ensure_ascii=False),
                color=info.color,
                summary="Request graceful shutdown",
            ),
        )

    def _disarm_ctrl_c_exit(self) -> None:
        self._ctrl_c_exit_armed_until = None

    def _is_ctrl_c_exit_armed(self) -> bool:
        armed_until = self._ctrl_c_exit_armed_until
        if armed_until is None:
            return False
        if time.monotonic() > armed_until:
            self._disarm_ctrl_c_exit()
            return False
        return True

    def _clear_pending_escape(self, *, disarm_ctrl_c: bool = False) -> None:
        self._pending_escape_at = None
        if disarm_ctrl_c:
            self._disarm_ctrl_c_exit()

    def _consume_pending_escape(self) -> bool:
        pending_at = self._pending_escape_at
        self._clear_pending_escape()
        if pending_at is None:
            return False
        return (time.monotonic() - pending_at) <= _DOUBLE_ESCAPE_WINDOW

    def _set_buffer_text(self, buffer: Buffer, text: str) -> None:
        buffer.set_document(
            Document(text=text, cursor_position=len(text)),
            bypass_readonly=True,
        )

    def _restore_external_draft(self, buffer: Buffer) -> None:
        if self._mode != PromptMode.AGENT:
            return
        if buffer.text:
            return
        draft = self._draft_provider()
        if not draft:
            return
        self._set_buffer_text(buffer, draft)
        self._sync_manual_completions(buffer)

    def _open_rewind_picker(self, event: KeyPressEvent) -> None:
        if self._rewind_picker_open or self._mode != PromptMode.AGENT:
            return
        self._clear_pending_escape(disarm_ctrl_c=True)
        self._rewind_picker_open = True
        self._pending_rewind_original_text = event.current_buffer.text
        event.app.exit(result=_OPEN_REWIND_PICKER)

    def _request_prompt_exit(self, event: KeyPressEvent) -> None:
        self._clear_pending_escape(disarm_ctrl_c=True)
        event.app.exit(result=_EXIT_PROMPT)

    def _apply_single_ctrl_c_action(self, buffer: Buffer) -> None:
        self._clear_pending_escape()
        if buffer.text or self._pending_images:
            self._set_buffer_text(buffer, "")
            self._sync_manual_completions(buffer)
            self._clear_pending_images()
            toast("Input cleared. Press Ctrl-C again to exit", topic="ctrl-c-exit", immediate=True)
        else:
            toast("Press Ctrl-C again to exit", topic="ctrl-c-exit", immediate=True)
        self._ctrl_c_exit_armed_until = time.monotonic() + _CTRL_C_EXIT_WINDOW

    def _set_image_strip_active(self, active: bool) -> None:
        self._image_strip_active = bool(active and self._pending_images)
        if not self._image_strip_active:
            self._selected_image_index = max(min(self._selected_image_index, len(self._pending_images) - 1), 0)

    def _clear_pending_images(self) -> None:
        self._pending_images.clear()
        self._image_strip_active = False
        self._selected_image_index = 0

    def _move_selected_image(self, step: int) -> None:
        if not self._pending_images:
            self._set_image_strip_active(False)
            return
        total = len(self._pending_images)
        self._selected_image_index = (self._selected_image_index + step) % total

    def _remove_selected_image(self) -> None:
        if not self._pending_images:
            self._set_image_strip_active(False)
            return
        removed_index = self._selected_image_index
        self._pending_images.pop(removed_index)
        if not self._pending_images:
            self._clear_pending_images()
            toast("Removed image attachment", topic="image-attach", immediate=True)
            return
        self._selected_image_index = min(removed_index, len(self._pending_images) - 1)
        toast("Removed image attachment", topic="image-attach", immediate=True)

    def _attach_image_payload(self, payload: ImagePayload, *, filename: str | None = None) -> bool:
        media_type = str(payload.get("media_type") or "").strip().lower()
        data = str(payload.get("data") or "").strip()
        if not media_type.startswith("image/") or not data:
            return False

        stored: ImagePayload = {}
        if "type" in payload:
            stored["type"] = payload["type"]
        if "media_type" in payload:
            stored["media_type"] = payload["media_type"]
        if "data" in payload:
            stored["data"] = payload["data"]
        if "dimensions" in payload:
            stored["dimensions"] = payload["dimensions"]
        if "filename" in payload:
            stored["filename"] = payload["filename"]
        stored["filename"] = filename or stored.get("filename") or f"pasted-image-{len(self._pending_images) + 1}"
        self._pending_images.append(stored)
        self._selected_image_index = len(self._pending_images) - 1
        self._set_image_strip_active(False)

        dims = stored.get("dimensions") or {}
        width = dims.get("width")
        height = dims.get("height")
        logger.debug(
            "prompt attach_image index={} filename={} media_type={} dimensions={} data_len={}",
            len(self._pending_images),
            stored.get("filename"),
            media_type,
            f"{width}x{height}" if width and height else None,
            len(data),
        )
        return True

    def _attach_clipboard_image(self) -> bool:
        try:
            payload = read_clipboard_image()
        except ClipboardDependencyError as exc:
            toast(str(exc), topic="image-attach", immediate=True)
            return False
        if payload is None:
            return False
        return self._attach_image_payload(payload)

    def _attach_pasted_image_paths(self, text: str) -> bool:
        paths = split_pasted_paths(text)
        if not paths:
            return False

        payloads: list[tuple[ImagePayload, str]] = []
        for path in paths:
            payload = read_image_file(path.as_posix())
            if payload is None:
                return False
            payloads.append((payload, path.name))

        attached = False
        for payload, filename in payloads:
            attached = self._attach_image_payload(payload, filename=filename) or attached
        return attached

    def _render_image_strip(self) -> FormattedText:
        fragments: list[tuple[str, str]] = []
        for index, _payload in enumerate(self._pending_images, start=1):
            if index > 1:
                fragments.append(("", " "))
            is_selected = self._image_strip_active and (index - 1) == self._selected_image_index
            style = "bg:#ffffff fg:#000000" if is_selected else "fg:#d1d5db"
            fragments.append((style, f"[Image #{index}]"))

        hint = (
            "  <- prev  -> next  Del remove  Esc return"
            if self._image_strip_active
            else " (Up to select)"
        )
        fragments.append(("fg:#6b7280", hint))
        return FormattedText(fragments)

    async def _run_rewind_picker(self, original_text: str) -> str:
        try:
            session_id = self._session_id_provider()
            if not session_id:
                toast("No active session to rewind", topic="rewind", immediate=True)
                return original_text

            request = await pick_rewind_request(session_id)
            if request is None:
                return original_text

            await apply_rewind_request(session_id, request)
            await repaint_session_transcript(session_id, show_welcome=True)
            set_context_tokens(await load_session_visible_token_total(session_id))

            choice = request.choice
            if choice.current:
                return original_text
            return choice.input_text
        except Exception as exc:
            toast(f"Rewind failed: {exc}", topic="rewind", immediate=True)
            return original_text
        finally:
            self._rewind_picker_open = False
            self._pending_rewind_original_text = None

    def _apply_mode(self, event: KeyPressEvent | None = None) -> None:
        try:
            buff = event.current_buffer if event is not None else self._session.default_buffer
        except Exception:
            buff = None

        if self._mode == PromptMode.SHELL:
            if buff is not None:
                buff.completer = self._shell_mode_completer
        else:
            if buff is not None:
                buff.completer = self._agent_mode_completer
        self._refresh_inline_suggestion()
        self._seed_auto_suggestion(buff)
        self._reset_manual_completions()
        self._publish_prompt_indicator()

    def set_editing_mode(self, editing_mode: EditingMode) -> EditingMode:
        self._editing_mode = editing_mode
        self._session.app.editing_mode = editing_mode
        self._session.app.vi_state.reset()
        app = get_app_or_none()
        if app is not None:
            app.invalidate()
        return self._editing_mode

    def toggle_editing_mode(self) -> EditingMode:
        next_mode = EditingMode.VI if self._current_editing_mode() != EditingMode.VI else EditingMode.EMACS
        return self.set_editing_mode(next_mode)

    def _current_editing_mode(self) -> EditingMode:
        return getattr(self._session.app, "editing_mode", self._editing_mode)

    def _current_vi_input_mode(self) -> InputMode:
        return self._session.app.vi_state.input_mode

    def _is_vi_insert_mode(self) -> bool:
        if self._current_editing_mode() != EditingMode.VI:
            return False
        return self._current_vi_input_mode() in {
            InputMode.INSERT,
            InputMode.INSERT_MULTIPLE,
            InputMode.REPLACE,
            InputMode.REPLACE_SINGLE,
        }

    def _editor_mode_badge(self) -> tuple[str, str]:
        if self._current_editing_mode() != EditingMode.VI:
            return "", ""
        input_mode = self._current_vi_input_mode()
        if input_mode in {InputMode.INSERT, InputMode.INSERT_MULTIPLE}:
            return "fg:#34d399", "-- INSERT --"
        if input_mode in {InputMode.REPLACE, InputMode.REPLACE_SINGLE}:
            return "fg:#f59e0b", "-- REPLACE --"
        return "fg:#93c5fd", "-- NORMAL --"

    @staticmethod
    def _build_waiting_hint(
            mode: PromptMode,
            editing_mode: EditingMode = EditingMode.EMACS,
    ) -> tuple[str, str]:
        return build_waiting_prompt_hint(mode, editing_mode)

    def waiting_hint(self) -> tuple[str, str]:
        return self._build_waiting_hint(self._mode, self._current_editing_mode())

    def _current_prompt_suggestion_state(self):
        if self._mode != PromptMode.AGENT or not init_prompt_suggestion_enabled():
            return None
        return get_prompt_suggestion(self._session_id_provider())

    def _can_accept_prompt_suggestion(self, buffer: Buffer) -> bool:
        state = self._current_prompt_suggestion_state()
        if state is None or not state.text or state.shown_at <= 0 or state.accepted_at > 0:
            return False
        return not buffer.text and buffer.document.is_cursor_at_the_end

    def _refresh_inline_suggestion(self) -> None:
        prompt_suggestion = self._current_prompt_suggestion_state()
        if prompt_suggestion is not None and prompt_suggestion.text:
            self._inline_suggestion_text = prompt_suggestion.text
            self._inline_suggestion_is_prompt_generated = True
            return

        self._inline_suggestion_is_prompt_generated = False
        self._inline_suggestion_text = ""

    def _seed_auto_suggestion(self, buffer: Buffer | None = None) -> None:
        target = buffer or self._session.default_buffer
        try:
            if (
                    self._inline_suggestion_is_prompt_generated
                    and (state := self._current_prompt_suggestion_state()) is not None
                    and state.accepted_at == 0
                    and not target.document.text
                    and target.document.is_cursor_at_the_end
            ):
                mark_prompt_suggestion_shown(self._session_id_provider())
            target.suggestion = self._build_inline_suggestion(target.document)
            app = get_app_or_none()
            if app is not None:
                app.invalidate()
        except Exception:
            pass

    def _build_inline_suggestion(self, document: Document) -> Suggestion | None:
        if document.text_after_cursor:
            return None

        text = document.text
        if "\n" in text:
            return None

        if self._inline_suggestion_is_prompt_generated:
            state = self._current_prompt_suggestion_state()
            suggestion_text = (state.text if state is not None else "").strip()
            if (
                    not suggestion_text
                    or state is None
                    or state.accepted_at > 0
                    or text
            ):
                return None
            return Suggestion(suggestion_text)

        stripped = text.lstrip()
        if stripped.startswith("/") or "@" in text:
            return None

        suggestion_text = self._inline_suggestion_text.strip()
        if not suggestion_text:
            return None

        if not text:
            return Suggestion(suggestion_text)

        if suggestion_text.startswith(text):
            suffix = suggestion_text[len(text):]
            if suffix:
                return Suggestion(suffix)
        return None

    def _accept_auto_suggestion(self, buffer: Buffer) -> bool:
        suggestion = getattr(buffer, "suggestion", None)
        if suggestion is None:
            suggestion = self._inline_auto_suggest.get_suggestion(buffer, buffer.document)
        if suggestion is None or not suggestion.text or not buffer.document.is_cursor_at_the_end:
            return False
        if self._inline_suggestion_is_prompt_generated:
            mark_prompt_suggestion_accepted(self._session_id_provider())
        buffer.insert_text(suggestion.text)
        return True

    def _finalize_prompt_suggestion_submission(self, command: str) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        state = get_prompt_suggestion(session_id)
        if state is not None and state.text and command == state.text:
            mark_prompt_suggestion_accepted(session_id)
        clear_prompt_suggestion(session_id)

    def _publish_prompt_indicator(self, *, mode: PromptMode | None = None, status: PromptStatus | None = None) -> None:
        set_current_prompt_indicator(mode or self._mode, status or self._status)

    def _has_pending_plan_exit_transition(self) -> bool:
        return self._pending_outbound_agent == "build" and _PLAN_EXIT_REMINDER in self._pending_system_reminders

    def _has_local_only_plan_status(self) -> bool:
        return (
                self._status == PromptStatus.PLAN
                and not self._plan_context_active
                and self._pending_status == PromptStatus.PLAN
                and self._pending_status_agent == "plan"
        )

    def _begin_plan_exit_transition(self, next_status: PromptStatus) -> None:
        self._status = next_status
        self._pending_status = next_status
        self._pending_status_agent = "build"
        self._pending_outbound_agent = "build"
        if _PLAN_EXIT_REMINDER not in self._pending_system_reminders:
            self._pending_system_reminders.append(_PLAN_EXIT_REMINDER)
        self._publish_prompt_indicator()

    def _cancel_local_plan_status(self, next_status: PromptStatus) -> None:
        self._status = next_status
        self._pending_status = None
        self._pending_status_agent = None
        self._pending_outbound_agent = None
        self._pending_system_reminders = [
            reminder for reminder in self._pending_system_reminders if reminder != _PLAN_EXIT_REMINDER
        ]
        self._publish_prompt_indicator()

    def _clear_pending_plan_exit_transition(self) -> None:
        self._pending_system_reminders = [
            reminder for reminder in self._pending_system_reminders if reminder != _PLAN_EXIT_REMINDER
        ]
        self._pending_status_agent = None
        self._pending_outbound_agent = None

    def _reset_manual_completions(self) -> None:
        self._manual_completions = []
        self._manual_completion_sig = tuple()
        self._manual_completion_index = 0
        self._clear_inline_manual_completion()

    def _clear_inline_manual_completion(self) -> None:
        self._inline_completion_active = False
        self._inline_completion_base_document = None

    def _should_apply_manual_completion_on_enter(self) -> bool:
        return bool(self._manual_completions) and not self._inline_completion_active

    def set_tip(self, key: str, text: str, *, style: str = "fg:#93c5fd", priority: int = 0) -> None:
        self._tips.set(key, text, style=style, priority=priority)

    def clear_tip(self, key: str) -> None:
        self._tips.clear(key)

    def _collect_visible_completions(self, buffer: Buffer) -> list[Completion]:
        state = getattr(buffer, "complete_state", None)
        if state is not None and state.completions:
            return list(state.completions)
        completer = getattr(buffer, "completer", None)
        if completer is None:
            return []
        try:
            return list(
                completer.get_completions(
                    buffer.document,
                    CompleteEvent(completion_requested=False),
                )
            )
        except Exception:
            return []

    @staticmethod
    def _completion_sig(comps: list[Completion]) -> tuple[tuple[str, int], ...]:
        return tuple((c.text, c.start_position) for c in comps)

    def _sync_manual_completions(self, buffer: Buffer) -> None:
        if self._inline_completion_active:
            current_text = self._current_inline_completion_text()
            if current_text is not None and buffer.text == current_text:
                return
            self._clear_inline_manual_completion()
        comps = self._collect_visible_completions(buffer)
        sig = self._completion_sig(comps)
        if sig != self._manual_completion_sig:
            self._manual_completion_sig = sig
            self._manual_completions = comps
            self._manual_completion_index = 0
            return
        self._manual_completions = comps
        if not comps:
            self._manual_completion_index = 0
        else:
            self._manual_completion_index = max(
                0,
                min(self._manual_completion_index, len(comps) - 1),
            )

    def _cycle_manual_completion(self, delta: int) -> None:
        if not self._manual_completions:
            return
        count = len(self._manual_completions)
        self._manual_completion_index = (self._manual_completion_index + delta) % count

    @staticmethod
    def _is_inline_command_completion_context(buffer: Buffer) -> bool:
        document = buffer.document
        if document.text_after_cursor.strip():
            return False
        text = document.text_before_cursor
        last_space = text.rfind(" ")
        token = text[last_space + 1:]
        prefix = text[: last_space + 1] if last_space != -1 else ""
        return not prefix.strip() and token.startswith("/")

    @staticmethod
    def _is_inline_file_completion_context(buffer: Buffer) -> bool:
        document = buffer.document
        if document.text_after_cursor.strip():
            return False
        return LocalFileMentionCompleter._extract_fragment(document.text_before_cursor) is not None

    def _is_inline_manual_completion_context(self, buffer: Buffer) -> bool:
        return (
            self._is_inline_command_completion_context(buffer)
            or self._is_inline_file_completion_context(buffer)
        )

    @staticmethod
    def _document_with_completion(base_document: Document, completion: Completion) -> Document:
        replace_start = max(0, base_document.cursor_position + completion.start_position)
        new_text = (
                base_document.text[:replace_start]
                + completion.text
                + base_document.text[base_document.cursor_position:]
        )
        return Document(text=new_text, cursor_position=replace_start + len(completion.text))

    def _current_inline_completion_text(self) -> str | None:
        if not self._inline_completion_active or self._inline_completion_base_document is None:
            return None
        if not self._manual_completions:
            return None
        idx = max(0, min(self._manual_completion_index, len(self._manual_completions) - 1))
        return self._document_with_completion(
            self._inline_completion_base_document,
            self._manual_completions[idx],
        ).text

    def _set_inline_manual_completion(self, buffer: Buffer) -> bool:
        if not self._inline_completion_active or self._inline_completion_base_document is None:
            return False
        if not self._manual_completions:
            self._clear_inline_manual_completion()
            return False
        idx = max(0, min(self._manual_completion_index, len(self._manual_completions) - 1))
        buffer.document = self._document_with_completion(
            self._inline_completion_base_document,
            self._manual_completions[idx],
        )
        return True

    def _begin_inline_manual_completion(self, buffer: Buffer) -> bool:
        self._sync_manual_completions(buffer)
        if len(self._manual_completions) <= 1:
            return False
        if not self._is_inline_manual_completion_context(buffer):
            return False
        self._inline_completion_active = True
        self._inline_completion_base_document = buffer.document
        self._manual_completion_index = max(
            0,
            min(self._manual_completion_index, len(self._manual_completions) - 1),
        )
        return self._set_inline_manual_completion(buffer)

    def _advance_inline_manual_completion(self, buffer: Buffer, delta: int) -> bool:
        if not self._inline_completion_active or not self._manual_completions:
            return False
        count = len(self._manual_completions)
        self._manual_completion_index = (self._manual_completion_index + delta) % count
        return self._set_inline_manual_completion(buffer)

    def _apply_manual_completion(self, buffer: Buffer) -> None:
        self._sync_manual_completions(buffer)
        if not self._manual_completions:
            return
        idx = max(0, min(self._manual_completion_index, len(self._manual_completions) - 1))
        buffer.apply_completion(self._manual_completions[idx])
        self._sync_manual_completions(buffer)

    def _apply_single_manual_completion(self, buffer: Buffer) -> bool:
        self._sync_manual_completions(buffer)
        if len(self._manual_completions) != 1:
            return False
        self._manual_completion_index = 0
        self._apply_manual_completion(buffer)
        return True

    def _handle_file_mention_tab_completion(self, buffer: Buffer) -> bool:
        if not self._is_inline_file_completion_context(buffer):
            return False
        self._sync_manual_completions(buffer)
        if self._apply_single_manual_completion(buffer):
            return True
        return self._begin_inline_manual_completion(buffer)

    def _activate_line_selector(self, buffer: Buffer) -> bool:
        before = buffer.text[:buffer.cursor_position]
        after = buffer.text[buffer.cursor_position:]
        mention_match = re.search(
            # Only allow activation when file mention is already completed
            # as an independent token (e.g. "@foo.py ").
            r"(?:(?<=^)|(?<=\s))@(?P<path>[^\s@]+)(?P<trailing>\s)$",
            before,
        )
        if not mention_match:
            return False

        raw_path = (mention_match.group("path") or "").strip()
        if not raw_path:
            toast("No @file mention near cursor.")
            return False
        if LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.search(raw_path):
            toast("Line selector already active.")
            return False

        mention_path = LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.sub("", raw_path).rstrip("/")
        if not mention_path:
            toast("Current @mention is not a file.")
            return False

        path_obj = self._resolve_mention_path(mention_path)
        if path_obj is None:
            toast("Invalid @file path.")
            return False

        if not path_obj.is_file():
            toast("Current @mention is not a file.")
            return False

        new_before = before[:mention_match.start()] + f"@{mention_path}#L"
        buffer.document = Document(text=new_before + after, cursor_position=len(new_before))
        return True

    def _install_task_panel_container(self) -> None:
        root = self._session.app.layout.container
        children = getattr(root, "children", None)
        if not isinstance(children, list):
            return
        if self._task_panel_container in children:
            return
        insert_at = max(len(children) - 1, 0)
        children.insert(insert_at, self._task_panel_container)

    def _focus_task_panel(self) -> None:
        try:
            self._session.app.layout.focus(self._task_panel_window)
        except Exception:
            pass

    def _focus_input_buffer(self) -> None:
        try:
            self._session.app.layout.focus(self._session.default_buffer)
        except Exception:
            pass

    def _capture_input_windows(self) -> None:
        default_buffer = self._session.default_buffer
        self._input_windows = []

        for window in self._session.layout.find_all_windows():
            content = window.content
            if isinstance(content, BufferControl) and content.buffer is default_buffer:
                window.height = lambda: (
                    Dimension(min=0, max=0)
                    if self._task_panel.is_open
                    else Dimension(min=1, max=_MAX_INPUT_ROWS)
                )
                # Keep the input collapsed to its content height instead of
                # letting HSplit expand it to the max rows on tall terminals.
                window.dont_extend_height = Condition(lambda: True)
                self._input_windows.append(window)

    def _render_fixed_completions(self) -> list[tuple[str, str]]:
        app = get_app_or_none()
        if app is None:
            return []

        buff = getattr(app, "current_buffer", None) or self._session.default_buffer
        self._sync_manual_completions(buff)
        comps = self._manual_completions
        if not comps:
            return []
        total = len(comps)
        current = max(0, min(self._manual_completion_index, total - 1))
        window = min(_MAX_COMPLETION_ROWS, total)

        # Keep current completion inside visible window while moving with arrow keys.
        start = max(0, current - window // 2)
        if start + window > total:
            start = total - window
        end = start + window

        lines: list[tuple[str, str]] = []
        for i, comp in enumerate(comps[start:end], start=start):
            label = getattr(comp, "display_text", comp.text)
            if not label.lstrip().startswith("+"):
                label = f"+ {label}"
            meta = getattr(comp, "display_meta_text", "")
            text = label
            if meta:
                text += f"  {meta}"
            style = "bold fg:#4fc3f7" if i == current else "fg:#bbbbbb"
            lines.append((style, text))

        if total > window:
            lines.append(("fg:#6b7280", f"{start + 1}-{end} / {total}"))
        return lines

    def __enter__(self) -> CustomPromptSession:
        import asyncio

        if self._status_refresh_task is not None and not self._status_refresh_task.done():
            return self

        async def _refresh(interval: float) -> None:
            try:
                while True:
                    await self._refresh_task_summary()
                    await self._refresh_prompt_permission_panel()
                    await self._refresh_team_panel()
                    self._refresh_inline_suggestion()
                    self._seed_auto_suggestion(self._session.default_buffer)
                    app = get_app_or_none()
                    if app is not None:
                        app.invalidate()
                    try:
                        asyncio.get_running_loop()
                    except RuntimeError:
                        self._status_refresh_task = None
                        break
                    await asyncio.sleep(interval)
            except asyncio.CancelledError:
                pass

        self._status_refresh_task = asyncio.create_task(_refresh(_REFRESH_INTERVAL))
        return self

    def __exit__(self, *_: Any) -> None:
        self._clear_pending_escape(disarm_ctrl_c=True)
        clear_current_prompt_hint()
        if self._status_refresh_task is not None and not self._status_refresh_task.done():
            self._status_refresh_task.cancel()
        self._status_refresh_task = None

    async def prompt(self) -> UserInput:
        await self._refresh_task_summary()
        await self._refresh_prompt_permission_panel()
        await self._refresh_team_panel()
        await self._sync_pending_status_from_session()
        self._publish_prompt_indicator()
        self._refresh_inline_suggestion()
        self._restore_external_draft(self._session.default_buffer)
        self._seed_auto_suggestion(self._session.default_buffer)
        default_text = self._session.default_buffer.text
        pending_switch = self._consume_pending_team_switch_input()
        if pending_switch is not None:
            return pending_switch

        while True:
            if self._task_panel_controller.is_open:
                self._task_panel.open()
                self._focus_task_panel()
            else:
                self._focus_input_buffer()
            with patch_stdout(raw=True):
                result = await self._session.prompt_async(
                    default=Document(text=default_text, cursor_position=len(default_text)),
                    pre_run=lambda: self._seed_auto_suggestion(self._session.default_buffer),
                )
            if result is _EXIT_PROMPT:
                raise EOFError
            if result is _CLOSE_TASK_PANEL:
                self._focus_input_buffer()
                default_text = self._session.default_buffer.text or default_text
                continue
            if result is _OPEN_REWIND_PICKER:
                default_text = await self._run_rewind_picker(
                    self._pending_rewind_original_text or default_text
                )
                continue
            if result is _SWITCH_TEAM_SESSION:
                pending_switch = self._consume_pending_team_switch_input()
                if pending_switch is not None:
                    return pending_switch
                continue
            command = str(result).strip()
            command = command.replace("\x00", "")
            command = _sanitize_surrogates(command)
            break

        self._finalize_prompt_suggestion_submission(command)

        if self._status == PromptStatus.PLAN:
            system_reminders = list(self._pending_system_reminders)
            self._pending_system_reminders.clear()
            self._status = PromptStatus.DEFAULT
            self._publish_prompt_indicator(mode=PromptMode.AGENT, status=PromptStatus.PLAN)
            self._set_buffer_text(self._session.default_buffer, "")
            self._sync_manual_completions(self._session.default_buffer)
            self._clear_pending_images()
            self._draft_setter("")
            return UserInput(
                mode=PromptMode.AGENT,
                command=command,
                status=PromptStatus.PLAN,
                images=[],
                system_reminders=system_reminders,
            )

        system_reminders = list(self._pending_system_reminders) if self._mode == PromptMode.AGENT else []
        if self._mode == PromptMode.AGENT:
            self._pending_system_reminders.clear()
        override_agent = self._pending_outbound_agent if self._mode == PromptMode.AGENT else None
        if self._mode == PromptMode.AGENT:
            self._pending_outbound_agent = None
        images = [dict(item) for item in self._pending_images] if self._mode == PromptMode.AGENT else []
        self._set_buffer_text(self._session.default_buffer, "")
        self._sync_manual_completions(self._session.default_buffer)
        self._clear_pending_images()

        if self._mode == PromptMode.AGENT:
            self._draft_setter("")

        if command or images:
            symbol = PROMPT_SYMBOL_SHELL if self._mode == PromptMode.SHELL else PROMPT_SYMBOL
            style = "#f0c040" if self._mode == PromptMode.SHELL else "white"
            console.print(
                _render_submitted_user_message(
                    symbol=symbol,
                    style=style,
                    command=command,
                    images=images,
                )
            )

        self._append_history_entry(command)

        return UserInput(
            mode=self._mode,
            command=command,
            status=self._status,
            override_agent=override_agent,
            images=images,
            system_reminders=system_reminders,
        )

    def _append_history_entry(self, text: str) -> None:
        entry = _HistoryEntry(content=text.strip())
        if not entry.content:
            return
        if entry.content == self._last_history_content:
            return
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            with self._history_file.open("a", encoding="utf-8") as f:
                f.write(entry.model_dump_json(ensure_ascii=False) + "\n")
            self._last_history_content = entry.content
        except OSError:
            pass

    def _render_rprompt(self) -> FormattedText:
        return FormattedText([])

    def _resolve_mention_path(self, mention_path: str) -> Path | None:
        cleaned = LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.sub("", mention_path).rstrip("/")
        if not cleaned:
            return None
        try:
            if cleaned.startswith("~/"):
                return (Path.home() / cleaned[2:]).resolve()
            if os.path.isabs(cleaned):
                return Path(cleaned).resolve()
            return (self._root / cleaned).resolve()
        except Exception:
            return None

    def _input_tip(self) -> tuple[str, str] | None:
        app = get_app_or_none()
        if app is None:
            return self._tips.resolve([])
        buff = getattr(app, "current_buffer", None) or self._session.default_buffer
        text_before_cursor = buff.text[:buff.cursor_position]
        runtime_entries: list[_TipEntry] = []
        runtime_seq = 0

        def _add_runtime_tip(text: str, *, style: str, priority: int) -> None:
            nonlocal runtime_seq
            runtime_seq += 1
            runtime_entries.append(
                _TipEntry(
                    key=f"runtime:{runtime_seq}",
                    text=text,
                    style=style,
                    priority=priority,
                    order=runtime_seq,
                )
            )

        # 1) line selector mode
        line_match = re.search(
            r"(?:(?<=^)|(?<=\s))@(?P<path>[^\s@]+)#L(?P<selector>\d*(?:-(?:L)?\d*)?)$",
            text_before_cursor,
        )
        if line_match:
            selector = (line_match.group("selector") or "").strip()
            base_hint = "Did you know? Enter single line 12 or range 12-20 (start <= end)."
            if not selector:
                _add_runtime_tip(base_hint, style="fg:#93c5fd", priority=30)
                return self._tips.resolve(runtime_entries)

            if "-" not in selector:
                if selector.isdigit() and int(selector) > 0:
                    _add_runtime_tip(base_hint, style="fg:#93c5fd", priority=30)
                    return self._tips.resolve(runtime_entries)
                _add_runtime_tip(
                    "Did you know? Line selectors use positive integers.",
                    style="bold fg:#fca5a5",
                    priority=90,
                )
                return self._tips.resolve(runtime_entries)

            start_raw, end_raw = selector.split("-", 1)
            if end_raw.startswith("L"):
                end_raw = end_raw[1:]
            if not start_raw or not end_raw:
                _add_runtime_tip(base_hint, style="fg:#93c5fd", priority=30)
                return self._tips.resolve(runtime_entries)
            if not start_raw.isdigit() or not end_raw.isdigit():
                _add_runtime_tip(
                    "Did you know? Line ranges use the format 12-20.",
                    style="bold fg:#fca5a5",
                    priority=90,
                )
                return self._tips.resolve(runtime_entries)

            start = int(start_raw)
            end = int(end_raw)
            if start <= 0 or end <= 0:
                _add_runtime_tip(
                    "Did you know? Line numbers start at 1.",
                    style="bold fg:#fca5a5",
                    priority=90,
                )
                return self._tips.resolve(runtime_entries)
            if start > end:
                _add_runtime_tip(
                    "Did you know? Line ranges must have start <= end.",
                    style="bold fg:#fca5a5",
                    priority=90,
                )
                return self._tips.resolve(runtime_entries)
            _add_runtime_tip(base_hint, style="fg:#93c5fd", priority=30)
            return self._tips.resolve(runtime_entries)

        # 2) file mention completed
        completed_match = re.search(
            r"(?:(?<=^)|(?<=\s))@(?P<path>[^\s@]+)\s$",
            text_before_cursor,
        )
        if completed_match:
            mention_path = (completed_match.group("path") or "").strip()
            path_obj = self._resolve_mention_path(mention_path)
            if path_obj is not None and path_obj.is_file():
                _add_runtime_tip(
                    "Did you know? Press Ctrl+X to add a #L line selector, or keep typing.",
                    style="fg:#93c5fd",
                    priority=20,
                )
                return self._tips.resolve(runtime_entries)

        # 3) mention in progress
        mention_match = re.search(
            r"(?:(?<=^)|(?<=\s))@(?P<fragment>[^\s@]*)$",
            text_before_cursor,
        )
        if mention_match is not None:
            _add_runtime_tip(
                "Did you know? Type @ then press Tab to autocomplete files.",
                style="fg:#93c5fd",
                priority=10,
            )
        return self._tips.resolve(runtime_entries)

    async def _apply_prompt_status(self) -> None:
        if self._status == PromptStatus.PLAN:
            if self._mode == PromptMode.SHELL:
                self._status = PromptStatus.DEFAULT
                self._publish_prompt_indicator()
                toast("Plan mode is only available in agent mode", topic="prompt-status", immediate=True)
            return

        session_id = self._session_id_provider()
        if not session_id:
            return
        if self._status == PromptStatus.ACCEPT_EDITS:
            await Session.set_permission(session_id, [
                PermissionRule(permission=Constants.PermissionNames.BASH, action="allow", pattern="*"),
                PermissionRule(permission=Constants.PermissionNames.EDIT, action="allow", pattern="*"),
                PermissionRule(permission=Constants.PermissionNames.WRITE, action="allow", pattern="*"),
                PermissionRule(permission=Constants.PermissionNames.GREP, action="allow", pattern="*"),
                PermissionRule(permission=Constants.PermissionNames.GLOB, action="allow", pattern="*"),
            ])
            return
        await Session.set_permission(session_id, [])

    def _queue_prompt_status_apply(self, app: Any) -> None:
        if self._mode_sync_task is not None and not self._mode_sync_task.done():
            self._mode_sync_task.cancel()
        self._mode_sync_task = app.create_background_task(self._apply_prompt_status())

    async def _sync_pending_status_from_session(self) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        agent = await Session.get_last_user_agent(session_id)
        if not self._session_agent_synced:
            self._last_session_agent = agent
            self._session_agent_synced = True
            self._plan_context_active = agent == "plan"
            if agent == "plan":
                self._status = PromptStatus.PLAN
                self._publish_prompt_indicator()
            return

        target = self._pending_status
        expected_agent = self._pending_status_agent
        if target is not None:
            if expected_agent is not None and agent != expected_agent:
                self._last_session_agent = agent
                return
            self._status = target
            self._pending_status = None
            self._pending_status_agent = None
            self._last_session_agent = agent
            self._plan_context_active = agent == "plan"
            self._publish_prompt_indicator()
            return

        previous_agent = self._last_session_agent
        self._last_session_agent = agent
        if previous_agent == agent:
            return
        if previous_agent != "plan" and agent == "plan":
            self._plan_context_active = True
            self._status = PromptStatus.PLAN
            self._publish_prompt_indicator()
            return
        if previous_agent == "plan" and agent != "plan":
            self._plan_context_active = False
            self._status = PromptStatus.ACCEPT_EDITS
            self._publish_prompt_indicator()

    def _status_badge(self) -> tuple[str, str]:
        return format_prompt_badge(self._mode, self._status)

    def restore_agent_mode(self) -> None:
        if self._mode == PromptMode.AGENT:
            return
        self._mode = PromptMode.AGENT
        self._apply_mode()
        self._publish_prompt_indicator()

    def _render_bottom_toolbar(self) -> FormattedText:
        if self._task_panel.is_open:
            return FormattedText([])
        toast_text = self._consume_left_toast()
        width = self._get_frame_width()
        input_frame = self._input_frame_renderer()
        left_style, left_text = self._status_badge()
        editor_style, editor_text = self._editor_mode_badge()
        compact_team_toolbar = self._render_team_compact_toolbar(width)
        parts: list[tuple[str, str]] = []
        if compact_team_toolbar:
            parts.extend(
                _formatted_fragments(input_frame.render_top_border_formatted(width))
            )
            parts.append(("", "\n"))
            parts.extend(_formatted_fragments(_render_footer_box_row(
                width=width,
                right_text=format_input_footer_status(),
                left_fragments=compact_team_toolbar,
            )))
        else:
            parts.extend(_formatted_fragments(input_frame.render_header_line(
                width=width,
                right_text=format_input_footer_status(),
                right_style="fg:#6b7280",
            )))

        if left_text:
            parts.append(("", "\n"))
            parts.append((left_style or "", left_text))

        if editor_text:
            parts.append(("", "\n"))
            parts.append((editor_style or "", editor_text))

        if toast_text:
            parts.append(("", "\n"))
            parts.append(("fg:#9ca3af", toast_text))

        completion_lines = self._render_fixed_completions()
        if completion_lines:
            parts.append(("", "\n"))
            for i, (style, line) in enumerate(completion_lines):
                parts.append((style, line))
                if i != len(completion_lines) - 1:
                    parts.append(("", "\n"))
        return FormattedText(parts)

    def _render_task_panel(self) -> FormattedText:
        return self._task_panel.render(
            width=self._get_frame_width(),
            toast_text=self._consume_left_toast(),
        )

    def _render_team_panel(self) -> FormattedText:
        if not self._should_render_team_panel():
            return FormattedText([])
        return TeamPanel.render(
            self._team_panel_snapshot,
            width=self._get_frame_width(),
            selection_active=self._team_panel_selection_active,
            selected_agent_name=self._team_panel_selected_name,
            active_session_id=self._session_id_provider(),
        )

    def _render_prompt_permission_panel(self) -> FormattedText:
        if self._prompt_permission_panel is None:
            return FormattedText([])
        return self._prompt_permission_panel.render(
            width=self._get_frame_width(),
            input_frame=self._input_frame_renderer(),
        )

    @staticmethod
    def _consume_left_toast() -> str:
        current_toast_left = _current_toast("left")
        if current_toast_left is None:
            return ""
        message = current_toast_left.message
        current_toast_left.duration -= _REFRESH_INTERVAL
        if current_toast_left.duration <= 0.0:
            _toast_queues["left"].popleft()
        return message

    def _get_frame_width(self) -> int:
        app = get_app_or_none()
        if app is not None:
            return max(app.output.get_size().columns - 1, 1)
        return max(shutil.get_terminal_size().columns - 1, 1)


import asyncio  # noqa: E402 — needed for task creation inside methods
