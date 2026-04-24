from __future__ import annotations

import json
import re
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from we0_agent.core.background.agent_manager import BackgroundAgentInfo
from we0_agent.core.background.shell_manager import ShellInfo
from we0_agent.core.session.message import (
    AgentPart,
    AssistantMessage,
    CompactionPart,
    FilePart,
    Message,
    Part,
    PatchPart,
    ReasoningPart,
    RetryPart,
    SnapshotPart,
    StepFinishPart,
    StepStartPart,
    TextPart,
    ToolPart,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.team.runtime import TeamRuntimeState, TeamRuntimeStore
from we0_agent.tui.tasks.models import (
    AgentDetail,
    AgentToolProgress,
    DreamTurn,
    TaskItem,
    TaskSnapshot,
    ToolProgressStatus,
)
from we0_agent.tui.tool_labels import first_command_line

_RECENT_TOOL_LIMIT = 5
_SHELL_OUTPUT_LINE_LIMIT = 9
_OUTPUT_PART_TYPE_MAP: dict[str, type[Part]] = {
    "text": TextPart,
    "reasoning": ReasoningPart,
    "tool": ToolPart,
    "step-start": StepStartPart,
    "step-finish": StepFinishPart,
    "snapshot": SnapshotPart,
    "patch": PatchPart,
    "file": FilePart,
    "agent": AgentPart,
    "compaction": CompactionPart,
    "retry": RetryPart,
}


@dataclass(frozen=True, slots=True)
class _FileCacheEntry:
    signature: tuple[int, int]
    text: str


@dataclass(frozen=True, slots=True)
class _ParsedAgentOutput:
    detail: AgentDetail
    messages: tuple[MessageWithParts, ...]


@dataclass(frozen=True, slots=True)
class _RuntimeCacheEntry:
    signature: tuple[int, int]
    state: TeamRuntimeState | None


@dataclass(slots=True)
class _TaskTokenProgressAccumulator:
    latest_input_tokens: int = 0
    cumulative_output_tokens: int = 0
    fallback_total_tokens: int = 0

    def add(self, tokens: object) -> None:
        input_tokens, output_tokens, total_tokens = _progress_token_components_from_dict(tokens)
        if input_tokens > 0 or output_tokens > 0:
            if input_tokens > 0:
                self.latest_input_tokens = input_tokens
            self.cumulative_output_tokens += output_tokens
            self.fallback_total_tokens = max(self.fallback_total_tokens, total_tokens)
            return
        self.fallback_total_tokens = max(self.fallback_total_tokens, total_tokens)

    @property
    def total(self) -> int:
        progressed = self.latest_input_tokens + self.cumulative_output_tokens
        if progressed > 0:
            return progressed
        return self.fallback_total_tokens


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
        self._agent_output_cache: OrderedDict[str, _ParsedAgentOutput] = OrderedDict()
        self._runtime_cache: OrderedDict[str, _RuntimeCacheEntry] = OrderedDict()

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
        return self._read_agent_output_by_output_file(item.output_file).detail

    def read_agent_prompt_lines(self, item: TaskItem) -> tuple[str, ...]:
        detail = self._read_agent_output_by_output_file(item.output_file).detail
        if detail.prompt_lines:
            return detail.prompt_lines
        return self._runtime_prompt_lines(item)

    def read_agent_prompt_lines_by_output_file(self, output_file: str) -> tuple[str, ...]:
        return self._read_agent_output_by_output_file(output_file).detail.prompt_lines

    def read_agent_messages(self, output_file: str) -> tuple[MessageWithParts, ...]:
        return self._read_agent_output_by_output_file(output_file).messages

    def read_agent_detail_by_output_file(self, output_file: str) -> AgentDetail:
        return self._read_agent_output_by_output_file(output_file).detail

    def _read_agent_output_by_output_file(self, output_file: str) -> _ParsedAgentOutput:
        if not output_file:
            return _ParsedAgentOutput(detail=AgentDetail(), messages=())

        signature = self._file_signature(output_file)
        if signature is None:
            return self._agent_output_cache.get(
                output_file,
                _ParsedAgentOutput(detail=AgentDetail(), messages=()),
            )

        cached_text = self._file_cache.get(output_file)
        cached_output = self._agent_output_cache.get(output_file)
        if (
                cached_text is not None
                and cached_output is not None
                and cached_text.signature == signature
        ):
            self._file_cache.move_to_end(output_file)
            self._agent_output_cache.move_to_end(output_file)
            return cached_output

        content = self._read_text(output_file)
        detail, messages = _parse_agent_output(content)
        parsed_output = _ParsedAgentOutput(detail=detail, messages=messages)
        self._agent_output_cache[output_file] = parsed_output
        self._agent_output_cache.move_to_end(output_file)
        self._prune_cache()
        return parsed_output

    def _ordered_shells(self, shells: list[ShellInfo]) -> list[TaskItem]:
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
                recent_activity=self._shell_recent_activity(shell),
            )
            for shell in ordered
        ]

    def _ordered_agents(self, agents: list[BackgroundAgentInfo]) -> list[TaskItem]:
        ordered = list(reversed(agents))
        ordered.sort(key=lambda item: item.status != "running")
        items: list[TaskItem] = []
        for agent in ordered:
            detail = self._read_agent_output_by_output_file(agent.output_file).detail
            is_dream = agent.agent_type == "dream"
            sessions_reviewing = TaskStore._dream_sessions_reviewing(agent.description)
            items.append(
                TaskItem(
                    key=f"agent:{agent.id}",
                    kind="agent",
                    id=agent.id,
                    title=(
                        "dreaming"
                        if is_dream
                        else agent.description.strip() or agent.id
                    ),
                    status=agent.status,
                    duration=max((agent.end_time or time.time()) - agent.start_time, 0.0),
                    output_file=agent.output_file,
                    session_id=agent.session_id,
                    team_name=(agent.team_name or "").strip(),
                    description=agent.description,
                    agent_type=agent.agent_type,
                    token_count=agent.progress.token_count,
                    tool_use_count=agent.progress.tool_use_count,
                    result=agent.result,
                    error=agent.error,
                    recent_activity=self._agent_recent_activity(
                        detail,
                        agent_type=agent.agent_type,
                        sessions_reviewing=sessions_reviewing,
                    ),
                    owner_name=(agent.teammate_name or "").strip(),
                    dream_phase=detail.dream_phase,
                    dream_sessions_reviewing=sessions_reviewing,
                    dream_files_touched_count=len(detail.dream_files_touched),
                )
            )
        return items

    @staticmethod
    def _shell_recent_activity(shell: ShellInfo) -> str:
        if shell.status != "running":
            return ""
        if shell.description and shell.description.strip():
            return shell.description.strip()
        command = shell.command.strip()
        if not command:
            return ""
        first_line = first_command_line(command)
        if command != first_line:
            return command
        return ""

    @staticmethod
    def _agent_recent_activity(
            detail: AgentDetail,
            *,
            agent_type: str,
            sessions_reviewing: int = 0,
    ) -> str:
        if agent_type == "dream":
            if detail.dream_phase == "updating" and detail.dream_files_touched:
                count = len(detail.dream_files_touched)
                noun = "file" if count == 1 else "files"
                return f"updating · {count} {noun}"
            if sessions_reviewing > 0:
                noun = "session" if sessions_reviewing == 1 else "sessions"
                return f"starting · {sessions_reviewing} {noun}"
            return detail.dream_phase
        if detail.recent_tools:
            summarized = TaskStore._summarize_recent_tools(detail.recent_tools)
            if summarized:
                return summarized
            return detail.recent_tools[-1].title
        if detail.prompt_lines:
            return detail.prompt_lines[0]
        return ""

    @staticmethod
    def _dream_sessions_reviewing(description: str) -> int:
        match = re.search(r"(\d+)\s+sessions?\b", description or "", flags=re.IGNORECASE)
        if match is None:
            return 0
        try:
            return max(int(match.group(1)), 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _summarize_recent_tools(tools: tuple[AgentToolProgress, ...]) -> str:
        if not tools:
            return ""
        if len(tools) == 1:
            return tools[0].title
        categories = {
            "search": 0,
            "read": 0,
            "list": 0,
            "bash": 0,
            "memory": 0,
        }
        last_other = ""
        for tool in tools:
            lowered = tool.title.strip().lower()
            if not lowered:
                continue
            if lowered.startswith("search") or lowered.startswith("grep"):
                categories["search"] += 1
                continue
            if lowered.startswith("read"):
                categories["read"] += 1
                continue
            if lowered.startswith("list"):
                categories["list"] += 1
                continue
            if lowered.startswith("bash") or lowered.startswith("run"):
                categories["bash"] += 1
                continue
            if lowered.startswith("memory") or lowered.startswith("recall"):
                categories["memory"] += 1
                continue
            last_other = tool.title.strip()

        parts: list[str] = []
        if categories["search"] > 0:
            noun = "search" if categories["search"] == 1 else "searches"
            parts.append(f"{categories['search']} {noun}")
        if categories["read"] > 0:
            noun = "file" if categories["read"] == 1 else "files"
            parts.append(f"read {categories['read']} {noun}")
        if categories["list"] > 0:
            noun = "listing" if categories["list"] == 1 else "listings"
            parts.append(f"{categories['list']} {noun}")
        if categories["bash"] > 0:
            noun = "command" if categories["bash"] == 1 else "commands"
            parts.append(f"ran {categories['bash']} {noun}")
        if categories["memory"] > 0:
            noun = "memory lookup" if categories["memory"] == 1 else "memory lookups"
            parts.append(f"{categories['memory']} {noun}")
        if parts:
            return " · ".join(parts)
        return last_other

    def _read_text(self, file_path: str) -> str:
        signature = self._file_signature(file_path)
        if signature is None:
            self._file_cache.pop(file_path, None)
            self._agent_output_cache.pop(file_path, None)
            return ""

        cached = self._file_cache.get(file_path)
        if cached is not None and cached.signature == signature:
            self._file_cache.move_to_end(file_path)
            return cached.text

        try:
            text = Path(file_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._file_cache.pop(file_path, None)
            self._agent_output_cache.pop(file_path, None)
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
            self._agent_output_cache.pop(file_path, None)
        while len(self._agent_output_cache) > self._max_cached_files:
            file_path, _detail = self._agent_output_cache.popitem(last=False)
            self._file_cache.pop(file_path, None)
        while len(self._runtime_cache) > self._max_cached_files:
            self._runtime_cache.popitem(last=False)

    def _runtime_prompt_lines(self, item: TaskItem) -> tuple[str, ...]:
        if item.agent_type != "teammate":
            return ()
        team_name = item.team_name.strip()
        agent_name = item.owner_name.strip().lstrip("@")
        if not team_name or not agent_name or agent_name == "main":
            return ()
        runtime_state = self._read_team_runtime_state(team_name)
        if runtime_state is None:
            return ()
        for member in runtime_state.teammates:
            if (
                member.agent_name == agent_name
                or (
                    item.session_id.strip()
                    and member.session_id == item.session_id.strip()
                )
            ):
                prompt = (member.initial_prompt or "").strip()
                if not prompt:
                    return ()
                return tuple(_split_prompt_lines(prompt))
        return ()

    def _read_team_runtime_state(self, team_name: str) -> TeamRuntimeState | None:
        path = TeamRuntimeStore.runtime_path(team_name)
        signature = self._file_signature(path.as_posix())
        cache_key = path.as_posix()
        if signature is None:
            self._runtime_cache.pop(cache_key, None)
            return None
        cached = self._runtime_cache.get(cache_key)
        if cached is not None and cached.signature == signature:
            self._runtime_cache.move_to_end(cache_key)
            return cached.state
        try:
            raw = path.read_text(encoding="utf-8")
            state = TeamRuntimeState.model_validate_json(raw)
        except Exception:
            self._runtime_cache.pop(cache_key, None)
            return None
        self._runtime_cache[cache_key] = _RuntimeCacheEntry(signature=signature, state=state)
        self._runtime_cache.move_to_end(cache_key)
        self._prune_cache()
        return state


def _parse_agent_output(content: str) -> tuple[AgentDetail, tuple[MessageWithParts, ...]]:
    if not content:
        return AgentDetail(), ()

    text_parts: dict[str, list[str]] = {}
    preview_lines: list[str] = []
    first_user_message_id: str | None = None
    assistant_message_order: list[str] = []
    tool_order: list[str] = []
    tool_states: dict[str, AgentToolProgress] = {}
    tool_counts_by_message: dict[str, set[str]] = defaultdict(set)
    dream_files_touched: list[str] = []
    seen_dream_files: set[str] = set()
    token_progress = _TaskTokenProgressAccumulator()
    assistant_token_fallback = 0
    messages_by_id: dict[str, Message] = {}
    message_order: list[str] = []
    parts_by_message: dict[str, OrderedDict[str, Part]] = defaultdict(OrderedDict)

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue

        entry_type = str(entry.get("type") or "")
        data = entry.get("data") or {}
        if not isinstance(data, dict):
            continue
        if entry_type == "message":
            parsed_message = _parse_output_message(data)
            if parsed_message is not None:
                messages_by_id[parsed_message.id] = parsed_message
                if parsed_message.id not in message_order:
                    message_order.append(parsed_message.id)
            message_id = str(data.get("id") or "")
            role = str(data.get("role") or "")
            if message_id and first_user_message_id is None and role == "user":
                first_user_message_id = message_id
            if message_id and role == "assistant" and message_id not in assistant_message_order:
                assistant_message_order.append(message_id)
            if role == "assistant":
                assistant_token_fallback = max(
                    assistant_token_fallback,
                    _token_total_from_dict(data.get("tokens") or {}),
                )
            continue

        if entry_type != "part":
            continue

        parsed_part = _parse_output_part(data)
        if parsed_part is not None and parsed_part.message_id:
            part_key = parsed_part.id or f"{parsed_part.message_id}:{len(parts_by_message[parsed_part.message_id])}"
            parts_by_message[parsed_part.message_id][part_key] = parsed_part

        part_type = str(data.get("type") or "")
        if part_type == "text":
            if data.get("synthetic"):
                continue
            message_id = str(data.get("message_id") or "")
            text = str(data.get("text") or "").strip()
            if message_id and text:
                split_lines = _split_prompt_lines(text)
                text_parts.setdefault(message_id, []).extend(split_lines)
                if split_lines:
                    preview_lines = _merge_preview_lines(preview_lines, split_lines)
            continue

        if part_type == "step-finish":
            token_progress.add(data.get("tokens") or {})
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
        message_id = str(data.get("message_id") or "")
        if message_id:
            tool_counts_by_message[message_id].add(tool_key)
        for file_path in _dream_touched_paths(data):
            if file_path in seen_dream_files:
                continue
            seen_dream_files.add(file_path)
            dream_files_touched.append(file_path)

    prompt_lines = tuple(text_parts.get(first_user_message_id or "", ()))
    recent_tools = tuple(tool_states[key] for key in tool_order[-_RECENT_TOOL_LIMIT:] if key in tool_states)
    dream_turns: list[DreamTurn] = []
    for message_id in assistant_message_order:
        message_lines = text_parts.get(message_id, ())
        text = _join_message_lines(message_lines)
        tool_use_count = len(tool_counts_by_message.get(message_id, ()))
        if not text and tool_use_count <= 0:
            continue
        dream_turns.append(DreamTurn(text=text, tool_use_count=tool_use_count))
    detail = AgentDetail(
        prompt_lines=prompt_lines,
        preview_lines=tuple(preview_lines[-3:]),
        recent_tools=recent_tools,
        tool_use_count=len(tool_states),
        token_count=max(token_progress.total, assistant_token_fallback),
        dream_phase="updating" if dream_files_touched else "starting",
        dream_files_touched=tuple(dream_files_touched),
        dream_turns=tuple(dream_turns),
    )
    messages = tuple(
        MessageWithParts(
            info=message,
            parts=list(parts_by_message.get(message_id, {}).values()),
        )
        for message_id in message_order
        if (message := messages_by_id.get(message_id)) is not None
    )
    return detail, messages


def _parse_output_message(data: dict[str, object]) -> Message | None:
    role = str(data.get("role") or "").strip()
    try:
        if role == "user":
            return UserMessage.model_validate(data)
        if role == "assistant":
            return AssistantMessage.model_validate(data)
    except Exception:
        return None
    return None


def _parse_output_part(data: dict[str, object]) -> Part | None:
    part_type = str(data.get("type") or "").strip()
    part_model = _OUTPUT_PART_TYPE_MAP.get(part_type)
    if part_model is None:
        return None
    try:
        return part_model.model_validate(data)
    except Exception:
        return None


def _safe_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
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


def _progress_token_components_from_dict(tokens: object) -> tuple[int, int, int]:
    total_tokens = _token_total_from_dict(tokens)
    if not isinstance(tokens, dict):
        return 0, 0, total_tokens

    token_map: dict[str, object] = {str(key): value for key, value in tokens.items()}
    cache = token_map.get("cache")
    cache_dict: dict[str, object] = (
        {str(key): value for key, value in cache.items()}
        if isinstance(cache, dict)
        else {}
    )
    input_tokens = (
        _safe_int(token_map.get("input"))
        + _safe_int(cache_dict.get("read"))
        + _safe_int(cache_dict.get("write"))
    )
    output_tokens = (
        _safe_int(token_map.get("output"))
        + _safe_int(token_map.get("reasoning"))
    )
    return input_tokens, output_tokens, total_tokens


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


def _merge_preview_lines(existing: list[str], new_lines: list[str]) -> list[str]:
    merged = [line for line in existing if line.strip()]
    for line in new_lines:
        normalized = line.strip()
        if not normalized:
            continue
        merged.append(normalized)
    if len(merged) <= 3:
        return merged
    return merged[-3:]


def _join_message_lines(lines: tuple[str, ...] | list[str]) -> str:
    if not lines:
        return ""
    joined = "\n".join(lines).strip()
    return joined


def _dream_touched_paths(part_data: dict[str, object]) -> tuple[str, ...]:
    tool_name = str(part_data.get("tool") or "").strip().casefold()
    if tool_name not in {"write", "edit"}:
        return ()

    raw_state = part_data.get("state") or {}
    state = cast(dict[str, object], raw_state) if isinstance(raw_state, dict) else {}
    input_data = state.get("input") or {}
    metadata = state.get("metadata") or {}

    paths: list[str] = []
    for source in (input_data, metadata):
        if not isinstance(source, dict):
            continue
        source_dict = cast(dict[str, object], source)
        for key in ("file_path", "filepath", "path"):
            value = source_dict.get(key)
            if not isinstance(value, str):
                continue
            normalized = value.strip()
            if normalized and normalized not in paths:
                paths.append(normalized)
    return tuple(paths)
