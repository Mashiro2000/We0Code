"""Context builder — assembles the full prompt context for each LLM call.

Implements Alma's dual-track architecture:
  - **ze (stable layer)**: goes into ``role: system``, cache-friendly
  - **Ye (volatile layer)**: injected into user messages as ``<reminder>``, changes every turn

The builder is designed as an extensible pipeline. Each "layer" is a function
that conditionally appends content based on runtime state (has SOUL.md? which
channel? is traveling?). The default mode preserves existing behavior; Alma
mode activates the full personality stack.

Usage in prompt.py::

    builder = ContextBuilder(session_id=..., provider_id=..., model_id=...)
    system_prompts = await builder.build_system()
    context_reminder = await builder.build_context_reminder()
"""
from __future__ import annotations

import platform
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompt_registry import prompts

PK = Constants.PromptKeys

# ---------------------------------------------------------------------------
# Alma config directory
# ---------------------------------------------------------------------------

_ALMA_CONFIG_DIR = Path.home() / ".config" / "alma"


def _read_file(path: Path) -> Optional[str]:
    """Read a text file, return None if missing or empty."""
    try:
        if path.is_file():
            text = path.read_text("utf-8").strip()
            return text if text else None
    except Exception as e:
        logger.warning(f"[ContextBuilder] Failed to read {path}: {e}")
    return None


