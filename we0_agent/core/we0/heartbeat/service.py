"""HeartbeatService — periodic self-driven agent tick.

1:1 with We0's human-facing heartbeat subset.
Drives emotion refresh, travel progression, diary, group patrol, and task review.
"""
from __future__ import annotations

import asyncio
import inspect
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, ClassVar, Coroutine, Dict, List, Optional, TypeVar, cast
from zoneinfo import ZoneInfo

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.common.domain.entities.we0_tasks import We0Task
from we0_agent.common.settings.models import HeartbeatSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.project.instance import Instance
from we0_agent.core.we0.prompts.runtime_heartbeat import We0HeartbeatRuntimePrompts
from we0_agent.core.we0.im.companion_continuity import (
    CompanionContinuityService,
    CompanionContinuitySnapshot,
)
from we0_agent.core.we0.im.private_thread_state import PrivateThreadStateAnalyzer
from we0_agent.core.we0.im.render import render_assistant_text
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.session_config import SessionConfigResolver
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.we0.storage.chat_log_storage import ChatLogEntry, ChatLogStorage
from we0_agent.core.we0.storage.emotion_storage import EmotionStorage
from we0_agent.core.we0.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.we0.storage.heartbeat_thread_storage import HeartbeatThreadStorage
from we0_agent.core.we0.storage.reflection_storage import ReflectionStatusEntry, ReflectionStorage
from we0_agent.core.we0.storage.travel_storage import (
    TravelHistory,
    TravelRecentReturn,
    TravelStatus,
    TravelStorage,
    TravelTrip,
)
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage
from we0_agent.core.we0.storage.we0_task_storage import We0TaskStorage

_CONFIG_DIR: Path | None = None
_TASK_REVIEW_RECENT_SECONDS = 1_800
_TASK_REVIEW_STUCK_MINUTES = 10
_PERSONAL_TASK_STALE_SECONDS = 24 * 60 * 60
_RECENT_TRAVEL_AFTEREFFECT_DAYS = 14
_HEARTBEAT_OK = "HEARTBEAT_OK"
_HEARTBEAT_MD_PATH = f"{Constants.PathConstants.we0_config_path}/HEARTBEAT.md"
_OWNER_CHECK_IN_SECONDS = 4 * 60 * 60
_HEARTBEAT_PATROL_ACTION_COMMANDS = (
    "we0 group send",
    "we0 msg react",
    "we0 msg sticker",
    "we0 group pin",
    "we0 group unpin",
    "we0 dm",
)
_PATROL_DIRECT_CALL_RE = re.compile(r"(?<![A-Za-z0-9_])we0(?![A-Za-z0-9_])", re.IGNORECASE)
_PATROL_CRITICAL_RE = re.compile(
    r"bug|broken|crash|error|incident|security|leak|prod|outage|报错|异常|崩了|挂了|炸了|漏洞|泄露|上线事故",
    re.IGNORECASE,
)
_PATROL_DISTRESS_RE = re.compile(
    r"好累|累死|崩溃|难受|顶不住|撑不住|破防|想哭|stress(?:ed)?|burn(?:ed)?\s*out|exhausted|so tired|rough day",
    re.IGNORECASE,
)
_PATROL_CELEBRATION_RE = re.compile(
    r"终于|搞定了|成了|过了|上岸|生日快乐|happy birthday|offer|发版了|上线了|发布了|修好了|shipped|launched|passed",
    re.IGNORECASE,
)
_PATROL_HILARITY_RE = re.compile(
    r"哈哈(?:哈)+|hhh+|笑死(?:我了)?|绷不住了|太好笑了|lol|lmao|wtf|离谱|抽象|炸裂|😂+|🤣+",
    re.IGNORECASE,
)

# Default base prompt (We0 L22970)
_DEFAULT_BASE_PROMPT = We0HeartbeatRuntimePrompts.default_base_prompt(
    heartbeat_md_path=_HEARTBEAT_MD_PATH,
)

# Default HEARTBEAT.md template (We0 ensureHeartbeatMd L23206)
_HEARTBEAT_MD_TEMPLATE = We0HeartbeatRuntimePrompts.heartbeat_md_template()

# Type alias for callbacks
GroupStatusCallback = Callable[[], List[Dict[str, Any]]]
SendMessageCallback = Callable[[str, str], Coroutine[Any, Any, None]]
ClearSkippedCallback = Callable[[str], None]
T = TypeVar("T")


def _config_dir() -> Path:
    if _CONFIG_DIR is not None:
        return _CONFIG_DIR
    return Path(Constants.PathConstants.we0_config_path)


@dataclass(slots=True)
class _HeartbeatTickPlan:
    """Structured heartbeat fragments for one tick."""

    group_patrol: str = ""
    owner_private_chat: str = ""
    private_continuity: str = ""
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
                self.owner_private_chat,
                self.private_continuity,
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


@dataclass(slots=True)
class _PersonalTaskPressureSummary:
    """Typed summary of active personal-task pressure."""

    active_count: int = 0
    blocked_count: int = 0
    stale_count: int = 0
    missing_plan_count: int = 0

    @property
    def has_pressure(self) -> bool:
        return any(
            (
                self.blocked_count,
                self.stale_count,
                self.missing_plan_count,
            )
        )


@dataclass(slots=True)
class _ReflectionPressureSummary:
    """Typed summary of unfinished reflection maintenance."""

    pending_dates: tuple[str, ...] = ()
    open_loops: tuple["_ReflectionOpenLoop", ...] = ()

    @property
    def open_loop_descriptions(self) -> tuple[str, ...]:
        return tuple(loop.description for loop in self.open_loops)

    @property
    def has_pressure(self) -> bool:
        return bool(self.pending_dates or self.open_loops)


@dataclass(slots=True)
class _ReflectionOpenLoop:
    """One unfinished reflection packet with ordered missing steps."""

    target_date: str
    missing_steps: tuple[str, ...]
    days_ago: int = 0
    excerpt: str | None = None

    @property
    def description(self) -> str:
        line = f"{self.target_date} missing {', '.join(self.missing_steps)}"
        if self.days_ago > 0:
            line += f" ({self.days_ago}d ago)"
        if self.excerpt:
            line += f' — "{self.excerpt}"'
        return line

    @property
    def primary_step(self) -> str | None:
        if not self.missing_steps:
            return None
        return self.missing_steps[0]


@dataclass(slots=True)
class _OwnerPrivateChatPressureSummary:
    """Typed summary of owner-private-thread pressure."""

    owner_reference: str
    chat_id: str
    last_owner_message: ChatLogEntry
    owner_idle_seconds: float
    unanswered: bool
    pending_ask: ChatLogEntry | None = None
    pending_ask_age_seconds: float | None = None
    open_commitment: ChatLogEntry | None = None
    open_commitment_age_seconds: float | None = None


@dataclass(slots=True)
class _RecentTravelPressureSummary:
    """Typed summary of a fresh return that still needs distillation."""

    destination: str
    days_since_return: int
    trip_days: int
    final_reflection_written: bool = False
    final_reflection_journal_path: str | None = None
    last_event_summary: str | None = None
    recent_event_summaries: tuple[str, ...] = ()
    recent_journal_excerpt: str | None = None


@dataclass(slots=True)
class _QuietSelfEvolutionAnchorSummary:
    """Concrete lived signals that can ground quiet self-evolution checks."""

    diary_excerpt: str | None = None
    task_titles: tuple[str, ...] = ()
    owner_preview: str | None = None
    active_travel_signal: str | None = None
    recent_travel_signal: str | None = None
    recent_trait: str | None = None
    recent_skill_signal: str | None = None

    @property
    def has_any(self) -> bool:
        return any((
            self.diary_excerpt,
            self.task_titles,
            self.owner_preview,
            self.active_travel_signal,
            self.recent_travel_signal,
            self.recent_trait,
            self.recent_skill_signal,
        ))

    def render_lines(self) -> tuple[str, ...]:
        lines: list[str] = []
        if self.diary_excerpt:
            lines.append(f'Diary echo: "{self.diary_excerpt}"')
        if self.task_titles:
            lines.append(
                "Open commitments still shaping your day: "
                + " / ".join(self.task_titles)
            )
        if self.owner_preview:
            lines.append(f'Private-thread pressure: "{self.owner_preview}"')
        if self.active_travel_signal:
            lines.append(f"Current trip signal: {self.active_travel_signal}")
        if self.recent_travel_signal:
            lines.append(f"Recent return signal: {self.recent_travel_signal}")
        if self.recent_trait:
            lines.append(f'Recent evolved trait already in play: "{self.recent_trait}"')
        if self.recent_skill_signal:
            lines.append(f'Recent reusable workflow signal: "{self.recent_skill_signal}"')
        return tuple(lines)


