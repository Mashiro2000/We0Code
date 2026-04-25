from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    FuzzyCompleter,
    WordCompleter,
)
from prompt_toolkit.document import Document
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRule, Ruleset
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.thinking_state import (
    get_thinking_enabled as _get_thinking_enabled,
    set_thinking_enabled as _set_thinking_enabled,
)
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.pasted_text_refs import PastedTextReferenceCodec
from we0_agent.tui.theme import TuiThemeCatalog


class SlashCommandLike(Protocol):
    name: str
    description: str
    aliases: list[str]


def _completion_marker_style() -> str:
    return f"fg:{TuiThemeCatalog.palette().subtle}"


def _extract_at_fragment(text: str) -> str | None:
    index = text.rfind("@")
    if index == -1:
        return None
    if index > 0 and not text[index - 1].isspace():
        return None
    fragment = text[index + 1:]
    if not fragment:
        return ""
    if any(ch.isspace() for ch in fragment):
        return None
    return fragment


class PromptMode(Enum):
    AGENT = "agent"
    SHELL = "shell"

    def toggle(self) -> "PromptMode":
        return PromptMode.SHELL if self == PromptMode.AGENT else PromptMode.AGENT

    def __str__(self) -> str:
        return self.value


class PromptStatus(Enum):
    DEFAULT = "default"
    ACCEPT_EDITS = "accept_edits"
    PLAN = "plan"

    def cycle(self) -> "PromptStatus":
        if self == PromptStatus.DEFAULT:
            return PromptStatus.ACCEPT_EDITS
        if self == PromptStatus.ACCEPT_EDITS:
            return PromptStatus.PLAN
        return PromptStatus.DEFAULT


def prompt_status_runtime_permissions(status: PromptStatus) -> Ruleset | None:
    if status != PromptStatus.ACCEPT_EDITS:
        return None
    return [
        PermissionRule(permission="bash", action="allow", pattern="*"),
        PermissionRule(permission="edit", action="allow", pattern="*"),
        PermissionRule(permission="write", action="allow", pattern="*"),
        PermissionRule(permission="grep", action="allow", pattern="*"),
        PermissionRule(permission="glob", action="allow", pattern="*"),
    ]


class UserInput(BaseModel):
    mode: PromptMode
    command: str
    status: PromptStatus = PromptStatus.DEFAULT
    override_agent: str | None = None
    override_model: MessageModel | None = None
    switch_session_id: str | None = None
    resume_background_live_view: bool = False
    images: list[dict[str, Any]] = Field(default_factory=list)
    pasted_texts: list[dict[str, Any]] = Field(default_factory=list)
    system_reminders: list[str] = Field(default_factory=list)

    def expanded_command(self) -> str:
        if not self.pasted_texts:
            return self.command
        contents_by_id = {
            int(item.get("id") or 0): str(item.get("content") or "")
            for item in self.pasted_texts
            if int(item.get("id") or 0) > 0
        }
        return PastedTextReferenceCodec.expand(self.command, contents_by_id)

    def __str__(self) -> str:
        return self.command

    def __bool__(self) -> bool:
        return bool(
            self.command
            or self.images
            or self.pasted_texts
            or self.switch_session_id
            or self.resume_background_live_view
        )


_current_model_label: str = ""
_current_prompt_mode: PromptMode = PromptMode.AGENT
_current_prompt_status: PromptStatus = PromptStatus.DEFAULT


def get_current_model_label() -> str:
    return _current_model_label


def set_current_model_label(label: str) -> None:
    global _current_model_label
    _current_model_label = (label or "").strip()


def set_current_prompt_indicator(mode: PromptMode, status: PromptStatus) -> None:
    global _current_prompt_mode, _current_prompt_status
    _current_prompt_mode = mode
    _current_prompt_status = status


def get_current_prompt_indicator() -> tuple[PromptMode, PromptStatus]:
    return _current_prompt_mode, _current_prompt_status


def set_thinking_stream_enabled(enabled: bool, *, persist: bool = False) -> None:
    _set_thinking_enabled(enabled, persist=persist)