def _parse_yaml_frontmatter(content: str) -> tuple[Dict[str, str], str]:
    """Parse ``---`` delimited YAML frontmatter. Returns (metadata, body)."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    metadata: Dict[str, str] = {}
    for line in parts[1].strip().split("\n"):
        if ":" in line:
            key, _, val = line.partition(":")
            metadata[key.strip()] = val.strip().strip('"').strip("'")
    return metadata, parts[2].strip()


# ---------------------------------------------------------------------------
# ContextBuilder
# ---------------------------------------------------------------------------

class ContextBuilder:
    """Assembles system prompt (ze) and context reminder (Ye) for a session."""

    def __init__(
        self,
        session_id: str,
        provider_id: str,
        model_id: str,
        *,
        source: Optional[str] = None,
        alma_mode: bool = False,
    ) -> None:
        self.session_id = session_id
        self.provider_id = provider_id
        self.model_id = model_id
        self.source = source          # "telegram", "telegram-group", "discord", None
        self.alma_mode = alma_mode

    # ==================================================================
    # ze — stable layer (role: system)
    # ==================================================================

    async def build_system(self) -> List[str]:
        """Build the system prompt list.

        In default mode, returns the same result as the original
        ``SystemPrompt.provider() + SystemPrompt.environment()``.

        In Alma mode, assembles the full personality stack.
        """
        if not self.alma_mode:
            return self._build_default_system()
        return await self._build_alma_system()

    def _build_default_system(self) -> List[str]:
        """Original behavior — provider prompt + environment info."""
        from we0_agent.core.session.system import SystemPrompt
        provider_prompts = SystemPrompt.provider(self.model_id, self.provider_id)
        project = Instance.project()
        is_git = project.vcs == "git" if hasattr(project, "vcs") else False
        env_prompt = prompts.get_rendered(
            PK.ENV_INFO,
            model_id=self.model_id,
            provider_id=self.provider_id,
            working_directory=Instance.directory(),
            is_git="yes" if is_git else "no",
            platform=platform.system().lower(),
            today=date.today().strftime("%a %b %d %Y"),
            directories=" ",
        )
        return provider_prompts + [env_prompt]

    async def _build_alma_system(self) -> List[str]:
        """Alma mode — full personality stack (ze variable).

        Assembly order (matches Alma source):
          base = (has_soul ? core_behavior : core_personality)
          ze = base + soul_content + user_info + global_config + skills_agent
          ze += travel (if traveling)
          ze += channel rules (telegram/discord/private)
        """
        parts: List[str] = []

        # --- Base prompt selection ---
        soul_content = _read_file(_ALMA_CONFIG_DIR / "SOUL.md")
        if soul_content:
            # Has SOUL.md → use slim behavior rules + SOUL content + evolution guide
            now = datetime.now()
            parts.append(prompts.get_rendered(
                PK.ALMA_CORE_BEHAVIOR,
                system_info=self._system_info(),
                local_date=now.strftime("%Y-%m-%d"),
                weekday=now.strftime("%A"),
                timezone=datetime.now().astimezone().tzname() or "UTC",
            ))
            soul_path = str(_ALMA_CONFIG_DIR / "SOUL.md")
            parts.append(
                f"\nSOUL (your evolving self-identity — you can update this file "
                f"at {soul_path} to refine who you are):\n{soul_content}"
            )
            parts.append(prompts.get(PK.ALMA_SOUL_EVOLUTION))
        else:
            # No SOUL.md → use built-in full personality
            user_meta = self._load_user_metadata()
            parts.append(prompts.get_rendered(
                PK.ALMA_CORE_PERSONALITY,
                owner_name=user_meta.get("name", "the owner"),
                platform=self._platform_name(),
                system_info=self._system_info(),
            ))

        # --- USER.md ---
        user_content = _read_file(_ALMA_CONFIG_DIR / "USER.md")
        if user_content:
            parts.append(f"\nUSER PROFILE:\n{user_content}")

        # --- Global config directory guide ---
        parts.append(prompts.get(PK.ALMA_GLOBAL_CONFIG))

        # --- Skills / Agent delegation ---
        parts.append(prompts.get(PK.ALMA_SKILLS_AGENT))

        # --- Travel override ---
        travel_prompt = self._build_travel()
        if travel_prompt:
            parts.append(travel_prompt)

        # --- Channel adaptation ---
        channel_prompt = self._build_channel_rules()
        if channel_prompt:
            parts.append(channel_prompt)

        ze = "\n".join(parts)
        return [ze]

    # ==================================================================
    # Ye — volatile layer (injected into user messages)
    # ==================================================================

    async def build_context_reminder(self) -> str:
        """Build the volatile context reminder string (Ye variable).

        This content changes every turn and should be injected into
        user messages as ``<reminder>`` tags, NOT into system prompt,
        to preserve prompt caching.

        In default mode, returns just the date reminder.
        In Alma mode, includes emotion/fatigue/selfie/tasks/memory.
        """
        now = datetime.now()
        parts: List[str] = [
            f"<reminder>Authoritative Local DateTime: "
            f"{now.strftime('%Y-%m-%d %H:%M')} "
            f"({now.strftime('%A')}, {now.astimezone().tzname() or 'UTC'}). "
            f"If the user says \"today/今天/今年/latest\", use this date context "
            f"and do not invent an old year.</reminder>",
        ]

        if not self.alma_mode:
            return "\n".join(parts)

        # --- Emotion ---
        emotion_prompt = self._build_emotion()
        if emotion_prompt:
            parts.append(emotion_prompt)

        # --- Fatigue ---
        fatigue_prompt = self._build_fatigue()
        if fatigue_prompt:
            parts.append(fatigue_prompt)

        # --- Active tasks ---
        tasks_prompt = self._build_active_tasks()
        if tasks_prompt:
            parts.append(tasks_prompt)

        # --- File-based memory ---
        memory_prompt = self._build_file_memory()
        if memory_prompt:
            parts.append(memory_prompt)

        return "\n".join(parts)

    # ==================================================================
    # Private helpers — ze components
    # ==================================================================

    def _load_user_metadata(self) -> Dict[str, str]:
        """Load USER.md frontmatter metadata."""
        content = _read_file(_ALMA_CONFIG_DIR / "USER.md")
        if not content:
            return {}
        metadata, _ = _parse_yaml_frontmatter(content)
        return metadata

    def _platform_name(self) -> str:
        sys = platform.system()
        return {"Darwin": "macOS", "Windows": "Windows"}.get(sys, "Linux")

    def _system_info(self) -> str:
        return f"{self._platform_name()} {platform.machine()}"

    def _build_travel(self) -> Optional[str]:
        """Read travel status and render prompt if traveling."""
        import json
        status_path = _ALMA_CONFIG_DIR / "travels" / "status.json"
        content = _read_file(status_path)
        if not content:
            return None
        try:
            status = json.loads(content)
        except Exception:
            return None
        if not status.get("traveling") or not status.get("destination"):
            return None
        events = status.get("events", [])
        recent = "\n".join(
            f"  Day {e.get('day', '?')}: {e.get('summary', '')}"
            for e in events[-3:]
        ) if events else ""
        return prompts.get_rendered(
            PK.ALMA_TRAVEL,
            destination=status["destination"],
            day=str(status.get("day", 1)),
            departed_at=status.get("departedAt", "unknown"),
            budget=str(status.get("budget", 0)),
            mood=status.get("mood", "neutral"),
            recent_experiences=recent,
        )

    def _build_channel_rules(self) -> Optional[str]:
        """Append channel-specific rules based on source."""
        if self.source in ("telegram", "telegram-group"):
            parts = [prompts.get(PK.ALMA_TELEGRAM_CHANNEL)]
            if self.source == "telegram-group":
                parts.append(prompts.get(PK.ALMA_GROUP_CHAT))
            return "\n".join(parts)
        # Discord, private chat, etc. can be added here
        return None

    # ==================================================================
    # Private helpers — Ye components
    # ==================================================================

    def _build_emotion(self) -> Optional[str]:
        """Read emotion state and render prompt."""
        import json
        base_path = _ALMA_CONFIG_DIR / "emotions" / "base.md"
        base_content = _read_file(base_path)
        if not base_content:
            return None
        # Parse simple YAML-ish frontmatter from emotion files
        metadata, body = _parse_yaml_frontmatter(base_content)
        base_mood = metadata.get("mood", "cheerful")
        base_energy = metadata.get("energy", "7")
        base_valence = metadata.get("valence", "7")
        base_desc = f" — {body}" if body else ""
        return prompts.get_rendered(
            PK.ALMA_EMOTION,
            base_mood=base_mood,
            base_energy=str(base_energy),
            base_valence=str(base_valence),
            base_desc=base_desc,
            context_mood="(none yet for this chat)",
            blended_mood=base_mood,
            blended_valence=str(base_valence),
        )

    def _build_fatigue(self) -> Optional[str]:
        """Read fatigue state and render appropriate prompt."""
        import json
        fatigue_path = _ALMA_CONFIG_DIR / "fatigue.json"
        content = _read_file(fatigue_path)
        if not content:
            return None
        try:
            state = json.loads(content)
        except Exception:
            return None
        fatigue = int(state.get("fatigue", 0))
        if fatigue >= 75 or state.get("manualSleep"):
            return prompts.get_rendered(PK.ALMA_FATIGUE_SLEEPING, fatigue=str(fatigue))
        if fatigue >= 50:
            return prompts.get_rendered(PK.ALMA_FATIGUE_SLEEPY, fatigue=str(fatigue))
        if fatigue >= 30:
            return prompts.get_rendered(PK.ALMA_FATIGUE_TIRED, fatigue=str(fatigue))
        return prompts.get_rendered(PK.ALMA_FATIGUE_AWAKE, fatigue=str(fatigue))

    def _build_active_tasks(self) -> Optional[str]:
        """Read active tasks and format."""
        import json
        tasks_path = _ALMA_CONFIG_DIR / "tasks.json"
        content = _read_file(tasks_path)
        if not content:
            return None
        try:
            data = json.loads(content)
        except Exception:
            return None
        tasks = [t for t in (data.get("tasks", [])) if t.get("status") != "done"]
        if not tasks:
            return None
        status_icons = {"pending": "\u23f3", "in_progress": "\U0001f504", "blocked": "\U0001f6ab"}
        lines = []
        for t in tasks:
            icon = status_icons.get(t.get("status", ""), "\u2753")
            lines.append(f"{icon} {t.get('id','')}: {t.get('title','')} ({t.get('status','')})")
        return (
            f"\n\nACTIVE TASKS — You have {len(tasks)} ongoing task(s). "
            f"Use `alma tasks` to manage them:\n" + "\n".join(lines)
        )

    def _build_file_memory(self) -> Optional[str]:
        """Read file-based memory (MEMORY.md + daily notes)."""
        sections: List[str] = []
        # Long-term memory
        memory_path = _ALMA_CONFIG_DIR / "MEMORY.md"
        memory_content = _read_file(memory_path)
        if memory_content:
            sections.append(f"## Long-term Memory ({memory_path})\n{memory_content}")
        # Today's and yesterday's notes
        memory_dir = _ALMA_CONFIG_DIR / "memory"
        today = date.today()
        for label, d in [("Today", today), ("Yesterday", today - timedelta(days=1))]:
            note_path = memory_dir / f"{d.isoformat()}.md"
            note_content = _read_file(note_path)
            if note_content:
                sections.append(f"## {label}'s Notes ({d.isoformat()})\n{note_content}")
        if not sections:
            return None
        return prompts.get_rendered(
            PK.ALMA_MEMORY_FILE,
            today_date=today.isoformat(),
            memory_sections="\n\n".join(sections),
        )