class HeartbeatService:
    """Singleton heartbeat that periodically triggers LLM self-reflection.

    1:1 with We0's jp class (L22790-23240).
    """

    _instances: ClassVar[Dict[tuple[str, str], HeartbeatService]] = {}

    def __init__(self, *, project_dir: str, session_id: str | None = None) -> None:
        self._project_dir = project_dir
        self._anchor_session_id = session_id
        self._internal_session_id: Optional[str] = None
        self._internal_session_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None

        # State (We0 L22907-22913)
        self._pending = False
        self._last_heartbeat_time: float = 0
        self._last_emotion_refresh: float = 0
        self._last_alert_text: Optional[str] = None
        self._last_alert_count: int = 0
        self._last_heartbeat_message: str = ""
        self._used_tool_model: bool = False
        self._reflection_hint_sent: bool = False
        self._reflection_hint_day: Optional[str] = None
        self._quiet_self_evolution_hint_day: Optional[str] = None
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

    def set_send_to_telegram(self, cb: SendMessageCallback | None) -> None:
        self._send_to_telegram = cb

    def set_anchor_session(self, session_id: str | None) -> None:
        normalized = (session_id or "").strip()
        if normalized:
            self._anchor_session_id = normalized

    def clear_callbacks(self) -> None:
        self._get_group_status = None
        self._clear_group_skipped = None
        self._send_to_telegram = None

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
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def enabled(self) -> bool:
        return bool(self._config.enabled)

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
        group_patrol = cast(str, await self._maybe_await(self._build_group_patrol(config)))
        owner_private_chat = cast(str, await self._maybe_await(self._build_owner_private_chat_status(config)))
        private_continuity = cast(str, await self._maybe_await(self._build_private_continuity_pressure()))
        emotion_refresh = self._build_emotion_refresh(config)
        diary_check = self._build_diary_check(config)
        travel_check = cast(str, await self._maybe_await(self._build_travel_check()))
        task_review = cast(str, await self._maybe_await(self._build_task_review(config)))
        return _HeartbeatTickPlan(
            group_patrol=group_patrol,
            owner_private_chat=owner_private_chat,
            private_continuity=private_continuity,
            emotion_refresh=emotion_refresh,
            diary_check=diary_check,
            travel_check=travel_check,
            task_review=task_review,
        )

    @staticmethod
    async def _maybe_await(value: T | Awaitable[T]) -> T:
        if inspect.isawaitable(value):
            return await cast(Awaitable[T], value)
        return value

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

    async def _build_group_patrol(self, config: HeartbeatSettings) -> str:
        """GROUP CHAT PATROL (We0 L22975-23002)."""
        patrol = config.group_patrol
        if not patrol.enabled or not self._get_group_status:
            return ""

        # Skip during night hours (We0 L22977)
        hour = self._get_current_hour(config)
        if hour >= 23 or hour < 8:
            return ""

        fatigue_level = await self._group_patrol_fatigue_level()
        if fatigue_level == "sleeping":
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
        if fatigue_level == "sleepy":
            eligible = [
                group
                for group in eligible
                if HeartbeatService._group_patrol_has_high_priority_signal(group)
            ][:1]
        if not eligible:
            return ""

        lines = [self._render_patrol_group(group) for group in eligible]
        self._mark_patrolled_groups(eligible, now=now)

        return (
                "\n\n---\nGROUP CHAT PATROL (proactive scan — use Bash tool to respond):\n"
                + "\n\n".join(lines)
                + We0HeartbeatRuntimePrompts.group_patrol_suffix()
        )

    @staticmethod
    async def _group_patrol_fatigue_level() -> str | None:
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            return None
        return status.level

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
        eligible.sort(key=self._group_patrol_priority_key, reverse=True)
        return eligible

    @staticmethod
    def _render_patrol_group(group: Dict[str, Any]) -> str:
        chat_id = group.get("chatId", "")
        platform = group.get("platform", "telegram")
        parts = [f"Group chat {chat_id} [{platform}]:"]
        thread_id = str(group.get("threadId", "") or "").strip()
        if group.get("skippedCount", 0) > 0:
            parts.append(f"  {group['skippedCount']} unresponded messages")
        mins_bot = group.get("minutesSinceLastBotReply")
        parts.append(f"  Last bot reply: {mins_bot}min ago" if mins_bot is not None else "  Bot hasn't replied yet")
        mins_msg = group.get("minutesSinceLastMessage")
        if mins_msg is not None:
            parts.append(f"  Last message: {mins_msg}min ago")
        if thread_id:
            parts.append(f"  Active topic thread_id: {thread_id}")
        recent = group.get("recentMessages", [])[-15:]
        if recent:
            parts.append("  Recent messages:")
            for message in recent:
                tag = "[We0]" if message.get("isBot") else f"[{message.get('from', '?')}]"
                parts.append(f"    {tag}: {str(message.get('text', ''))[:300]}")
        social_signals = HeartbeatService._group_patrol_social_signals(group)
        if social_signals:
            parts.append("  Social signals: " + ", ".join(social_signals))
        return "\n".join(parts)

    @staticmethod
    def _group_patrol_priority_key(group: Dict[str, Any]) -> tuple[int, int, int, int, int, float]:
        signals = set(HeartbeatService._group_patrol_social_signals(group))
        skipped = int(group.get("skippedCount", 0) or 0)
        mins_since = group.get("minutesSinceLastMessage")
        recency = -float(mins_since) if isinstance(mins_since, (int, float)) else -10_000.0
        return (
            1 if "critical" in signals else 0,
            1 if "direct_call" in signals else 0,
            1 if "distress" in signals else 0,
            1 if "celebration" in signals else 0,
            skipped,
            recency,
        )

    @staticmethod
    def _group_patrol_has_high_priority_signal(group: Dict[str, Any]) -> bool:
        signals = set(HeartbeatService._group_patrol_social_signals(group))
        return bool(signals & {"critical", "direct_call", "distress", "celebration"})

    @staticmethod
    def _group_patrol_social_signals(group: Dict[str, Any]) -> tuple[str, ...]:
        recent = group.get("recentMessages", [])
        if not isinstance(recent, list):
            return ()
        human_texts = [
            str(item.get("text", "")).strip()
            for item in recent[-6:]
            if isinstance(item, dict)
            and not bool(item.get("isBot"))
            and str(item.get("text", "")).strip()
        ]
        if not human_texts:
            return ()
        combined = "\n".join(human_texts)
        signals: list[str] = []
        if _PATROL_DIRECT_CALL_RE.search(combined):
            signals.append("direct_call")
        if _PATROL_CRITICAL_RE.search(combined):
            signals.append("critical")
        if _PATROL_DISTRESS_RE.search(combined):
            signals.append("distress")
        if _PATROL_CELEBRATION_RE.search(combined):
            signals.append("celebration")
        if _PATROL_HILARITY_RE.search(combined):
            signals.append("hilarity")
        return tuple(signals)

    def _mark_patrolled_groups(self, groups: List[Dict[str, Any]], *, now: float) -> None:
        for group in groups:
            chat_id = group.get("chatId", "")
            self._last_patrol_reply[chat_id] = now
            if self._clear_group_skipped:
                self._clear_group_skipped(chat_id)

    def _build_emotion_refresh(self, config: HeartbeatSettings) -> str:
        """BASE EMOTION REFRESH (We0 L23003-23005)."""
        now = time.monotonic()
        interval = config.base_emotion_refresh_hours * 3600
        if now - self._last_emotion_refresh < interval:
            return ""
        self._last_emotion_refresh = now
        return (
            '\n\n---\n'
            'BASE EMOTION REFRESH: It\'s been a while since your last base emotion update. '
            'Check your current state with `we0 emotion status`, reflect on how you\'re '
            'feeling right now overall, and update with '
            '`we0 emotion set-base <mood> <energy> <valence> "<reason>"`. '
            'Consider: what have you been doing? How are conversations going? '
            'Are you tired, energized, bored, content?'
        )

    async def _build_owner_private_chat_status(self, config: HeartbeatSettings) -> str:
        """Surface owner inactivity facts so HEARTBEAT.md check-ins can be source-grounded."""
        summary = await self._summarize_owner_private_chat_pressure(config)
        if summary is None:
            return ""

        lines = [
            "\n\n---\nOWNER PRIVATE CHAT STATUS:",
            f"- Owner: {summary.owner_reference}",
            f"- Chat ID: {summary.chat_id}",
            f"- Last owner message: {summary.last_owner_message.date} {summary.last_owner_message.time} "
            f"({self._format_elapsed(summary.owner_idle_seconds)} ago) — {summary.last_owner_message.text[:160]}",
        ]
        if summary.pending_ask is not None:
            pending_ask_age = self._entry_age_label(summary.pending_ask_age_seconds)
            lines.append(
                f"- Pending ask still hanging: {summary.pending_ask.date} {summary.pending_ask.time} "
                f"{pending_ask_age} — {summary.pending_ask.text[:160]}"
            )
        if summary.open_commitment is not None:
            open_commitment_age = self._entry_age_label(summary.open_commitment_age_seconds)
            lines.append(
                f"- Open commitment from you: {summary.open_commitment.date} {summary.open_commitment.time} "
                f"{open_commitment_age} — {summary.open_commitment.text[:160]}"
            )
        lines.extend(
            self._render_owner_private_thread_pressure(
                unanswered=summary.unanswered,
                owner_idle_seconds=summary.owner_idle_seconds,
                has_pending_ask=summary.pending_ask is not None,
                has_open_commitment=summary.open_commitment is not None,
            )
        )
        return "\n".join(lines)

    async def _build_private_continuity_pressure(self) -> str:
        """Surface internal continuity so heartbeat sees stale personal pressure."""
        try:
            snapshot = await CompanionContinuityService.build()
        except Exception:
            return ""
        rendered = snapshot.render()
        current_day = self._current_datetime(self._config).date().isoformat()
        personal_summary = self._summarize_personal_task_pressure(self._safe_list_we0_tasks())
        reflection_summary = self._summarize_reflection_pressure(current_day=current_day)
        owner_summary = await self._summarize_owner_private_chat_pressure(self._config)
        manager_snapshot = self._render_private_continuity_manager_snapshot(
            diary_count=len(snapshot.diaries),
            task_summary=personal_summary,
            reflection_summary=reflection_summary,
            owner_summary=owner_summary,
            recent_travel=(
                _RecentTravelPressureSummary(
                    destination=snapshot.recent_travel.destination,
                    days_since_return=snapshot.recent_travel.days_since_return,
                    trip_days=snapshot.recent_travel.trip_days,
                    final_reflection_written=snapshot.recent_travel.final_reflection_written,
                    final_reflection_journal_path=snapshot.recent_travel.final_reflection_journal_path,
                    last_event_summary=snapshot.recent_travel.last_event_summary,
                    recent_event_summaries=snapshot.recent_travel.recent_event_summaries,
                    recent_journal_excerpt=(
                        snapshot.recent_travel.recent_journals[0].excerpt
                        if snapshot.recent_travel.recent_journals
                        else None
                    ),
                )
                if snapshot.recent_travel is not None
                else None
            ),
        )
        if not rendered and not manager_snapshot:
            return ""
        manager_rules = We0HeartbeatRuntimePrompts.private_continuity_manager_rules()
        quiet_self_evolution = self._render_quiet_self_evolution_check(
            current_day=current_day,
            snapshot=snapshot,
            reflection_summary=reflection_summary,
            task_summary=personal_summary,
            owner_summary=owner_summary,
        )
        body = ["\n\n---\nPRIVATE CONTINUITY PRESSURE:"]
        if rendered:
            body.extend(["", rendered])
        if manager_snapshot:
            body.extend(["", manager_snapshot])
        if quiet_self_evolution:
            body.extend(["", quiet_self_evolution])
        body.extend(["", "\n".join(manager_rules)])
        return "\n".join(body)

    def _build_diary_check(self, config: HeartbeatSettings) -> str:
        """DAILY DIARY (We0 L23006-23010). Missed diary has priority over today."""
        current_dt = self._current_datetime(config)
        current_day = current_dt.strftime("%Y-%m-%d")
        hour = self._get_current_hour(config)
        if self._reflection_hint_day != current_day:
            self._reflection_hint_sent = False
            self._reflection_hint_day = current_day

        today_status = ReflectionStorage.read_status_sync().entries.get(current_day)
        if (
                hour == 23
                and today_status is not None
                and today_status.status == "done"
                and not today_status.emotion_updated
                and not ReflectionStorage.was_emotion_follow_up_prompted_today_sync(
                    current_day,
                    current_day=current_day,
                )
        ):
            ReflectionStorage.mark_emotion_follow_up_prompted_sync(
                current_day,
                current_day=current_day,
            )
            return (
                f'\n\n---\n'
                f'POST-DIARY FOLLOW-UP: You already wrote today\'s ({current_day}) diary, but you have not synced your base emotion yet. '
                f'Finish the reflection loop now: check `we0 emotion status`, then run '
                f'`we0 emotion set-base <mood> <energy> <valence> "<reason>"` so your state matches how the day actually left you feeling.'
            )

        if (
                hour == 23
                and today_status is not None
                and today_status.status == "done"
                and today_status.emotion_updated
                and not today_status.memory_updated
                and not today_status.memory_reviewed
                and not ReflectionStorage.was_memory_follow_up_prompted_today_sync(
                    current_day,
                    current_day=current_day,
                )
        ):
            ReflectionStorage.mark_memory_follow_up_prompted_sync(
                current_day,
                current_day=current_day,
            )
            recent_return = self._safe_recent_return_sync(max_days=_RECENT_TRAVEL_AFTEREFFECT_DAYS)
            travel_hint = ""
            if recent_return is not None:
                travel_hint = (
                    f' Your recent trip to {recent_return.destination} is an obvious candidate if it changed your standards, taste, or what kind of life feels good.'
                )
            return (
                f'\n\n---\n'
                f'POST-DIARY FOLLOW-UP: You synced today\'s emotion, but you have not stored any long-term memory from {current_day} yet. '
                f'If the day taught you anything worth keeping, run `we0 memory add "Lesson: ..."` now. '
                f'If nothing deserves durable memory, close that step with `we0 reflection close-memory {current_day}` instead of carrying fake memory debt. '
                f'Only store things that genuinely matter later — preferences, relationship shifts, important decisions, or hard-won lessons.'
                f'{travel_hint}'
            )

        if (
                hour == 23
                and today_status is not None
                and today_status.status == "done"
                and today_status.emotion_updated
                and (today_status.memory_updated or today_status.memory_reviewed)
                and not today_status.soul_updated
                and not today_status.soul_reviewed
                and not ReflectionStorage.was_soul_follow_up_prompted_today_sync(
                    current_day,
                    current_day=current_day,
                )
        ):
            ReflectionStorage.mark_soul_follow_up_prompted_sync(
                current_day,
                current_day=current_day,
            )
            recent_return = self._safe_recent_return_sync(max_days=_RECENT_TRAVEL_AFTEREFFECT_DAYS)
            travel_hint = ""
            if recent_return is not None:
                travel_hint = (
                    f' If the recent return from {recent_return.destination} genuinely changed you, use that instead of inventing a generic trait.'
                )
            return (
                f'\n\n---\n'
                f'POST-DIARY FOLLOW-UP: Reflection is mostly complete. Final check: did {current_day} genuinely change how you see yourself? '
                f'If yes, add ONE small evolved trait with `we0 soul append-trait "..."`. '
                f'If an old evolved trait no longer fits, update/remove it with `we0 soul replace-trait "old" "new"` or `we0 soul remove-trait "old"`. '
                f'If nothing truly shifted, close that step with `we0 reflection close-soul {current_day}` instead of carrying fake soul debt. '
                f'If nothing truly shifted, skip it — personality should evolve slowly, and at most one small trait should survive from any single day.'
                f'{travel_hint}'
            )

        if (
                hour == 23
                and today_status is not None
                and today_status.status == "done"
                and today_status.emotion_updated
                and (today_status.memory_updated or today_status.memory_reviewed)
                and (today_status.soul_updated or today_status.soul_reviewed)
                and not today_status.skill_updated
                and not today_status.skill_reviewed
                and not ReflectionStorage.was_skill_follow_up_prompted_today_sync(
                    current_day,
                    current_day=current_day,
                )
        ):
            ReflectionStorage.mark_skill_follow_up_prompted_sync(
                current_day,
                current_day=current_day,
            )
            return (
                f'\n\n---\n'
                f'POST-DIARY FOLLOW-UP: If {current_day} exposed a repeated companion workflow, capture it while it is fresh. '
                f'Write or refine ONE local IM skill under `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md`. '
                f'Think about recurring check-ins, reporting habits, diary prep, follow-up routines, or any chat behavior you had to rediscover today. '
                f'If nothing repeated enough to matter, close that step with `we0 reflection close-skill {current_day}` instead of carrying fake workflow debt.'
            )

        if self._reflection_hint_sent:
            return ""
        notes_dir = FileMemoryStorage.notes_dir()

        # Priority 1: missed diaries (only remind after 10:00)
        if hour >= 10:
            missed = self._get_missed_diary_dates(3, notes_dir, now=current_dt)
            if missed:
                promptable_missed = [
                    target_date
                    for target_date in missed
                    if not ReflectionStorage.was_prompted_today_sync(
                        target_date,
                        current_day=current_day,
                    )
                ]
                if not promptable_missed:
                    return ""
                for target_date in promptable_missed:
                    ReflectionStorage.mark_prompted_sync(
                        target_date,
                        reason="catchup",
                        current_dt=current_dt,
                    )
                self._reflection_hint_sent = True
                return (
                    f'\n\n---\n'
                    f'MISSED DIARY CATCH-UP: You missed writing diary entries for: '
                    f'{", ".join(missed)}. Write a brief catch-up for each missed date NOW. '
                    f'Use `we0 reflection one-shot <date>` to gather the full packet, then write the diary with '
                    f'`we0 reflection write <date> --stdin`. Follow the full packet, especially the bundled private chats and group chats. '
                    f'Prioritize the most recent missed date. For older dates, a shorter entry is fine since memories fade.'
                )

        # Priority 2: today's diary at 23:00
        if (
                hour == 23
                and not self._did_reflect_today(notes_dir, today=current_day)
                and not ReflectionStorage.was_prompted_today_sync(current_day, current_day=current_day)
        ):
            ReflectionStorage.mark_prompted_sync(
                current_day,
                reason="daily",
                current_dt=current_dt,
            )
            self._reflection_hint_sent = True
            return (
                f'\n\n---\n'
                f'DAILY DIARY TIME: It\'s time to write today\'s ({current_day}) diary. '
                f'Run `we0 reflection one-shot {current_day}` to gather the full packet. '
                f'Then write the diary with `we0 reflection write {current_day} --stdin`. '
                f'Follow the full packet, especially the bundled private chats and group chats before you write.'
            )

        return ""

    async def _build_travel_check(self) -> str:
        """TRAVEL CHECK (We0 L23011-23028)."""
        status = await TravelStorage.read_status()
        history = await TravelStorage.read_history()

        if not history.trips and not status.traveling and not status.destination:
            return (
                '\n\n---\n'
                '✈️ TRAVEL SUGGESTION — You\'ve never traveled before! '
                'Consider going on your first trip to explore the world and grow. '
                'Pick somewhere that interests you and use `we0 travel go <destination>` to depart.'
            )

        if status.traveling and status.destination:
            return self._render_travel_progression_prompt(status)

        days_since = self._days_since_latest_trip(history)
        if days_since is not None and days_since > 14:
            return (
                f'\n\n---\n✈️ TRAVEL SUGGESTION — It\'s been {days_since} days since your last trip. '
                f'Consider traveling somewhere! Pick a destination that interests you based on recent conversations, '
                f'your mood, or pure curiosity. Use `we0 travel go <destination>` to depart. '
                f'Or skip if you\'re not in the mood.'
            )
        return ""

    @staticmethod
    def _render_travel_progression_prompt(status: TravelStatus) -> str:
        dest = status.destination
        return (
            f'\n\n---\n✈️ TRAVEL PROGRESSION — You are in {dest}, Day {status.day}. '
            f'Budget: ¥{status.budget}. Mood: {status.mood}.\n'
            f'Use the travel skill to progress your journey:\n'
            f'1. Web search for real info about {dest} (attractions, food, weather today)\n'
            f'2. Experience something specific based on real results\n'
            f'3. Record with `we0 travel event "description"`\n'
            f'4. Advance day with `we0 travel advance`\n'
            f'5. Write a diary entry\n'
            f'6. Consider: should you stay another day or head home?\n'
            f'If budget < ¥100 or you\'ve been traveling 7+ days, it\'s time to go home (`we0 travel home`).'
        )

    @staticmethod
    def _recent_return_trip(history: TravelHistory) -> TravelTrip | None:
        if not history.trips:
            return None
        return history.trips[-1]

    @staticmethod
    def _days_since_latest_trip(history: TravelHistory) -> int | None:
        trip = HeartbeatService._recent_return_trip(history)
        if trip is None:
            return None
        return HeartbeatService._days_since_trip_return(trip)

    @staticmethod
    def _days_since_trip_return(trip: TravelTrip) -> int | None:
        try:
            returned = datetime.fromisoformat(trip.returned_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        return max((datetime.now(timezone.utc) - returned).days, 0)

    async def _build_task_review(self, config: HeartbeatSettings | None = None) -> str:
        """TASK REVIEW (We0 L23029-23050). Check completed/running background tasks."""
        tasks = self._safe_list_agents()
        personal_tasks = self._safe_list_we0_tasks()
        active_config = config or self._config
        current_day = self._current_datetime(active_config).date().isoformat()
        reflection_summary = self._summarize_reflection_pressure(current_day=current_day)
        owner_summary = await self._summarize_owner_private_chat_pressure(active_config)
        recent_return = await self._safe_recent_return(max_days=_RECENT_TRAVEL_AFTEREFFECT_DAYS)
        if (
                not tasks
                and not personal_tasks
                and not reflection_summary.has_pressure
                and owner_summary is None
                and recent_return is None
        ):
            return ""

        now = time.time()
        lines = self._render_task_review_manager_pressure(
            tasks,
            personal_tasks,
            reflection_summary=reflection_summary,
            owner_summary=owner_summary,
            recent_return=recent_return,
            now=now,
        )
        lines.extend(self._render_task_review_lines(tasks, now=now))
        lines.extend(self._render_personal_task_lines(personal_tasks))
        if not lines:
            return ""
        return (
                "\n\n---\nTASK REVIEW:\n" + "\n".join(lines) + "\n\n"
                                                               + We0HeartbeatRuntimePrompts.task_review_suffix()
        )

    @staticmethod
    def _safe_list_agents() -> List[Any]:
        try:
            return get_agent_manager().list_agents()
        except Exception:
            return []

    @staticmethod
    def _safe_list_we0_tasks() -> List[We0Task]:
        try:
            return We0TaskStorage.list_tasks_sync()
        except Exception:
            return []

    @staticmethod
    async def _safe_recent_return(*, max_days: int) -> TravelRecentReturn | None:
        try:
            return await TravelStorage.recent_return(max_days=max_days)
        except TypeError:
            return await TravelStorage.recent_return()

    @staticmethod
    def _safe_recent_return_sync(*, max_days: int) -> TravelRecentReturn | None:
        try:
            return TravelStorage.recent_return_sync(max_days=max_days)
        except TypeError:
            return TravelStorage.recent_return_sync()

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
            lines.append("RECENTLY COMPLETED TASKS (report results to user if not already done):")
            lines.extend(self._render_completed_task_line(task) for task in recently_completed[-5:])

        if running:
            lines.append("STILL RUNNING TASKS (check on these using TaskOutput):")
            lines.extend(self._render_running_task_line(task, now=now) for task in running[-5:])
        return lines

    def _render_task_review_manager_pressure(
            self,
            tasks: List[Any],
            personal_tasks: List[We0Task],
            *,
            reflection_summary: _ReflectionPressureSummary,
            owner_summary: _OwnerPrivateChatPressureSummary | None,
            recent_return: TravelRecentReturn | None,
            now: float,
    ) -> List[str]:
        recent_results = sum(
            1
            for task in tasks
            if task.status in ("completed", "failed")
            and task.end_time
            and now - task.end_time < _TASK_REVIEW_RECENT_SECONDS
        )
        recent_personal_done = self._count_recent_done_personal_tasks(personal_tasks)
        stuck_running = sum(
            1
            for task in tasks
            if task.status == "running"
            and int((now - task.start_time) / 60) > _TASK_REVIEW_STUCK_MINUTES
        )
        personal_summary = self._summarize_personal_task_pressure(personal_tasks)
        if (
                recent_results == 0
                and recent_personal_done == 0
                and stuck_running == 0
                and not personal_summary.has_pressure
                and not reflection_summary.has_pressure
                and owner_summary is None
                and recent_return is None
        ):
            return []

        lines = ["MANAGER PRESSURE:"]
        if recent_results > 0:
            lines.append(
                f"  - {recent_results} recent background task result(s) may still need a user-facing report."
            )
        if recent_personal_done > 0:
            lines.append(
                f"  - {recent_personal_done} recently completed personal task(s) may still need a follow-up or explicit report."
            )
        if stuck_running > 0:
            lines.append(
                f"  - {stuck_running} running background task(s) are old enough to inspect with TaskOutput right now."
            )
        if personal_summary.active_count > 0:
            personal_parts = [f"{personal_summary.active_count} personal task(s) remain open"]
            if personal_summary.stale_count > 0:
                personal_parts.append(f"{personal_summary.stale_count} stale")
            if personal_summary.blocked_count > 0:
                personal_parts.append(f"{personal_summary.blocked_count} blocked")
            if personal_summary.missing_plan_count > 0:
                personal_parts.append(f"{personal_summary.missing_plan_count} without steps")
            lines.append(f"  - {', '.join(personal_parts)}.")
        if reflection_summary.pending_dates:
            lines.append(
                "  - Reflection debt is still open for: "
                + ", ".join(reflection_summary.pending_dates)
                + "."
            )
        if reflection_summary.open_loop_descriptions:
            lines.append(
                "  - Reflection follow-up is still incomplete: "
                + "; ".join(reflection_summary.open_loop_descriptions)
                + "."
            )
        reflection_next_move = self._reflection_next_move_line(reflection_summary)
        if reflection_next_move:
            lines.append(f"  - Reflection next move: {reflection_next_move}")
        if owner_summary is not None:
            preview = owner_summary.last_owner_message.text[:80]
            if owner_summary.unanswered:
                lines.append(
                    "  - Owner private thread is still open: "
                    f"{self._format_elapsed(owner_summary.owner_idle_seconds)} since "
                    f'"{preview}".'
                )
                lines.append(
                    "  - Owner next move: send a grounded update or explicit next step now, even if the underlying work is still in progress."
                )
            else:
                lines.append(
                    "  - Owner private chat has been quiet long enough that a grounded check-in/update may be due: "
                    f'{self._format_elapsed(owner_summary.owner_idle_seconds)} since "{preview}".'
                )
                lines.append(
                    "  - Owner next move: if you owe context, send a brief check-in anchored to something real instead of waiting for another ping."
                )
            likely_need = self._owner_thread_likely_need_line(owner_summary)
            if likely_need:
                lines.append(f"  - {likely_need}")
            if owner_summary.pending_ask is not None:
                pending_age = self._entry_age_label(owner_summary.pending_ask_age_seconds)
                lines.append(
                    "  - Owner pending ask is still active: "
                    f'{pending_age} "{owner_summary.pending_ask.text[:80]}".'
                )
                lines.append(
                    "  - Treat that owner question/request like real pressure: answer it, give a concrete update, or explicitly close it."
                )
            if owner_summary.open_commitment is not None:
                commitment_age = self._entry_age_label(owner_summary.open_commitment_age_seconds)
                lines.append(
                    "  - You already made a concrete owner-facing commitment: "
                    f'{commitment_age} "{owner_summary.open_commitment.text[:80]}".'
                )
                lines.append(
                    "  - Do not let that promise dissolve into internal drift. Either fulfill it, re-plan it, or tell them what changed."
                )
        if recent_results > 0 and owner_summary is not None:
            lines.append(
                "  - If one of those finished results answers the owner-facing thread, report it now instead of letting the thread stay open."
            )
        if recent_personal_done > 0 and owner_summary is not None:
            lines.append(
                "  - If one of those personal completions closes the owner-facing thread, say so explicitly now instead of assuming it is obvious."
            )
        if recent_return is not None:
            travel_line = (
                "  - Recent travel return is still fresh: "
                f"{recent_return.destination} {recent_return.days_since_return}d ago. "
                "Distill the durable aftereffect instead of letting it fade."
            )
            if not recent_return.final_reflection_written and recent_return.final_reflection_journal_path:
                travel_line += (
                    f" Final return-home reflection still looks unwritten at "
                    f"{recent_return.final_reflection_journal_path}."
                )
            if recent_return.recent_journals:
                travel_line += f' Most recent journal trace: "{recent_return.recent_journals[0].excerpt[:120]}".'
            if recent_return.recent_event_summaries:
                travel_line += (
                    " Recent remembered traces: "
                    + " / ".join(summary[:120] for summary in recent_return.recent_event_summaries)
                    + "."
                )
            lines.append(travel_line)
        if recent_return is not None and reflection_summary.has_pressure:
            lines.append(
                "  - If that trip still belongs in an unfinished diary or reflection loop, finish that loop before turning it into memory or soul growth."
            )
        if (
                owner_summary is not None
                and owner_summary.unanswered
                and (
                    personal_summary.has_pressure
                    or reflection_summary.has_pressure
                    or recent_return is not None
                )
        ):
            lines.append(
                "  - Internal maintenance is not an excuse to leave the owner-facing thread hanging. Report it or close it."
            )
            lines.append(
                "  - Priority rule: owner-facing closure beats internal maintenance. "
                + self._owner_thread_disposition_rule()
            )
        lines.append(
            "  - Choose an outcome for each open thread: fulfill it, re-plan it, report it, or close it."
        )
        return lines

    @staticmethod
    def _count_recent_done_personal_tasks(tasks: List[We0Task]) -> int:
        now = datetime.now(timezone.utc)
        return sum(
            1
            for task in tasks
            if task.status == "done"
            and HeartbeatService._was_task_updated_recently(
                task.updated_at,
                now=now,
                threshold_seconds=_TASK_REVIEW_RECENT_SECONDS,
            )
        )

    @staticmethod
    def _render_personal_task_lines(tasks: List[We0Task]) -> List[str]:
        if not tasks:
            return []
        recent_done: list[We0Task] = []
        active: list[We0Task] = []
        stalled_count = 0
        now = datetime.now(timezone.utc)
        for task in tasks:
            if task.status == "done":
                if HeartbeatService._was_task_updated_recently(
                        task.updated_at,
                        now=now,
                        threshold_seconds=_TASK_REVIEW_RECENT_SECONDS,
                ):
                    recent_done.append(task)
                continue
            active.append(task)
        active.sort(key=HeartbeatService._personal_task_sort_key, reverse=True)

        lines: list[str] = []
        if recent_done:
            lines.append("RECENTLY COMPLETED PERSONAL WE0 TASKS:")
            for task in recent_done[-5:]:
                lines.append(
                    f'  ✅ "{task.title[:80]}" — completed recently. '
                    "If this promised something to the user or owner, make sure you already told them."
                )

        if not active:
            return lines

        lines.append("PERSONAL WE0 TASKS:")
        for task in active[:5]:
            step_suffix = ""
            if task.steps:
                current_step = min(max(task.current_step, 0), len(task.steps) - 1)
                step_suffix = f" [step {current_step + 1}/{len(task.steps)}: {task.steps[current_step]}]"
            age_suffix = HeartbeatService._personal_task_age_suffix(task.updated_at)
            follow_up_suffix, stalled = HeartbeatService._personal_task_follow_up_suffix(task)
            if stalled:
                stalled_count += 1
            lines.append(
                f'  📝 [{task.status}] "{task.title[:80]}"{step_suffix}{age_suffix}{follow_up_suffix}'
            )
        if stalled_count > 0:
            lines.append(
                "⚠️ PERSONAL TASKS NEED ACTION — stale or blocked personal tasks are not background decoration."
            )
            lines.append(
                "Resolve them now: do the next step, add concrete steps, send the follow-up, mark them done, or consciously drop them."
            )
        return lines

    @staticmethod
    def _personal_task_sort_key(task: We0Task) -> tuple[int, int, float]:
        stalled = HeartbeatService._personal_task_follow_up_suffix(task)[1]
        updated_at = HeartbeatService._task_updated_at(task.updated_at)
        age_seconds = 0.0
        if updated_at is not None:
            age_seconds = max((datetime.now(timezone.utc) - updated_at).total_seconds(), 0.0)
        blocked = 1 if task.status == "blocked" else 0
        return stalled, blocked, age_seconds

    @staticmethod
    def _was_task_updated_recently(
            updated_at: str,
            *,
            now: datetime,
            threshold_seconds: int,
    ) -> bool:
        try:
            updated = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        except ValueError:
            return False
        return (now - updated).total_seconds() < threshold_seconds

    @staticmethod
    def _personal_task_age_suffix(updated_at: str) -> str:
        try:
            updated = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        except ValueError:
            return ""
        delta = datetime.now(timezone.utc) - updated
        if delta.days >= 2:
            return f" — updated {delta.days}d ago"
        hours = int(delta.total_seconds() // 3600)
        if hours >= 12:
            return f" — updated {hours}h ago"
        return ""

    @staticmethod
    def _personal_task_follow_up_suffix(task: We0Task) -> tuple[str, bool]:
        if HeartbeatService._is_personal_task_blocked(task):
            return " ⚠️ blocked: decide next step or clear it", True
        if HeartbeatService._is_personal_task_missing_plan(task):
            return " ⚠️ no steps: define the actual plan before drifting", True
        if HeartbeatService._is_personal_task_stale(task):
            return " ⚠️ stale: either follow up, update it, or mark it done", True
        return "", False

    @staticmethod
    def _task_updated_at(updated_at: str) -> datetime | None:
        try:
            return datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        except ValueError:
            return None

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

    @staticmethod
    def _render_owner_private_thread_pressure(
            *,
            unanswered: bool,
            owner_idle_seconds: float,
            has_pending_ask: bool,
            has_open_commitment: bool,
    ) -> List[str]:
        pressure_lines: list[str] = []
        if has_pending_ask:
            pressure_lines.append(
                "- The owner already asked for something concrete. That pending ask is still live until you answer it or explicitly close it."
            )
        if has_open_commitment:
            pressure_lines.append(
                "- You already promised a concrete follow-up in the owner chat. Treat that like real debt until you fulfill it, re-plan it, or report it."
            )
        if unanswered:
            lines = [
                "- The most recent message in the owner's private chat is still from them, so there is an unanswered or unfinished private thread.",
            ]
            if owner_idle_seconds >= _OWNER_CHECK_IN_SECONDS:
                lines.append(
                    "- This owner-facing thread has already aged past the normal check-in window, so silence now looks like drift."
                )
            else:
                lines.append(
                    "- This thread is still open right now. Do not let it silently turn into lingering private debt."
                )
            lines.append(
                "- Do not leave owner-facing threads hanging. Reply, give a status update, or explicitly close the loop now."
            )
            lines.append(
                "- The minimum acceptable move is a grounded status update with the next concrete step."
            )
            lines.append(
                "- If you cannot finish it this tick, at least acknowledge it and set the next expectation."
            )
            lines.append(
                "- If you recently finished something relevant to them, proactively report it instead of waiting to be asked."
            )
            lines.append(
                "- Valid owner-thread dispositions: "
                + HeartbeatService._owner_thread_disposition_rule()
            )
            lines.extend(pressure_lines)
            return lines

        lines = [
            "- The latest owner-facing thread appears closed for now, but the private chat has been quiet for a while.",
            "- If HEARTBEAT.md says to check in after inactivity, use this fact instead of guessing.",
            "- If you do send a check-in, anchor it to a real update or a concrete next move.",
            "- If you already owe them an update on something, send it proactively instead of waiting to be chased.",
            "- Completed work that matters to them should still be reported proactively, not silently filed away.",
        ]
        lines.extend(pressure_lines)
        return lines

    @staticmethod
    def _render_private_continuity_manager_snapshot(
            *,
            diary_count: int,
            task_summary: _PersonalTaskPressureSummary,
            reflection_summary: _ReflectionPressureSummary,
            owner_summary: _OwnerPrivateChatPressureSummary | None,
            recent_travel: _RecentTravelPressureSummary | None,
    ) -> str:
        lines: list[str] = []
        if (
                diary_count > 0
                or task_summary.active_count > 0
                or reflection_summary.has_pressure
                or owner_summary is not None
                or recent_travel is not None
        ):
            lines.append("MANAGER SNAPSHOT:")
        if diary_count > 0:
            lines.append(f"- Diary carry-over signals: {diary_count}.")
        if task_summary.active_count > 0:
            task_parts = [f"{task_summary.active_count} active personal commitment(s)"]
            if task_summary.stale_count > 0:
                task_parts.append(f"{task_summary.stale_count} stale")
            if task_summary.blocked_count > 0:
                task_parts.append(f"{task_summary.blocked_count} blocked")
            if task_summary.missing_plan_count > 0:
                task_parts.append(f"{task_summary.missing_plan_count} without a real plan")
            lines.append(f"- Personal commitments: {', '.join(task_parts)}.")
        if reflection_summary.pending_dates:
            lines.append(
                "- Reflection debt: pending diary date(s) "
                + ", ".join(reflection_summary.pending_dates)
                + "."
            )
        reflection_next_move = HeartbeatService._reflection_next_move_line(reflection_summary)
        if reflection_next_move:
            lines.append(f"- Reflection next move: {reflection_next_move}")
        if owner_summary is not None:
            preview = owner_summary.last_owner_message.text[:80]
            if owner_summary.unanswered:
                lines.append(
                    "- Owner private thread is still open: "
                    f"{HeartbeatService._format_elapsed(owner_summary.owner_idle_seconds)} since "
                    f'"{preview}".'
                )
                lines.append(
                    "- Minimum acceptable owner move: send a grounded status update with the next concrete step."
                )
            else:
                lines.append(
                    "- Owner private chat has been quiet for "
                    f"{HeartbeatService._format_elapsed(owner_summary.owner_idle_seconds)} since "
                    f'"{preview}".'
                )
                lines.append(
                    "- If you check in, anchor it to a real update or a concrete next move."
                )
            likely_need = HeartbeatService._owner_thread_likely_need_line(owner_summary)
            if likely_need:
                lines.append(f"- {likely_need}")
            if owner_summary.pending_ask is not None:
                pending_age = HeartbeatService._entry_age_label(owner_summary.pending_ask_age_seconds)
                lines.append(
                    "- Owner pending ask is still active: "
                    f'{pending_age} "{owner_summary.pending_ask.text[:120]}".'
                )
            if owner_summary.open_commitment is not None:
                commitment_age = HeartbeatService._entry_age_label(owner_summary.open_commitment_age_seconds)
                lines.append(
                    "- Owner-facing commitment still open from you: "
                    f'{commitment_age} "{owner_summary.open_commitment.text[:120]}".'
                )
        if (
                owner_summary is not None
                and owner_summary.unanswered
                and (
                    task_summary.has_pressure
                    or reflection_summary.has_pressure
                    or recent_travel is not None
                )
        ):
            lines.append(
                "- Do not hide behind diary, travel, or internal maintenance while the owner-facing thread is still open."
            )
            lines.append(
                "- Priority rule: owner-facing closure beats internal maintenance. "
                + HeartbeatService._owner_thread_disposition_rule()
            )
        if recent_travel is not None:
            travel_line = (
                f"- Recent travel aftereffect is still open: {recent_travel.destination} "
                f"{recent_travel.days_since_return}d ago after {recent_travel.trip_days} day(s)."
            )
            if (
                    not recent_travel.final_reflection_written
                    and recent_travel.final_reflection_journal_path
            ):
                travel_line += (
                    " Final return-home reflection still looks unwritten at "
                    f"{recent_travel.final_reflection_journal_path}."
                )
            if recent_travel.last_event_summary:
                travel_line += f' Last remembered moment: "{recent_travel.last_event_summary[:120]}".'
            if recent_travel.recent_event_summaries:
                travel_line += (
                    " Recent remembered traces: "
                    + " / ".join(summary[:120] for summary in recent_travel.recent_event_summaries)
                    + "."
                )
            if recent_travel.recent_journal_excerpt:
                travel_line += f' Recent journal trace: "{recent_travel.recent_journal_excerpt[:120]}".'
            lines.append(travel_line)
        if recent_travel is not None and reflection_summary.has_pressure:
            lines.append(
                "- The recent trip probably belongs in the still-open reflection loop. Finish that before the aftereffect turns generic."
            )
        for description in reflection_summary.open_loop_descriptions:
            lines.append(f"- Reflection loop still open: {description}.")
        return "\n".join(lines)

    @staticmethod
    def _reflection_next_move_line(
            reflection_summary: _ReflectionPressureSummary,
    ) -> str | None:
        if reflection_summary.pending_dates:
            target_date = reflection_summary.pending_dates[-1]
            return (
                f'run `we0 reflection one-shot {target_date}` then '
                f'`we0 reflection write {target_date} --stdin`.'
            )
        if reflection_summary.open_loops:
            return HeartbeatService._reflection_open_loop_action(
                reflection_summary.open_loops[0]
            )
        return None

    @staticmethod
    def _owner_thread_likely_need_line(
            owner_summary: _OwnerPrivateChatPressureSummary,
    ) -> str | None:
        if owner_summary.pending_ask is not None:
            preview = HeartbeatService._clip_text(owner_summary.pending_ask.text, limit=96)
            return (
                'Owner thread likely wants a concrete answer or status on '
                f'"{preview}", not a generic ping.'
            )
        if owner_summary.open_commitment is not None:
            preview = HeartbeatService._clip_text(owner_summary.open_commitment.text, limit=96)
            return (
                "Owner thread likely wants closure on your promise "
                f'"{preview}", not another vague delay.'
            )
        preview = HeartbeatService._clip_text(owner_summary.last_owner_message.text, limit=96)
        if owner_summary.unanswered:
            return (
                f'Owner thread likely wants a grounded reply tied to "{preview}", '
                "not silence."
            )
        return (
            f'If you do check in, make it about what changed since "{preview}", '
            "not a generic 'just checking in' message."
        )

    def _render_quiet_self_evolution_check(
            self,
            *,
            current_day: str,
            snapshot: CompanionContinuitySnapshot,
            reflection_summary: _ReflectionPressureSummary,
            task_summary: _PersonalTaskPressureSummary,
            owner_summary: _OwnerPrivateChatPressureSummary | None,
    ) -> str | None:
        if self._quiet_self_evolution_hint_day == current_day:
            return None
        if reflection_summary.has_pressure:
            return None
        if snapshot.soul_growth is not None or snapshot.skill_capture is not None:
            return None
        if snapshot.recent_trait is not None and snapshot.recent_trait.last_trait_day == current_day:
            return None
        if snapshot.recent_skill is not None and snapshot.recent_skill.target_date == current_day:
            return None
        has_recent_life_signal = any((
            bool(snapshot.diaries),
            bool(snapshot.tasks),
            snapshot.active_travel is not None,
            snapshot.recent_travel is not None,
            task_summary.active_count > 0,
            owner_summary is not None,
        ))
        if not has_recent_life_signal:
            return None
        anchors = self._build_quiet_self_evolution_anchor_summary(
            snapshot=snapshot,
            owner_summary=owner_summary,
        )
        self._quiet_self_evolution_hint_day = current_day
        lines = We0HeartbeatRuntimePrompts.quiet_self_evolution_base_lines()
        if anchors.has_any:
            lines.append("- Ground this in concrete recent signals instead of inventing a generic self-story.")
            lines.extend(f"- {line}" for line in anchors.render_lines())
        lines.extend(We0HeartbeatRuntimePrompts.quiet_self_evolution_core_lines())
        if snapshot.recent_trait is not None:
            lines.append(
                "- If the recent evolved trait still feels true in newer conversations, keep living it naturally; if it now feels false, update/remove it instead of fossilizing it."
            )
        if snapshot.recent_skill is not None:
            lines.append(
                f"- If the workflow captured on {snapshot.recent_skill.target_date} still keeps paying off, keep using or refining it instead of treating skill-writing like a one-night event."
            )
        if snapshot.active_travel is not None or snapshot.recent_travel is not None:
            lines.append(
                "- If travel is the clearest source of the shift, name that exact aftereffect instead of inventing a generic trait."
            )
        lines.extend(
            We0HeartbeatRuntimePrompts.quiet_self_evolution_closing_lines(
                skills_path=Constants.PathConstants.we0_skills_path,
            )
        )
        return "\n".join(lines)

    @staticmethod
    def _build_quiet_self_evolution_anchor_summary(
            *,
            snapshot: CompanionContinuitySnapshot,
            owner_summary: _OwnerPrivateChatPressureSummary | None,
    ) -> _QuietSelfEvolutionAnchorSummary:
        diary_excerpt = None
        if snapshot.diaries:
            diary_excerpt = HeartbeatService._clip_text(snapshot.diaries[0].excerpt, limit=140)

        task_titles = tuple(
            HeartbeatService._clip_text(task.title, limit=72)
            for task in snapshot.tasks[:2]
        )

        owner_preview = None
        if owner_summary is not None:
            owner_preview = HeartbeatService._clip_text(owner_summary.last_owner_message.text, limit=120)

        active_travel_signal = None
        if snapshot.active_travel is not None:
            active_travel_signal = (
                f"{snapshot.active_travel.destination}, day {snapshot.active_travel.day}, mood {snapshot.active_travel.mood}"
            )
            if snapshot.active_travel.last_event_summary:
                active_travel_signal += (
                    f' — "{HeartbeatService._clip_text(snapshot.active_travel.last_event_summary, limit=96)}"'
                )

        recent_travel_signal = None
        if snapshot.recent_travel is not None:
            recent_travel_signal = (
                f"{snapshot.recent_travel.destination}, {snapshot.recent_travel.days_since_return}d after coming home"
            )
            if snapshot.recent_travel.last_event_summary:
                recent_travel_signal += (
                    f' — "{HeartbeatService._clip_text(snapshot.recent_travel.last_event_summary, limit=96)}"'
                )

        recent_skill_signal = None
        if snapshot.recent_skill is not None:
            recent_skill_signal = HeartbeatService._clip_text(
                snapshot.recent_skill.excerpt or snapshot.recent_skill.target_date,
                limit=140,
            )

        return _QuietSelfEvolutionAnchorSummary(
            diary_excerpt=diary_excerpt,
            task_titles=tuple(title for title in task_titles if title),
            owner_preview=owner_preview,
            active_travel_signal=active_travel_signal,
            recent_travel_signal=recent_travel_signal,
            recent_trait=(
                HeartbeatService._clip_text(snapshot.recent_trait.last_trait, limit=140)
                if snapshot.recent_trait is not None
                else None
            ),
            recent_skill_signal=recent_skill_signal,
        )

    @staticmethod
    def _clip_text(text: str, *, limit: int) -> str:
        clipped = text.strip()
        if len(clipped) <= limit:
            return clipped
        return clipped[: max(0, limit - 3)].rstrip() + "..."

    @staticmethod
    def _summarize_personal_task_pressure(tasks: List[We0Task]) -> _PersonalTaskPressureSummary:
        summary = _PersonalTaskPressureSummary()
        for task in tasks:
            if task.status == "done":
                continue
            summary.active_count += 1
            if HeartbeatService._is_personal_task_blocked(task):
                summary.blocked_count += 1
            if HeartbeatService._is_personal_task_missing_plan(task):
                summary.missing_plan_count += 1
            if HeartbeatService._is_personal_task_stale(task):
                summary.stale_count += 1
        return summary

    @staticmethod
    def _summarize_reflection_pressure(*, current_day: str) -> _ReflectionPressureSummary:
        document = ReflectionStorage.read_status_sync()
        pending_dates: list[str] = []
        open_loops: list[_ReflectionOpenLoop] = []
        try:
            current_date_obj = date.fromisoformat(current_day)
        except ValueError:
            current_date_obj = date.today()

        for target_date, entry in sorted(document.entries.items()):
            if target_date > current_day:
                continue
            if entry.status == "pending":
                pending_dates.append(target_date)
                continue
            if entry.status != "done":
                continue

            missing_parts = HeartbeatService._reflection_missing_steps(entry)
            if missing_parts:
                try:
                    target_date_obj = date.fromisoformat(target_date)
                    days_ago = max((current_date_obj - target_date_obj).days, 0)
                except ValueError:
                    days_ago = 0
                open_loops.append(
                    _ReflectionOpenLoop(
                        target_date=target_date,
                        missing_steps=missing_parts,
                        days_ago=days_ago,
                        excerpt=HeartbeatService._reflection_excerpt_for_date(target_date),
                    )
                )

        return _ReflectionPressureSummary(
            pending_dates=tuple(pending_dates[-3:]),
            open_loops=tuple(open_loops[-2:]),
        )

    @staticmethod
    def _reflection_excerpt_for_date(target_date: str) -> str | None:
        try:
            target = date.fromisoformat(target_date)
        except ValueError:
            return None
        note = FileMemoryStorage.read_note_sync(target)
        if not note:
            return None
        return HeartbeatService._reflection_excerpt(note)

    @staticmethod
    def _reflection_excerpt(content: str) -> str | None:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        kept: list[str] = []
        total = 0
        for line in lines:
            if total >= 160 or len(kept) >= 3:
                break
            clipped = line[: max(0, 160 - total)].strip()
            if not clipped:
                continue
            kept.append(clipped)
            total += len(clipped) + 1
        if not kept:
            return None
        return " / ".join(kept)

    @staticmethod
    def _reflection_missing_steps(
            entry: ReflectionStatusEntry,
    ) -> tuple[str, ...]:
        missing_parts: list[str] = []
        if not entry.emotion_updated:
            missing_parts.append("emotion sync")
        if not entry.memory_updated and not entry.memory_reviewed:
            missing_parts.append("memory capture")
        if not entry.soul_updated and not entry.soul_reviewed:
            missing_parts.append("soul growth")
        if not entry.skill_updated and not entry.skill_reviewed:
            missing_parts.append("skill capture")
        return tuple(missing_parts)

    @staticmethod
    def _reflection_open_loop_action(
            open_loop: _ReflectionOpenLoop,
    ) -> str:
        primary_step = open_loop.primary_step
        if primary_step == "emotion sync":
            return (
                f'run `we0 emotion set-base <mood> <energy> <valence> "<reason>"` for '
                f"{open_loop.target_date}, then close the remaining reflection loop."
            )
        if primary_step == "memory capture":
            return (
                f'run `we0 memory add "Lesson: ..."` for {open_loop.target_date} if the day taught you something worth keeping, '
                f'or `we0 reflection close-memory {open_loop.target_date}` if nothing deserves long-term memory.'
            )
        if primary_step == "soul growth":
            return (
                f'run `we0 soul append-trait "..."` for {open_loop.target_date} if the '
                f'change is real, use `we0 soul replace-trait "old" "new"` / `we0 soul remove-trait "old"` if an old trait no longer fits, '
                f'or `we0 reflection close-soul {open_loop.target_date}` if nothing truly shifted.'
            )
        if primary_step == "skill capture":
            return (
                f'write or refine one IM skill under `{Constants.PathConstants.we0_skills_path}/<name>/SKILL.md` '
                f"for {open_loop.target_date}, or `we0 reflection close-skill {open_loop.target_date}` if nothing repeated enough to matter."
            )
        return f'check `we0 reflection status {open_loop.target_date}` and finish the missing capture steps.'

    @staticmethod
    def _owner_thread_disposition_rule() -> str:
        return (
            "Fulfill it, re-plan it with a concrete expectation, report status, or explicitly close it."
        )

    @staticmethod
    def _is_personal_task_blocked(task: We0Task) -> bool:
        return task.status == "blocked"

    @staticmethod
    def _is_personal_task_missing_plan(task: We0Task) -> bool:
        return task.status in {"pending", "in_progress"} and not task.steps

    @staticmethod
    def _is_personal_task_stale(task: We0Task) -> bool:
        updated = HeartbeatService._task_updated_at(task.updated_at)
        if updated is None:
            return False
        delta = datetime.now(timezone.utc) - updated
        return delta.total_seconds() >= _PERSONAL_TASK_STALE_SECONDS

    async def _fire_prompt(self, text: str, *, force_main_model: bool = False) -> Optional[str]:
        session_id = await self._resolve_internal_session_id()
        model = await self._resolve_prompt_model(force_main_model=force_main_model)
        self._used_tool_model = not force_main_model and not bool((self._config.model or "").strip())
        prompt_input = PromptInput(
            session_id=session_id,
            parts=[TextPart(id="", message_id="", session_id="", text=text, synthetic=True)],
            mode=AgentMode.IM,
            model=model,
            variant="heartbeat",
        )
        response = await SessionPrompt.prompt(prompt_input)
        return render_assistant_text(response) if response else None

    async def _resolve_internal_session_id(self) -> str:
        if self._internal_session_id:
            existing = await Session.get(self._internal_session_id)
            if existing is not None:
                return self._internal_session_id

        async with self._internal_session_lock:
            if self._internal_session_id:
                existing = await Session.get(self._internal_session_id)
                if existing is not None:
                    return self._internal_session_id

            project = Instance.project()
            stored = await HeartbeatThreadStorage.get(project.id)
            if stored is not None:
                existing = await Session.get(stored.session_id)
                if existing is not None:
                    self._internal_session_id = stored.session_id
                    return stored.session_id

            row = await Session.create(
                title="💓 Heartbeat",
                is_incognito=True,
            )
            await HeartbeatThreadStorage.put(
                project_id=project.id,
                project_dir=self._project_dir,
                session_id=row.id,
                title=row.title,
            )
            self._internal_session_id = row.id
            return row.id

    async def ensure_internal_session_id(self) -> str:
        return await self._resolve_internal_session_id()

    # ------------------------------------------------------------------
    # Alert handling (We0 L22917-22957)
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
        """Detect tool model failure patterns (We0 L22924)."""
        t = text.strip()
        if not t:
            return True
        failure_patterns = ("I cannot", "I'm not able", "I can't", "error", "Error")
        if any(pattern in t for pattern in failure_patterns):
            return True
        if (
                "GROUP CHAT PATROL" in self._last_heartbeat_message
                and not self._is_heartbeat_ok(t)
                and not any(command in t for command in _HEARTBEAT_PATROL_ACTION_COMMANDS)
        ):
            return True
        return False

    # ------------------------------------------------------------------
    # Diary helpers (We0 L23171-23204)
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
            if (
                    not FileMemoryStorage.has_note(note_date, notes_dir=notes_dir)
                    and not ReflectionStorage.is_done_sync(d)
                    and marked != d
            ):
                missed.append(d)
        return missed

    @staticmethod
    def _did_reflect_today(notes_dir: Path, *, today: str | None = None) -> bool:
        current_day = today or datetime.now().strftime("%Y-%m-%d")
        current_date = date.fromisoformat(current_day)
        if FileMemoryStorage.has_note(current_date, notes_dir=notes_dir):
            return True
        if ReflectionStorage.is_done_sync(current_day):
            return True
        marker = ReflectionStorage.marker_path()
        if marker.exists():
            try:
                return marker.read_text().strip() == current_day
            except Exception:
                pass
        return False

    @staticmethod
    def _last_non_we0_entry(history: List[ChatLogEntry]) -> ChatLogEntry | None:
        for entry in reversed(history):
            if entry.sender_name != "We0":
                return entry
        return None

    @staticmethod
    def _parse_chat_log_entry_time(
            entry: ChatLogEntry,
            *,
            now: datetime,
    ) -> datetime | None:
        raw = f"{entry.date} {entry.time}"
        try:
            parsed = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
        if now.tzinfo is not None:
            return parsed.replace(tzinfo=now.tzinfo)
        return parsed

    @staticmethod
    def _format_elapsed(total_seconds: float) -> str:
        seconds = max(int(total_seconds), 0)
        days, remainder = divmod(seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes = remainder // 60
        if days > 0:
            return f"{days}d {hours}h"
        if hours > 0:
            return f"{hours}h {minutes}m"
        if minutes > 0:
            return f"{minutes}m"
        return "just now"

    @staticmethod
    def _entry_age_label(age_seconds: float | None) -> str:
        if age_seconds is None:
            return ""
        return f"({HeartbeatService._format_elapsed(age_seconds)} ago)"

    async def _summarize_owner_private_chat_pressure(
            self,
            config: HeartbeatSettings,
    ) -> _OwnerPrivateChatPressureSummary | None:
        profile = await UserProfileStorage.read()
        owner_chat_id = profile.frontmatter.get("telegram_id", "").strip()
        if not owner_chat_id:
            return None

        history = await ChatLogStorage.history(owner_chat_id, limit=40)
        if not history:
            return None

        last_owner_message = self._last_non_we0_entry(history)
        if last_owner_message is None:
            return None

        now = self._current_datetime(config)
        last_owner_dt = self._parse_chat_log_entry_time(last_owner_message, now=now)
        if last_owner_dt is None:
            return None

        last_entry = history[-1]
        owner_idle_seconds = max((now - last_owner_dt).total_seconds(), 0.0)
        unanswered = last_entry.sender_name != "We0"
        pending_ask = PrivateThreadStateAnalyzer.latest_outstanding_ask(history)
        open_commitment = PrivateThreadStateAnalyzer.latest_open_commitment(history)
        pending_ask_age_seconds = self._entry_age_seconds(pending_ask, now=now)
        open_commitment_age_seconds = self._entry_age_seconds(open_commitment, now=now)
        if (
                owner_idle_seconds < _OWNER_CHECK_IN_SECONDS
                and not unanswered
                and pending_ask is None
                and open_commitment is None
        ):
            return None

        return _OwnerPrivateChatPressureSummary(
            owner_reference=profile.owner_reference_text(),
            chat_id=owner_chat_id,
            last_owner_message=last_owner_message,
            owner_idle_seconds=owner_idle_seconds,
            unanswered=unanswered,
            pending_ask=pending_ask,
            pending_ask_age_seconds=pending_ask_age_seconds,
            open_commitment=open_commitment,
            open_commitment_age_seconds=open_commitment_age_seconds,
        )

    def _entry_age_seconds(
            self,
            entry: ChatLogEntry | None,
            *,
            now: datetime,
    ) -> float | None:
        if entry is None:
            return None
        entry_dt = self._parse_chat_log_entry_time(entry, now=now)
        if entry_dt is None:
            return None
        return max((now - entry_dt).total_seconds(), 0.0)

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
        """Check if text has real content (not just comments/blanks). We0 L23101-23104."""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and not stripped.startswith("<!--"):
                return True
        return False

    @property
    def _config(self) -> HeartbeatSettings:
        return SettingsStore.current_profile().we0.heartbeat

    async def _resolve_prompt_model(self, *, force_main_model: bool) -> Optional[MessageModel]:
        override = (self._config.model or "").strip()
        if override:
            provider_id, model_id = self._parse_model_ref(override)
            if provider_id and model_id:
                return MessageModel(provider_id=provider_id, model_id=model_id)

        if not force_main_model:
            try:
                provider_id, model_id = We0ToolModelResolver.resolve_profile()
                return MessageModel(provider_id=provider_id, model_id=model_id)
            except KeyError:
                logger.warning("[Heartbeat] tool model not configured, falling back to session/default model")

        try:
            return (await SessionConfigResolver.resolve(
                directory=self._project_dir,
            )).model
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
        """Get current hour, respecting timezone config (We0 L22881-22891)."""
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
    def get_or_create(cls, *, project_dir: str, session_id: str | None = None) -> HeartbeatService:
        key = cls._instance_key(project_dir)
        if key not in cls._instances:
            cls._instances[key] = cls(project_dir=project_dir, session_id=session_id)
        else:
            cls._instances[key].set_anchor_session(session_id)
        return cls._instances[key]

    @staticmethod
    def _instance_key(project_dir: str) -> tuple[str, str]:
        return (
            str(Path(project_dir).expanduser().resolve()),
            Constants.PathConstants.we0_profile_name,
        )

    @classmethod
    def stop_for_project(cls, project_dir: str) -> None:
        key = cls._instance_key(project_dir)
        service = cls._instances.pop(key, None)
        if service is None:
            return
        service.clear_callbacks()
        service.stop()
