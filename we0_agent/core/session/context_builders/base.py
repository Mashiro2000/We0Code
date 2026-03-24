"""Shared context-builder primitives for TUI and IM modes."""
from __future__ import annotations

import json
import platform
import re
from abc import ABC, abstractmethod
from datetime import date, datetime
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, cast

import aiofiles
from loguru import logger
from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.core.memory.service import MemoryEntry
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.storage.user_profile_storage import UserProfileStorage

PK = Constants.PromptKeys


class SemanticMemoryPayload(BaseModel):
    """Structured semantic-memory injection payload."""

    model_config = ConfigDict(frozen=True)

    text: str
    memories: List[MemoryEntry]


class SelectionCandidate(BaseModel):
    """One tool/skill candidate shown to the fast selection model."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str = ""

    def render(self) -> str:
        if self.description:
            return f"- {self.name}: {self.description}"
        return f"- {self.name}"


async def aread(path: Path) -> Optional[str]:
    """Async read text file; return ``None`` when missing or blank."""
    try:
        if not path.is_file():
            return None
        async with aiofiles.open(path, "r", encoding="utf-8") as handle:
            text = (await handle.read()).strip()
            return text or None
    except Exception as exc:
        logger.warning("[ContextBuilder] read failed {}: {}", path, exc)
        return None


def fatigue_level(fatigue: int, manual_sleep: bool) -> str:
    if fatigue >= 75 or manual_sleep:
        return "sleeping"
    if fatigue >= 50:
        return "sleepy"
    if fatigue >= 30:
        return "tired"
    return "awake"


class BaseContextBuilder(BaseModel, ABC):
    """Shared prompt assembly helpers."""

    session_id: str
    provider_id: str
    model_id: str
    mode: AgentMode = AgentMode.TUI
    source: Optional[ChannelSource] = None
    user_id: Optional[str] = None
    parent_session_id: Optional[str] = None

    CONFIG_DIR: ClassVar[Path | None] = None
    _PROVIDER_RULES: ClassVar[list[tuple[str, str]]] = [
        ("gpt-5", PK.CORE_CODEX),
        ("trinity", PK.CORE_TRINITY),
    ]

    @property
    def is_im(self) -> bool:
        return self.mode.is_im

    @abstractmethod
    async def build_system(self, *, selected_skills: Optional[List[str]] = None) -> List[str]:
        raise NotImplementedError

    async def build_context_reminder(self, user_text: str = "") -> str:
        return self._render_datetime_reminder()

    async def build_semantic_memory(self, user_text: str) -> Optional[SemanticMemoryPayload]:
        return None

    async def analyze_tools(
            self,
            user_text: str,
            available_tools: List[SelectionCandidate],
    ) -> Optional[List[str]]:
        return None

    async def analyze_skills(self, user_text: str) -> Optional[List[str]]:
        return None

    def _render_datetime_reminder(self) -> str:
        now = datetime.now()
        tz = now.astimezone().tzname() or "UTC"
        return (
            f"<reminder>Authoritative Local DateTime: "
            f"{now.strftime('%Y-%m-%d %H:%M')} ({now.strftime('%A')}, {tz}). "
            f"If the user says \"today/今天/今年/latest\", use this date context "
            f"and do not invent an old year.</reminder>"
        )

    def _select_provider_prompt(self) -> str:
        mid = self.model_id.lower()
        for pattern, key in self._PROVIDER_RULES:
            if pattern in mid:
                return prompts.get(key)
        if any(pattern in mid for pattern in ("gpt-", "o1", "o3")):
            return prompts.get(PK.CORE_BEAST)
        if "gemini-" in mid:
            return prompts.get(PK.CORE_GEMINI)
        if "claude" in mid:
            return prompts.get(PK.CORE_ANTHROPIC)
        return prompts.get(PK.CORE_DEFAULT)

    def _render_env_info(self) -> str:
        project = Instance.project()
        is_git = project.vcs == "git" if hasattr(project, "vcs") else False
        return prompts.get_rendered(
            PK.ENV_INFO,
            model_id=self.model_id,
            provider_id=self.provider_id,
            working_directory=Instance.directory(),
            is_git="yes" if is_git else "no",
            platform=platform.system().lower(),
            today=date.today().strftime("%a %b %d %Y"),
            directories=" ",
        )

    def _render_core_behavior(self) -> str:
        now = datetime.now()
        return prompts.get_rendered(
            PK.ALMA_CORE_BEHAVIOR,
            system_info=self._system_info,
            local_date=now.strftime("%Y-%m-%d"),
            weekday=now.strftime("%A"),
            timezone=now.astimezone().tzname() or "UTC",
        )

    async def _load_user_metadata(self) -> Dict[str, str]:
        return await UserProfileStorage.read_frontmatter()

    async def _render_active_tasks(self) -> Optional[str]:
        raw = await aread(self._config_dir() / "tasks.json")
        if not raw:
            return None
        data = self._parse_json_object(raw)
        if data is None:
            return None

        tasks_raw = data.get("tasks", [])
        if not isinstance(tasks_raw, list):
            return None
        tasks = [task for task in cast(List[Dict[str, Any]], tasks_raw) if task.get("status") != "done"]
        if not tasks:
            return None

        lines = [
            f"{self._task_icon(task.get('status', ''))} "
            f"{task.get('id', '')}: {task.get('title', '')}"
            f"{self._task_progress_suffix(task)} ({task.get('status', '')})"
            for task in tasks
        ]
        return (
                f"\n\nACTIVE TASKS — You have {len(tasks)} ongoing task(s). "
                "Use `alma tasks` to manage them:\n"
                + "\n".join(lines)
        )

    @classmethod
    def _config_dir(cls) -> Path:
        if cls.CONFIG_DIR is not None:
            return cls.CONFIG_DIR
        return Path(Constants.PathConstants.AlmaConfigPath)

    async def _render_file_memory(self) -> Optional[str]:
        today = date.today()
        sections = await FileMemoryStorage.context_sections(today=today)
        if not sections:
            return None

        return prompts.get_rendered(
            PK.ALMA_MEMORY_FILE,
            today_date=today.isoformat(),
            memory_sections="\n\n".join(sections),
        )

    async def _render_selected_skills(self, selected_skills: Optional[List[str]]) -> Optional[str]:
        if not selected_skills:
            return None

        selected_set = set(selected_skills)
        available = await skill_scanner.list_skills()
        matched = [
            skill for skill in available
            if skill.name in selected_set
        ]
        if not matched:
            return None

        lines = [f"- {skill.name}: {skill.description}" for skill in matched]
        return self._wrap_available_skills(lines)

    async def _run_fast_json_analysis(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            result_key: str,
    ) -> Optional[List[str]]:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids("fast")
        except KeyError:
            return None

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[system_prompt],
                messages=[{"role": "user", "content": user_prompt}],
                temperature=0.0,
                max_tokens=256,
            ))
        except Exception as exc:
            logger.warning("[ContextBuilder] fast analysis failed: {}", exc)
            return None

        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            return None

        payload = self._parse_json_object(match.group())
        if payload is None:
            return None

        result = payload.get(result_key, [])
        if not isinstance(result, list):
            return None
        strings = [item for item in result if isinstance(item, str)]
        return strings if len(strings) == len(result) else None

    @staticmethod
    def _parse_json_object(raw: str) -> Optional[Dict[str, object]]:
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("[ContextBuilder] invalid json payload: {}", exc)
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _task_icon(status: str) -> str:
        return {
            "pending": "\u23f3",
            "in_progress": "\U0001f504",
            "blocked": "\U0001f6ab",
        }.get(status, chr(0x2753))

    @staticmethod
    def _task_progress_suffix(task: Dict[str, object]) -> str:
        steps = task.get("steps")
        if not isinstance(steps, list) or not steps:
            return ""

        current_step = task.get("currentStep", 0)
        if not isinstance(current_step, int):
            current_step = 0

        clamped_index = min(max(current_step, 0), len(steps) - 1)
        current_label = str(steps[clamped_index]) if steps[clamped_index] else "?"
        return f" [step {clamped_index + 1}/{len(steps)}: {current_label}]"

    @staticmethod
    def _wrap_available_skills(lines: List[str]) -> str:
        return "<available_skills>\n" + "\n".join(lines) + "\n</available_skills>"

    @property
    def _platform_name(self) -> str:
        return {"Darwin": "macOS", "Windows": "Windows"}.get(platform.system(), "Linux")

    @property
    def _system_info(self) -> str:
        return f"{self._platform_name} {platform.machine()}"
