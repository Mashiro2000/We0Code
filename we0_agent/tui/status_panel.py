from __future__ import annotations

import asyncio
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import AssistantMessage, TextPart
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.tui.components.message_surface import EmptyTranscriptFormatter
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.mcp_panel import build_mcp_snapshot
from we0_agent.tui.prompt_local_panel import (
    PromptLocalInputFrameRenderer,
    PromptLocalPanelFormatter,
    PromptLocalPanelLine,
    PromptLocalPanelSpec,
)
from we0_agent.tui.theme_tokens import style as themed_style


@dataclass(slots=True)
class StatusPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class StatusPanelSnapshot:
    provider: str = ""
    model: str = ""
    loaded_skill_names: tuple[str, ...] = ()
    skill_names: tuple[str, ...] = ()
    cache_hit_rate: float | None = None
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    external_mcp_names: tuple[str, ...] = ()
    external_mcp_connected_count: int = 0
    external_mcp_total_count: int = 0
    version: str = ""
    cwd: str = ""
    session_id: str = ""
    session_name: str | None = None
    context_tokens: int = 0
    context_window: int | None = None
    branch: str | None = None
    warnings: tuple[str, ...] = ()
    loading: bool = False


@dataclass(slots=True, frozen=True)
class _StatusRow:
    label: str
    value: str
    tone: Literal["value", "meta", "warning", "success"] = "value"


@dataclass(slots=True, frozen=True)
class _PromptCacheSummary:
    uncached_input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total_prompt_tokens(self) -> int:
        return max(
            int(self.uncached_input_tokens or 0)
            + int(self.cache_read_tokens or 0)
            + int(self.cache_write_tokens or 0),
            0,
        )

    @property
    def hit_rate(self) -> float | None:
        total = self.total_prompt_tokens
        if total <= 0:
            return None
        return max(min(int(self.cache_read_tokens or 0) / total, 1.0), 0.0)


