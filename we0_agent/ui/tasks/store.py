from __future__ import annotations

import json
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from we0_agent.core.background.agent_manager import BackgroundAgentInfo
from we0_agent.core.background.shell_manager import ShellInfo
from we0_agent.ui.tasks.models import (
    AgentDetail,
    AgentToolProgress,
    TaskItem,
    TaskSnapshot,
    ToolProgressStatus,
)
from we0_agent.ui.tool_labels import first_command_line

_RECENT_TOOL_LIMIT = 5
_SHELL_OUTPUT_LINE_LIMIT = 9


@dataclass(frozen=True, slots=True)
class _FileCacheEntry:
    signature: tuple[int, int]
    text: str


class TaskStore:
    def __init__(
            self,
            *,
            shells_provider: Callable[[], list[ShellInfo]],
            agents_provider: Callable[[], list[BackgroundAgentInfo]],
            max_cached_files: int = 16,
    ) -> None:
        self._shells_provider = shells_provider
        self._agents_provider = agents_provider
        self._max_cached_files = max(1, max_cached_files)
        self._file_cache: OrderedDict[str, _FileCacheEntry] = OrderedDict()
        self._agent_detail_cache: OrderedDict[str, AgentDetail] = OrderedDict()

    def build_snapshot(self) -> TaskSnapshot:
        shells = self._ordered_shells(self._shells_provider())
        agents = self._ordered_agents(self._agents_provider())
        return TaskSnapshot(shells=tuple(shells), agents=tuple(agents))

    def read_shell_output(self, output_file: str) -> tuple[tuple[str, ...], int]:
        content = self._read_text(output_file)
        if not content:
            return (), 0

        lines = content.splitlines()
        if not lines:
            return (), 0
        return tuple(lines[-_SHELL_OUTPUT_LINE_LIMIT:]), len(lines)

    def read_agent_detail(self, item: TaskItem) -> AgentDetail:
        output_file = item.output_file
        if not output_file:
            return AgentDetail()

        signature = self._file_signature(output_file)
        if signature is None:
            return self._agent_detail_cache.get(output_file, AgentDetail())

        cached_text = self._file_cache.get(output_file)
        cached_detail = self._agent_detail_cache.get(output_file)
        if (
                cached_text is not None
                and cached_detail is not None
                and cached_text.signature == signature
        ):
            self._file_cache.move_to_end(output_file)
            self._agent_detail_cache.move_to_end(output_file)
            return cached_detail

        content = self._read_text(output_file)
        detail = _parse_agent_detail(content)
        self._agent_detail_cache[output_file] = detail
        self._agent_detail_cache.move_to_end(output_file)
        self._prune_cache()
        return detail

    @staticmethod
    def _ordered_shells(shells: list[ShellInfo]) -> list[TaskItem]:
        ordered = list(reversed(shells))
        ordered.sort(key=lambda item: item.status != "running")
        return [
            TaskItem(
                key=f"shell:{shell.id}",
                kind="shell",
                id=shell.id,
                title=first_command_line(shell.command) or shell.id,
                status=shell.status,
                duration=shell.duration,
                output_file=shell.output_file,
                command=shell.command,
                description=shell.description or "",
            )
            for shell in ordered
        ]

    @staticmethod
    def _ordered_agents(agents: list[BackgroundAgentInfo]) -> list[TaskItem]:
        ordered = list(reversed(agents))
        ordered.sort(key=lambda item: item.status != "running")
        return [
            TaskItem(
                key=f"agent:{agent.id}",
                kind="agent",
                id=agent.id,
                title=agent.description.strip() or agent.id,
                status=agent.status,
                duration=max((agent.end_time or time.time()) - agent.start_time, 0.0),
                output_file=agent.output_file,
                description=agent.description,
                agent_type=agent.agent_type,
                token_count=agent.progress.token_count,
                tool_use_count=agent.progress.tool_use_count,
                result=agent.result,
                error=agent.error,
            )
            for agent in ordered
        ]

    def _read_text(self, file_path: str) -> str:
        signature = self._file_signature(file_path)
        if signature is None:
            self._file_cache.pop(file_path, None)
            self._agent_detail_cache.pop(file_path, None)
            return ""

        cached = self._file_cache.get(file_path)
        if cached is not None and cached.signature == signature:
            self._file_cache.move_to_end(file_path)
            return cached.text

        try:
            text = Path(file_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._file_cache.pop(file_path, None)
            self._agent_detail_cache.pop(file_path, None)
            return ""

        self._file_cache[file_path] = _FileCacheEntry(signature=signature, text=text)
        self._file_cache.move_to_end(file_path)
        self._prune_cache()
        return text

    @staticmethod
    def _file_signature(file_path: str) -> tuple[int, int] | None:
        try:
            stat = Path(file_path).stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _prune_cache(self) -> None:
        while len(self._file_cache) > self._max_cached_files:
            file_path, _entry = self._file_cache.popitem(last=False)
            self._agent_detail_cache.pop(file_path, None)
        while len(self._agent_detail_cache) > self._max_cached_files:
            file_path, _detail = self._agent_detail_cache.popitem(last=False)
            self._file_cache.pop(file_path, None)


def _parse_agent_detail(content: str) -> AgentDetail:
    if not content:
        return AgentDetail()

    text_parts: dict[str, list[str]] = {}
    first_user_message_id: str | None = None
    tool_order: list[str] = []
    tool_states: dict[str, AgentToolProgress] = {}
    token_count = 0

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        entry_type = str(entry.get("type") or "")
        data = entry.get("data") or {}
        if entry_type == "message":
            message_id = str(data.get("id") or "")
            role = str(data.get("role") or "")
            if message_id and first_user_message_id is None and role == "user":
                first_user_message_id = message_id
            continue

        if entry_type != "part":
            continue

        part_type = str(data.get("type") or "")
        if part_type == "text":
            if data.get("synthetic"):
                continue
            message_id = str(data.get("message_id") or "")
            text = str(data.get("text") or "").strip()
            if message_id and text:
                text_parts.setdefault(message_id, []).extend(_split_prompt_lines(text))
            continue

        if part_type == "step-finish":
            tokens = data.get("tokens") or {}
            token_count += _token_total_from_dict(tokens)
            continue

        if part_type != "tool":
            continue

        state = data.get("state") or {}
        status_raw = str(state.get("status") or "")
        if status_raw not in {"running", "completed", "error"}:
            continue
        status = cast(ToolProgressStatus, status_raw)
        title = str(state.get("title") or data.get("tool") or "").strip()
        if not title:
            continue
        tool_key = str(data.get("id") or data.get("call_id") or f"tool:{len(tool_order)}")
        if tool_key not in tool_states:
            tool_order.append(tool_key)
        tool_states[tool_key] = AgentToolProgress(title=title, status=status)

    prompt_lines = tuple(text_parts.get(first_user_message_id or "", ()))
    recent_tools = tuple(tool_states[key] for key in tool_order[-_RECENT_TOOL_LIMIT:] if key in tool_states)
    return AgentDetail(
        prompt_lines=prompt_lines,
        recent_tools=recent_tools,
        tool_use_count=len(tool_states),
        token_count=token_count,
    )


def _safe_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _token_total_from_dict(tokens: object) -> int:
    if not isinstance(tokens, dict):
        return 0

    token_map: dict[str, object] = {str(key): value for key, value in tokens.items()}

    total = token_map.get("total")
    if isinstance(total, (int, float)) and total > 0:
        return int(total)

    cache = token_map.get("cache")
    cache_dict: dict[str, object] = (
        {str(key): value for key, value in cache.items()}
        if isinstance(cache, dict)
        else {}
    )
    return max(
        _safe_int(token_map.get("input"))
        + _safe_int(token_map.get("output"))
        + _safe_int(token_map.get("reasoning"))
        + _safe_int(cache_dict.get("read"))
        + _safe_int(cache_dict.get("write")),
        0,
    )


def _split_prompt_lines(text: str) -> list[str]:
    lines = [line.rstrip() for line in text.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()

    collapsed: list[str] = []
    previous_blank = False
    for line in lines:
        is_blank = not line.strip()
        if is_blank:
            if previous_blank:
                continue
            collapsed.append("")
        else:
            collapsed.append(line.strip())
        previous_blank = is_blank
    return collapsed