def get_thinking_stream_enabled() -> bool:
    return _get_thinking_enabled()


class SlashCommandCompleter(Completer):
    def __init__(self, available_commands: Sequence[SlashCommandLike]) -> None:
        super().__init__()
        self._available_commands = list(available_commands)
        self._command_lookup: dict[str, list[SlashCommandLike]] = {}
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

    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterable[Completion]:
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
            seen: set[str] = set()
            for cmd in self._command_lookup[typed]:
                if cmd.name in seen:
                    continue
                seen.add(cmd.name)
                yield Completion(
                    text=f"/{cmd.name} ",
                    start_position=-len(token),
                    display=[(_completion_marker_style(), "+ "), ("", f"/{cmd.name}")],
                    display_meta=cmd.description,
                )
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
                    display=[(_completion_marker_style(), "+ "), ("", f"/{insert_name}")],
                    display_meta=cmd.description,
                )

    @staticmethod
    def _completion_name(cmd: SlashCommandLike, typed: str, matched_name: str) -> str:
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


class LocalFileMentionCompleter(Completer):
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
        self._word_completer = WordCompleter(self._get_paths, WORD=False, pattern=self._FRAGMENT_PATTERN)
        self._fuzzy = FuzzyCompleter(self._word_completer, WORD=False, pattern=r"^[^\s@]*")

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
        ripgrep_path = Constants.PathConstants.ripgrep_path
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
        args = ["git", "-C", repo_root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
        if repo_prefix:
            args.extend(["--", repo_prefix])
        try:
            result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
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

    def _paths_from_index(self, visible_files: set[str], visible_dirs: set[str]) -> tuple[list[str], list[str]]:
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
        if now - self._cache_time <= self._refresh_interval and now - self._top_cache_time <= self._refresh_interval:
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
        return _extract_at_fragment(text)

    def _is_completed_file(self, fragment: str) -> bool:
        candidate = self._LINE_SELECTOR_SUFFIX.sub("", fragment).rstrip("/")
        if not candidate:
            return False
        try:
            return (self._root / candidate).is_file()
        except OSError:
            return False

    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterable[Completion]:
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

            def _rank(candidate: Completion) -> tuple[int]:
                path = candidate.text
                base = path.rstrip("/").split("/")[-1].lower()
                if base.startswith(frag_lower):
                    return (0,)
                if frag_lower in base:
                    return (1,)
                return (2,)

            candidates.sort(key=_rank)
            for candidate in candidates:
                yield Completion(
                    text=f"{candidate.text} ",
                    start_position=candidate.start_position,
                    display=[(_completion_marker_style(), "+ "), ("", candidate.text)],
                )
        finally:
            self._fragment_hint = None


class TeamMentionCompleter(Completer):
    def __init__(self, session_id_provider: Callable[[], str | None]) -> None:
        self._session_id_provider = session_id_provider

    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterable[Completion]:
        del complete_event
        fragment = _extract_at_fragment(document.text_before_cursor)
        if fragment is None:
            return
        session_id = (self._session_id_provider() or "").strip()
        if not session_id:
            return
        session_info = teammate_manager.get_by_session(session_id)
        if session_info is None:
            return

        team_name = session_info.team_name.strip()
        current_name = session_info.agent_name.strip()
        candidates: list[str] = []
        candidates.extend(
            teammate.agent_name.strip()
            for teammate in teammate_manager.list_team(team_name)
            if (
                teammate.agent_name.strip()
                and teammate.agent_name.strip() != current_name
                and not teammate.is_lead
            )
        )
        if not candidates:
            return

        fragment_lower = fragment.lower()
        seen: set[str] = set()
        for candidate in candidates:
            normalized = candidate.strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            candidate_lower = normalized.lower()
            if fragment_lower and not candidate_lower.startswith(fragment_lower):
                continue
            yield Completion(
                text=f"{normalized} ",
                start_position=-len(fragment),
                display=[("", f"@{normalized}")],
                display_meta="send message",
            )
