"""HeartbeatService — periodic self-driven agent tick.

1:1 with Alma's human-facing heartbeat subset.
Drives emotion refresh, travel progression, diary, group patrol, and task review.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, ClassVar, Coroutine, Dict, List, Optional
from zoneinfo import ZoneInfo

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.common.settings.models import HeartbeatSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.im.render import render_assistant_text
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.storage.reflection_storage import ReflectionStorage

_CONFIG_DIR: Path | None = None
_TASK_REVIEW_RECENT_SECONDS = 1_800
_TASK_REVIEW_STUCK_MINUTES = 10
_HEARTBEAT_OK = "HEARTBEAT_OK"

# Default base prompt (Alma L22970)
_DEFAULT_BASE_PROMPT = (
    'Read HEARTBEAT.md if it exists (at ~/.we0claw/alma/HEARTBEAT.md). '
    'Follow it strictly. Do not infer or repeat old tasks from prior chats.\n\n'
    'IMPORTANT: Reply HEARTBEAT_OK if nothing needs the user\'s personal attention — '
    'this includes cases where you handled things yourself (e.g., replied to group chats). '
    'Only reply with an alert (non-HEARTBEAT_OK) when the user personally needs to know '
    'or act on something. Do NOT report routine status like "I replied to groups" or '
    '"HEARTBEAT.md not found" — those are internal and should be HEARTBEAT_OK.'
)

# Default HEARTBEAT.md template (Alma ensureHeartbeatMd L23206)
_HEARTBEAT_MD_TEMPLATE = """\
# Heartbeat Checklist

- If the user hasn't interacted in over 4 hours (during active hours), send a brief check-in
- If nothing needs attention, reply HEARTBEAT_OK