class StatusPanel:
    _PINNED_TOP_LINE_COUNT = 3

    def __init__(
        self,
        controller: StatusPanelController,
        *,
        input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._snapshot = StatusPanelSnapshot(loading=True)
        self._focus_line = self._PINNED_TOP_LINE_COUNT

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    def open(self) -> None:
        self._controller.open()
        self.set_loading()

    def close(self) -> None:
        self._controller.close()
        self._focus_line = self._PINNED_TOP_LINE_COUNT

    def set_loading(self) -> None:
        self.set_snapshot(StatusPanelSnapshot(loading=True))

    def set_snapshot(self, snapshot: StatusPanelSnapshot) -> None:
        self._snapshot = snapshot
        total_lines = len(self._panel_lines())
        if total_lines <= 0:
            self._focus_line = 0
            return
        self._focus_line = max(
            self._PINNED_TOP_LINE_COUNT,
            min(self._focus_line, total_lines - 1),
        )

    def move(self, delta: int) -> None:
        total_lines = len(self._panel_lines())
        if total_lines <= self._PINNED_TOP_LINE_COUNT:
            return
        self._focus_line = max(
            self._PINNED_TOP_LINE_COUNT,
            min(self._focus_line + delta, total_lines - 1),
        )

    def preferred_height(self, *, width: int, max_height: int) -> int:
        return PromptLocalPanelFormatter.preferred_height(
            lines=self._panel_lines(),
            width=width,
            max_height=max_height,
            hint=self._hint_text(),
        )

    def render(self, *, width: int, height: int) -> FormattedText:
        lines = self._panel_lines()
        focus_line = self._focus_line if len(lines) > self._PINNED_TOP_LINE_COUNT else None
        return PromptLocalPanelFormatter.compose(
            spec=PromptLocalPanelSpec(
                width=width,
                height=height,
                lines=lines,
                hint=self._hint_text(),
                focus_line=focus_line,
                pinned_top_line_count=min(self._PINNED_TOP_LINE_COUNT, len(lines)),
            ),
            input_frame=self._input_frame,
        )

    @staticmethod
    def _hint_text() -> str:
        return "Esc to cancel"

    def _panel_lines(self) -> list[PromptLocalPanelLine]:
        lines: list[PromptLocalPanelLine] = [
            (themed_style("text", bold=True), "  Status"),
            ("", ""),
        ]
        if self._snapshot.loading:
            lines.append((themed_style("subtle"), "  Loading status…"))
            return lines
        if self._snapshot.warnings:
            for warning in self._snapshot.warnings:
                lines.append((themed_style("warning"), f"  {warning}"))
            lines.append(("", ""))
        rows = self._rows()
        if not rows:
            lines.append((themed_style("subtle"), "  No status data available"))
            return lines
        label_width = max(len(f"{row.label}:") for row in rows)
        for row in rows:
            lines.append(self._render_row(row, label_width=label_width))
        return lines

    def _rows(self) -> tuple[_StatusRow, ...]:
        snapshot = self._snapshot
        session_id_value = snapshot.session_id or "(not available)"
        if snapshot.session_id:
            session_name_value = snapshot.session_name or "/rename to add a name"
            session_name_tone: Literal["value", "meta", "warning", "success"] = (
                "value" if snapshot.session_name else "meta"
            )
        else:
            session_name_value = "(not available)"
            session_name_tone = "meta"
        external_mcp_value = (
            f"{snapshot.external_mcp_connected_count} connected"
            f" · {snapshot.external_mcp_total_count} total"
        )
        branch_value = snapshot.branch or "(not a git repo)"
        branch_tone: Literal["value", "meta", "warning", "success"] = (
            "value" if snapshot.branch else "meta"
        )
        context_value, context_tone = _format_context_value(
            snapshot.context_tokens,
            snapshot.context_window,
        )
        prompt_cache_value, prompt_cache_tone = _format_prompt_cache_value(
            snapshot.cache_hit_rate,
        )
        cache_tokens_value, cache_tokens_tone = _format_cache_tokens_value(
            snapshot.cache_hit_rate,
            snapshot.cache_read_tokens,
            snapshot.cache_write_tokens,
        )
        return (
            _StatusRow("Version", snapshot.version or "(unknown)", "value"),
            _StatusRow("cwd", snapshot.cwd or "(unknown)", "value"),
            _StatusRow("Branch", branch_value, branch_tone),
            _StatusRow("Provider", snapshot.provider or "(unknown)", "value"),
            _StatusRow("Model", snapshot.model or "(unknown)", "value"),
            _StatusRow("Prompt cache", prompt_cache_value, prompt_cache_tone),
            _StatusRow("Cache tokens", cache_tokens_value, cache_tokens_tone),
            _StatusRow(
                "Skills",
                f"{len(snapshot.loaded_skill_names)} loaded / {len(snapshot.skill_names)} available",
                "value",
            ),
            _StatusRow("Skill list", _summarize_names(snapshot.loaded_skill_names), "meta"),
            _StatusRow("External MCP", external_mcp_value, "value"),
            _StatusRow("MCP list", _summarize_names(snapshot.external_mcp_names), "meta"),
            _StatusRow("Session ID", session_id_value, "value"),
            _StatusRow("Session name", session_name_value, session_name_tone),
            _StatusRow("Context", context_value, context_tone),
        )

    @staticmethod
    def _render_row(row: _StatusRow, *, label_width: int) -> PromptLocalPanelLine:
        return [
            ("", "  "),
            (themed_style("inactive", bold=True), f"{f'{row.label}:':<{label_width}} "),
            (_row_style(row.tone), row.value),
        ]


def _row_style(tone: Literal["value", "meta", "warning", "success"]) -> str:
    if tone == "meta":
        return themed_style("subtle")
    if tone == "warning":
        return themed_style("warning")
    if tone == "success":
        return themed_style("success")
    return themed_style("text")


def _summarize_names(names: tuple[str, ...], *, limit: int = 4) -> str:
    if not names:
        return "(none)"
    if len(names) <= limit:
        return ", ".join(names)
    visible = ", ".join(names[:limit])
    return f"{visible}, +{len(names) - limit} more"


def _format_compact_int(value: int) -> str:
    if value < 1000:
        return str(value)
    if value < 1_000_000:
        scaled = value / 1000
        if scaled >= 100:
            return f"{scaled:.0f}K"
        return f"{scaled:.1f}".rstrip("0").rstrip(".") + "K"
    scaled = value / 1_000_000
    if scaled >= 100:
        return f"{scaled:.0f}M"
    return f"{scaled:.1f}".rstrip("0").rstrip(".") + "M"


def _format_context_value(
    used_tokens: int,
    context_window: int | None,
) -> tuple[str, Literal["value", "meta", "warning", "success"]]:
    used = max(int(used_tokens or 0), 0)
    if context_window is None or context_window <= 0:
        return (f"{_format_compact_int(used)} used · window unavailable", "meta")
    window = max(int(context_window), 0)
    remaining = max(window - used, 0)
    remaining_pct = int(round((remaining / window) * 100)) if window else 0
    tone: Literal["value", "meta", "warning", "success"] = "value"
    if remaining_pct <= 10:
        tone = "warning"
    return (
        f"{_format_compact_int(used)} / {_format_compact_int(window)} used · {remaining_pct}% left",
        tone,
    )


def _format_prompt_cache_value(
    hit_rate: float | None,
) -> tuple[str, Literal["value", "meta", "warning", "success"]]:
    if hit_rate is None:
        return ("(not available)", "meta")
    hit_pct = max(min(float(hit_rate) * 100, 100.0), 0.0)
    return (f"{hit_pct:.1f}% hit", "value")


def _format_cache_tokens_value(
    hit_rate: float | None,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> tuple[str, Literal["value", "meta", "warning", "success"]]:
    normalized_read = max(int(cache_read_tokens or 0), 0)
    normalized_write = max(int(cache_write_tokens or 0), 0)
    if hit_rate is None:
        return ("(not available)", "meta")
    return (
        f"{_format_compact_int(normalized_read)} read · {_format_compact_int(normalized_write)} write",
        "value",
    )


def _parse_model_label(value: str) -> tuple[str | None, str | None]:
    normalized = (value or "").strip()
    if "/" not in normalized:
        return None, None
    provider_id, model_id = normalized.split("/", 1)
    provider_id = provider_id.strip()
    model_id = model_id.strip()
    if not provider_id or not model_id:
        return None, None
    return provider_id, model_id


def _provider_display_name(provider_id: str, *, project_root: str) -> str:
    try:
        provider = model_card_manager.get_active_provider_for_project(
            provider_id,
            project_root=project_root,
        )
    except Exception:
        return provider_id
    return provider.name or provider.id or provider_id


def _git_branch_name(cwd: str) -> str | None:
    normalized_cwd = os.path.abspath(cwd or os.getcwd())
    result = subprocess.run(
        ["git", "-C", normalized_cwd, "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    branch = (result.stdout or "").strip()
    if not branch:
        return None
    if branch == "HEAD":
        return "(detached HEAD)"
    return branch


_SKILL_REMINDER_LINE_RE = re.compile(r"^- ([^:]+):")


def _parse_loaded_skill_names(reminder_text: str) -> tuple[str, ...]:
    names: list[str] = []
    for raw_line in reminder_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("- "):
            continue
        match = _SKILL_REMINDER_LINE_RE.match(line)
        if match is None:
            continue
        name = match.group(1).strip()
        if name:
            names.append(name)
    return tuple(names)


async def _loaded_skill_names_for_session(session_id: str) -> tuple[str, ...]:
    messages = await Session.stream_messages(session_id)
    return _loaded_skill_names_from_messages(messages)


def _loaded_skill_names_from_messages(messages: list[MessageWithParts]) -> tuple[str, ...]:
    for message in reversed(messages):
        for part in reversed(message.parts):
            if not isinstance(part, TextPart):
                continue
            metadata = part.metadata
            if not isinstance(metadata, dict) or metadata.get("source") != "skills":
                continue
            loaded = _parse_loaded_skill_names(part.text or "")
            if loaded:
                return loaded
    return ()


async def _prompt_cache_summary_for_session(session_id: str) -> _PromptCacheSummary:
    messages = await Session.stream_messages(session_id)
    return _prompt_cache_summary_from_messages(messages)


def _prompt_cache_summary_from_messages(messages: list[MessageWithParts]) -> _PromptCacheSummary:
    uncached_input_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0

    for message in messages:
        if not isinstance(message.info, AssistantMessage):
            continue
        tokens = message.info.tokens
        uncached_input_tokens += max(int(tokens.input or 0), 0)
        cache_read_tokens += max(int(tokens.cache.read or 0), 0)
        cache_write_tokens += max(int(tokens.cache.write or 0), 0)

    return _PromptCacheSummary(
        uncached_input_tokens=uncached_input_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )


async def build_status_panel_snapshot(
    *,
    session_id: str | None,
    current_directory: str,
    current_model_label: str,
    context_tokens: int,
) -> StatusPanelSnapshot:
    try:
        model_card_manager.reload_from_shared_config()
    except Exception:
        pass
    normalized_session_id = (session_id or "").strip()
    cwd = os.path.abspath(current_directory or os.getcwd())
    session_name: str | None = None
    loaded_skill_names: tuple[str, ...] = ()
    prompt_cache_summary = _PromptCacheSummary()
    provider_id: str | None = None
    model_id: str | None = None
    context_window: int | None = None
    warnings: list[str] = []

    if normalized_session_id:
        session_messages: list[MessageWithParts] | None = None
        try:
            row = await Session.get(normalized_session_id)
        except Exception:
            row = None
        if row is not None:
            normalized_session_id = row.id
            session_name = (row.name or "").strip() or None
            row_directory = (row.directory or "").strip()
            if row_directory:
                cwd = os.path.abspath(row_directory)
            try:
                session_messages = await Session.stream_messages(normalized_session_id)
            except Exception:
                session_messages = None
            if session_messages is not None:
                loaded_skill_names = _loaded_skill_names_from_messages(session_messages)
                prompt_cache_summary = _prompt_cache_summary_from_messages(session_messages)
        try:
            config = await Session.get_config(normalized_session_id)
        except Exception:
            provider_id, model_id = _parse_model_label(current_model_label)
        else:
            provider_id = config.model.provider_id
            model_id = config.model.model_id
    else:
        provider_id, model_id = _parse_model_label(current_model_label)

    if provider_id and model_id:
        try:
            model_card = model_card_manager.find_model(
                model_id,
                provider_id,
                project_root=cwd,
            )
        except Exception:
            context_window = None
        else:
            context_window = model_card.get_context_window()

    provider_value = _provider_display_name(provider_id, project_root=cwd) if provider_id else ""
    model_value = model_id or ""

    try:
        mcp_snapshot = await build_mcp_snapshot()
    except Exception:
        warnings.append("MCP status unavailable")
        external_mcp_names: tuple[str, ...] = ()
        external_mcp_connected_count = 0
    else:
        external_items = tuple(item for item in mcp_snapshot.items if not item.is_builtin)
        external_mcp_names = tuple(item.name for item in external_items)
        external_mcp_connected_count = sum(
            1 for item in external_items if item.status == "connected"
        )

    available_skills = await skill_scanner.list_skills()
    skill_names = tuple(
        sorted(skill.name for skill in available_skills if (skill.name or "").strip())
    )
    try:
        branch = await asyncio.to_thread(_git_branch_name, cwd)
    except Exception:
        branch = None
    return StatusPanelSnapshot(
        provider=provider_value,
        model=model_value,
        loaded_skill_names=loaded_skill_names,
        skill_names=skill_names,
        cache_hit_rate=prompt_cache_summary.hit_rate,
        cache_read_tokens=prompt_cache_summary.cache_read_tokens,
        cache_write_tokens=prompt_cache_summary.cache_write_tokens,
        external_mcp_names=external_mcp_names,
        external_mcp_connected_count=external_mcp_connected_count,
        external_mcp_total_count=len(external_mcp_names),
        version=EmptyTranscriptFormatter._project_version(),
        cwd=cwd,
        session_id=normalized_session_id,
        session_name=session_name,
        context_tokens=context_tokens,
        context_window=context_window,
        branch=branch,
        warnings=tuple(warnings),
        loading=False,
    )