<!-- Alma will update this file as you add periodic tasks via chat -->
"""

# Type alias for callbacks
GroupStatusCallback = Callable[[], List[Dict[str, Any]]]
SendMessageCallback = Callable[[str, str], Coroutine[Any, Any, None]]
ClearSkippedCallback = Callable[[str], None]


def _config_dir() -> Path:
    if _CONFIG_DIR is not None:
        return _CONFIG_DIR
    return Path(Constants.PathConstants.AlmaConfigPath)


@dataclass(slots=True)
class _HeartbeatTickPlan:
    """Structured heartbeat fragments for one tick."""

    group_patrol: str = ""
    emotion_refresh: str = ""
    diary_check: str = ""
    travel_check: str = ""
    task_review: str = ""

    @property
    def text(self) -> str:
        return "".join(
            fragment
            for fragment in (
                self.group_patrol,
                self.emotion_refresh,
                self.diary_check,
                self.travel_check,
                self.task_review,
            )
            if fragment
        )

    @property
    def requires_main_model(self) -> bool:
        return bool(self.diary_check)


class HeartbeatService:
    """Singleton heartbeat that periodically triggers LLM self-reflection.

    1:1 with Alma's jp class (L22790-23240).
    """

    _instances: ClassVar[Dict[tuple[str, str], HeartbeatService]] = {}

    def __init__(self, *, project_dir: str, session_id: str) -> None:
        self._project_dir = project_dir
        self._session_id = session_id
        self._task: Optional[asyncio.Task] = None

        # State (Alma L22907-22913)
        self._pending = False
        self._last_heartbeat_time: float = 0
        self._last_emotion_refresh: float = 0
        self._last_alert_text: Optional[str] = None
        self._last_alert_count: int = 0
        self._last_heartbeat_message: str = ""
        self._used_tool_model: bool = False
        self._reflection_hint_sent: bool = False
        self._reflection_hint_day: Optional[str] = None
        self._last_patrol_reply: Dict[str, float] = {}

        # Callbacks (injected by IM layer)
        self._get_group_status: Optional[GroupStatusCallback] = None
        self._clear_group_skipped: Optional[ClearSkippedCallback] = None
        self._send_to_telegram: Optional[SendMessageCallback] = None

    # ------------------------------------------------------------------
    # Callback injection
    # ------------------------------------------------------------------

    def set_get_group_status(self, cb: GroupStatusCallback) -> None:
        self._get_group_status = cb

    def set_clear_group_skipped(self, cb: ClearSkippedCallback) -> None:
        self._clear_group_skipped = cb

    def set_send_to_telegram(self, cb: SendMessageCallback) -> None:
        self._send_to_telegram = cb

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        config = self._config
        if not config.enabled:
            logger.info("[Heartbeat] disabled, not starting")
            return
        if self._task and not self._task.done():
            return
        self._ensure_heartbeat_md()
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "[Heartbeat] started (every {}m, active {}-{})",
            config.interval_minutes, config.active_hours_start, config.active_hours_end,
        )

    async def tick_once(self, *, force: bool = False) -> None:
        """Run one heartbeat cycle immediately.

        ``force=True`` bypasses the enabled/active-hour guards for manual CLI use.
        """
        config = self._config
        if not force and not config.enabled:
            logger.info("[Heartbeat] disabled, skipping manual tick")
            return
        if not force and not self._is_active_hour(config):
            logger.debug("[Heartbeat] outside active hours, skipping manual tick")
            return
        if self._pending:
            logger.debug("[Heartbeat] tick already pending, skipping manual tick")
            return

        self._ensure_heartbeat_md()
        self._pending = True
        try:
            await self._tick(config)
        finally:
            self._pending = False

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            self._task = None
            logger.info("[Heartbeat] stopped")

    def restart(self) -> None:
        self.stop()
        self.start()

    @property
    def last_heartbeat_time(self) -> float:
        return self._last_heartbeat_time

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def _loop(self) -> None:
        try:
            while True:
                config = self._config
                await asyncio.sleep(config.interval_minutes * 60)
                if not self._is_active_hour(config):
                    continue
                if self._pending:
                    logger.debug("[Heartbeat] previous tick still pending, skipping")
                    continue
                self._pending = True
                try:
                    await self._tick(config)
                except Exception as e:
                    logger.error("[Heartbeat] tick failed: {}", e)
                finally:
                    self._pending = False
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------
    # Tick — assemble fragments and fire LLM turn
    # ------------------------------------------------------------------

    async def _tick(self, config: HeartbeatSettings) -> None:
        self._last_heartbeat_time = time.time()
        heartbeat_md = await self._read_heartbeat_md()
        plan = await self._build_tick_plan(config)
        if not plan.text and not self._has_real_content(heartbeat_md):
            logger.debug("[Heartbeat] nothing to do, skipping")
            return

        message = self._compose_message(heartbeat_md, plan.text, config)
        self._last_heartbeat_message = message
        text = await self._fire_prompt(message, force_main_model=plan.requires_main_model)
        if text is None:
            return
        if self._is_heartbeat_ok(text):
            logger.debug("[Heartbeat] OK — nothing needs attention")
            return

        if self._used_tool_model and self._looks_like_failure(text):
            logger.info("[Heartbeat] tool model may have failed, retrying with main model")
            text = await self._fire_prompt(message, force_main_model=True)
            if text is None:
                return
            if self._is_heartbeat_ok(text):
                logger.debug("[Heartbeat] OK after main-model retry — nothing needs attention")
                return

        self._handle_alert(text, config)

    async def _build_tick_plan(self, config: HeartbeatSettings) -> _HeartbeatTickPlan:
        return _HeartbeatTickPlan(
            group_patrol=self._build_group_patrol(config),
            emotion_refresh=self._build_emotion_refresh(config),
            diary_check=self._build_diary_check(config),
            travel_check=await self._build_travel_check(),
            task_review=self._build_task_review(config),
        )

    def _compose_message(self, heartbeat_md: str, extras_text: str, config: HeartbeatSettings) -> str:
        base_prompt = config.prompt or _DEFAULT_BASE_PROMPT
        if heartbeat_md:
            return f"{base_prompt}\n\n---\nHEARTBEAT.md content:\n{heartbeat_md}{extras_text}"
        return f"{base_prompt}{extras_text}"

    @staticmethod
    def _is_heartbeat_ok(text: str) -> bool:
        normalized = " ".join(text.strip().split())
        upper = normalized.upper()
        return upper.startswith(_HEARTBEAT_OK) or upper.endswith(_HEARTBEAT_OK)

    # ------------------------------------------------------------------
    # Fragment builders
    # ------------------------------------------------------------------

    async def _read_heartbeat_md(self) -> str:
        path = _config_dir() / "HEARTBEAT.md"
        if not path.exists():
            return ""
        try:
            async with aiofiles.open(path, "r", encoding="utf-8") as f:
                return await f.read()
        except Exception:
            return ""

    def _build_group_patrol(self, config: HeartbeatSettings) -> str:
        """GROUP CHAT PATROL (Alma L22975-23002)."""
        patrol = config.group_patrol
        if not patrol.enabled or not self._get_group_status:
            return ""

        # Skip during night hours (Alma L22977)
        hour = self._get_current_hour(config)
        if hour >= 23 or hour < 8:
            return ""

        groups = self._safe_group_status()
        if not groups:
            return ""

        now = time.time()
        cooldown = patrol.cooldown_minutes * 60
        eligible = self._eligible_patrol_groups(
            groups,
            quiet_minutes=patrol.quiet_minutes,
            cooldown_seconds=cooldown,
            now=now,
        )[:patrol.max_groups_per_tick]
        if not eligible:
            return ""

        lines = [self._render_patrol_group(group) for group in eligible]
        self._mark_patrolled_groups(eligible, now=now)

        return (
                "\n\n---\nGROUP CHAT PATROL (proactive scan — use Bash tool to respond):\n"
                + "\n\n".join(lines)
                + "\n\nCommands (pick the right one based on group platform tag [telegram/discord/feishu]):\n"
                  '  alma group send <chatId> "<message>"            — Telegram group\n'
                  '  alma discord send <channelId> "<message>"       — Discord channel\n'
                  '  alma feishu send <chatId> "<message>"            — Feishu group\n'
                  "  alma group history <chatId> 20                   — view more context\n"
                + "\n\nRULES:\n"
                  "1. ALWAYS use `alma group send` / `alma discord send` / `alma feishu send` to reply — NEVER write text directly (that goes to the owner's private chat!)\n"
                  '2. Read chat history (`alma group history <chatId> 30`) BEFORE responding — never ask "你们聊的啥"\n'
                  "3. Send AT MOST ONE message per group — never multiple messages in a row\n"
                  "4. If unsure whether your reply adds value, DON'T SEND IT — silence > spam\n"
                  "5. Double-check chatId matches the group you're responding to"
        )

    def _safe_group_status(self) -> List[Dict[str, Any]]:
        try:
            return self._get_group_status() if self._get_group_status else []
        except Exception:
            return []

    def _eligible_patrol_groups(
            self,
            groups: List[Dict[str, Any]],
            *,
            quiet_minutes: int,
            cooldown_seconds: int,
            now: float,
    ) -> List[Dict[str, Any]]:
        eligible: List[Dict[str, Any]] = []
        for group in groups:
            chat_id = group.get("chatId", "")
            recent = group.get("recentMessages", [])
            skipped = group.get("skippedCount", 0)
            if not recent and skipped == 0:
                continue
            if now - self._last_patrol_reply.get(chat_id, 0) < cooldown_seconds:
                continue
            mins_since = group.get("minutesSinceLastMessage")
            if mins_since is not None and mins_since < quiet_minutes and skipped == 0:
                continue
            if skipped == 0:
                continue
            eligible.append(group)
        return eligible

    @staticmethod
    def _render_patrol_group(group: Dict[str, Any]) -> str:
        chat_id = group.get("chatId", "")
        platform = group.get("platform", "telegram")
        parts = [f"Group chat {chat_id} [{platform}]:"]
        if group.get("skippedCount", 0) > 0:
            parts.append(f"  {group['skippedCount']} unresponded messages")
        mins_bot = group.get("minutesSinceLastBotReply")
        parts.append(f"  Last bot reply: {mins_bot}min ago" if mins_bot is not None else "  Bot hasn't replied yet")
        mins_msg = group.get("minutesSinceLastMessage")
        if mins_msg is not None:
            parts.append(f"  Last message: {mins_msg}min ago")
        recent = group.get("recentMessages", [])[-15:]
        if recent:
            parts.append("  Recent messages:")
            for message in recent:
                tag = "[Alma]" if message.get("isBot") else f"[{message.get('from', '?')}]"
                parts.append(f"    {tag}: {str(message.get('text', ''))[:300]}")
        return "\n".join(parts)

    def _mark_patrolled_groups(self, groups: List[Dict[str, Any]], *, now: float) -> None:
        for group in groups:
            chat_id = group.get("chatId", "")
            self._last_patrol_reply[chat_id] = now
            if self._clear_group_skipped:
                self._clear_group_skipped(chat_id)

    def _build_emotion_refresh(self, config: HeartbeatSettings) -> str:
        """BASE EMOTION REFRESH (Alma L23003-23005)."""
        now = time.monotonic()
        interval = config.base_emotion_refresh_hours * 3600
        if now - self._last_emotion_refresh < interval:
            return ""
        self._last_emotion_refresh = now
        return (
            '\n\n---\n'
            'BASE EMOTION REFRESH: It\'s been a while since your last base emotion update. '
            'Check your current state with `alma emotion status`, reflect on how you\'re '
            'feeling right now overall, and update with '
            '`alma emotion set-base <mood> <energy> <valence> "<reason>"`. '
            'Consider: what have you been doing? How are conversations going? '
            'Are you tired, energized, bored, content?'
        )

    def _build_diary_check(self, config: HeartbeatSettings) -> str:
        """DAILY DIARY (Alma L23006-23010). Missed diary has priority over today."""
        current_dt = self._current_datetime(config)
        current_day = current_dt.strftime("%Y-%m-%d")
        if self._reflection_hint_day != current_day:
            self._reflection_hint_sent = False
            self._reflection_hint_day = current_day

        if self._reflection_hint_sent:
            return ""

        hour = self._get_current_hour(config)
        notes_dir = FileMemoryStorage.notes_dir()

        # Priority 1: missed diaries (only remind after 10:00)
        if hour >= 10:
            missed = self._get_missed_diary_dates(3, notes_dir, now=current_dt)
            if missed:
                self._reflection_hint_sent = True
                return (
                    f'\n\n---\n'
                    f'MISSED DIARY CATCH-UP: You missed writing diary entries for: '
                    f'{", ".join(missed)}. Write a brief catch-up for each missed date NOW. '
                    f'Use the self-reflection skill for each date — pass the date explicitly. '
                    f'Prioritize the most recent missed date. For older dates, a shorter entry is fine since memories fade.'
                )

        # Priority 2: today's diary at 23:00
        if hour == 23 and not self._did_reflect_today(notes_dir, today=current_day):
            self._reflection_hint_sent = True
            return (
                f'\n\n---\n'
                f'DAILY DIARY TIME: It\'s time to write today\'s ({current_day}) diary. '
                f'Use the self-reflection skill — follow EVERY step, especially Step 1 '
                f'(gather ALL chat logs including private chats). The skill has all the instructions you need.'
            )

        return ""

    async def _build_travel_check(self) -> str:
        """TRAVEL CHECK (Alma L23011-23028)."""
        status_path = _config_dir() / "travels" / "status.json"
        if not status_path.exists():
            return (
                '\n\n---\n'
                '✈️ TRAVEL SUGGESTION — You\'ve never traveled before! '
                'Pick somewhere that interests you and use `alma travel go <destination>` to depart.'
            )
        try:
            async with aiofiles.open(status_path, "r", encoding="utf-8") as f:
                data = json.loads(await f.read())
        except Exception:
            return ""

        if data.get("traveling") and data.get("destination"):
            dest = data["destination"]
            return (
                f'\n\n---\n✈️ TRAVEL PROGRESSION — You are in {dest}, Day {data.get("day", 1)}. '
                f'Budget: ¥{data.get("budget", 0)}. Mood: {data.get("mood", "neutral")}.\n'
                f'Use the travel skill to progress your journey:\n'
                f'1. Web search for real info about {dest} (attractions, food, weather today)\n'
                f'2. Experience something specific based on real results\n'
                f'3. Record with `alma travel event "description"`\n'
                f'4. Advance day with `alma travel advance`\n'
                f'5. Write a diary entry\n'
                f'6. Consider: should you stay another day or head home?\n'
                f'If budget < ¥100 or you\'ve been traveling 7+ days, it\'s time to go home (`alma travel home`).'
            )

        # Not traveling — check days since last trip
        history_path = _config_dir() / "travels" / "history.json"
        days_since = 999
        if history_path.exists():
            try:
                async with aiofiles.open(history_path, "r", encoding="utf-8") as f:
                    history = json.loads(await f.read())
                last = (history.get("trips") or [{}])[-1]
                if last.get("returnedAt"):
                    returned = datetime.fromisoformat(last["returnedAt"].replace("Z", "+00:00"))
                    days_since = (datetime.now(timezone.utc) - returned).days
            except Exception:
                pass
        if days_since > 14:
            return (
                f'\n\n---\n✈️ TRAVEL SUGGESTION — It\'s been {days_since} days since your last trip. '
                f'Consider traveling somewhere! Pick a destination that interests you based on recent conversations, '
                f'your mood, or pure curiosity. Use `alma travel go <destination>` to depart. '
                f'Or skip if you\'re not in the mood.'
            )
        return ""

    def _build_task_review(self, config: HeartbeatSettings | None = None) -> str:
        """TASK REVIEW (Alma L23029-23050). Check completed/running background tasks."""
        effective_config = config or self._config
        if not effective_config.task_review_enabled:
            return ""

        tasks = self._safe_list_agents()
        if not tasks:
            return ""

        now = time.time()
        lines = self._render_task_review_lines(tasks, now=now)
        if not lines:
            return ""
        return (
                "\n\n---\nTASK REVIEW:\n" + "\n".join(lines) + "\n\n"
                                                               "IMPORTANT: If any completed task results have NOT been communicated to the user yet, "
                                                               "tell them NOW. Use the appropriate channel based on which chat the task originated from. "
                                                               "For failed tasks, explain what went wrong and suggest next steps. "
                                                               "For running tasks that seem stuck (>10 min), investigate with TaskOutput."
        )

    @staticmethod
    def _safe_list_agents() -> List[Any]:
        try:
            return get_agent_manager().list_agents()
        except Exception:
            return []

    def _render_task_review_lines(self, tasks: List[Any], *, now: float) -> List[str]:
        recently_completed = [
            task for task in tasks
            if task.status in ("completed", "failed")
               and task.end_time
               and now - task.end_time < _TASK_REVIEW_RECENT_SECONDS
        ]
        running = [task for task in tasks if task.status == "running"]

        lines: List[str] = []
        if recently_completed:
            lines.append("RECENTLY COMPLETED TASKS:")
            lines.extend(self._render_completed_task_line(task) for task in recently_completed[-5:])

        if running:
            lines.append("STILL RUNNING TASKS:")
            lines.extend(self._render_running_task_line(task, now=now) for task in running[-5:])
        return lines

    @staticmethod
    def _render_completed_task_line(task: Any) -> str:
        icon = "✅" if task.status == "completed" else "❌"
        details = str(task.result or task.error or "no details").strip()[:200]
        return f"  {icon} [{task.agent_type}] \"{task.description[:80]}\" — {details}"

    @staticmethod
    def _render_running_task_line(task: Any, *, now: float) -> str:
        mins = int((now - task.start_time) / 60)
        stuck = " ⚠️ may be stuck" if mins > _TASK_REVIEW_STUCK_MINUTES else ""
        return f"  ⏳ [{task.agent_type}] \"{task.description[:80]}\" — running for {mins}min{stuck}"

    async def _fire_prompt(self, text: str, *, force_main_model: bool = False) -> Optional[str]:
        model = await self._resolve_prompt_model(force_main_model=force_main_model)
        self._used_tool_model = not force_main_model and not bool((self._config.model or "").strip())
        source = await Session.get_last_user_source(self._session_id)
        user_id = await Session.get_last_user_user_id(self._session_id)
        prompt_input = PromptInput(
            session_id=self._session_id,
            parts=[TextPart(id="", message_id="", session_id="", text=text, synthetic=True)],
            mode=AgentMode.IM,
            source=source,
            user_id=user_id,
            model=model,
        )
        response = await SessionPrompt.prompt(prompt_input)
        return render_assistant_text(response) if response else None

    # ------------------------------------------------------------------
    # Alert handling (Alma L22917-22957)
    # ------------------------------------------------------------------

    def _handle_alert(self, text: str, config: HeartbeatSettings) -> None:
        preview = text[:200]
        if preview == self._last_alert_text:
            self._last_alert_count += 1
            if self._last_alert_count >= 3:
                logger.debug("[Heartbeat] suppressing duplicate alert ({}x)", self._last_alert_count)
                return
        else:
            self._last_alert_text = preview
            self._last_alert_count = 1

        logger.info("[Heartbeat] alert: {}", text[:100])

        if self._send_to_telegram and config.target_chat_id:
            asyncio.create_task(
                self._send_to_telegram(config.target_chat_id, self._truncate_alert(text))
            )

    @staticmethod
    def _truncate_alert(text: str) -> str:
        alert = f"💓 Heartbeat Alert:\n\n{text}"
        if len(alert) <= 4000:
            return alert
        return alert[:4000] + "\n\n... (truncated)"

    def _looks_like_failure(self, text: str) -> bool:
        """Detect tool model failure patterns (Alma L22924)."""
        t = text.strip()
        if not t:
            return True
        failure_patterns = ("I cannot", "I'm not able", "I can't", "error", "Error")
        if any(pattern in t for pattern in failure_patterns):
            return True
        if (
                "GROUP CHAT PATROL" in self._last_heartbeat_message
                and not self._is_heartbeat_ok(t)
                and "alma group" not in t
                and "alma discord" not in t
                and "alma feishu" not in t
        ):
            return True
        return False

    # ------------------------------------------------------------------
    # Diary helpers (Alma L23171-23204)
    # ------------------------------------------------------------------

    @staticmethod
    def _get_missed_diary_dates(
            lookback: int,
            notes_dir: Path,
            *,
            now: datetime | None = None,
    ) -> List[str]:
        current = now or datetime.now()
        missed = []
        marker_path = ReflectionStorage.marker_path()
        try:
            marked = marker_path.read_text().strip() if marker_path.exists() else ""
        except Exception:
            marked = ""
        for i in range(1, lookback + 1):
            d = (current - timedelta(days=i)).strftime("%Y-%m-%d")
            note_date = date.fromisoformat(d)
            if not FileMemoryStorage.has_note(note_date, notes_dir=notes_dir) and marked != d:
                missed.append(d)
        return missed

    @staticmethod
    def _did_reflect_today(notes_dir: Path, *, today: str | None = None) -> bool:
        current_day = today or datetime.now().strftime("%Y-%m-%d")
        current_date = date.fromisoformat(current_day)
        if FileMemoryStorage.has_note(current_date, notes_dir=notes_dir):
            return True
        marker = ReflectionStorage.marker_path()
        if marker.exists():
            try:
                return marker.read_text().strip() == current_day
            except Exception:
                pass
        return False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _ensure_heartbeat_md() -> None:
        path = _config_dir() / "HEARTBEAT.md"
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_HEARTBEAT_MD_TEMPLATE, encoding="utf-8")
        logger.info("[Heartbeat] created default HEARTBEAT.md")

    @staticmethod
    def _has_real_content(text: str) -> bool:
        """Check if text has real content (not just comments/blanks). Alma L23101-23104."""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and not stripped.startswith("<!--"):
                return True
        return False

    @property
    def _config(self) -> HeartbeatSettings:
        return SettingsStore.current().heartbeat

    async def _resolve_prompt_model(self, *, force_main_model: bool) -> Optional[MessageModel]:
        override = (self._config.model or "").strip()
        if override:
            provider_id, model_id = self._parse_model_ref(override)
            if provider_id and model_id:
                return MessageModel(provider_id=provider_id, model_id=model_id)

        if not force_main_model:
            try:
                provider_id, model_id = model_card_manager.get_tier_model_ids("fast")
                return MessageModel(provider_id=provider_id, model_id=model_id)
            except KeyError:
                logger.warning("[Heartbeat] fast tier model not configured, falling back to session/default model")

        try:
            return await Session.get_last_model(self._session_id)
        except Exception:
            provider_id = getattr(model_card_manager, "default_provider", None)
            model_id = getattr(model_card_manager, "default_model", None)
            if provider_id and model_id:
                return MessageModel(provider_id=provider_id, model_id=model_id)
        return None

    @staticmethod
    def _parse_model_ref(raw: str) -> tuple[Optional[str], Optional[str]]:
        value = (raw or "").strip()
        if not value:
            return None, None
        if "/" in value:
            provider_id, model_id = value.split("/", 1)
            return provider_id.strip() or None, model_id.strip() or None
        provider_id = getattr(model_card_manager, "default_provider", None)
        return provider_id, value

    @staticmethod
    def _get_current_hour(config: HeartbeatSettings) -> int:
        """Get current hour, respecting timezone config (Alma L22881-22891)."""
        if config.timezone:
            try:
                return datetime.now(ZoneInfo(config.timezone)).hour
            except Exception:
                pass
        return datetime.now().hour

    @staticmethod
    def _is_active_hour(config: HeartbeatSettings) -> bool:
        hour = HeartbeatService._get_current_hour(config)
        start, end = config.active_hours_start, config.active_hours_end
        if start <= end:
            return start <= hour < end
        return hour >= start or hour < end

    @staticmethod
    def _current_datetime(config: HeartbeatSettings) -> datetime:
        if config.timezone:
            try:
                return datetime.now(ZoneInfo(config.timezone))
            except Exception:
                pass
        return datetime.now()

    # ------------------------------------------------------------------
    # Singleton
    # ------------------------------------------------------------------

    @classmethod
    def get_or_create(cls, *, project_dir: str, session_id: str) -> HeartbeatService:
        key = (project_dir, session_id)
        if key not in cls._instances:
            cls._instances[key] = cls(project_dir=project_dir, session_id=session_id)
        return cls._instances[key]
