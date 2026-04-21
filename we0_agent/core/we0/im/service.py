from __future__ import annotations

import asyncio
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, Literal, Optional, cast

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.common.domain.entities.bus_message import (
    MessagePartDeltaPayload,
    MessagePartUpdatedPayload,
    MessageUpdatedPayload,
)
from we0_agent.common.domain.entities.permission import (
    PermissionAskedPayload,
    PermissionName,
    PermissionRepliedPayload,
    PermissionRequest,
    Ruleset,
)
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.we0.runtime.background_runtime import (
    We0BackgroundRuntime,
    We0BackgroundRuntimeHooks,
)
from we0_agent.core.we0.im.attachment_semantics import TelegramAttachmentSemantics
from we0_agent.core.we0.im.background_tasks import BackgroundTaskTracker
from we0_agent.core.we0.im.base import BaseIMChannel
from we0_agent.core.we0.im.commitment_followup import CommitmentFollowupRequest, CommitmentFollowupService
from we0_agent.core.we0.im.config import IMRoutingConfig
from we0_agent.core.we0.im.current_chat_delivery import (
    CurrentChatDeliveryReceiptRegistry,
    CurrentChatToolDelivery,
    CurrentChatToolDeliveryInspector,
)
from we0_agent.core.we0.im.explicit_sleep import ExplicitSleepRequestService
from we0_agent.core.we0.im.explicit_wake import ExplicitWakeRequestService
from we0_agent.core.we0.im.execution_lane import IMExecutionLaneRegistry
from we0_agent.core.we0.im.group_rule_capture import TelegramGroupRuleCaptureService
from we0_agent.core.we0.im.group_runtime_actions import TelegramGroupRuntimeActionService
from we0_agent.core.we0.im.group_response_gate import TelegramGroupResponseGate
from we0_agent.core.we0.im.group_response_gate import TelegramGroupRoomStateSnapshot
from we0_agent.core.we0.im.group_owner_reporter import TelegramGroupOwnerReportService
from we0_agent.core.we0.im.group_enrichment import (
    TelegramGroupEnrichmentService,
    TelegramGroupImageSummary,
    TelegramGroupImageSummaryRequest,
    TelegramGroupLinkSummary,
    TelegramGroupLinkSummaryRequest,
    TelegramGroupVideoSummary,
    TelegramGroupVideoSummaryRequest,
    TelegramVoiceTranscriptionRequest,
)
from we0_agent.core.we0.im.people_observer import PeopleObservationService
from we0_agent.core.we0.im.owner_report import OwnerReportService, TelegramGroupMessageRef
from we0_agent.core.we0.im.owner_onboarding import (
    OwnerOnboardingReplyInspector,
    OwnerProfileUpdateRegistry,
)
from we0_agent.core.we0.im.patrol_state import TelegramGroupPatrolRecord, TelegramGroupPatrolStateStorage
from we0_agent.core.we0.im.models import (
    IMAttachment,
    IMConversationRef,
    IMHandleResult,
    IMInboundMessage,
    IMOutboundMessage,
    IMAction,
    IMPendingPermission,
    IMRoute,
    IMSendResult,
)
from we0_agent.core.we0.im.render import (
    _normalize_permission_reply_text,
    build_permission_actions,
    extract_outbound_attachments,
    format_permission_prompt,
    parse_permission_reply,
    render_assistant_text,
)
from we0_agent.core.we0.im.runtime import BaseIMRuntime, We0AgentIMRuntime
from we0_agent.core.we0.im.telegram_actions import TelegramChatMemberProfile, TelegramNativeControl
from we0_agent.core.we0.im.telegram_commands import TelegramCommandProcessor
from we0_agent.core.we0.im.telegram_profile_config import TelegramReactionSupport
from we0_agent.core.we0.im.telegram_sessions import TelegramSessionDirectoryService
from we0_agent.core.we0.im.telegram_native import TelegramNativeExperience
from we0_agent.core.we0.im.tool_reaction import TelegramToolReactionRequest, TelegramToolReactionService
from we0_agent.core.we0.im.voice_reply import TelegramVoiceReplyDecisionService
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    AssistantMessage,
    Message,
    Part,
    ReasoningPart,
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateRunning,
)
from we0_agent.core.session.session import MessageWithParts, Session, SessionHistoryStats
from we0_agent.core.we0.storage.chat_log_storage import ChatLogStorage
from we0_agent.core.we0.storage.emotion_storage import EmotionStorage
from we0_agent.core.we0.storage.group_log_storage import GroupLogStorage
from we0_agent.core.we0.storage.people_storage import PeopleStorage
from we0_agent.core.we0.storage.profile_permission_store import We0ProfilePermissionStore
from we0_agent.core.we0.speech.service import We0SpeechService
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage
from we0_agent.core.permission.permission import PermissionNext

_STALE_TELEGRAM_CONTEXT_RE = re.compile(
    r"\bmsg_[a-zA-Z0-9]+\b.*not found|not found.*\bmsg_[a-zA-Z0-9]+\b",
    re.IGNORECASE,
)
_ERROR_PREFIX_RE = re.compile(r"^(?:Error:\s*|AI_APICallError:\s*)+", re.IGNORECASE)
_OWNER_URGENT_WAKE_RE = re.compile(
    r"紧急|马上|立刻|现在就|快点|救命|急事|asap|urgent|right\s+now|"
    r"线上炸了|prod|outage|broken|crash|incident|报错|崩了|挂了|炸了|故障",
    re.IGNORECASE,
)
_REPEATED_SENTENCE_RE = re.compile(r"[^。！？!?~～]+[。！？!?~～]?")


class _TelegramRecoveryErrorClassifier:
    _TOKEN_LIMIT_MARKERS = (
        "context length exceeded",
        "context_length_exceeded",
        "maximum context length",
        "max_tokens",
        "token limit",
        "tokens exceed",
        "input is too long",
        "request too large",
        "prompt is too long",
        "exceeds the model",
        "exceeds the context window",
        "reduce the length",
        "reduce your prompt",
        "too many tokens",
        "content_too_large",
        "request_too_large",
        "max_context_length",
        "input_too_long",
        "string too long",
        "maximum length",
    )

    @staticmethod
    def is_context_limit(error: Exception) -> bool:
        message = str(error or "").strip().lower()
        return any(marker in message for marker in _TelegramRecoveryErrorClassifier._TOKEN_LIMIT_MARKERS)


@dataclass(slots=True)
class _IMSessionTarget:
    project_dir: str
    session_id: str
    channel_name: str
    conversation: IMConversationRef
    reply_to_message_id: str | None
    requester_id: str
    requester_name: str | None
    request_text: str
    restrict_to_requester: bool


@dataclass(slots=True)
class _TelegramPromptRecovery:
    route: IMRoute
    message: IMInboundMessage
    mode: Literal["fresh_session", "retry_last_turn"]
    retry_of_message_id: str | None = None
    retry_attempt: int = 0


class _PromptIdleTimeoutError(RuntimeError):
    pass


class _PromptToolWaitRecoveryError(RuntimeError):
    pass


@dataclass(slots=True)
class _IMGroupState:
    project_dir: str
    session_id: str
    platform: str
    chat_id: str
    recent_messages: list[dict[str, Any]]
    last_thread_id: str | None = None
    skipped_count: int = 0
    last_message_at: float = 0.0
    last_bot_reply_at: float = 0.0

    def record_inbound(
            self,
            *,
            sender: str | None,
            text: str,
            now: float,
            thread_id: str | None = None,
    ) -> None:
        self.last_message_at = now
        if thread_id:
            self.last_thread_id = thread_id
        self.skipped_count += 1
        self._append_message({
            "from": sender or "?",
            "text": text,
            "isBot": False,
        })

    def record_bot_reply(
            self,
            *,
            text: str,
            now: float,
            thread_id: str | None = None,
    ) -> None:
        self.last_bot_reply_at = now
        if thread_id:
            self.last_thread_id = thread_id
        self.skipped_count = 0
        self._append_message({
            "from": "We0",
            "text": text,
            "isBot": True,
        })

    def clear_skipped(self) -> None:
        self.skipped_count = 0

    def append_observation(
            self,
            *,
            sender: str,
            text: str,
            is_bot: bool = False,
    ) -> None:
        self._append_message({
            "from": sender,
            "text": text,
            "isBot": is_bot,
        })

    def replace_last_audio_placeholder(
            self,
            *,
            sender: str | None,
            text: str,
    ) -> bool:
        sender_name = str(sender or "").strip()
        placeholders = {"[attachment]", "[sent an audio]", "[sent a voice message]"}
        for payload in reversed(self.recent_messages):
            if bool(payload.get("isBot")):
                continue
            if sender_name and str(payload.get("from") or "").strip() != sender_name:
                continue
            current_text = str(payload.get("text") or "").strip()
            if current_text not in placeholders:
                continue
            payload["text"] = text
            return True
        return False

    def snapshot(self, *, now: float) -> dict[str, Any]:
        return {
            "chatId": self.chat_id,
            "platform": self.platform,
            "threadId": self.last_thread_id,
            "recentMessages": list(self.recent_messages),
            "skippedCount": self.skipped_count,
            "minutesSinceLastMessage": _minutes_since(now, self.last_message_at),
            "minutesSinceLastBotReply": _minutes_since(now, self.last_bot_reply_at),
        }

    @property
    def last_activity_at(self) -> float:
        return max(self.last_message_at, self.last_bot_reply_at)

    def _append_message(self, message: dict[str, Any]) -> None:
        self.recent_messages.append(message)
        if len(self.recent_messages) > 20:
            del self.recent_messages[:-20]


def _group_state_key(project_dir: str, conversation: IMConversationRef) -> tuple[str, str]:
    platform = str(conversation.platform or "").strip() or "telegram"
    chat_id = str(conversation.chat_id or "").strip()
    return _normalize_project_dir(project_dir), f"{platform}:{chat_id}"


@dataclass(slots=True)
class _PendingTelegramGroupDetection:
    channel_name: str
    route: IMRoute
    message: IMInboundMessage


@dataclass(slots=True)
class _AssistantRelayContext:
    source: Literal["cron", "notification"]
    task_id: str | None = None
    task_type: str | None = None
    task_status: str | None = None

    def outbound_metadata(self, *, session_id: str, message_id: str) -> dict[str, str]:
        metadata: dict[str, str] = {
            "session_id": session_id,
            "message_id": message_id,
            "source": self.source,
        }
        if self.task_id:
            metadata["task_id"] = self.task_id
        if self.task_type:
            metadata["task_type"] = self.task_type
        if self.task_status:
            metadata["task_status"] = self.task_status
        return metadata


@dataclass(slots=True)
class _TelegramGroupPreActionOutcome:
    report_sent: bool = False
    action_taken: bool = False
    skip_prompt: bool = False


@dataclass(slots=True)
class _PreparedPromptMessage:
    message: IMInboundMessage
    immediate_reply_text: str | None = None


@dataclass(slots=True)
class _TelegramEarlyAckState:
    text: str
    visible_sent: bool = False


@dataclass(slots=True, frozen=True)
class _TelegramTtsResolvedSettings:
    auto: str
    model: str | None
    voice: str


@dataclass(slots=True)
class _TelegramLiveTextMirror:
    assistant_message_id: str | None = None
    text_parts: dict[str, str] = field(default_factory=dict)
    ordered_part_ids: list[str] = field(default_factory=list)
    last_activity_at: float = 0.0

    def reset(self) -> None:
        self.assistant_message_id = None
        self.text_parts.clear()
        self.ordered_part_ids.clear()
        self.last_activity_at = 0.0

    def note_message(self, *, message_id: str) -> None:
        normalized_message_id = str(message_id or "").strip()
        if not normalized_message_id:
            return
        if self.assistant_message_id and self.assistant_message_id != normalized_message_id:
            self.reset()
        self.assistant_message_id = normalized_message_id
        self.last_activity_at = time.time()

    def apply_delta(
            self,
            *,
            message_id: str,
            part_id: str,
            delta: str,
    ) -> None:
        normalized_part_id = str(part_id or "").strip()
        if not normalized_part_id or not delta:
            return
        self.note_message(message_id=message_id)
        if normalized_part_id not in self.text_parts:
            self.ordered_part_ids.append(normalized_part_id)
            self.text_parts[normalized_part_id] = ""
        self.text_parts[normalized_part_id] += delta
        self.last_activity_at = time.time()

    def apply_part(self, part: TextPart) -> None:
        normalized_part_id = str(part.id or "").strip()
        if not normalized_part_id:
            return
        self.note_message(message_id=part.message_id)
        if normalized_part_id not in self.text_parts:
            self.ordered_part_ids.append(normalized_part_id)
        self.text_parts[normalized_part_id] = str(part.text or "")
        self.last_activity_at = time.time()

    def render_text(self, *, message_id: str | None = None) -> str:
        normalized_message_id = str(message_id or "").strip()
        if normalized_message_id and self.assistant_message_id != normalized_message_id:
            return ""
        return "".join(
            self.text_parts.get(part_id, "")
            for part_id in self.ordered_part_ids
        ).strip()


@dataclass(slots=True)
class _TelegramLiveDraftState:
    last_sent_text: str = ""
    last_sent_at: float = 0.0
    closed: bool = False
    flush_task: asyncio.Task[Any] | None = None


@dataclass(slots=True, frozen=True)
class _TelegramStaleItemRetryWindow:
    expires_at: float
    provider_keys: tuple[str, ...] = ()

    def is_active(self, *, now: float) -> bool:
        return now < self.expires_at


@dataclass(slots=True)
class _IMActiveGenerationState:
    inbound_message_id: str | None = None
    response_sent: bool = False


@dataclass(slots=True, frozen=True)
class _IMRecentGeneration:
    inbound_message_id: str
    completed_at: float


@dataclass(slots=True, frozen=True)
class _ProviderItemStateCleanupSummary:
    stripped: int = 0
    provider_keys: tuple[str, ...] = ()


@dataclass(slots=True)
class _OwnerPermissionPrompt:
    pending: IMPendingPermission
    conversation: IMConversationRef
    text: str
    actions: list[IMAction]
    source_requires_owner_block: bool = False


@dataclass(frozen=True, slots=True)
class _TelegramPermissionRouting:
    kind: Literal["same_chat", "owner_private", "reject_non_owner_private"]
    owner_id: str


class IMService:
    """IM integration entrypoint for we0_agent.

    This layer turns IM conversations into project/session-scoped prompt flows.
    Concrete platform adapters only need to normalize inbound/outbound messages.
    """

    _TELEGRAM_GROUP_DETECTION_DEBOUNCE_SECONDS = 1.5
    _GROUP_CONTEXT_EMOTION_DEBOUNCE_SECONDS = 5.0
    _AUTO_OWNER_REPORT_COOLDOWN_SECONDS = 300.0
    _TELEGRAM_TYPING_LOOP_START_DELAY_SECONDS = 0.75
    _TELEGRAM_TYPING_LOOP_INTERVAL_SECONDS = 3.0
    _TELEGRAM_TYPING_LOOP_MAX_SECONDS = 600.0
    _TELEGRAM_IDLE_TIMEOUT_POLL_SECONDS = 30.0
    _TELEGRAM_PROMPT_IDLE_TIMEOUT_SECONDS = 300.0
    _TELEGRAM_TOOL_IDLE_TIMEOUT_SECONDS = 900.0
    _TELEGRAM_TOOL_WAIT_RECOVERY_SECONDS = 15.0
    _TELEGRAM_EMPTY_RESULT_RETRY_DELAY_SECONDS = 0.5
    _TELEGRAM_IDLE_TIMEOUT_RETRY_DELAY_SECONDS = 1.0
    _TELEGRAM_IDLE_TIMEOUT_MAX_RETRY_ATTEMPTS = 2
    _TELEGRAM_STALE_ITEM_RETRY_WINDOW_SECONDS = 60.0
    _TELEGRAM_LIVE_DRAFT_MIN_INTERVAL_SECONDS = 0.6
    _TELEGRAM_LIVE_DRAFT_MIN_CHARS = 8
    _OUTBOUND_TEXT_DEDUP_TTL_SECONDS = 5.0
    _RECENT_GENERATION_TTL_SECONDS = 30.0

    def __init__(
            self,
            *,
            runtime: BaseIMRuntime | None = None,
            project_resolver=None,
            routing: IMRoutingConfig | None = None,
            telegram_commands: TelegramCommandProcessor | None = None,
            group_runtime_actions: TelegramGroupRuntimeActionService | None = None,
            group_rule_capture: TelegramGroupRuleCaptureService | None = None,
            group_owner_reporter: TelegramGroupOwnerReportService | None = None,
            group_enrichment: TelegramGroupEnrichmentService | None = None,
            people_observer: PeopleObservationService | None = None,
            commitment_followup: CommitmentFollowupService | None = None,
            tool_reaction: TelegramToolReactionService | None = None,
            default_project_dir: str | None = None,
    ) -> None:
        self._runtime = runtime or We0AgentIMRuntime(project_resolver=project_resolver)
        self._routing = routing or IMRoutingConfig()
        self._telegram_commands = telegram_commands or TelegramCommandProcessor()
        self._telegram_native = TelegramNativeExperience()
        self._group_runtime_actions = group_runtime_actions or TelegramGroupRuntimeActionService()
        self._group_rule_capture = group_rule_capture or TelegramGroupRuleCaptureService()
        self._group_owner_reporter = group_owner_reporter or TelegramGroupOwnerReportService()
        self._group_enrichment = group_enrichment or TelegramGroupEnrichmentService()
        self._people_observer = people_observer or PeopleObservationService()
        self._commitment_followup = commitment_followup or CommitmentFollowupService()
        self._tool_reaction = tool_reaction or TelegramToolReactionService()
        self._default_project_dir = (
            _normalize_project_dir(default_project_dir)
            if default_project_dir is not None
            else None
        )
        self._channels: Dict[str, BaseIMChannel] = {}
        self._pending: Dict[str, IMPendingPermission] = {}
        self._owner_pending_permissions: Dict[str, IMPendingPermission] = {}
        self._owner_permission_sources: Dict[str, str] = {}
        self._pending_timeouts: Dict[str, asyncio.Task[Any]] = {}
        self._session_targets: Dict[tuple[str, str], _IMSessionTarget] = {}
        self._group_states: Dict[tuple[str, str], _IMGroupState] = {}
        self._group_admin_profiled_chats: set[tuple[str, str]] = set()
        self._pending_group_detections: Dict[str, list[_PendingTelegramGroupDetection]] = {}
        self._group_detection_timeouts: Dict[str, asyncio.Task[Any]] = {}
        self._group_context_emotion_timeouts: Dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._active_runs: set[tuple[str, str]] = set()
        self._active_inbound_conversations: Dict[str, int] = {}
        self._telegram_live_text_by_session: Dict[tuple[str, str], _TelegramLiveTextMirror] = {}
        self._telegram_live_drafts_by_session: Dict[tuple[str, str], _TelegramLiveDraftState] = {}
        self._forwarded_assistant_messages: set[tuple[str, str]] = set()
        self._tool_reacted_assistant_messages: set[tuple[str, str]] = set()
        self._pending_telegram_early_ack_by_session: Dict[
            tuple[str, str],
            _TelegramEarlyAckState,
        ] = {}
        self._telegram_stale_item_retry_windows: Dict[
            tuple[str, str],
            _TelegramStaleItemRetryWindow,
        ] = {}
        self._active_generations: Dict[tuple[str, str], _IMActiveGenerationState] = {}
        self._recent_generations: Dict[tuple[str, str], _IMRecentGeneration] = {}
        self._recent_outbound_texts: Dict[tuple[str, str], float] = {}
        self._inflight_outbound_texts: set[tuple[str, str]] = set()
        self._owner_reported_group_messages: set[tuple[str, str, str]] = set()
        self._last_auto_owner_report_at: Dict[str, float] = {}
        self._bus_unsubscribers: list[Callable[[], None]] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    def register(self, channel: BaseIMChannel) -> None:
        if channel.name in self._channels:
            raise ValueError(f"IM channel already registered: {channel.name}")
        self._channels[channel.name] = channel
        channel.attach_service(self)
        set_commands = getattr(channel, "set_commands", None)
        if callable(set_commands):
            set_commands(self._telegram_commands.menu_specs())

    def unregister(self, name: str) -> BaseIMChannel | None:
        channel = self._channels.pop(name, None)
        if channel is not None:
            channel.detach_service()
        return channel

    def get_channel(self, name: str) -> Optional[BaseIMChannel]:
        return self._channels.get(name)

    @property
    def telegram_commands(self) -> TelegramCommandProcessor:
        return self._telegram_commands

    async def start_all(self) -> None:
        self._ensure_bus_subscriptions()
        await self._restore_group_patrol_states()
        await asyncio.gather(*(channel.start() for channel in self._channels.values()))
        await self.start_background_services()

    async def start_background_services(self) -> None:
        await self._restore_group_patrol_states()
        telegram_channel = self.get_channel("telegram")
        for project_dir, session_id in self._background_runtime_targets():
            await self._ensure_background_services(
                project_dir=project_dir,
                session_id=session_id,
                channel=telegram_channel,
            )

    async def stop_all(self) -> None:
        heartbeat_projects = {
            _normalize_project_dir(target.project_dir)
            for target in self._session_targets.values()
        }
        heartbeat_projects.update(state.project_dir for state in self._group_states.values())
        if self._default_project_dir:
            heartbeat_projects.add(self._default_project_dir)
        for project_dir in heartbeat_projects:
            We0BackgroundRuntime.stop_for_project(project_dir)
        await asyncio.gather(*(channel.stop() for channel in self._channels.values()))
        for unsubscribe in self._bus_unsubscribers:
            unsubscribe()
        self._bus_unsubscribers.clear()
        for task in self._pending_timeouts.values():
            task.cancel()
        self._pending_timeouts.clear()
        for task in self._group_detection_timeouts.values():
            task.cancel()
        self._group_detection_timeouts.clear()
        for task in self._group_context_emotion_timeouts.values():
            task.cancel()
        self._group_context_emotion_timeouts.clear()
        self._pending_group_detections.clear()
        tasks = list(self._tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._pending.clear()
        self._session_targets.clear()
        self._group_states.clear()
        self._active_runs.clear()
        self._active_inbound_conversations.clear()
        self._telegram_live_text_by_session.clear()
        self._telegram_live_drafts_by_session.clear()
        self._forwarded_assistant_messages.clear()
        self._tool_reacted_assistant_messages.clear()
        self._pending_telegram_early_ack_by_session.clear()
        self._telegram_stale_item_retry_windows.clear()
        self._active_generations.clear()
        self._recent_generations.clear()
        self._recent_outbound_texts.clear()
        self._inflight_outbound_texts.clear()
        self._owner_reported_group_messages.clear()
        self._last_auto_owner_report_at.clear()
        CurrentChatDeliveryReceiptRegistry.clear()

    def _background_runtime_targets(self) -> list[tuple[str, str | None]]:
        targets: dict[str, str | None] = {}
        if self._default_project_dir:
            targets[self._default_project_dir] = None

        ordered_group_states = sorted(
            self._group_states.values(),
            key=lambda state: state.last_activity_at,
            reverse=True,
        )
        for state in ordered_group_states:
            if state.project_dir not in targets or targets[state.project_dir] is None:
                targets[state.project_dir] = state.session_id

        for target in self._session_targets.values():
            project_dir = _normalize_project_dir(target.project_dir)
            if project_dir not in targets or targets[project_dir] is None:
                targets[project_dir] = target.session_id

        return list(targets.items())

    async def bind_conversation(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._runtime.bind_conversation(
            conversation=conversation,
            project_dir=project_dir,
            session_id=session_id,
            title=title,
        )

    async def resolve_route(
            self,
            message: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
    ) -> IMRoute:
        return await self._runtime.resolve_route(
            message,
            project_dir=project_dir,
            session_id=session_id,
        )

    def remember_route_target(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        self._remember_session_target(channel, route, message)

    async def start_new_session(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._runtime.start_new_session(
            conversation=conversation,
            project_dir=project_dir,
            title=title,
        )

    async def cancel_session(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        return await self._runtime.cancel_session(
            project_dir=project_dir,
            session_id=session_id,
        )

    def can_control_route(
            self,
            route: IMRoute,
            message: IMInboundMessage,
            *,
            is_owner: bool,
    ) -> bool:
        if is_owner or not _is_group_message(message):
            return True
        target = self._session_targets.get(_session_key(route.project_dir, route.session_id))
        if target is None:
            return True
        return target.requester_id == message.sender_id

    async def handle_inbound(
            self,
            channel: BaseIMChannel,
            message: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
    ) -> IMHandleResult:
        conversation_key = message.conversation.key()
        execution_key = self._execution_key(message.conversation)
        self._mark_active_inbound_conversation(conversation_key)
        try:
            async with self._execution_lock(execution_key):
                self._ensure_bus_subscriptions()
                await self._maybe_apply_explicit_wake_request(message)
                await self._maybe_apply_owner_urgent_wake_request(message)
                await self._maybe_apply_explicit_sleep_request(message)
                await self._record_fatigue_from_inbound(message)
                if owner_permission := await self._match_owner_permission_reply(message):
                    return await self._handle_owner_permission_reply(channel, message, owner_permission)
                if await self._is_ambiguous_owner_permission_reply(message):
                    text = "I have multiple pending approval requests right now. Please use the buttons on the specific request."
                    await channel.send(IMOutboundMessage(
                        conversation=message.conversation,
                        text=text,
                        reply_to_message_id=message.message_id,
                    ))
                    return IMHandleResult(mode="invalid_reply", response_text=text)
                owner_only_text = self._maybe_owner_only_permission_text(message)
                if owner_only_text:
                    await channel.send(IMOutboundMessage(
                        conversation=message.conversation,
                        text=owner_only_text,
                        reply_to_message_id=message.message_id,
                    ))
                    return IMHandleResult(mode="invalid_reply", response_text=owner_only_text)
                if channel.name == "telegram":
                    await self._telegram_native.observe_inbound(message)
                if _is_telegram_reaction_update(message):
                    route = await self._runtime.resolve_route(
                        message,
                        project_dir=project_dir,
                        session_id=session_id,
                    )
                    self._ensure_group_state(route, message)
                    await self._bootstrap_group_state_from_logs(route, message)
                    await self._ensure_background_services(
                        project_dir=route.project_dir,
                        session_id=route.session_id,
                        channel=channel,
                    )
                    await self._handle_telegram_reaction_update(channel, route, message)
                    return IMHandleResult(route=route, mode="message")
                command_result = await self._handle_telegram_command(
                    channel,
                    message,
                    project_dir=project_dir,
                    session_id=session_id,
                )
                if command_result is not None:
                    return command_result
                if pending := self._pending.get(conversation_key):
                    pending_result = await self._handle_pending_reply(channel, message, pending)
                    if pending_result is not None:
                        return pending_result
                if _is_callback_query(message):
                    text = "This request is no longer active. Send a new message if you want to continue."
                    await channel.send(IMOutboundMessage(
                        conversation=message.conversation,
                        text=text,
                        reply_to_message_id=message.message_id,
                    ))
                    return IMHandleResult(mode="invalid_reply", response_text=text)

                route = await self._runtime.resolve_route(
                    message,
                    project_dir=project_dir,
                    session_id=session_id,
                )
                await self._remember_telegram_session_directory(route, message)
                self._ensure_group_state(route, message)
                await self._bootstrap_group_state_from_logs(route, message)
                await self._ensure_background_services(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                    channel=channel,
                )
                prepared_prompt = await self._prepare_telegram_prompt_message(route, message)
                if prepared_prompt.immediate_reply_text:
                    await self._record_private_prepare_failure_log(prepared_prompt.message)
                    await channel.send(IMOutboundMessage(
                        conversation=message.conversation,
                        text=prepared_prompt.immediate_reply_text,
                        reply_to_message_id=message.message_id,
                        metadata={
                            "session_id": route.session_id,
                            "project_dir": route.project_dir,
                            "source": "telegram_private_voice_error",
                        },
                    ))
                    return IMHandleResult(
                        route=route,
                        mode="message",
                        response_text=prepared_prompt.immediate_reply_text,
                    )
                prompt_message = prepared_prompt.message
                await self._maybe_complete_owner_onboarding_from_reply(
                    route=route,
                    message=prompt_message,
                )
                await self._record_group_inbound(route, message)
                await self._record_private_inbound(route, prompt_message)
                lightweight_outcome = await self._handle_telegram_group_lightweight_pipeline(
                    channel=channel,
                    route=route,
                    message=message,
                )
                if lightweight_outcome.skip_prompt:
                    return IMHandleResult(route=route, mode="message")
                self._maybe_schedule_group_enrichment(route, message)
                return await self._process_routed_message(channel, route, prompt_message)
        finally:
            self._clear_active_inbound_conversation(conversation_key)

    async def _run_prompt(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        self._begin_generation(route=route, inbound=inbound)
        self._begin_telegram_live_generation(route=route)
        typing_task = self._maybe_start_telegram_typing_loop(
            channel=channel,
            conversation=inbound.conversation,
        )
        try:
            response_text = await self._runtime.run_prompt(
                route,
                _apply_direct_group_sender_header_for_prompt(inbound),
            )
            visible_reply = await self._deliver_prompt_response(
                channel=channel,
                route=route,
                inbound=inbound,
                response_text=response_text,
            )
            if visible_reply:
                self._remember_recent_generation(route=route, inbound=inbound)
            try:
                await self._maybe_schedule_commitment_followup(
                    channel=channel,
                    route=route,
                    inbound=inbound,
                    response_text=response_text,
                )
            except Exception:
                if (
                        self._generation_response_sent(route=route, inbound=inbound)
                        or self._was_recent_generation(route=route, inbound=inbound)
                ):
                    logger.opt(exception=True).warning(
                        "Follow-up scheduling failed after reply was already delivered session_id={} chat_id={}",
                        route.session_id,
                        inbound.conversation.chat_id,
                    )
                    return visible_reply
                raise
            return visible_reply
        finally:
            await self._stop_background_task(typing_task)
            self._clear_generation(route=route)

    async def _run_prompt_with_idle_timeout(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        if channel.name != "telegram":
            return await self._run_prompt(channel, route, inbound)

        prompt_task = asyncio.create_task(self._run_prompt(channel, route, inbound))
        try:
            return await self._await_prompt_task_with_idle_timeout(
                prompt_task=prompt_task,
                route=route,
            )
        finally:
            if not prompt_task.done():
                await self._runtime.cancel_session(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                )
                prompt_task.cancel()
                await asyncio.gather(prompt_task, return_exceptions=True)

    async def _await_prompt_task_with_idle_timeout(
            self,
            *,
            prompt_task: asyncio.Task[str | None],
            route: IMRoute,
    ) -> str | None:
        last_activity_ms = await self._session_activity_timestamp_ms(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        if last_activity_ms <= 0:
            last_activity_ms = int(time.time() * 1000)

        poll_seconds = max(self._TELEGRAM_IDLE_TIMEOUT_POLL_SECONDS, 0.01)
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(prompt_task), timeout=poll_seconds)
            except asyncio.TimeoutError:
                current_activity_ms = await self._session_activity_timestamp_ms(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                )
                if current_activity_ms > last_activity_ms:
                    last_activity_ms = current_activity_ms
                    continue

                has_tool_activity = await self._session_has_tool_activity(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                )
                if has_tool_activity:
                    recovery_timeout_ms = int(
                        1000 * max(self._TELEGRAM_TOOL_WAIT_RECOVERY_SECONDS, 0.01)
                    )
                    if int(time.time() * 1000) - last_activity_ms >= recovery_timeout_ms:
                        session_active = await self._runtime.is_session_active(
                            project_dir=route.project_dir,
                            session_id=route.session_id,
                        )
                        if not session_active:
                            raise _PromptToolWaitRecoveryError(
                                "telegram tool-wait recovery"
                            )

                idle_timeout_ms = int(
                    1000 * (
                        self._TELEGRAM_TOOL_IDLE_TIMEOUT_SECONDS
                        if has_tool_activity
                        else self._TELEGRAM_PROMPT_IDLE_TIMEOUT_SECONDS
                    )
                )
                if int(time.time() * 1000) - last_activity_ms < idle_timeout_ms:
                    continue
                raise _PromptIdleTimeoutError("telegram prompt idle timeout")

    async def _session_activity_timestamp_ms(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> int:
        try:
            async def _run() -> SessionHistoryStats:
                return await Session.history_stats(session_id)

            stats = await Instance.provide(project_dir, _run)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to read session history stats for timeout monitor session_id={}",
                session_id,
            )
            return 0
        return max(
            int(stats.message_updated_at or 0),
            int(stats.part_updated_at or 0),
        )

    async def _telegram_idle_timeout_seconds(self, project_dir: str, session_id: str) -> float:
        if await self._session_has_tool_activity(project_dir=project_dir, session_id=session_id):
            return self._TELEGRAM_TOOL_IDLE_TIMEOUT_SECONDS
        return self._TELEGRAM_PROMPT_IDLE_TIMEOUT_SECONDS

    async def _session_has_tool_activity(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        try:
            async def _run() -> list[MessageWithParts]:
                return await Session.stream_messages(session_id)

            messages = await Instance.provide(project_dir, _run)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to inspect session tool activity for timeout monitor session_id={}",
                session_id,
            )
            return False
        for message in reversed(messages):
            if not isinstance(message.info, AssistantMessage):
                continue
            for part in message.parts:
                if isinstance(part, ToolPart):
                    return True
        return False

    async def _deliver_prompt_response(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
            response_text: str | None,
    ) -> str | None:
        tool_delivery = CurrentChatToolDelivery()
        if channel.name == "telegram":
            tool_delivery = await self._telegram_current_chat_delivery(route=route, inbound=inbound)
            if tool_delivery.suppress_direct_reply:
                self._mark_generation_response_sent(route=route, inbound=inbound)
                self._remember_recent_generation(route=route, inbound=inbound)
                if tool_delivery.log_text:
                    await self._record_chat_reply(route, inbound, tool_delivery.log_text)
                return None
        if not response_text:
            return response_text

        response_text, attachments = extract_outbound_attachments(response_text)
        response_text = self._consume_pending_telegram_early_ack(
            route=route,
            text=response_text,
        )
        if channel.name == "telegram":
            response_text = _suppress_telegram_status_reply_text(response_text)
            response_text = _collapse_duplicated_im_reply_text(response_text)
        if not response_text and not attachments:
            return None
        delivery_text = response_text
        metadata = {
            "session_id": route.session_id,
            "project_dir": route.project_dir,
        }
        native_plan = None
        if channel.name == "telegram":
            native_plan = await self._telegram_native.plan_reply(
                inbound=inbound,
                response_text=response_text,
            )
            delivery_text = native_plan.delivery_text(response_text)
            metadata.update(native_plan.metadata())
        visible_reply = (
            native_plan.visible_reply(delivery_text, attachment_count=len(attachments))
            if native_plan is not None
            else delivery_text or (f"[{len(attachments)} attachment(s)]" if attachments else "")
        )
        claimed_outbound = False
        if not attachments:
            claimed_outbound = self._claim_outbound_text_send(
                conversation=inbound.conversation,
                text=delivery_text,
            )
            if not claimed_outbound:
                logger.debug(
                    "Skip duplicate IM outbound before channel send chat_id={} preview={}",
                    inbound.conversation.chat_id,
                    delivery_text[:80],
                )
                return visible_reply or None
        if channel.name == "telegram":
            await self._maybe_send_telegram_voice_reply(
                channel=channel,
                route=route,
                inbound=inbound,
                response_text=delivery_text,
                voice_sent_by_tool=tool_delivery.voice_sent_by_tool if channel.name == "telegram" else False,
            )
        try:
            if delivery_text or attachments:
                self._mark_generation_response_sent(route=route, inbound=inbound)
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=delivery_text,
                attachments=attachments,
                reply_to_message_id=inbound.message_id,
                metadata=metadata,
            ))
        except Exception:
            self._mark_generation_response_unsent(route=route, inbound=inbound)
            if claimed_outbound:
                self._release_outbound_text_send(
                    conversation=inbound.conversation,
                    text=delivery_text,
                )
            raise
        if visible_reply:
            await self._record_chat_reply(route, inbound, visible_reply)
        if delivery_text and not attachments:
            self._remember_outbound_text(
                conversation=inbound.conversation,
                text=delivery_text,
            )
        await self._maybe_capture_group_rule(
            route=route,
            inbound=inbound,
            response_text=response_text,
        )
        return visible_reply or None

    async def _maybe_send_telegram_voice_reply(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
            response_text: str,
            voice_sent_by_tool: bool = False,
    ) -> None:
        if channel.name != "telegram":
            return
        if voice_sent_by_tool:
            return
        normalized_text = str(response_text or "").strip()
        if not TelegramVoiceReplyDecisionService.is_speakable(normalized_text):
            return

        tts_settings = self._telegram_tts_settings(channel)
        decision = await TelegramVoiceReplyDecisionService.decide(
            auto_mode=tts_settings.auto,
            inbound=inbound,
            response_text=normalized_text,
            recent_context=self._telegram_voice_recent_context(route=route, inbound=inbound),
        )
        if not decision.should_send_voice:
            return

        artifact = None
        try:
            await self._maybe_send_telegram_record_voice_action(
                channel=channel,
                conversation=inbound.conversation,
            )
            artifact = await We0SpeechService.synthesize(
                normalized_text,
                model_selector=tts_settings.model,
                voice=tts_settings.voice,
                project_root=route.project_dir,
            )
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                attachments=[IMAttachment(
                    kind="voice",
                    path=artifact.path,
                    filename=Path(artifact.path).name,
                    mime="audio/ogg",
                )],
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                    "source": "telegram_auto_tts",
                },
            ))
            self._record_telegram_generation_delivery(
                route=route,
                inbound=inbound,
                delivery=CurrentChatToolDelivery(
                    voice_sent_by_tool=True,
                ),
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send Telegram auto TTS voice reply session_id={} chat_id={}",
                route.session_id,
                inbound.conversation.chat_id,
            )
        finally:
            if artifact is not None:
                await We0SpeechService.cleanup(artifact)

    async def _maybe_send_telegram_record_voice_action(
            self,
            *,
            channel: BaseIMChannel,
            conversation: IMConversationRef,
    ) -> None:
        if channel.name != "telegram":
            return
        try:
            await channel.send(IMOutboundMessage(
                conversation=conversation,
                text="",
                metadata={
                    "source": "telegram_record_voice",
                    "telegram_chat_action": "record_voice",
                },
            ))
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send Telegram record_voice action chat_id={} thread_id={}",
                conversation.chat_id,
                conversation.thread_id,
            )

    async def _maybe_capture_group_rule(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
            response_text: str,
    ) -> None:
        if not _is_group_message(inbound):
            return
        if inbound.conversation.platform != "telegram":
            return
        normalized_response = response_text.strip()
        if not normalized_response:
            return
        try:
            await self._group_rule_capture.capture_turn(
                project_dir=route.project_dir,
                chat_id=inbound.conversation.chat_id,
                user_text=inbound.text,
                assistant_text=normalized_response,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to capture Telegram group rule chat_id={} session_id={}",
                inbound.conversation.chat_id,
                route.session_id,
            )

    async def _maybe_schedule_commitment_followup(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
            response_text: str | None,
    ) -> bool:
        if channel.name != "telegram":
            return False
        summary = await self._runtime.summarize_last_turn(route, inbound)
        decision = await self._commitment_followup.decide(CommitmentFollowupRequest(
            project_dir=route.project_dir,
            response_text=response_text or "",
            had_tool_calls=summary.had_tool_calls,
            user_variant=summary.user_variant,
        ))
        if decision.action != "followup":
            return False
        logger.info(
            "[IMService] scheduling commitment follow-up session_id={} reason={}",
            route.session_id,
            decision.reason,
        )
        self._spawn(self._run_commitment_followup(
            channel=channel,
            route=route,
            inbound=inbound,
        ))
        return True

    async def _run_commitment_followup(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        await asyncio.sleep(self._commitment_followup.FOLLOWUP_DELAY_SECONDS)
        async with self._execution_lock(self._execution_key(inbound.conversation)):
            if not await self._should_continue_commitment_followup(route=route, inbound=inbound):
                return
            self._begin_generation(route=route, inbound=inbound)
            self._begin_telegram_live_generation(route=route)
            typing_task = self._maybe_start_telegram_typing_loop(
                channel=channel,
                conversation=inbound.conversation,
            )
            try:
                response_text = await self._runtime.run_commitment_followup(route, inbound)
                visible_reply = await self._deliver_prompt_response(
                    channel=channel,
                    route=route,
                    inbound=inbound,
                    response_text=response_text,
                )
                if visible_reply:
                    self._remember_recent_generation(route=route, inbound=inbound)
            finally:
                self._clear_pending_telegram_early_ack(route=route)
                self._clear_telegram_live_generation(route=route)
                self._clear_generation(route=route)
                await self._stop_background_task(typing_task)

    async def _handle_telegram_command(
            self,
            channel: BaseIMChannel,
            message: IMInboundMessage,
            *,
            project_dir: str | None,
            session_id: str | None,
    ) -> IMHandleResult | None:
        result = await self._telegram_commands.handle(
            self,
            channel,
            message,
            project_dir=project_dir,
            session_id=session_id,
        )
        if result is None:
            return None
        if result.route is not None:
            await self._remember_telegram_session_directory(result.route, message)

        await channel.send(IMOutboundMessage(
            conversation=message.conversation,
            text=result.text,
            actions=result.actions,
            reply_to_message_id=message.message_id,
            metadata={
                "session_id": result.route.session_id if result.route else None,
                "project_dir": result.route.project_dir if result.route else None,
                "source": "telegram_command",
            },
        ))
        return IMHandleResult(route=result.route, mode="message", response_text=result.text)

    @staticmethod
    async def _remember_telegram_session_directory(
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if message.conversation.platform != "telegram":
            return
        try:
            await TelegramSessionDirectoryService.remember_route(
                route=route,
                message=message,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to remember Telegram session directory chat_id={} session_id={}",
                message.conversation.chat_id,
                route.session_id,
            )

    async def _handle_pending_reply(
            self,
            channel: BaseIMChannel,
            message: IMInboundMessage,
            pending: IMPendingPermission,
    ) -> IMHandleResult | None:
        conversation_key = message.conversation.key()
        if bool(pending.metadata.get("owner_routed")):
            if _owner_permission_request_id(message.text) is None:
                if _looks_like_manual_permission_reply(message.text):
                    text = "Use the approval buttons on the pending permission request. Typed replies do not authorize IM actions."
                    await channel.send(IMOutboundMessage(
                        conversation=message.conversation,
                        text=text,
                        reply_to_message_id=message.message_id,
                    ))
                    return IMHandleResult(mode="invalid_reply", response_text=text)
                return None
        try:
            if pending.requester_id and message.sender_id != pending.requester_id:
                text = _unauthorized_reply_text(pending)
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text=text,
                    reply_to_message_id=message.message_id,
                ))
                return IMHandleResult(mode="invalid_reply", response_text=text)
            reply, note = parse_permission_reply(message.text)
            resolved = self._resolve_pending(conversation_key)
            await self._runtime.reply_permission(
                pending.request_id,
                reply,
                note,
                pending.project_dir,
            )
            await self._delete_pending_prompt(channel, message.conversation, resolved)
            return IMHandleResult(mode="permission_reply")
        except ValueError as exc:
            prompt_payload = _pending_permission_payload(pending)
            prompt = format_permission_prompt(prompt_payload)
            actions = build_permission_actions(prompt_payload)
            text = f"{exc}\n\n{prompt}"
            result = await channel.send(IMOutboundMessage(
                conversation=message.conversation,
                text=text,
                actions=actions,
                reply_to_message_id=message.message_id,
            ))
            self._remember_pending_prompt_delivery(pending, result)
            return IMHandleResult(mode="invalid_reply", response_text=text)

    def _ensure_bus_subscriptions(self) -> None:
        if self._bus_unsubscribers:
            return
        self._bus_unsubscribers.append(Bus.on_event(self._on_bus_message))

    def _on_bus_message(self, msg: Any) -> None:
        if msg.type not in {
            BusEvents.PermissionAsked.type,
            BusEvents.PermissionReplied.type,
            BusEvents.MessageUpdated.type,
            BusEvents.MessagePartUpdated.type,
            BusEvents.MessagePartDelta.type,
        }:
            return
        try:
            project_dir = _normalize_project_dir(Instance.directory())
        except LookupError:
            return
        self._spawn(self._dispatch_bus_message(project_dir, msg))

    async def _dispatch_bus_message(self, project_dir: str, msg: Any) -> None:
        session_id = self._bus_session_id(msg)
        if not session_id:
            return
        target = self._session_targets.get((project_dir, session_id))
        if target is None:
            return
        channel = self.get_channel(target.channel_name)
        if channel is None:
            logger.debug(f"Skip IM bus dispatch without channel {target.channel_name}")
            return
        if msg.type == BusEvents.MessageUpdated.type:
            await self._on_message_updated(channel, target, msg.payload)
            return
        if msg.type == BusEvents.MessagePartUpdated.type:
            await self._on_message_part_updated(channel, target, msg.payload)
            return
        if msg.type == BusEvents.MessagePartDelta.type:
            await self._on_message_part_delta(channel, target, msg.payload)
            return
        if msg.type == BusEvents.PermissionReplied.type:
            await self._on_permission_replied(channel, target, msg.payload)
            return
        await self._on_permission_asked(channel, target, msg.payload)

    @staticmethod
    def _bus_session_id(msg: Any) -> str | None:
        if msg.type == BusEvents.MessageUpdated.type:
            payload = cast(MessageUpdatedPayload, msg.payload)
            return str(payload.info.session_id or "").strip() or None
        if msg.type == BusEvents.MessagePartUpdated.type:
            payload = cast(MessagePartUpdatedPayload, msg.payload)
            return str(payload.part.session_id or "").strip() or None
        if msg.type == BusEvents.MessagePartDelta.type:
            payload = cast(MessagePartDeltaPayload, msg.payload)
            return str(payload.session_id or "").strip() or None
        if msg.type == BusEvents.PermissionAsked.type:
            payload = cast(PermissionAskedPayload, msg.payload)
            return str(payload.session_id or "").strip() or None
        if msg.type == BusEvents.PermissionReplied.type:
            payload = cast(PermissionRepliedPayload, msg.payload)
            return str(payload.session_id or "").strip() or None
        return None

    async def _on_permission_asked(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: PermissionAskedPayload,
    ) -> None:
        if payload.session_id != target.session_id:
            return
        owner_routed = await self._build_owner_permission_prompt(target=target, payload=payload)
        if owner_routed is None and await self._should_reject_non_owner_private_permission(target):
            await self._runtime.reply_permission(
                payload.id,
                "reject",
                None,
                target.project_dir,
            )
            await channel.send(IMOutboundMessage(
                conversation=target.conversation,
                text=_non_owner_private_permission_text(target.request_text),
                reply_to_message_id=target.reply_to_message_id,
                metadata={"session_id": target.session_id, "request_id": payload.id},
            ))
            return
        if owner_routed is not None:
            self._owner_pending_permissions[payload.id] = owner_routed.pending
            if owner_routed.source_requires_owner_block:
                self._owner_permission_sources[target.conversation.key()] = payload.id
            owner_target = _IMSessionTarget(
                project_dir=target.project_dir,
                session_id=target.session_id,
                channel_name=channel.name,
                conversation=owner_routed.conversation,
                reply_to_message_id=None,
                requester_id=owner_routed.pending.requester_id or "",
                requester_name=owner_routed.pending.requester_name,
                request_text=target.request_text,
                restrict_to_requester=False,
            )
            self._set_pending(owner_routed.conversation.key(), owner_routed.pending, channel, owner_target)
            result = await channel.send(IMOutboundMessage(
                conversation=owner_routed.conversation,
                text=owner_routed.text,
                actions=owner_routed.actions,
                metadata={"session_id": target.session_id, "request_id": payload.id},
            ))
            self._remember_pending_prompt_delivery(owner_routed.pending, result, replace=True)
            if target.conversation.key() != owner_routed.conversation.key():
                await channel.send(IMOutboundMessage(
                    conversation=target.conversation,
                    text=_owner_approval_wait_text(target.request_text),
                    reply_to_message_id=target.reply_to_message_id,
                    metadata={"session_id": target.session_id, "request_id": payload.id},
                ))
            return

        pending = IMPendingPermission(
            request_id=payload.id,
            session_id=payload.session_id,
            project_dir=target.project_dir,
            requester_id=target.requester_id if target.restrict_to_requester else None,
            requester_name=target.requester_name if target.restrict_to_requester else None,
            expires_at=_expires_at(self._routing.pending_timeout_seconds),
            permission=payload.permission,
            patterns=list(payload.patterns),
            message=payload.message,
            always=list(payload.always),
            metadata=dict(payload.metadata),
        )
        self._set_pending(target.conversation.key(), pending, channel, target)
        result = await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=format_permission_prompt(payload),
            actions=build_permission_actions(payload),
            reply_to_message_id=target.reply_to_message_id,
            metadata={"session_id": target.session_id, "request_id": payload.id},
        ))
        self._remember_pending_prompt_delivery(pending, result, replace=True)

    async def _on_permission_replied(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: Any,
    ) -> None:
        request_id = payload.request_id
        # 查找并移除匹配的 pending permission
        for conv_key, pending in list(self._pending.items()):
            if isinstance(pending, IMPendingPermission) and pending.request_id == request_id:
                removed = self._resolve_pending(conv_key)
                await self._delete_pending_prompt(channel, target.conversation, removed)
                break

    async def _on_message_updated(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: MessageUpdatedPayload,
    ) -> None:
        info = payload.info
        if not isinstance(info, AssistantMessage):
            return
        if info.session_id != target.session_id:
            return
        self._note_telegram_live_message(
            project_dir=target.project_dir,
            session_id=target.session_id,
            message_id=info.id,
        )
        if info.finish == "tool_calls":
            await self._maybe_send_telegram_tool_reaction(channel, target, info)
            return
        if info.time.completed is None or not info.finish or info.finish in {"tool_calls", "unknown"}:
            return

        delivery_key = (_normalize_project_dir(target.project_dir), info.id)
        if delivery_key in self._forwarded_assistant_messages:
            return
        relay_context = await self._resolve_assistant_relay_context(info.parent_id)
        if relay_context is None:
            return

        parts = await Session.parts(info.id)
        text = render_assistant_text(MessageWithParts(info=info, parts=parts))
        if not text:
            return
        if not self._claim_outbound_text_send(
                conversation=target.conversation,
                text=text,
        ):
            self._forwarded_assistant_messages.add(delivery_key)
            logger.debug(
                "Skip duplicate IM relay outbound chat_id={} message_id={} preview={}",
                target.conversation.chat_id,
                info.id,
                text[:80],
            )
            return

        self._forwarded_assistant_messages.add(delivery_key)
        try:
            await channel.send(IMOutboundMessage(
                conversation=target.conversation,
                text=text,
                reply_to_message_id=target.reply_to_message_id,
                metadata=relay_context.outbound_metadata(
                    session_id=target.session_id,
                    message_id=info.id,
                ),
            ))
        except Exception:
            self._release_outbound_text_send(
                conversation=target.conversation,
                text=text,
            )
            raise
        self._remember_outbound_text(
            conversation=target.conversation,
            text=text,
        )

    async def _on_message_part_updated(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: MessagePartUpdatedPayload,
    ) -> None:
        if channel.name != "telegram":
            return
        part = payload.part
        if part.session_id != target.session_id:
            return
        if isinstance(part, TextPart):
            self._note_telegram_live_text_part(target=target, part=part)
            self._maybe_schedule_telegram_live_draft(
                channel=channel,
                target=target,
            )
            return
        if not isinstance(part, ToolPart):
            return
        if not isinstance(part.state, ToolStateRunning):
            return
        await self._maybe_send_telegram_tool_reaction_for_running_part(
            channel=channel,
            target=target,
            part=part,
        )

    async def _on_message_part_delta(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: MessagePartDeltaPayload,
    ) -> None:
        if channel.name != "telegram":
            return
        if payload.session_id != target.session_id:
            return
        if payload.field != "text" or not payload.delta:
            return
        self._note_telegram_live_text_delta(
            project_dir=target.project_dir,
            session_id=target.session_id,
            message_id=payload.message_id,
            part_id=payload.part_id,
            delta=payload.delta,
        )
        self._maybe_schedule_telegram_live_draft(
            channel=channel,
            target=target,
        )

    def _remember_session_target(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        self._ensure_group_state(route, message)
        self._session_targets[_session_key(route.project_dir, route.session_id)] = _IMSessionTarget(
            project_dir=_normalize_project_dir(route.project_dir),
            session_id=route.session_id,
            channel_name=channel.name,
            conversation=message.conversation,
            reply_to_message_id=message.message_id,
            requester_id=message.sender_id,
            requester_name=message.sender_name,
            request_text=message.text,
            restrict_to_requester=self._routing.restrict_group_interactions_to_requester and _is_group_message(message),
        )

    def _begin_telegram_live_generation(self, *, route: IMRoute) -> None:
        if route.conversation.platform != "telegram":
            return
        key = _session_key(route.project_dir, route.session_id)
        state = self._telegram_live_text_by_session.setdefault(
            key,
            _TelegramLiveTextMirror(),
        )
        state.reset()
        if _is_private_telegram_conversation(route.conversation):
            self._telegram_live_drafts_by_session[key] = _TelegramLiveDraftState()

    def _clear_telegram_live_generation(self, *, route: IMRoute) -> None:
        key = _session_key(route.project_dir, route.session_id)
        self._telegram_live_text_by_session.pop(key, None)
        draft_state = self._telegram_live_drafts_by_session.pop(key, None)
        if draft_state is not None and draft_state.flush_task is not None and not draft_state.flush_task.done():
            draft_state.flush_task.cancel()

    def _close_telegram_live_generation(self, *, route: IMRoute) -> None:
        draft_state = self._telegram_live_drafts_by_session.get(
            _session_key(route.project_dir, route.session_id)
        )
        if draft_state is None:
            return
        draft_state.closed = True
        if draft_state.flush_task is not None and not draft_state.flush_task.done():
            draft_state.flush_task.cancel()

    def _note_telegram_live_message(
            self,
            *,
            project_dir: str,
            session_id: str,
            message_id: str,
    ) -> None:
        state = self._telegram_live_text_by_session.get(_session_key(project_dir, session_id))
        if state is None:
            return
        state.note_message(message_id=message_id)

    def _note_telegram_live_text_delta(
            self,
            *,
            project_dir: str,
            session_id: str,
            message_id: str,
            part_id: str,
            delta: str,
    ) -> None:
        state = self._telegram_live_text_by_session.get(_session_key(project_dir, session_id))
        if state is None:
            return
        state.apply_delta(
            message_id=message_id,
            part_id=part_id,
            delta=delta,
        )

    def _note_telegram_live_text_part(
            self,
            *,
            target: _IMSessionTarget,
            part: TextPart,
    ) -> None:
        state = self._telegram_live_text_by_session.get(
            _session_key(target.project_dir, target.session_id)
        )
        if state is None:
            return
        state.apply_part(part)

    def _current_telegram_live_text(
            self,
            *,
            project_dir: str,
            session_id: str,
            message_id: str | None = None,
    ) -> str:
        state = self._telegram_live_text_by_session.get(_session_key(project_dir, session_id))
        if state is None:
            return ""
        return state.render_text(message_id=message_id)

    def _render_telegram_live_draft_text(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> str:
        text = self._current_telegram_live_text(
            project_dir=project_dir,
            session_id=session_id,
        )
        text = self._strip_pending_telegram_early_ack(
            project_dir=project_dir,
            session_id=session_id,
            text=text,
        )
        text = _suppress_telegram_status_reply_text(text)
        return _collapse_duplicated_im_reply_text(text)

    def _maybe_schedule_telegram_live_draft(
            self,
            *,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
    ) -> None:
        if not channel.supports_live_text_drafts():
            return
        if not _is_private_telegram_conversation(target.conversation):
            return
        key = _session_key(target.project_dir, target.session_id)
        state = self._telegram_live_drafts_by_session.get(key)
        if state is None or state.closed:
            return
        text = self._render_telegram_live_draft_text(
            project_dir=target.project_dir,
            session_id=target.session_id,
        )
        if len(text) < self._TELEGRAM_LIVE_DRAFT_MIN_CHARS:
            return
        if text == state.last_sent_text:
            return
        now = time.monotonic()
        elapsed = now - state.last_sent_at
        delay = max(self._TELEGRAM_LIVE_DRAFT_MIN_INTERVAL_SECONDS - elapsed, 0.0)
        if state.flush_task is not None and not state.flush_task.done():
            return
        state.flush_task = self._spawn(self._flush_telegram_live_draft(
            target=target,
            delay=delay,
        ))

    async def _flush_telegram_live_draft(
            self,
            *,
            target: _IMSessionTarget,
            delay: float,
    ) -> None:
        key = _session_key(target.project_dir, target.session_id)
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            state = self._telegram_live_drafts_by_session.get(key)
            if state is None or state.closed:
                return
            text = self._render_telegram_live_draft_text(
                project_dir=target.project_dir,
                session_id=target.session_id,
            )
            if len(text) < self._TELEGRAM_LIVE_DRAFT_MIN_CHARS or text == state.last_sent_text:
                return
            await TelegramNativeControl.send_message_draft_from_settings(
                chat_id=target.conversation.chat_id,
                text=text,
                project_root=target.project_dir,
            )
            state.last_sent_text = text
            state.last_sent_at = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception:
            state = self._telegram_live_drafts_by_session.get(key)
            if state is not None:
                state.closed = True
            logger.opt(exception=True).debug(
                "Failed to send Telegram live draft chat_id={} session_id={}",
                target.conversation.chat_id,
                target.session_id,
            )
        finally:
            state = self._telegram_live_drafts_by_session.get(key)
            current_task = asyncio.current_task()
            if state is not None and state.flush_task is current_task:
                state.flush_task = None
            if state is not None and not state.closed:
                channel = self.get_channel(target.channel_name)
                if channel is not None:
                    self._maybe_schedule_telegram_live_draft(
                        channel=channel,
                        target=target,
                    )

    def _should_skip_duplicate_outbound_text(
            self,
            *,
            conversation: IMConversationRef,
            text: str,
    ) -> bool:
        return not self._claim_outbound_text_send(
            conversation=conversation,
            text=text,
        )

    def _claim_outbound_text_send(
            self,
            *,
            conversation: IMConversationRef,
            text: str,
    ) -> bool:
        normalized = str(text or "").strip()
        if not normalized:
            return True
        now = time.monotonic()
        expired = [
            key
            for key, timestamp in self._recent_outbound_texts.items()
            if now - timestamp >= self._OUTBOUND_TEXT_DEDUP_TTL_SECONDS
        ]
        for key in expired:
            self._recent_outbound_texts.pop(key, None)
        dedupe_key = (conversation.key(), normalized)
        previous = self._recent_outbound_texts.get(dedupe_key)
        if previous is not None and now - previous < self._OUTBOUND_TEXT_DEDUP_TTL_SECONDS:
            return False
        if dedupe_key in self._inflight_outbound_texts:
            return False
        self._inflight_outbound_texts.add(dedupe_key)
        self._recent_outbound_texts[dedupe_key] = now
        return True

    async def _should_continue_commitment_followup(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> bool:
        try:
            current_route = await self._runtime.resolve_route(
                inbound,
                project_dir=route.project_dir,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to resolve current route before commitment follow-up session_id={} chat_id={}",
                route.session_id,
                inbound.conversation.chat_id,
            )
            return True

        if current_route.session_id != route.session_id:
            logger.debug(
                "Skip stale commitment follow-up because conversation moved to a different session old_session_id={} new_session_id={} chat_id={}",
                route.session_id,
                current_route.session_id,
                inbound.conversation.chat_id,
            )
            return False

        target = self._session_targets.get(_session_key(route.project_dir, route.session_id))
        if target is None:
            return True
        original_message_id = str(inbound.message_id or "").strip()
        current_message_id = str(target.reply_to_message_id or "").strip()
        if original_message_id and current_message_id and original_message_id != current_message_id:
            logger.debug(
                "Skip stale commitment follow-up because a newer inbound is now bound to the same session session_id={} old_message_id={} new_message_id={} chat_id={}",
                route.session_id,
                original_message_id,
                current_message_id,
                inbound.conversation.chat_id,
            )
            return False
        return True

    def _remember_outbound_text(
            self,
            *,
            conversation: IMConversationRef,
            text: str,
    ) -> None:
        normalized = str(text or "").strip()
        if not normalized:
            return
        dedupe_key = (conversation.key(), normalized)
        self._recent_outbound_texts[dedupe_key] = time.monotonic()
        self._inflight_outbound_texts.discard(dedupe_key)

    def _release_outbound_text_send(
            self,
            *,
            conversation: IMConversationRef,
            text: str,
    ) -> None:
        normalized = str(text or "").strip()
        if not normalized:
            return
        dedupe_key = (conversation.key(), normalized)
        self._inflight_outbound_texts.discard(dedupe_key)
        self._recent_outbound_texts.pop(dedupe_key, None)

    def _prune_recent_generations(self) -> None:
        now = time.monotonic()
        expired = [
            key
            for key, record in self._recent_generations.items()
            if now - record.completed_at >= self._RECENT_GENERATION_TTL_SECONDS
        ]
        for key in expired:
            self._recent_generations.pop(key, None)

    def _begin_generation(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        self._active_generations[_session_key(route.project_dir, route.session_id)] = _IMActiveGenerationState(
            inbound_message_id=str(inbound.message_id or "").strip() or None,
            response_sent=False,
        )

    def _mark_generation_response_sent(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        self._close_telegram_live_generation(route=route)
        key = _session_key(route.project_dir, route.session_id)
        state = self._active_generations.get(key)
        inbound_message_id = str(inbound.message_id or "").strip() or None
        if state is None:
            self._active_generations[key] = _IMActiveGenerationState(
                inbound_message_id=inbound_message_id,
                response_sent=True,
            )
            return
        state.inbound_message_id = inbound_message_id
        state.response_sent = True

    def _mark_generation_response_unsent(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        key = _session_key(route.project_dir, route.session_id)
        state = self._active_generations.get(key)
        inbound_message_id = str(inbound.message_id or "").strip() or None
        if state is None or state.inbound_message_id != inbound_message_id:
            return
        state.response_sent = False

    def _clear_generation(
            self,
            *,
            route: IMRoute,
    ) -> None:
        self._active_generations.pop(
            _session_key(route.project_dir, route.session_id),
            None,
        )

    def _generation_response_sent(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> bool:
        key = _session_key(route.project_dir, route.session_id)
        state = self._active_generations.get(key)
        if state is None or not state.response_sent:
            return False
        inbound_message_id = str(inbound.message_id or "").strip() or None
        return state.inbound_message_id == inbound_message_id

    def _remember_recent_generation(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        inbound_message_id = str(inbound.message_id or "").strip()
        if not inbound_message_id:
            return
        self._prune_recent_generations()
        self._recent_generations[_session_key(route.project_dir, route.session_id)] = _IMRecentGeneration(
            inbound_message_id=inbound_message_id,
            completed_at=time.monotonic(),
        )

    def _was_recent_generation(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> bool:
        inbound_message_id = str(inbound.message_id or "").strip()
        if not inbound_message_id:
            return False
        self._prune_recent_generations()
        record = self._recent_generations.get(_session_key(route.project_dir, route.session_id))
        if record is None:
            return False
        return record.inbound_message_id == inbound_message_id

    def _record_telegram_generation_delivery(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
            delivery: CurrentChatToolDelivery,
    ) -> None:
        if not delivery.has_any:
            return
        CurrentChatDeliveryReceiptRegistry.record(
            session_id=route.session_id,
            conversation=inbound.conversation,
            inbound_message_id=str(inbound.message_id or "").strip() or None,
            delivery=delivery,
        )

    async def _telegram_current_chat_delivery(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        receipt_delivery = CurrentChatDeliveryReceiptRegistry.delivery_for_generation(
            session_id=route.session_id,
            inbound_message_id=str(inbound.message_id or "").strip() or None,
            conversation=inbound.conversation,
        )
        if receipt_delivery.has_any:
            return receipt_delivery
        return await self._runtime.detect_current_chat_tool_delivery(route, inbound)

    def _current_telegram_tool_early_ack_text(
            self,
            *,
            project_dir: str,
            session_id: str,
            message_id: str,
            fallback_text: str,
    ) -> str:
        normalized_fallback = str(fallback_text or "").strip()
        if normalized_fallback:
            return normalized_fallback
        return self._current_telegram_live_text(
            project_dir=project_dir,
            session_id=session_id,
            message_id=message_id,
        )

    async def _maybe_send_telegram_tool_reaction(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            info: AssistantMessage,
    ) -> None:
        if channel.name != "telegram":
            return
        if not target.reply_to_message_id:
            return

        delivery_key = (_normalize_project_dir(target.project_dir), info.id)
        if delivery_key in self._tool_reacted_assistant_messages:
            return

        parts = await Session.parts(info.id)
        tool_name = self._extract_running_tool_name(parts)
        if not tool_name:
            return
        early_ack_text = self._current_telegram_tool_early_ack_text(
            project_dir=target.project_dir,
            session_id=target.session_id,
            message_id=info.id,
            fallback_text=self._extract_tool_reaction_early_response(parts),
        )
        await self._send_telegram_tool_reaction(
            channel=channel,
            target=target,
            message_id=info.id,
            tool_name=tool_name,
            early_ack_text=early_ack_text,
        )

    async def _maybe_send_telegram_tool_reaction_for_running_part(
            self,
            *,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            part: ToolPart,
    ) -> None:
        if channel.name != "telegram":
            return
        if not target.reply_to_message_id:
            return
        delivery_key = (_normalize_project_dir(target.project_dir), part.message_id)
        if delivery_key in self._tool_reacted_assistant_messages:
            return

        parts = await Session.parts(part.message_id)
        early_ack_text = self._current_telegram_tool_early_ack_text(
            project_dir=target.project_dir,
            session_id=target.session_id,
            message_id=part.message_id,
            fallback_text=self._extract_tool_reaction_early_response(parts),
        )
        await self._send_telegram_tool_reaction(
            channel=channel,
            target=target,
            message_id=part.message_id,
            tool_name=part.tool,
            early_ack_text=early_ack_text,
        )

    async def _send_telegram_tool_reaction(
            self,
            *,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            message_id: str,
            tool_name: str,
            early_ack_text: str,
    ) -> None:
        delivery_key = (_normalize_project_dir(target.project_dir), message_id)
        if delivery_key in self._tool_reacted_assistant_messages:
            return

        emoji = await self._tool_reaction.pick_emoji(TelegramToolReactionRequest(
            project_dir=target.project_dir,
            tool_name=tool_name,
            user_text=target.request_text,
            early_response=early_ack_text,
        ))
        emoji = TelegramReactionSupport.normalize(emoji)
        if not emoji:
            return

        self._tool_reacted_assistant_messages.add(delivery_key)
        reaction_metadata = {
            "session_id": target.session_id,
            "source": "telegram_tool_reaction",
            "telegram_reaction": emoji,
        }
        await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text="",
            reply_to_message_id=target.reply_to_message_id,
            metadata=reaction_metadata,
        ))

        normalized_early_ack = str(early_ack_text or "").strip()
        if not normalized_early_ack:
            return
        key = _session_key(target.project_dir, target.session_id)
        existing_early_ack = self._pending_telegram_early_ack_by_session.get(key)
        should_send_visible_ack = not (
            existing_early_ack is not None and existing_early_ack.visible_sent
        )
        self._remember_pending_telegram_early_ack(
            project_dir=target.project_dir,
            session_id=target.session_id,
            text=normalized_early_ack,
            visible_sent=True,
        )
        if not should_send_visible_ack:
            return
        await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=normalized_early_ack,
            reply_to_message_id=target.reply_to_message_id,
            metadata={
                "session_id": target.session_id,
                "source": "telegram_tool_early_ack",
            },
        ))

    def _maybe_start_telegram_typing_loop(
            self,
            *,
            channel: BaseIMChannel,
            conversation: IMConversationRef,
    ) -> asyncio.Task[Any] | None:
        if channel.name != "telegram":
            return None
        return self._spawn(self._run_telegram_typing_loop(
            channel=channel,
            conversation=conversation,
        ))

    async def _run_telegram_typing_loop(
            self,
            *,
            channel: BaseIMChannel,
            conversation: IMConversationRef,
    ) -> None:
        started_at = time.monotonic()
        interval_seconds = max(0.001, float(self._TELEGRAM_TYPING_LOOP_INTERVAL_SECONDS))
        start_delay_seconds = max(0.0, float(self._TELEGRAM_TYPING_LOOP_START_DELAY_SECONDS))
        max_seconds = max(interval_seconds, float(self._TELEGRAM_TYPING_LOOP_MAX_SECONDS))
        try:
            await asyncio.sleep(start_delay_seconds)
            while (time.monotonic() - started_at) < max_seconds:
                await channel.send(IMOutboundMessage(
                    conversation=conversation,
                    text="",
                    metadata={
                        "source": "telegram_typing_loop",
                        "telegram_chat_action": "typing",
                    },
                ))
                await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send Telegram typing loop chat_id={} thread_id={}",
                conversation.chat_id,
                conversation.thread_id,
            )

    @staticmethod
    async def _stop_background_task(task: asyncio.Task[Any] | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _process_routed_message(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> IMHandleResult:
        if not await self._should_process_group_message(route, message):
            return IMHandleResult(route=route, mode="message")
        prompt_message = message
        if self._was_recent_generation(route=route, inbound=prompt_message):
            logger.debug(
                "Skip duplicate IM turn after recent completion session_id={} chat_id={} message_id={}",
                route.session_id,
                prompt_message.conversation.chat_id,
                prompt_message.message_id,
            )
            return IMHandleResult(route=route, mode="message")
        session_key = _session_key(route.project_dir, route.session_id)
        session_active = session_key in self._active_runs or await self._runtime.is_session_active(
                project_dir=route.project_dir,
                session_id=route.session_id,
        )
        if session_active:
            active_generation = self._active_generations.get(session_key)
            inbound_message_id = str(prompt_message.message_id or "").strip() or None
            if (
                    active_generation is not None
                    and inbound_message_id
                    and inbound_message_id == active_generation.inbound_message_id
            ):
                logger.debug(
                    "Skip duplicate active IM inbound session_id={} chat_id={} message_id={}",
                    route.session_id,
                    prompt_message.conversation.chat_id,
                    prompt_message.message_id,
                )
                return IMHandleResult(route=route, mode="message")
            self._remember_session_target(channel, route, prompt_message)
            await self._runtime.enqueue_prompt(route, prompt_message)
            return IMHandleResult(route=route, mode="message")

        self._remember_session_target(channel, route, prompt_message)
        if session_key in self._active_runs or await self._runtime.is_session_active(
                project_dir=route.project_dir,
                session_id=route.session_id,
        ):
            active_generation = self._active_generations.get(session_key)
            inbound_message_id = str(prompt_message.message_id or "").strip() or None
            if (
                    active_generation is not None
                    and inbound_message_id
                    and inbound_message_id == active_generation.inbound_message_id
            ):
                logger.debug(
                    "Skip duplicate IM enqueue session_id={} chat_id={} message_id={}",
                    route.session_id,
                    prompt_message.conversation.chat_id,
                    prompt_message.message_id,
                )
                return IMHandleResult(route=route, mode="message")
            await self._runtime.enqueue_prompt(route, prompt_message)
            return IMHandleResult(route=route, mode="message")

        self._active_runs.add(session_key)
        try:
            try:
                response_text = await self._run_prompt_with_idle_timeout(
                    channel=channel,
                    route=route,
                    inbound=prompt_message,
                )
                if response_text is None:
                    response_text = await self._maybe_recover_missing_prompt_reply(
                        channel=channel,
                        route=route,
                        inbound=prompt_message,
                    )
                if response_text is None:
                    empty_result_recovery = await self._maybe_retry_telegram_empty_prompt_result(
                        route=route,
                        message=prompt_message,
                    )
                    if empty_result_recovery is not None:
                        return await self._execute_telegram_recovery(
                            channel=channel,
                            recovery=empty_result_recovery,
                        )
                return IMHandleResult(route=route, mode="message", response_text=response_text)
            except Exception as exc:
                recovery = await self._maybe_retry_telegram_stale_item_state_failure(
                    route=route,
                    message=prompt_message,
                    error=exc,
                )
                if recovery is None:
                    recovered = await self._maybe_retry_telegram_stale_context_failure(
                        route=route,
                        message=prompt_message,
                        error=exc,
                    )
                    if recovered is not None:
                        recovery = _TelegramPromptRecovery(
                            route=recovered[0],
                            message=recovered[1],
                            mode="fresh_session",
                        )
                if recovery is None:
                    recovered = await self._maybe_retry_telegram_context_limit_failure(
                        route=route,
                        message=prompt_message,
                        error=exc,
                    )
                    if recovered is not None:
                        recovery = _TelegramPromptRecovery(
                            route=recovered[0],
                            message=recovered[1],
                            mode="fresh_session",
                        )
                if recovery is not None:
                    return await self._execute_telegram_recovery(
                        channel=channel,
                        recovery=recovery,
                    )
                recovered_text = await self._maybe_send_completion_recovery(
                    channel=channel,
                    route=route,
                    inbound=prompt_message,
                    allow_incomplete=True,
                )
                if recovered_text is not None:
                    return IMHandleResult(route=route, mode="message", response_text=recovered_text)
                idle_recovery = await self._maybe_retry_telegram_idle_timeout_failure(
                    route=route,
                    message=prompt_message,
                    error=exc,
                )
                if idle_recovery is not None:
                    return await self._execute_telegram_recovery(
                        channel=channel,
                        recovery=idle_recovery,
                    )
                if (
                        self._generation_response_sent(route=route, inbound=prompt_message)
                        or self._was_recent_generation(route=route, inbound=prompt_message)
                ):
                    logger.warning(
                        "Suppressing terminal prompt error after reply already delivered session_id={} chat_id={} error={}",
                        route.session_id,
                        prompt_message.conversation.chat_id,
                        type(exc).__name__,
                    )
                    return IMHandleResult(route=route, mode="message")
                error_text = (
                    await self._send_timeout_reply(
                        channel=channel,
                        route=route,
                        inbound=prompt_message,
                    )
                    if isinstance(exc, _PromptIdleTimeoutError)
                    else await self._send_tool_wait_recovery_reply(
                        channel=channel,
                        route=route,
                        inbound=prompt_message,
                    )
                    if isinstance(exc, _PromptToolWaitRecoveryError)
                    else await self._send_prompt_failure_reply(
                        channel=channel,
                        route=route,
                        inbound=prompt_message,
                        error=exc,
                    )
                )
                return IMHandleResult(route=route, mode="message", response_text=error_text)
        finally:
            self._active_runs.discard(session_key)
            self._clear_pending_telegram_early_ack(route=route)
            self._clear_telegram_live_generation(route=route)

    async def _execute_telegram_recovery(
            self,
            *,
            channel: BaseIMChannel,
            recovery: _TelegramPromptRecovery,
    ) -> IMHandleResult:
        if (
                self._generation_response_sent(route=recovery.route, inbound=recovery.message)
                or self._was_recent_generation(route=recovery.route, inbound=recovery.message)
        ):
            logger.debug(
                "Skip Telegram recovery after response already sent session_id={} chat_id={} mode={}",
                recovery.route.session_id,
                recovery.message.conversation.chat_id,
                recovery.mode,
            )
            return IMHandleResult(route=recovery.route, mode="message")
        recovered_key = _session_key(recovery.route.project_dir, recovery.route.session_id)
        tracked_extra_run = False
        if recovery.mode == "fresh_session":
            self._remember_session_target(channel, recovery.route, recovery.message)
            if recovered_key not in self._active_runs:
                self._active_runs.add(recovered_key)
                tracked_extra_run = True
        try:
            if recovery.mode == "retry_last_turn":
                self._begin_telegram_live_generation(route=recovery.route)
                self._begin_generation(route=recovery.route, inbound=recovery.message)
                retry_of_message_id = recovery.retry_of_message_id
                if retry_of_message_id is None:
                    retry_of_message_id = await self._latest_assistant_message_id(
                        project_dir=recovery.route.project_dir,
                        session_id=recovery.route.session_id,
                    )
                retried_text = await self._runtime.retry_last_turn(
                    recovery.route,
                    retry_of_message_id=retry_of_message_id,
                )
                response_text = await self._deliver_prompt_response(
                    channel=channel,
                    route=recovery.route,
                    inbound=recovery.message,
                    response_text=retried_text,
                )
                if response_text:
                    self._remember_recent_generation(route=recovery.route, inbound=recovery.message)
            else:
                response_text = await self._run_prompt_with_idle_timeout(
                    channel=channel,
                    route=recovery.route,
                    inbound=recovery.message,
                )
            return IMHandleResult(
                route=recovery.route,
                mode="message",
                response_text=response_text,
            )
        except Exception as retry_exc:
            if recovery.mode == "retry_last_turn":
                fallback = await self._maybe_retry_telegram_stale_context_failure(
                    route=recovery.route,
                    message=recovery.message,
                    error=retry_exc,
                )
                if fallback is not None:
                    return await self._execute_telegram_recovery(
                        channel=channel,
                        recovery=_TelegramPromptRecovery(
                            route=fallback[0],
                            message=fallback[1],
                            mode="fresh_session",
                        ),
                    )
            recovered_text = await self._maybe_send_completion_recovery(
                channel=channel,
                route=recovery.route,
                inbound=recovery.message,
                allow_incomplete=True,
            )
            if recovered_text is not None:
                return IMHandleResult(
                    route=recovery.route,
                    mode="message",
                    response_text=recovered_text,
                )
            continued_retry = await self._maybe_continue_telegram_idle_timeout_retry(
                recovery=recovery,
                error=retry_exc,
            )
            if continued_retry is not None:
                return await self._execute_telegram_recovery(
                    channel=channel,
                    recovery=continued_retry,
                )
            if (
                    self._generation_response_sent(route=recovery.route, inbound=recovery.message)
                    or self._was_recent_generation(route=recovery.route, inbound=recovery.message)
            ):
                logger.warning(
                    "Suppressing terminal recovery error after reply already delivered session_id={} chat_id={} error={}",
                    recovery.route.session_id,
                    recovery.message.conversation.chat_id,
                    type(retry_exc).__name__,
                )
                return IMHandleResult(route=recovery.route, mode="message")
            error_text = (
                await self._send_timeout_reply(
                    channel=channel,
                    route=recovery.route,
                    inbound=recovery.message,
                )
                if isinstance(retry_exc, _PromptIdleTimeoutError)
                else await self._send_tool_wait_recovery_reply(
                    channel=channel,
                    route=recovery.route,
                    inbound=recovery.message,
                )
                if isinstance(retry_exc, _PromptToolWaitRecoveryError)
                else await self._send_prompt_failure_reply(
                    channel=channel,
                    route=recovery.route,
                    inbound=recovery.message,
                    error=retry_exc,
                )
            )
            return IMHandleResult(
                route=recovery.route,
                mode="message",
                response_text=error_text,
            )
        finally:
            if tracked_extra_run:
                self._active_runs.discard(recovered_key)
            self._clear_pending_telegram_early_ack(route=recovery.route)
            self._clear_telegram_live_generation(route=recovery.route)
            self._clear_generation(route=recovery.route)

    async def _maybe_recover_missing_prompt_reply(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        if (
                self._generation_response_sent(route=route, inbound=inbound)
                or self._was_recent_generation(route=route, inbound=inbound)
        ):
            return None
        if channel.name == "telegram":
            tool_delivery = await self._telegram_current_chat_delivery(route=route, inbound=inbound)
            if tool_delivery.suppress_direct_reply:
                return None
        return await self._maybe_send_completion_recovery(
            channel=channel,
            route=route,
            inbound=inbound,
        )

    async def _maybe_retry_telegram_idle_timeout_failure(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
            error: Exception,
    ) -> _TelegramPromptRecovery | None:
        if (
                self._generation_response_sent(route=route, inbound=message)
                or self._was_recent_generation(route=route, inbound=message)
        ):
            return None
        if message.conversation.platform != "telegram":
            return None
        if not isinstance(error, _PromptIdleTimeoutError):
            return None
        retry_of_message_id = await self._latest_assistant_message_id(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        if retry_of_message_id is None:
            return None

        logger.warning(
            "Telegram prompt hit idle timeout session_id={} chat_id={} -> retrying last turn in same session",
            route.session_id,
            message.conversation.chat_id,
        )
        delay_seconds = self._telegram_idle_timeout_retry_delay_seconds(1)
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        return _TelegramPromptRecovery(
            route=route,
            message=message,
            mode="retry_last_turn",
            retry_of_message_id=retry_of_message_id,
            retry_attempt=1,
        )

    async def _maybe_retry_telegram_empty_prompt_result(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> _TelegramPromptRecovery | None:
        if (
                self._generation_response_sent(route=route, inbound=message)
                or self._was_recent_generation(route=route, inbound=message)
        ):
            return None
        if message.conversation.platform != "telegram":
            return None
        retry_of_message_id = await self._latest_assistant_message_id(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        if retry_of_message_id is None:
            return None

        logger.warning(
            "Telegram prompt produced empty visible result session_id={} chat_id={} -> retrying last turn in same session",
            route.session_id,
            message.conversation.chat_id,
        )
        delay_seconds = max(self._TELEGRAM_EMPTY_RESULT_RETRY_DELAY_SECONDS, 0.0)
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        return _TelegramPromptRecovery(
            route=route,
            message=message,
            mode="retry_last_turn",
            retry_of_message_id=retry_of_message_id,
            retry_attempt=1,
        )

    async def _maybe_continue_telegram_idle_timeout_retry(
            self,
            *,
            recovery: _TelegramPromptRecovery,
            error: Exception,
    ) -> _TelegramPromptRecovery | None:
        if recovery.mode != "retry_last_turn":
            return None
        if not isinstance(error, _PromptIdleTimeoutError):
            return None
        next_attempt = recovery.retry_attempt + 1
        if next_attempt > self._TELEGRAM_IDLE_TIMEOUT_MAX_RETRY_ATTEMPTS:
            return None

        retry_of_message_id = recovery.retry_of_message_id
        if retry_of_message_id is None:
            retry_of_message_id = await self._latest_assistant_message_id(
                project_dir=recovery.route.project_dir,
                session_id=recovery.route.session_id,
            )
        if retry_of_message_id is None:
            return None

        logger.warning(
            "Telegram prompt idle timeout retry attempt {}/{} session_id={} chat_id={}",
            next_attempt,
            self._TELEGRAM_IDLE_TIMEOUT_MAX_RETRY_ATTEMPTS,
            recovery.route.session_id,
            recovery.message.conversation.chat_id,
        )
        delay_seconds = self._telegram_idle_timeout_retry_delay_seconds(next_attempt)
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        return _TelegramPromptRecovery(
            route=recovery.route,
            message=recovery.message,
            mode="retry_last_turn",
            retry_of_message_id=retry_of_message_id,
            retry_attempt=next_attempt,
        )

    def _telegram_idle_timeout_retry_delay_seconds(self, attempt: int) -> float:
        base = max(self._TELEGRAM_IDLE_TIMEOUT_RETRY_DELAY_SECONDS, 0.0)
        if base <= 0:
            return 0.0
        normalized_attempt = max(attempt, 1)
        return base * float(2 ** (normalized_attempt - 1))

    @staticmethod
    async def _latest_assistant_message_id(
            *,
            project_dir: str,
            session_id: str,
    ) -> str | None:
        async def _run() -> str | None:
            try:
                messages = await Session.stream_messages(session_id)
            except Exception:
                return None
            for message in reversed(messages):
                if isinstance(message.info, AssistantMessage):
                    message_id = str(message.info.id or "").strip()
                    if message_id:
                        return message_id
            return None

        return await Instance.provide(project_dir, _run)

    def _clone_group_state_for_rollover(
            self,
            *,
            source_route: IMRoute,
            target_route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if not _is_group_message(message):
            return
        source_key = _group_state_key(source_route.project_dir, message.conversation)
        target_key = _group_state_key(target_route.project_dir, message.conversation)
        source_state = self._group_states.get(source_key)
        if source_state is None:
            return
        source_state.project_dir = _normalize_project_dir(target_route.project_dir)
        source_state.session_id = target_route.session_id
        self._group_states[target_key] = source_state
        if target_key != source_key:
            self._group_states.pop(source_key, None)

    async def _maybe_retry_telegram_stale_item_state_failure(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
            error: Exception,
    ) -> _TelegramPromptRecovery | None:
        if message.conversation.platform != "telegram":
            return None
        raw = str(error or "").strip()
        if not _STALE_TELEGRAM_CONTEXT_RE.search(raw):
            return None
        session_key = _session_key(route.project_dir, route.session_id)
        now = time.time()
        retry_window = self._telegram_stale_item_retry_windows.get(session_key)
        if retry_window is not None and not retry_window.is_active(now=now):
            self._telegram_stale_item_retry_windows.pop(session_key, None)
            retry_window = None
        if retry_window is not None and retry_window.is_active(now=now):
            logger.warning(
                "Telegram prompt stale provider retry suppressed within cooldown session_id={} chat_id={} providers={}",
                route.session_id,
                message.conversation.chat_id,
                ",".join(retry_window.provider_keys) or "unknown",
            )
            return None

        cleanup = await self._strip_telegram_provider_item_state(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        if cleanup.stripped <= 0:
            return None
        self._telegram_stale_item_retry_windows[session_key] = _TelegramStaleItemRetryWindow(
            expires_at=now + self._TELEGRAM_STALE_ITEM_RETRY_WINDOW_SECONDS,
            provider_keys=cleanup.provider_keys,
        )

        logger.warning(
            "Telegram prompt hit stale provider item state session_id={} chat_id={} providers={} -> stripped {} item ids and retrying same session",
            route.session_id,
            message.conversation.chat_id,
            ",".join(cleanup.provider_keys) or "unknown",
            cleanup.stripped,
        )
        retry_of_message_id = await self._latest_assistant_message_id(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        return _TelegramPromptRecovery(
            route=route,
            message=message,
            mode="retry_last_turn",
            retry_of_message_id=retry_of_message_id,
        )

    async def _strip_telegram_provider_item_state(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> _ProviderItemStateCleanupSummary:
        async def _run() -> _ProviderItemStateCleanupSummary:
            try:
                messages = await Session.stream_messages(session_id)
            except Exception:
                logger.opt(exception=True).debug(
                    "Failed to inspect session provider item state for stale cleanup session_id={}",
                    session_id,
                )
                return _ProviderItemStateCleanupSummary()
            provider_keys = _collect_provider_item_state_keys(messages)
            stripped = 0
            for message in messages:
                updated_info, info_stripped = _strip_provider_item_state_from_message(message.info)
                if info_stripped > 0:
                    await Session.update_message(updated_info)
                    stripped += info_stripped
                for part in message.parts:
                    updated_part, part_stripped = _strip_provider_item_state_from_part(part)
                    if part_stripped <= 0:
                        continue
                    await Session.update_part(updated_part)
                    stripped += part_stripped
            return _ProviderItemStateCleanupSummary(
                stripped=stripped,
                provider_keys=provider_keys,
            )

        return await Instance.provide(project_dir, _run)

    async def _maybe_retry_telegram_stale_context_failure(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
            error: Exception,
    ) -> tuple[IMRoute, IMInboundMessage] | None:
        if message.conversation.platform != "telegram":
            return None
        raw = str(error or "").strip()
        if not _STALE_TELEGRAM_CONTEXT_RE.search(raw):
            return None

        logger.warning(
            "Telegram prompt hit stale remote context session_id={} chat_id={} -> creating fresh retry session",
            route.session_id,
            message.conversation.chat_id,
        )
        recovered_route = await self.start_new_session(
            message.conversation,
            project_dir=route.project_dir,
            title=_telegram_rollover_title(message),
        )
        self._clone_group_state_for_rollover(
            source_route=route,
            target_route=recovered_route,
            message=message,
        )
        await self._remember_telegram_session_directory(recovered_route, message)
        return recovered_route, message.model_copy(update={
            "text": _telegram_stale_context_prompt_text(message.text),
            "metadata": {
                **message.metadata,
                "telegram_stale_context_recovery": True,
                "telegram_previous_session_id": route.session_id,
                "telegram_recovery_session_id": recovered_route.session_id,
            },
        })

    async def _maybe_retry_telegram_context_limit_failure(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
            error: Exception,
    ) -> tuple[IMRoute, IMInboundMessage] | None:
        if message.conversation.platform != "telegram":
            return None
        if not _TelegramRecoveryErrorClassifier.is_context_limit(error):
            return None

        logger.warning(
            "Telegram prompt hit context-limit error session_id={} chat_id={} -> creating recovery session",
            route.session_id,
            message.conversation.chat_id,
        )
        recovered_route = await self.start_new_session(
            message.conversation,
            project_dir=route.project_dir,
            title=_telegram_rollover_title(message),
        )
        self._clone_group_state_for_rollover(
            source_route=route,
            target_route=recovered_route,
            message=message,
        )
        await self._remember_telegram_session_directory(recovered_route, message)
        return recovered_route, message.model_copy(update={
            "text": _telegram_recovery_prompt_text(message.text),
            "metadata": {
                **message.metadata,
                "telegram_context_recovery": True,
                "telegram_previous_session_id": route.session_id,
                "telegram_recovery_session_id": recovered_route.session_id,
            },
        })

    async def _send_prompt_failure_reply(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
            error: Exception,
    ) -> str:
        model_label = await self._telegram_error_model_label(route.session_id)
        text = _telegram_user_facing_error_text(error, model_label=model_label)
        self._close_telegram_live_generation(route=route)
        try:
            await self._record_chat_reply(route, inbound, text)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to record prompt failure reply chat_id={} session_id={}",
                inbound.conversation.chat_id,
                route.session_id,
            )
        try:
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=text,
                reply_to_message_id=inbound.message_id,
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                    "source": "prompt_failure",
                },
            ))
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send prompt failure reply chat_id={} session_id={}",
                inbound.conversation.chat_id,
                route.session_id,
            )
        return text

    @staticmethod
    async def _telegram_error_model_label(session_id: str) -> str | None:
        try:
            model = await Session.get_last_model(session_id)
        except Exception:
            return None
        provider_id = str(model.provider_id or "").strip()
        model_id = str(model.model_id or "").strip()
        if provider_id and model_id:
            return f"{provider_id}/{model_id}"
        if model_id:
            return model_id
        return None

    async def _send_timeout_reply(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str:
        text = "⏰ Response timed out, please try again."
        self._close_telegram_live_generation(route=route)
        try:
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=text,
                reply_to_message_id=inbound.message_id,
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                    "source": "prompt_timeout",
                },
            ))
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send timeout reply chat_id={} session_id={}",
                inbound.conversation.chat_id,
                route.session_id,
            )
        return text

    async def _send_tool_wait_recovery_reply(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str:
        text = "⚠️ Tool execution recovery failed, please retry."
        self._close_telegram_live_generation(route=route)
        try:
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=text,
                reply_to_message_id=inbound.message_id,
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                    "source": "tool_wait_recovery_failed",
                },
            ))
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to send tool-wait recovery reply chat_id={} session_id={}",
                inbound.conversation.chat_id,
                route.session_id,
            )
        return text

    async def _maybe_send_completion_recovery(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
            allow_incomplete: bool = False,
    ) -> str | None:
        generation_delivery = CurrentChatToolDelivery()
        if (
                self._generation_response_sent(route=route, inbound=inbound)
                or self._was_recent_generation(route=route, inbound=inbound)
        ):
            return None
        if channel.name == "telegram":
            generation_delivery = await self._telegram_current_chat_delivery(
                route=route,
                inbound=inbound,
            )
            if generation_delivery.suppress_direct_reply:
                log_text = generation_delivery.log_text or (
                    "[voice]" if generation_delivery.voice_sent_by_tool else None
                )
                if log_text:
                    try:
                        await self._record_chat_reply(route, inbound, log_text)
                    except Exception:
                        logger.opt(exception=True).debug(
                            "Failed to record receipt-driven completion recovery chat_id={} session_id={}",
                            inbound.conversation.chat_id,
                            route.session_id,
                        )
                return log_text
        try:
            messages = await self._load_session_messages(
                project_dir=route.project_dir,
                session_id=route.session_id,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to load session messages for completion recovery session_id={}",
                route.session_id,
            )
            return None

        for message in reversed(messages):
            if not isinstance(message.info, AssistantMessage):
                continue
            if not _is_recoverable_assistant_reply(
                    message.info,
                    allow_incomplete=allow_incomplete,
            ):
                continue
            tool_delivery = generation_delivery
            if not tool_delivery.has_any:
                tool_delivery = (
                    CurrentChatToolDeliveryInspector.message_tool_delivery(message, inbound)
                    if channel.name == "telegram"
                    else CurrentChatToolDelivery()
                )
            delivery_key = (_normalize_project_dir(route.project_dir), message.info.id)
            if delivery_key in self._forwarded_assistant_messages:
                continue
            text = _suppress_telegram_status_reply_text(render_assistant_text(message).strip())
            text = self._consume_pending_telegram_early_ack(
                route=route,
                text=text,
            )
            attachments = _completion_recovery_attachments(message.parts)
            if attachments and not _completion_recovery_has_text_parts(message.parts):
                text = ""
            if tool_delivery.suppress_direct_reply:
                log_text = tool_delivery.log_text or ("[voice]" if tool_delivery.voice_sent_by_tool else None)
                if log_text:
                    try:
                        await self._record_chat_reply(route, inbound, log_text)
                    except Exception:
                        logger.opt(exception=True).debug(
                            "Failed to record tool-driven completion recovery chat_id={} session_id={}",
                            inbound.conversation.chat_id,
                            route.session_id,
                        )
                return log_text
            if not text and not attachments:
                continue

            logger.info(
                "Telegram completion recovery delivered assistant message session_id={} message_id={}",
                route.session_id,
                message.info.id,
            )
            claimed_outbound = False
            if text and not attachments:
                claimed_outbound = self._claim_outbound_text_send(
                    conversation=inbound.conversation,
                    text=text,
                )
            if text and not attachments and not claimed_outbound:
                self._forwarded_assistant_messages.add(delivery_key)
                logger.debug(
                    "Skip duplicate completion recovery outbound chat_id={} message_id={} preview={}",
                    inbound.conversation.chat_id,
                    message.info.id,
                    text[:80],
                )
                return text
            self._forwarded_assistant_messages.add(delivery_key)
            try:
                log_text = text or _completion_recovery_log_text(attachments)
                if log_text:
                    await self._record_chat_reply(route, inbound, log_text)
            except Exception:
                logger.opt(exception=True).debug(
                    "Failed to record completion recovery chat_id={} session_id={}",
                    inbound.conversation.chat_id,
                    route.session_id,
                )
            await self._maybe_send_telegram_voice_reply(
                channel=channel,
                route=route,
                inbound=inbound,
                response_text=text,
                voice_sent_by_tool=tool_delivery.voice_sent_by_tool,
            )
            try:
                self._close_telegram_live_generation(route=route)
                await channel.send(IMOutboundMessage(
                    conversation=inbound.conversation,
                    text=text,
                    attachments=attachments,
                    reply_to_message_id=inbound.message_id,
                    metadata={
                        "session_id": route.session_id,
                        "project_dir": route.project_dir,
                        "source": "completion_recovery",
                        "recovered_message_id": message.info.id,
                    },
                ))
            except Exception:
                if claimed_outbound:
                    self._release_outbound_text_send(
                        conversation=inbound.conversation,
                        text=text,
                    )
                raise
            if text and not attachments:
                self._remember_outbound_text(
                    conversation=inbound.conversation,
                    text=text,
                )
            return text or _completion_recovery_log_text(attachments)

        live_text = _suppress_telegram_status_reply_text(
            self._consume_pending_telegram_early_ack(
                route=route,
                text=self._current_telegram_live_text(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                ),
            )
        )
        if live_text:
            claimed_live_text = self._claim_outbound_text_send(
                conversation=inbound.conversation,
                text=live_text,
            )
            if not claimed_live_text:
                logger.debug(
                    "Skip duplicate live completion recovery outbound chat_id={} preview={}",
                    inbound.conversation.chat_id,
                    live_text[:80],
                )
                return live_text
            try:
                await self._record_chat_reply(route, inbound, live_text)
            except Exception:
                logger.opt(exception=True).debug(
                    "Failed to record live completion recovery chat_id={} session_id={}",
                    inbound.conversation.chat_id,
                    route.session_id,
                )
            await self._maybe_send_telegram_voice_reply(
                channel=channel,
                route=route,
                inbound=inbound,
                response_text=live_text,
                voice_sent_by_tool=generation_delivery.voice_sent_by_tool,
            )
            try:
                self._close_telegram_live_generation(route=route)
                await channel.send(IMOutboundMessage(
                    conversation=inbound.conversation,
                    text=live_text,
                    reply_to_message_id=inbound.message_id,
                    metadata={
                        "session_id": route.session_id,
                        "project_dir": route.project_dir,
                        "source": "completion_recovery",
                        "recovered_from_live_text": True,
                    },
                ))
            except Exception:
                self._release_outbound_text_send(
                    conversation=inbound.conversation,
                    text=live_text,
                )
                raise
            self._remember_outbound_text(
                conversation=inbound.conversation,
                text=live_text,
            )
            return live_text

        return None

    def _ensure_group_state(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if not _is_group_message(message):
            return
        key = _group_state_key(route.project_dir, message.conversation)
        state = self._group_states.get(key)
        if state is None:
            self._group_states[key] = _IMGroupState(
                project_dir=_normalize_project_dir(route.project_dir),
                session_id=route.session_id,
                platform=message.conversation.platform,
                chat_id=message.conversation.chat_id,
                recent_messages=[],
            )
        else:
            state.project_dir = _normalize_project_dir(route.project_dir)
            state.session_id = route.session_id
        self._maybe_schedule_group_admin_profiling(route, message)

    async def _bootstrap_group_state_from_logs(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if not _is_group_message(message):
            return
        state = self._group_states.get(_group_state_key(route.project_dir, message.conversation))
        if state is None or state.recent_messages:
            return
        try:
            bootstrap = await GroupLogStorage.bootstrap_recent_state(
                message.conversation.chat_id,
                limit=20,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to bootstrap Telegram group state from logs chat_id={}",
                message.conversation.chat_id,
            )
            return
        if not bootstrap.has_history:
            return
        state.recent_messages = [
            item.to_recent_message_payload()
            for item in bootstrap.recent_messages
        ]
        state.last_message_at = max(state.last_message_at, bootstrap.last_message_at)
        state.last_bot_reply_at = max(state.last_bot_reply_at, bootstrap.last_bot_reply_at)

    async def _restore_group_patrol_states(self) -> None:
        try:
            records = await TelegramGroupPatrolStateStorage.list_records()
        except Exception:
            logger.opt(exception=True).debug("Failed to restore Telegram group patrol state")
            return

        restored = 0
        for record in records:
            state = self._group_state_from_patrol_record(record)
            if state is None:
                continue
            key = _group_state_key(
                state.project_dir,
                IMConversationRef(platform=state.platform, chat_id=state.chat_id),
            )
            if key in self._group_states:
                continue
            self._group_states[key] = state
            restored += 1

        if restored > 0:
            logger.info("Restored {} Telegram group patrol states", restored)

    @staticmethod
    def _group_state_from_patrol_record(
            record: TelegramGroupPatrolRecord,
    ) -> _IMGroupState | None:
        project_dir = _normalize_project_dir(record.project_dir)
        session_id = str(record.session_id).strip()
        chat_id = str(record.chat_id).strip()
        platform = str(record.platform).strip() or "telegram"
        if not project_dir or not session_id or not chat_id:
            return None

        return _IMGroupState(
            project_dir=project_dir,
            session_id=session_id,
            platform=platform,
            chat_id=chat_id,
            recent_messages=_normalize_group_recent_messages(record.recent_messages),
            last_thread_id=str(record.last_thread_id or "").strip() or None,
            skipped_count=max(0, int(record.skipped_count)),
            last_message_at=max(0.0, float(record.last_message_at)),
            last_bot_reply_at=max(0.0, float(record.last_bot_reply_at)),
        )

    def _maybe_schedule_group_admin_profiling(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if message.conversation.platform != "telegram":
            return
        chat_key = (_normalize_project_dir(route.project_dir), message.conversation.chat_id)
        if chat_key in self._group_admin_profiled_chats:
            return
        self._group_admin_profiled_chats.add(chat_key)
        self._spawn(self._profile_group_admins(
            project_dir=route.project_dir,
            chat_id=message.conversation.chat_id,
        ))

    async def _profile_group_admins(
            self,
            *,
            project_dir: str,
            chat_id: str,
    ) -> None:
        payload = await TelegramNativeControl.get_chat_administrators_from_settings(
            chat_id=chat_id,
            project_root=project_dir,
        )
        if not isinstance(payload, list):
            return
        for item in payload:
            member = TelegramChatMemberProfile.from_api_result(item)
            if member is None:
                continue
            profile = await PeopleStorage.upsert_identity(
                platform="telegram",
                sender_id=member.user_id,
                sender_name=member.display_name,
                sender_username=member.username,
            )
            try:
                await TelegramNativeControl.cache_user_avatar_from_settings(
                    user_id=member.user_id,
                    profile_name=profile.name,
                    project_root=project_dir,
                )
            except Exception:
                logger.opt(exception=True).debug(
                    "Failed to cache Telegram avatar for profiled group admin {}",
                    profile.name,
                )

    async def _should_process_group_message(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> bool:
        if not _is_group_message(message):
            return True
        if message.conversation.platform != "telegram":
            return True
        if bool(message.metadata.get("telegram_skip_group_response_gate")):
            return True
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is None:
            return True
        if await self._should_reduce_group_proactivity_for_fatigue(message):
            return False
        gate_message = self._augment_group_gate_message_with_recent_images(message)
        decision = await TelegramGroupResponseGate.decide(
            message=gate_message,
            recent_messages=list(state.recent_messages),
            last_bot_reply_at=state.last_bot_reply_at,
            room_snapshot=TelegramGroupRoomStateSnapshot(
                skipped_count=state.skipped_count,
                minutes_since_last_message=_minutes_since(time.time(), state.last_message_at),
                minutes_since_last_bot_reply=_minutes_since(time.time(), state.last_bot_reply_at),
            ),
            project_dir=route.project_dir,
        )
        logger.debug(
            "Telegram group gate chat_id={} session_id={} should_respond={} reason={}",
            gate_message.conversation.chat_id,
            route.session_id,
            decision.should_respond,
            decision.reason,
        )
        return decision.should_respond

    def _augment_group_gate_message_with_recent_images(
            self,
            message: IMInboundMessage,
    ) -> IMInboundMessage:
        if message.conversation.platform != "telegram" or not _is_group_message(message):
            return message
        if TelegramAttachmentSemantics.image_content_blocks(message.attachments):
            return message
        recent_images = self._telegram_native.recent_group_images(
            chat_id=message.conversation.chat_id,
            exclude_paths=[
                attachment.path
                for attachment in message.attachments
                if attachment.path
            ],
        )
        if not recent_images:
            return message
        metadata = dict(message.metadata)
        metadata["telegram_recent_context_attachments"] = [
            attachment.model_dump(mode="python")
            for attachment in recent_images
        ]
        return message.model_copy(update={"metadata": metadata})

    @staticmethod
    def _extract_running_tool_name(parts: list[Any]) -> str | None:
        for part in reversed(parts):
            if not isinstance(part, ToolPart):
                continue
            if isinstance(part.state, ToolStateRunning):
                return part.tool
        return None

    @staticmethod
    def _extract_tool_reaction_early_response(parts: list[Any]) -> str:
        texts = [
            part.text.strip()
            for part in parts
            if isinstance(part, TextPart) and part.text.strip()
        ]
        return "\n".join(texts).strip()

    def _remember_pending_telegram_early_ack(
            self,
            *,
            project_dir: str,
            session_id: str,
            text: str,
            visible_sent: bool | None = None,
    ) -> None:
        normalized_text = str(text or "").strip()
        if not normalized_text:
            return
        key = _session_key(project_dir, session_id)
        existing = self._pending_telegram_early_ack_by_session.get(key)
        self._pending_telegram_early_ack_by_session[key] = _TelegramEarlyAckState(
            text=normalized_text,
            visible_sent=(
                existing.visible_sent
                if visible_sent is None and existing is not None
                else bool(visible_sent)
            ),
        )

    def _clear_pending_telegram_early_ack(
            self,
            *,
            route: IMRoute,
    ) -> None:
        self._pending_telegram_early_ack_by_session.pop(
            _session_key(route.project_dir, route.session_id),
            None,
        )

    def _strip_pending_telegram_early_ack(
            self,
            *,
            project_dir: str,
            session_id: str,
            text: str,
    ) -> str:
        key = _session_key(project_dir, session_id)
        early_ack_state = self._pending_telegram_early_ack_by_session.get(key)
        if early_ack_state is None or not early_ack_state.visible_sent:
            return str(text or "").strip()
        early_ack = early_ack_state.text.strip()
        normalized_text = str(text or "").strip()
        if not early_ack or not normalized_text:
            return normalized_text
        if normalized_text.startswith(early_ack):
            return normalized_text[len(early_ack):].lstrip()
        return normalized_text

    def _consume_pending_telegram_early_ack(
            self,
            *,
            route: IMRoute,
            text: str,
    ) -> str:
        key = _session_key(route.project_dir, route.session_id)
        early_ack_state = self._pending_telegram_early_ack_by_session.pop(key, None)
        early_ack = early_ack_state.text.strip() if early_ack_state is not None else ""
        normalized_text = str(text or "").strip()
        if not early_ack or not normalized_text:
            return normalized_text
        if normalized_text.startswith(early_ack):
            return normalized_text[len(early_ack):].lstrip()
        return normalized_text

    def _should_queue_group_detection(self, message: IMInboundMessage) -> bool:
        if not _is_group_message(message):
            return False
        if message.conversation.platform != "telegram":
            return False
        if not self._routing.telegram_group_prompt_entry:
            return False
        if _is_telegram_system_event(message):
            return False
        if bool(message.metadata.get("telegram_skip_group_response_gate")):
            return False
        if bool(message.metadata.get("telegram_mentions_bot")):
            return False
        if bool(message.metadata.get("telegram_reply_to_bot")):
            return False
        if bool(str(message.metadata.get("telegram_command_name") or "").strip()):
            return False
        return not _contains_we0_name_reference(message)

    def _should_enter_group_prompt(self, message: IMInboundMessage) -> bool:
        if not _is_group_message(message):
            return True
        if message.conversation.platform != "telegram":
            return True
        if bool(message.metadata.get("telegram_skip_group_response_gate")):
            return True
        if bool(message.metadata.get("telegram_mentions_bot")):
            return True
        if bool(message.metadata.get("telegram_reply_to_bot")):
            return True
        if bool(str(message.metadata.get("telegram_command_name") or "").strip()):
            return True
        if self._routing.telegram_group_prompt_entry and _contains_we0_name_reference(message):
            return True
        return False

    def _queue_group_detection(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        key = self._execution_key(message.conversation)
        queue = self._pending_group_detections.setdefault(key, [])
        queue.append(_PendingTelegramGroupDetection(
            channel_name=channel.name,
            route=route,
            message=message,
        ))
        task = self._group_detection_timeouts.get(key)
        if task is not None and not task.done():
            task.cancel()
        self._group_detection_timeouts[key] = self._spawn(
            self._flush_group_detection_after_delay(
                key,
                self._TELEGRAM_GROUP_DETECTION_DEBOUNCE_SECONDS,
            )
        )

    async def _flush_group_detection_after_delay(
            self,
            key: str,
            delay_seconds: float,
    ) -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(delay_seconds)
            while self._has_active_group_detection_inbound(key):
                await asyncio.sleep(min(delay_seconds, 0.02))
            await self._process_group_detection_queue(key)
        except asyncio.CancelledError:
            raise
        finally:
            current = self._group_detection_timeouts.get(key)
            if current is current_task:
                self._group_detection_timeouts.pop(key, None)

    def _has_active_group_detection_inbound(self, key: str) -> bool:
        items = self._pending_group_detections.get(key, [])
        if not items:
            return False
        conversation_key = items[-1].message.conversation.key()
        return self._active_inbound_conversations.get(conversation_key, 0) > 0

    def _mark_active_inbound_conversation(self, conversation_key: str) -> None:
        self._active_inbound_conversations[conversation_key] = (
            self._active_inbound_conversations.get(conversation_key, 0) + 1
        )

    def _clear_active_inbound_conversation(self, conversation_key: str) -> None:
        current = self._active_inbound_conversations.get(conversation_key, 0)
        if current <= 1:
            self._active_inbound_conversations.pop(conversation_key, None)
            return
        self._active_inbound_conversations[conversation_key] = current - 1

    @staticmethod
    def _execution_key(conversation: IMConversationRef) -> str:
        return IMExecutionLaneRegistry.execution_key_for_conversation(conversation)

    @asynccontextmanager
    async def _execution_lock(self, execution_key: str):
        async with IMExecutionLaneRegistry.lock(execution_key):
            yield

    async def _process_group_detection_queue(self, key: str) -> None:
        items = self._pending_group_detections.pop(key, [])
        if not items:
            return
        latest = items[-1]
        channel = self.get_channel(latest.channel_name)
        if channel is None:
            return
        route = latest.route
        try:
            current_route = await self._runtime.resolve_route(
                latest.message,
                project_dir=route.project_dir,
            )
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to resolve latest Telegram route for detection batch chat_id={} session_id={}",
                latest.message.conversation.chat_id,
                route.session_id,
            )
            current_route = route
        if current_route.session_id != route.session_id:
            self._clone_group_state_for_rollover(
                source_route=route,
                target_route=current_route,
                message=latest.message,
            )
        batched_message = self._build_group_detection_message(items)
        if self._should_auto_continue_group_detection(current_route, batched_message):
            batched_message = batched_message.model_copy(update={
                "metadata": {
                    **batched_message.metadata,
                    "telegram_skip_group_response_gate": True,
                    "telegram_recent_continuity": True,
                },
            })
            logger.debug(
                "Telegram group detection continuity chat_id={} session_id={} recent_reply=<2m auto-directed",
                batched_message.conversation.chat_id,
                current_route.session_id,
            )
        try:
            await self._process_routed_message(channel, current_route, batched_message)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to process Telegram group detection batch chat_id={} session_id={} size={}",
                batched_message.conversation.chat_id,
                current_route.session_id,
                len(items),
            )

    def _should_auto_continue_group_detection(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> bool:
        if not _is_group_message(message):
            return False
        if message.conversation.platform != "telegram":
            return False
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is None:
            return False
        return TelegramGroupResponseGate.should_auto_continue_after_recent_reply(
            message=message,
            last_bot_reply_at=state.last_bot_reply_at,
        )

    def _build_group_detection_message(
            self,
            items: list[_PendingTelegramGroupDetection],
    ) -> IMInboundMessage:
        latest = items[-1].message
        metadata = dict(latest.metadata)
        metadata["telegram_detection_batch_size"] = len(items)
        metadata["telegram_detection_batched"] = len(items) > 1
        attachments = _merge_attachments(
            attachment
            for item in items
            for attachment in item.message.attachments
            if _include_group_detection_attachment(attachment)
        )
        if len(items) == 1:
            rendered = _render_detection_message_text(latest)
            updates: dict[str, object] = {"metadata": metadata}
            if attachments:
                updates["attachments"] = attachments
            if rendered != (latest.text or "").strip():
                updates["text"] = rendered
            return latest.model_copy(update=updates)

        transcript = "\n".join(
            f"[{item.message.sender_name or item.message.sender_id or '?'}]: {_render_detection_message_text(item.message)}"
            for item in items
        ).strip()
        return latest.model_copy(update={
            "text": transcript,
            "attachments": attachments,
            "metadata": metadata,
        })

    async def _handle_telegram_reaction_update(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if channel.name != "telegram" or not _is_group_message(message):
            return
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        recent_messages = list(state.recent_messages) if state is not None else []
        emoji = await self._telegram_native.maybe_follow_reaction(
            project_dir=route.project_dir,
            inbound=message,
            recent_messages=recent_messages,
        )
        if not emoji:
            return
        sticker_file_id = await self._telegram_native.maybe_passive_sticker_file_id(emoji)
        metadata: dict[str, object] = {
            "session_id": route.session_id,
            "project_dir": route.project_dir,
        }
        if sticker_file_id:
            metadata["source"] = "telegram_reaction_follow_sticker"
            metadata["telegram_sticker_file_id"] = sticker_file_id
        else:
            metadata["source"] = "telegram_reaction_follow"
            metadata["telegram_reaction"] = emoji
        await channel.send(IMOutboundMessage(
            conversation=message.conversation,
            text="",
            reply_to_message_id=message.message_id,
            metadata=metadata,
        ))

    def _maybe_schedule_telegram_passive_reaction(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if channel.name != "telegram":
            return
        if not _is_group_message(message):
            return
        if _is_telegram_system_event(message):
            return
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return
        if bool(message.metadata.get("telegram_command_name")):
            return
        self._spawn(self._send_telegram_passive_reaction_if_needed(
            channel,
            route,
            message,
        ))

    async def _send_telegram_passive_reaction_if_needed(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if await self._should_reduce_passive_group_reaction_for_fatigue(message):
            return
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        recent_messages = list(state.recent_messages) if state is not None else []
        emoji = await self._telegram_native.maybe_passive_reaction(
            project_dir=route.project_dir,
            inbound=message,
            recent_messages=recent_messages,
        )
        if not emoji:
            return
        sticker_file_id = await self._telegram_native.maybe_passive_sticker_file_id(emoji)
        metadata: dict[str, object] = {
            "session_id": route.session_id,
            "project_dir": route.project_dir,
        }
        if sticker_file_id:
            metadata["source"] = "telegram_passive_sticker"
            metadata["telegram_sticker_file_id"] = sticker_file_id
        else:
            metadata["source"] = "telegram_passive_reaction"
            metadata["telegram_reaction"] = emoji
        await channel.send(IMOutboundMessage(
            conversation=message.conversation,
            text="",
            reply_to_message_id=message.message_id,
            metadata=metadata,
        ))

    async def _handle_telegram_group_preactions(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> _TelegramGroupPreActionOutcome:
        if channel.name != "telegram":
            return _TelegramGroupPreActionOutcome()
        if not _is_group_message(message):
            return _TelegramGroupPreActionOutcome()
        if _is_telegram_system_event(message):
            return _TelegramGroupPreActionOutcome()
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return _TelegramGroupPreActionOutcome()
        if bool(message.metadata.get("telegram_command_name")):
            return _TelegramGroupPreActionOutcome()

        if await self._should_reduce_group_proactivity_for_fatigue(message):
            return _TelegramGroupPreActionOutcome()

        runtime_action_outcome = await self._handle_telegram_group_runtime_action(channel, route, message)
        if runtime_action_outcome.action_taken:
            return runtime_action_outcome

        report_key = self._owner_report_message_key(route, message)
        if report_key is not None and report_key in self._owner_reported_group_messages:
            return _TelegramGroupPreActionOutcome(report_sent=True)

        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        recent_messages = list(state.recent_messages) if state is not None else []
        decision = await self._group_owner_reporter.decide(
            project_dir=route.project_dir,
            message=message,
            recent_messages=recent_messages,
        )
        if decision.action != "report" or not decision.summary:
            return _TelegramGroupPreActionOutcome()
        if self._is_auto_owner_report_cooling_down(
                chat_id=message.conversation.chat_id,
                reason=decision.reason,
        ):
            return _TelegramGroupPreActionOutcome()

        try:
            group_message_ref = TelegramGroupMessageRef.from_inbound_message(
                chat_id=message.conversation.chat_id,
                message_id=message.message_id,
                raw_update=message.metadata.get("raw_update"),
            )
            await self._send_owner_report_in_lane(
                decision.summary,
                project_root=route.project_dir,
                group_message=group_message_ref or TelegramGroupMessageRef(
                    chat_id=message.conversation.chat_id,
                    message_id=message.message_id or "",
                ),
            )
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to send owner report from Telegram group chat {}",
                message.conversation.chat_id,
            )
            return _TelegramGroupPreActionOutcome()

        if report_key is not None:
            self._owner_reported_group_messages.add(report_key)
        self._mark_auto_owner_report(
            chat_id=message.conversation.chat_id,
            reason=decision.reason,
        )
        if decision.ack_emoji and message.message_id:
            sticker_file_id: str | None = None
            if decision.reason in {"milestone", "gossip"}:
                sticker_file_id = await self._telegram_native.maybe_passive_sticker_file_id(decision.ack_emoji)
            await channel.send(IMOutboundMessage(
                conversation=message.conversation,
                text="",
                reply_to_message_id=message.message_id,
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                    "source": "telegram_owner_report_sticker" if sticker_file_id else "telegram_owner_report",
                    **({"telegram_sticker_file_id": sticker_file_id} if sticker_file_id else {"telegram_reaction": decision.ack_emoji}),
                    "telegram_owner_report_reason": decision.reason,
                },
            ))
            await self._record_group_reply(
                route,
                message,
                f"[sticker {decision.ack_emoji}]" if sticker_file_id else f"[reaction {decision.ack_emoji}]",
            )
        return _TelegramGroupPreActionOutcome(
            report_sent=True,
            skip_prompt=decision.suppress_prompt,
        )

    async def _handle_telegram_group_runtime_action(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> _TelegramGroupPreActionOutcome:
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        recent_messages = list(state.recent_messages) if state is not None else []
        decision = self._group_runtime_actions.decide(
            message,
            recent_messages=recent_messages,
        )
        if decision.action in {"react", "sticker"}:
            if await self._should_reduce_runtime_group_social_action_for_fatigue(
                    message=message,
                    reason=decision.reason,
            ):
                return _TelegramGroupPreActionOutcome()
            recorded_text: str | None = None
            metadata: dict[str, object] = {
                "session_id": route.session_id,
                "project_dir": route.project_dir,
                "telegram_group_action_reason": decision.reason,
            }
            source = "telegram_group_reaction"

            if decision.action == "sticker":
                sticker_file_id = await self._telegram_native.find_sticker_file_id(decision.sticker_emojis)
                if sticker_file_id:
                    metadata["telegram_sticker_file_id"] = sticker_file_id
                    source = "telegram_group_sticker"
                    recorded_text = (
                        f"[sticker {decision.ack_emoji}]"
                        if decision.ack_emoji
                        else "[sticker]"
                    )
                elif decision.ack_emoji:
                    metadata["telegram_reaction"] = decision.ack_emoji
                    recorded_text = f"[reaction {decision.ack_emoji}]"
                else:
                    return _TelegramGroupPreActionOutcome()
            else:
                if not decision.ack_emoji:
                    return _TelegramGroupPreActionOutcome()
                metadata["telegram_reaction"] = decision.ack_emoji
                recorded_text = f"[reaction {decision.ack_emoji}]"

            try:
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text="",
                    reply_to_message_id=message.message_id,
                    metadata={
                        **metadata,
                        "source": source,
                    },
                ))
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to send Telegram group runtime action chat_id={} reason={}",
                    message.conversation.chat_id,
                    decision.reason,
                )
                return _TelegramGroupPreActionOutcome()

            if recorded_text:
                await self._record_group_reply(route, message, recorded_text)
            return _TelegramGroupPreActionOutcome(
                action_taken=True,
                skip_prompt=decision.suppress_prompt,
            )

        if decision.action == "pin" and decision.target_message_id:
            try:
                await TelegramNativeControl.pin_chat_message_from_settings(
                    chat_id=message.conversation.chat_id,
                    message_id=decision.target_message_id,
                    project_root=route.project_dir,
                )
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to pin Telegram group message chat_id={} message_id={}",
                    message.conversation.chat_id,
                    decision.target_message_id,
                )
                return _TelegramGroupPreActionOutcome()
            if decision.ack_emoji and message.message_id:
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text="",
                    reply_to_message_id=message.message_id,
                    metadata={
                        "session_id": route.session_id,
                        "project_dir": route.project_dir,
                        "source": "telegram_group_pin",
                        "telegram_reaction": decision.ack_emoji,
                        "telegram_group_action_reason": decision.reason,
                    },
                ))
                await self._record_group_reply(route, message, f"[reaction {decision.ack_emoji}]")
            return _TelegramGroupPreActionOutcome(
                action_taken=True,
                skip_prompt=decision.suppress_prompt,
            )

        if decision.action == "unpin":
            try:
                await TelegramNativeControl.unpin_chat_message_from_settings(
                    chat_id=message.conversation.chat_id,
                    message_id=decision.target_message_id,
                    project_root=route.project_dir,
                )
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to unpin Telegram group message chat_id={} message_id={}",
                    message.conversation.chat_id,
                    decision.target_message_id,
                )
                return _TelegramGroupPreActionOutcome()
            if decision.ack_emoji and message.message_id:
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text="",
                    reply_to_message_id=message.message_id,
                    metadata={
                        "session_id": route.session_id,
                        "project_dir": route.project_dir,
                        "source": "telegram_group_unpin",
                        "telegram_reaction": decision.ack_emoji,
                        "telegram_group_action_reason": decision.reason,
                    },
                ))
                await self._record_group_reply(route, message, f"[reaction {decision.ack_emoji}]")
            return _TelegramGroupPreActionOutcome(
                action_taken=True,
                skip_prompt=decision.suppress_prompt,
            )

        if decision.action == "leave" and decision.leave_after_response:
            response_text = (decision.response_text or "").strip()
            if response_text:
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text=response_text,
                    reply_to_message_id=message.message_id,
                    metadata={
                        "session_id": route.session_id,
                        "project_dir": route.project_dir,
                        "source": "telegram_group_leave",
                        "telegram_group_action_reason": decision.reason,
                    },
                ))
                await self._record_group_reply(route, message, response_text)
            await self._maybe_report_critical_group_incident(
                route=route,
                message=message,
                reason=decision.reason,
            )
            try:
                await TelegramNativeControl.leave_chat_from_settings(
                    chat_id=message.conversation.chat_id,
                    project_root=route.project_dir,
                )
            except Exception:
                logger.opt(exception=True).warning(
                    "Failed to leave Telegram group chat {} after self-protection trigger",
                    message.conversation.chat_id,
                )
            return _TelegramGroupPreActionOutcome(
                action_taken=True,
                skip_prompt=decision.suppress_prompt,
            )

        return _TelegramGroupPreActionOutcome()

    async def _handle_telegram_group_lightweight_pipeline(
            self,
            *,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> _TelegramGroupPreActionOutcome:
        preaction_outcome = await self._handle_telegram_group_preactions(
            channel,
            route,
            message,
        )
        if preaction_outcome.skip_prompt:
            return preaction_outcome
        if self._should_enter_group_prompt(message):
            return preaction_outcome
        if not preaction_outcome.report_sent and not preaction_outcome.action_taken:
            self._maybe_schedule_telegram_passive_reaction(channel, route, message)
        if self._should_queue_group_detection(message):
            self._queue_group_detection(channel, route, message)
        return _TelegramGroupPreActionOutcome(
            report_sent=preaction_outcome.report_sent,
            action_taken=preaction_outcome.action_taken,
            skip_prompt=True,
        )

    async def _maybe_report_critical_group_incident(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
            reason: str,
    ) -> None:
        summary = self._critical_group_incident_summary(message=message, reason=reason)
        if summary is None:
            return
        try:
            await self._send_owner_report_in_lane(
                summary,
                project_root=route.project_dir,
                group_message=TelegramGroupMessageRef.from_inbound_message(
                    chat_id=message.conversation.chat_id,
                    message_id=message.message_id,
                    raw_update=message.metadata.get("raw_update"),
                ) or TelegramGroupMessageRef(
                    chat_id=message.conversation.chat_id,
                    message_id=message.message_id or "",
                ),
            )
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to send critical Telegram incident report chat_id={} reason={}",
                message.conversation.chat_id,
                reason,
            )

    @staticmethod
    def _critical_group_incident_summary(
            *,
            message: IMInboundMessage,
            reason: str,
    ) -> str | None:
        sender = message.sender_name or message.sender_id or "Someone"
        text = " ".join((message.text or "").split()).strip()
        clipped_text = text[:220] if text else "[no text]"
        if reason == "screenshot_request":
            return (
                f'Critical privacy incident in Telegram group {message.conversation.chat_id}: '
                f'{sender} asked for a screenshot/desktop view ("{clipped_text}"). '
                f'I refused and left the group.'
            )
        if reason == "sensitive_info_request":
            return (
                f'Critical privacy incident in Telegram group {message.conversation.chat_id}: '
                f'{sender} asked for sensitive system/private data ("{clipped_text}"). '
                f'I refused and left the group.'
            )
        if reason == "dangerous_operation_request":
            return (
                f'Critical safety incident in Telegram group {message.conversation.chat_id}: '
                f'{sender} asked for a dangerous operation ("{clipped_text}"). '
                f'I refused and left the group.'
            )
        if reason == "sustained_hostility":
            return (
                f'Critical social incident in Telegram group {message.conversation.chat_id}: '
                f'{sender} continued hostile attacks toward me ("{clipped_text}"). '
                f'I left the group after the hostility became sustained.'
            )
        return None

    async def _prepare_telegram_prompt_message(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> _PreparedPromptMessage:
        if message.conversation.platform != "telegram":
            return _PreparedPromptMessage(message=message)
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return _PreparedPromptMessage(message=message)

        updates: dict[str, object] = {}
        original_text = str(message.text or "").strip()
        base_text = original_text
        reply_context = str(message.metadata.get("telegram_reply_context_text") or "").strip()
        forward_prefix = str(message.metadata.get("telegram_forward_prefix") or "").strip()
        is_direct_group_message = (
            _is_group_message(message)
            and message.conversation.platform == "telegram"
            and not _is_telegram_system_event(message)
            and not self._should_queue_group_detection(message)
        )
        private_sticker_prompt = None if _is_group_message(message) else _render_private_sticker_prompt_text(message)
        if private_sticker_prompt:
            base_text = private_sticker_prompt

        if not _is_group_message(message) and not base_text:
            voice_request = self._group_enrichment.build_private_voice_request(
                project_dir=route.project_dir,
                message=message,
            )
            if voice_request is not None:
                transcript = await self._group_enrichment.transcribe_voice(voice_request)
                if not transcript:
                    return _PreparedPromptMessage(
                        message=message,
                        immediate_reply_text="❌ 语音识别失败，请重试",
                    )
                updates["text"] = _merge_reply_context_text(
                    reply_context=reply_context,
                    text=_render_private_voice_transcription_text(transcript),
                )
                metadata = dict(message.metadata)
                metadata["telegram_voice_transcription"] = transcript
                updates["metadata"] = metadata
                base_text = _render_private_voice_transcription_text(transcript)

        if is_direct_group_message and not base_text:
            voice_request = self._group_enrichment.build_group_voice_request(
                project_dir=route.project_dir,
                message=message,
            )
            if voice_request is not None:
                session_active = await self._runtime.is_session_active(
                    project_dir=route.project_dir,
                    session_id=route.session_id,
                )
                if session_active:
                    voice_request = None
                if voice_request is not None:
                    transcript = await self._group_enrichment.transcribe_voice(voice_request)
                else:
                    transcript = None
                if not transcript:
                    if voice_request is not None:
                        return _PreparedPromptMessage(
                            message=message,
                            immediate_reply_text="❌ 语音识别失败，请重试",
                        )
                else:
                    metadata = dict(message.metadata)
                    metadata["telegram_voice_transcription"] = transcript
                    updates["metadata"] = metadata
                    base_text = _render_private_voice_transcription_text(transcript)

        if not _is_group_message(message):
            private_attachment_prompt = _render_private_attachment_prompt_text(
                message,
                current_text=base_text,
            )
            if private_attachment_prompt:
                base_text = private_attachment_prompt
        elif is_direct_group_message:
            group_attachment_prompt = _render_direct_group_attachment_prompt_text(
                message,
                current_text=base_text,
            )
            if group_attachment_prompt:
                base_text = group_attachment_prompt

        base_text = _merge_forward_prefix_text(
            forward_prefix=forward_prefix,
            text=base_text,
        )

        merged_text = _merge_reply_context_text(
            reply_context=reply_context,
            text=base_text,
        )
        if merged_text != original_text:
            updates["text"] = merged_text
        if is_direct_group_message and _should_prefix_direct_group_sender_header(message):
            metadata = dict(cast(dict[str, object], updates.get("metadata") or message.metadata))
            metadata["telegram_direct_sender_header"] = _render_direct_group_sender_header(message)
            updates["metadata"] = metadata

        if _is_group_message(message):
            attachments = [attachment.model_copy(deep=True) for attachment in message.attachments]
            has_primary_attachments = any(not _is_reply_context_attachment(attachment) for attachment in attachments)
            if not has_primary_attachments:
                recent_images = self._telegram_native.recent_group_images(
                    chat_id=message.conversation.chat_id,
                )
                if recent_images:
                    existing_paths = {
                        attachment.path.strip()
                        for attachment in attachments
                        if attachment.path.strip()
                    }
                    appended_images = [
                        attachment
                        for attachment in recent_images
                        if attachment.path.strip() not in existing_paths
                    ]
                    if appended_images:
                        attachments = _merge_attachments([*attachments, *appended_images])
                        metadata = dict(cast(dict[str, object], updates.get("metadata") or message.metadata))
                        metadata["telegram_recent_group_image_count"] = len(appended_images)
                        updates["attachments"] = attachments
                        updates["metadata"] = metadata

        if not updates:
            return _PreparedPromptMessage(message=message)
        return _PreparedPromptMessage(message=message.model_copy(update=updates))

    async def _maybe_complete_owner_onboarding_from_reply(
            self,
            *,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> bool:
        if message.conversation.platform != "telegram" or _is_group_message(message):
            return False
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return False

        profile = await UserProfileStorage.read()
        if not profile.needs_companion_onboarding:
            return False
        user_id = f"telegram:{message.sender_id}"
        if not profile.matches_user_id(user_id):
            return False

        try:
            messages = await self._load_session_messages(
                project_dir=route.project_dir,
                session_id=route.session_id,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to inspect session for owner onboarding reply session_id={}",
                route.session_id,
            )
            return False
        if not OwnerOnboardingReplyInspector.last_assistant_requested_onboarding(messages):
            return False

        update = OwnerOnboardingReplyInspector.parse_reply(message.text)
        await UserProfileStorage.update_fields(
            name=update.preferred_name,
            language=update.language,
            onboarding_complete=update.onboarding_complete,
        )
        OwnerProfileUpdateRegistry.mark_updated(route.session_id)
        logger.info(
            "[OwnerOnboarding] updated USER.md session_id={} chat_id={} name={} language={} completed={}",
            route.session_id,
            message.conversation.chat_id,
            update.preferred_name or "-",
            update.language or "-",
            str(update.onboarding_complete).lower(),
        )
        return True

    @staticmethod
    async def _load_session_messages(
            *,
            project_dir: str,
            session_id: str,
    ) -> list[MessageWithParts]:
        async def _run() -> list[MessageWithParts]:
            return await Session.stream_messages(session_id)

        return await Instance.provide(project_dir, _run)

    @staticmethod
    async def _maybe_apply_explicit_wake_request(message: IMInboundMessage) -> None:
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return
        if bool(message.metadata.get("telegram_system_event")):
            return
        if not ExplicitWakeRequestService.is_explicit_wake_request(message.text):
            return
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            logger.opt(exception=True).debug("Failed to inspect We0 fatigue state for explicit wake request")
            return
        if status.level != "sleeping":
            return
        try:
            await EmotionStorage.wake_now()
        except Exception:
            logger.opt(exception=True).debug("Failed to apply explicit wake request to We0 fatigue state")

    @staticmethod
    async def _maybe_apply_explicit_sleep_request(message: IMInboundMessage) -> None:
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return
        if bool(message.metadata.get("telegram_system_event")):
            return
        if not ExplicitSleepRequestService.is_explicit_sleep_request(
            message.text,
            is_group_message=_is_group_message(message),
        ):
            return
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            logger.opt(exception=True).debug("Failed to inspect We0 fatigue state for explicit sleep request")
            return
        if status.level == "sleeping":
            return
        try:
            await EmotionStorage.sleep_now()
        except Exception:
            logger.opt(exception=True).debug("Failed to apply explicit sleep request to We0 fatigue state")

    @staticmethod
    async def _maybe_apply_owner_urgent_wake_request(message: IMInboundMessage) -> None:
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return
        if bool(message.metadata.get("telegram_system_event")):
            return
        chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
        if chat_type in {"group", "supergroup"}:
            return
        owner_id = await IMService._owner_telegram_id()
        if not owner_id or str(message.sender_id or "").strip() != owner_id:
            return
        normalized_text = " ".join((message.text or "").split()).strip()
        if not normalized_text or _OWNER_URGENT_WAKE_RE.search(normalized_text) is None:
            return
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            logger.opt(exception=True).debug("Failed to inspect We0 fatigue state for owner urgent wake request")
            return
        if status.level != "sleeping":
            return
        try:
            await EmotionStorage.wake_now()
        except Exception:
            logger.opt(exception=True).debug("Failed to auto-wake We0 for owner urgent request")

    @staticmethod
    async def _record_fatigue_from_inbound(message: IMInboundMessage) -> None:
        if _is_callback_query(message) or _is_telegram_reaction_update(message):
            return
        if bool(message.metadata.get("telegram_system_event")):
            return
        try:
            await EmotionStorage.record_message()
        except Exception:
            logger.opt(exception=True).debug("Failed to record We0 fatigue tick")

    @staticmethod
    async def _should_reduce_group_proactivity_for_fatigue(message: IMInboundMessage) -> bool:
        if not _is_group_message(message):
            return False
        if bool(message.metadata.get("telegram_mentions_bot")):
            return False
        if bool(message.metadata.get("telegram_reply_to_bot")):
            return False
        if _contains_we0_name_reference(message):
            return False
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            logger.opt(exception=True).debug("Failed to inspect We0 fatigue state for group proactivity gate")
            return False
        return status.level == "sleeping"

    @staticmethod
    async def _group_fatigue_level_for_social_behavior(message: IMInboundMessage) -> str | None:
        if not _is_group_message(message):
            return None
        try:
            status = await EmotionStorage.get_fatigue_status()
        except Exception:
            logger.opt(exception=True).debug("Failed to inspect We0 fatigue state for group social behavior")
            return None
        return status.level

    @staticmethod
    async def _should_reduce_passive_group_reaction_for_fatigue(message: IMInboundMessage) -> bool:
        if bool(message.metadata.get("telegram_mentions_bot")):
            return False
        if bool(message.metadata.get("telegram_reply_to_bot")):
            return False
        if _contains_we0_name_reference(message):
            return False
        level = await IMService._group_fatigue_level_for_social_behavior(message)
        return level in {"sleeping", "sleepy"}

    @staticmethod
    async def _should_reduce_runtime_group_social_action_for_fatigue(
            *,
            message: IMInboundMessage,
            reason: str,
    ) -> bool:
        if reason not in {
            "ambient_hilarity_signal",
            "ambient_gratitude_signal",
            "ambient_greeting_signal",
            "ambient_wholesome_signal",
            "ambient_shock_signal",
            "ambient_agreement_signal",
        }:
            return False
        level = await IMService._group_fatigue_level_for_social_behavior(message)
        return level in {"sleeping", "sleepy"}

    async def _ensure_background_services(
            self,
            *,
            project_dir: str,
            session_id: str | None,
            channel: BaseIMChannel | None,
    ) -> None:
        normalized_project_dir = _normalize_project_dir(project_dir)
        send_to_telegram = None
        if channel is not None and channel.name == "telegram":
            send_to_telegram = lambda chat_id, text: self._send_heartbeat_alert(
                channel,
                normalized_project_dir,
                chat_id,
                text,
            )
        hooks = We0BackgroundRuntimeHooks(
            group_status=lambda: self._heartbeat_group_status(normalized_project_dir),
            clear_group_skipped=lambda chat_id: self._clear_group_skipped(normalized_project_dir, chat_id),
            send_to_telegram=send_to_telegram,
        )
        runtime = We0BackgroundRuntime.get_or_create(project_dir=normalized_project_dir)
        await runtime.ensure_started(session_id=session_id, hooks=hooks)

    @staticmethod
    def _telegram_tts_settings(channel: BaseIMChannel):
        settings = SettingsStore.current_profile().we0
        config = getattr(channel, "config", None)
        auto = "inbound"
        if config is not None and getattr(config, "tts", None) is not None:
            auto = config.tts.auto
        return _TelegramTtsResolvedSettings(
            auto=auto,
            model=settings.speech.model,
            voice=settings.speech.voice,
        )

    def _telegram_voice_recent_context(
            self,
            *,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> tuple[str, ...]:
        if not str(inbound.conversation.chat_id).startswith("-"):
            return ()
        state = self._group_states.get(
            (_normalize_project_dir(route.project_dir), inbound.conversation.key())
        )
        if state is None:
            for (_, conversation_key), candidate in self._group_states.items():
                if conversation_key == inbound.conversation.key():
                    state = candidate
                    break
        if state is None:
            return ()
        rendered: list[str] = []
        for item in state.recent_messages[-5:]:
            sender = str(item.get("from") or "").strip() or "?"
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            rendered.append(f"[{sender}]: {text[:100]}")
        return tuple(rendered)

    def _heartbeat_group_status(self, project_dir: str) -> list[dict[str, Any]]:
        statuses = [
            state.snapshot(now=time.time())
            for state in self._group_states.values()
            if state.project_dir == project_dir
        ]
        statuses.sort(key=lambda item: (item["skippedCount"], item["minutesSinceLastMessage"] or 0), reverse=True)
        return statuses

    def _clear_group_skipped(self, project_dir: str, chat_id: str) -> None:
        target_chat_id = str(chat_id)
        for state in self._group_states.values():
            if state.project_dir != project_dir or state.chat_id != target_chat_id:
                continue
            state.clear_skipped()
            self._spawn(self._persist_group_state(state))

    async def _send_heartbeat_alert(
            self,
            channel: BaseIMChannel,
            project_dir: str,
            chat_id: str,
            text: str,
    ) -> None:
        conversation = IMConversationRef(
            platform="telegram",
            chat_id=str(chat_id),
            thread_id=self._active_group_thread_id(project_dir, str(chat_id)),
        )
        async with self._execution_lock(self._execution_key(conversation)):
            await channel.send(IMOutboundMessage(
                conversation=conversation,
                text=text,
                metadata={"source": "heartbeat"},
            ))

    async def _send_owner_report_in_lane(
            self,
            summary: str,
            *,
            project_root: str | None,
            group_message: TelegramGroupMessageRef | None = None,
    ) -> None:
        target = await OwnerReportService.resolve_telegram_target()
        if not target.telegram_user_id:
            raise RuntimeError("telegram_id is not configured in USER.md")
        async with self._execution_lock(
            self._execution_key(IMConversationRef(platform="telegram", chat_id=target.telegram_user_id))
        ):
            await OwnerReportService.send_telegram_report(
                summary,
                project_root=project_root,
                group_message=group_message,
            )

    def _active_group_thread_id(self, project_dir: str | None, chat_id: str) -> str | None:
        normalized_project_dir = _normalize_project_dir(project_dir) if project_dir else None
        target_chat_id = str(chat_id).strip()
        if not target_chat_id:
            return None

        candidates = [
            state
            for state in self._group_states.values()
            if state.chat_id == target_chat_id
            and state.last_thread_id
            and (normalized_project_dir is None or state.project_dir == normalized_project_dir)
        ]
        if not candidates:
            return None

        selected = max(candidates, key=lambda state: state.last_activity_at)
        return str(selected.last_thread_id or "").strip() or None

    async def _record_group_inbound(self, route: IMRoute, message: IMInboundMessage) -> None:
        if not self._should_track_group_message(message):
            return
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is None:
            return
        rendered_text = _render_group_history_message_text(message)
        state.record_inbound(
            sender=message.sender_name or message.sender_id,
            text=rendered_text,
            now=time.time(),
            thread_id=message.conversation.thread_id,
        )
        try:
            await GroupLogStorage.record_inbound(message.model_copy(update={"text": rendered_text}))
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist inbound Telegram group log for chat {}",
                message.conversation.chat_id,
            )
        try:
            await self._sync_group_person_profile(route, message)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to sync group person profile for chat {}",
                message.conversation.chat_id,
            )
        self._schedule_group_context_emotion_analysis(route)
        self._spawn(self._persist_group_state(state))

    async def _record_private_inbound(self, route: IMRoute, message: IMInboundMessage) -> None:
        if not self._should_track_private_message(message):
            return
        log_message = _message_for_private_chat_log(message)
        try:
            await ChatLogStorage.record_inbound(log_message)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist inbound private chat log for chat {}",
                message.conversation.chat_id,
            )
        try:
            await self._sync_private_person_profile(route, message)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to sync private person profile for chat {}",
                message.conversation.chat_id,
            )

    async def _record_private_prepare_failure_log(self, message: IMInboundMessage) -> None:
        if not self._should_track_private_message(message):
            return
        log_message = _message_for_private_chat_log(message)
        try:
            await ChatLogStorage.record_inbound(log_message)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist prepare-failure private chat log for chat {}",
                message.conversation.chat_id,
            )

    async def _record_group_reply(
            self,
            route: IMRoute,
            message: IMInboundMessage,
            response_text: str,
    ) -> None:
        if not _is_group_message(message):
            return
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is None:
            return
        state.record_bot_reply(
            text=response_text.strip(),
            now=time.time(),
            thread_id=message.conversation.thread_id,
        )
        try:
            await GroupLogStorage.record_outbound(message.conversation, response_text)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist outbound Telegram group log for chat {}",
                message.conversation.chat_id,
            )
        self._spawn(self._persist_group_state(state))

    async def _record_private_reply(
            self,
            inbound: IMInboundMessage,
            response_text: str,
    ) -> None:
        if not self._should_track_private_message(inbound):
            return
        try:
            await ChatLogStorage.record_outbound(inbound.conversation, response_text)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist outbound private chat log for chat {}",
                inbound.conversation.chat_id,
            )

    def _maybe_schedule_group_enrichment(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        if not self._should_track_group_message(message):
            return
        if message.conversation.platform != "telegram":
            return
        if not self._should_enter_group_prompt(message):
            return

        voice_request = self._group_enrichment.build_group_voice_request(
            project_dir=route.project_dir,
            message=message,
        )
        if voice_request is not None:
            self._spawn(self._run_group_voice_transcription(route, voice_request))

        link_request = self._group_enrichment.build_link_request(
            project_dir=route.project_dir,
            message=message,
        )
        if link_request is not None:
            self._spawn(self._run_group_link_summaries(route, link_request))

        image_request = self._group_enrichment.build_image_request(
            project_dir=route.project_dir,
            message=message,
        )
        if image_request is not None:
            self._spawn(self._run_group_image_summaries(route, image_request))

        video_request = self._group_enrichment.build_video_request(
            project_dir=route.project_dir,
            message=message,
        )
        if video_request is not None:
            self._spawn(self._run_group_video_summaries(route, video_request))

    async def _run_group_voice_transcription(
            self,
            route: IMRoute,
            request: TelegramVoiceTranscriptionRequest,
    ) -> None:
        transcript = await self._group_enrichment.transcribe_voice(request)
        if not transcript:
            return

        rendered = f'🎤 "{transcript}"'
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is not None:
            if not state.replace_last_audio_placeholder(
                    sender=request.sender_name,
                    text=rendered,
            ):
                state.append_observation(sender=request.sender_name, text=rendered)
            self._spawn(self._persist_group_state(state))

        try:
            await GroupLogStorage.record_synthetic(
                request.chat_id,
                rendered,
                sender_name=request.sender_name,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to persist group voice transcription chat_id={} message_id={}",
                request.chat_id,
                request.message_id,
            )

    async def _run_group_link_summaries(
            self,
            route: IMRoute,
            request: TelegramGroupLinkSummaryRequest,
    ) -> None:
        summaries = await self._group_enrichment.summarize_links(request)
        if not summaries:
            return

        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is not None:
            for item in summaries:
                state.append_observation(sender="System", text=item.rendered_text)
            self._spawn(self._persist_group_state(state))
            self._schedule_group_context_emotion_analysis(route)

        for item in summaries:
            await self._persist_group_link_summary(request.chat_id, item)

    async def _persist_group_link_summary(
            self,
            chat_id: str,
            item: TelegramGroupLinkSummary,
    ) -> None:
        try:
            await GroupLogStorage.record_synthetic(
                chat_id,
                item.rendered_text,
                sender_name="System",
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to persist group link summary chat_id={} url={}",
                chat_id,
                item.url,
            )

    async def _run_group_image_summaries(
            self,
            route: IMRoute,
            request: TelegramGroupImageSummaryRequest,
    ) -> None:
        summaries = await self._group_enrichment.summarize_images(request)
        if not summaries:
            return

        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is not None:
            for item in summaries:
                state.append_observation(sender="System", text=item.rendered_text)
            self._spawn(self._persist_group_state(state))
            self._schedule_group_context_emotion_analysis(route)

        for item in summaries:
            await self._persist_group_image_summary(request.chat_id, item)

    async def _persist_group_image_summary(
            self,
            chat_id: str,
            item: TelegramGroupImageSummary,
    ) -> None:
        try:
            await GroupLogStorage.record_synthetic(
                chat_id,
                item.rendered_text,
                sender_name="System",
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to persist group image summary chat_id={}",
                chat_id,
            )

    async def _run_group_video_summaries(
            self,
            route: IMRoute,
            request: TelegramGroupVideoSummaryRequest,
    ) -> None:
        summaries = await self._group_enrichment.summarize_videos(request)
        if not summaries:
            return

        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is not None:
            for item in summaries:
                state.append_observation(sender="System", text=item.rendered_text)
            self._spawn(self._persist_group_state(state))
            self._schedule_group_context_emotion_analysis(route)

        for item in summaries:
            await self._persist_group_video_summary(request.chat_id, item)

    async def _persist_group_video_summary(
            self,
            chat_id: str,
            item: TelegramGroupVideoSummary,
    ) -> None:
        try:
            await GroupLogStorage.record_synthetic(
                chat_id,
                item.rendered_text,
                sender_name="System",
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to persist group video summary chat_id={}",
                chat_id,
            )

    def _schedule_group_context_emotion_analysis(self, route: IMRoute) -> None:
        key = _group_state_key(route.project_dir, route.conversation)
        task = self._group_context_emotion_timeouts.get(key)
        if task is not None and not task.done():
            task.cancel()
        self._group_context_emotion_timeouts[key] = self._spawn(
            self._run_group_context_emotion_after_delay(
                key=key,
                delay_seconds=self._GROUP_CONTEXT_EMOTION_DEBOUNCE_SECONDS,
            )
        )

    async def _run_group_context_emotion_after_delay(
            self,
            *,
            key: tuple[str, str],
            delay_seconds: float,
    ) -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(delay_seconds)
            state = self._group_states.get(key)
            if state is None:
                return
            await self._group_enrichment.analyze_context_emotion(
                project_dir=state.project_dir,
                chat_id=state.chat_id,
                recent_messages=list(state.recent_messages),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to analyze Telegram group context emotion key={}",
                key,
            )
        finally:
            current = self._group_context_emotion_timeouts.get(key)
            if current is current_task:
                self._group_context_emotion_timeouts.pop(key, None)

    async def _sync_private_person_profile(self, route: IMRoute, message: IMInboundMessage) -> None:
        profile = await UserProfileStorage.read()
        user_id = f"telegram:{message.sender_id}"
        if profile.matches_user_id(user_id):
            return
        person = await PeopleStorage.upsert_identity(
            platform="telegram",
            sender_id=message.sender_id,
            sender_name=message.sender_name,
            sender_username=str(message.metadata.get("telegram_sender_username") or "").strip() or None,
        )
        if person is None:
            return
        recent_self_messages = await self._recent_private_sender_messages(message)
        self._spawn(self._observe_people_profile(
            project_dir=route.project_dir,
            profile_name=person.name,
            channel_kind="private",
            message=message,
            recent_self_messages=recent_self_messages,
        ))
        try:
            await TelegramNativeControl.cache_user_avatar_from_settings(
                user_id=message.sender_id,
                profile_name=person.name,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to cache Telegram avatar for private profile {}",
                person.name,
            )

    async def _sync_group_person_profile(self, route: IMRoute, message: IMInboundMessage) -> None:
        profile = await UserProfileStorage.read()
        user_id = f"telegram:{message.sender_id}"
        if profile.matches_user_id(user_id):
            return
        person = await PeopleStorage.upsert_identity(
            platform="telegram",
            sender_id=message.sender_id,
            sender_name=message.sender_name,
            sender_username=str(message.metadata.get("telegram_sender_username") or "").strip() or None,
        )
        if person is None:
            return
        recent_self_messages = self._recent_group_sender_messages(route, message)
        self._spawn(self._observe_people_profile(
            project_dir=route.project_dir,
            profile_name=person.name,
            channel_kind="group",
            message=message,
            recent_self_messages=recent_self_messages,
        ))
        self._spawn(self._enrich_group_person_profile(
            project_dir=route.project_dir,
            chat_id=route.conversation.chat_id,
            user_id=message.sender_id,
            profile_name=person.name,
        ))
        try:
            await TelegramNativeControl.cache_user_avatar_from_settings(
                user_id=message.sender_id,
                profile_name=person.name,
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to cache Telegram avatar for group profile {}",
                person.name,
            )

    async def _observe_people_profile(
            self,
            *,
            project_dir: str,
            profile_name: str,
            channel_kind: Literal["private", "group"],
            message: IMInboundMessage,
            recent_self_messages: tuple[str, ...] = (),
    ) -> None:
        normalized_project_dir = project_dir.strip()
        if not normalized_project_dir:
            return
        await self._people_observer.observe_message(
            project_dir=normalized_project_dir,
            profile_name=profile_name,
            channel_kind=channel_kind,
            message=message,
            recent_self_messages=recent_self_messages,
        )

    async def _enrich_group_person_profile(
            self,
            *,
            project_dir: str,
            chat_id: str,
            user_id: str,
            profile_name: str,
    ) -> None:
        member = await TelegramNativeControl.get_chat_member_profile_from_settings(
            chat_id=chat_id,
            user_id=user_id,
            project_root=project_dir,
        )
        if member is None:
            return
        await PeopleStorage.enrich_telegram_chat_member(
            profile_name,
            display_name=member.display_name,
            status=member.status,
            custom_title=member.custom_title,
        )

    def _recent_group_sender_messages(
            self,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> tuple[str, ...]:
        state = self._group_states.get(_group_state_key(route.project_dir, route.conversation))
        if state is None:
            return ()
        sender_label = (message.sender_name or message.sender_id).strip()
        if not sender_label:
            return ()

        fragments: list[str] = []
        for item in state.recent_messages[:-1]:
            if bool(item.get("isBot")):
                continue
            item_sender = str(item.get("from") or "").strip()
            if not item_sender or item_sender.casefold() != sender_label.casefold():
                continue
            text = str(item.get("text") or "").strip()
            if text:
                fragments.append(text)
        return tuple(fragments[-4:])

    async def _recent_private_sender_messages(
            self,
            message: IMInboundMessage,
    ) -> tuple[str, ...]:
        chat_id = str(message.conversation.chat_id).strip()
        if not chat_id or chat_id.startswith("-"):
            return ()

        sender_label = (message.sender_name or message.sender_id).strip()
        if not sender_label:
            return ()

        try:
            history = await ChatLogStorage.history(chat_id, limit=8)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to read private chat history for people observer chat_id={}",
                chat_id,
            )
            return ()

        current_text = str(message.text or "").strip()
        fragments: list[str] = []
        skipped_current = False
        for entry in reversed(history):
            if entry.sender_name.strip().casefold() != sender_label.casefold():
                continue
            text = str(entry.text or "").strip()
            if not text:
                continue
            if not skipped_current and current_text and text == current_text:
                skipped_current = True
                continue
            fragments.append(text)
            if len(fragments) >= 4:
                break
        fragments.reverse()
        return tuple(fragments)

    async def _record_chat_reply(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
            response_text: str,
    ) -> None:
        if _is_group_message(inbound):
            await self._record_group_reply(route, inbound, response_text)
            return
        await self._record_private_reply(inbound, response_text)

    async def _persist_group_state(self, state: _IMGroupState) -> None:
        try:
            await TelegramGroupPatrolStateStorage.upsert(TelegramGroupPatrolRecord(
                chat_id=state.chat_id,
                session_id=state.session_id,
                project_dir=state.project_dir,
                platform=state.platform,
                recent_messages=list(state.recent_messages),
                last_thread_id=state.last_thread_id,
                skipped_count=state.skipped_count,
                last_message_at=state.last_message_at,
                last_bot_reply_at=state.last_bot_reply_at,
                updated_at=time.time(),
            ))
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to persist group patrol state for chat {}",
                state.chat_id,
            )

    @staticmethod
    def _should_track_group_message(message: IMInboundMessage) -> bool:
        if not _is_group_message(message):
            return False
        if _is_callback_query(message):
            return False
        return not bool(message.metadata.get("telegram_command_name"))

    @staticmethod
    def _should_track_private_message(message: IMInboundMessage) -> bool:
        if _is_group_message(message):
            return False
        if _is_callback_query(message):
            return False
        return message.conversation.platform == "telegram"

    def _spawn(
            self,
            coro: Awaitable[Any],
    ) -> asyncio.Task[Any]:
        return BackgroundTaskTracker.spawn(
            coro,
            tasks=self._tasks,
            scope="IM service",
        )

    @staticmethod
    def _owner_report_message_key(
            route: IMRoute,
            message: IMInboundMessage,
    ) -> tuple[str, str, str] | None:
        message_id = str(message.message_id or "").strip()
        if not message_id:
            return None
        return (
            _normalize_project_dir(route.project_dir),
            message.conversation.chat_id,
            message_id,
        )

    def _is_auto_owner_report_cooling_down(
            self,
            *,
            chat_id: str,
            reason: str,
    ) -> bool:
        if reason == "explicit_owner_request":
            return False
        last_report_at = self._last_auto_owner_report_at.get(str(chat_id), 0.0)
        return (time.time() - last_report_at) < self._AUTO_OWNER_REPORT_COOLDOWN_SECONDS

    def _mark_auto_owner_report(
            self,
            *,
            chat_id: str,
            reason: str,
    ) -> None:
        if reason == "explicit_owner_request":
            return
        self._last_auto_owner_report_at[str(chat_id)] = time.time()

    async def _resolve_assistant_relay_context(
            self,
            parent_message_id: str,
    ) -> _AssistantRelayContext | None:
        for part in await Session.parts(parent_message_id):
            if not isinstance(part, TextPart):
                continue
            metadata = part.metadata or {}
            source = str(metadata.get("source") or "").strip()
            if source == "cron":
                return _AssistantRelayContext(
                    source="cron",
                    task_id=_metadata_value(metadata, "task_id"),
                )
            if source == "notification":
                return _AssistantRelayContext(
                    source="notification",
                    task_id=_metadata_value(metadata, "task_id"),
                    task_type=_metadata_value(metadata, "task_type"),
                    task_status=_metadata_value(metadata, "status"),
                )
        return None

    def _set_pending(
            self,
            conversation_key: str,
            pending: IMPendingPermission,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
    ) -> None:
        self._pending[conversation_key] = pending
        self._arm_pending_timeout(conversation_key, pending, channel, target)

    async def _match_owner_permission_reply(
            self,
            message: IMInboundMessage,
    ) -> IMPendingPermission | None:
        owner_id = await self._owner_telegram_id()
        if not owner_id or message.sender_id != owner_id:
            return None
        request_id = _owner_permission_request_id(message.text)
        if not request_id:
            return None
        return self._owner_pending_permissions.get(request_id)

    async def _is_ambiguous_owner_permission_reply(
            self,
            message: IMInboundMessage,
    ) -> bool:
        del message
        return False

    async def _handle_owner_permission_reply(
            self,
            channel: BaseIMChannel,
            message: IMInboundMessage,
            pending: IMPendingPermission,
    ) -> IMHandleResult:
        request_id = pending.request_id
        reply, note = parse_permission_reply(_owner_permission_reply_text(message.text))
        current_execution_key = self._execution_key(message.conversation)

        async def _apply_reply() -> None:
            if reply == "always":
                allow_rules = PermissionNext._allow_rules_for_request(PermissionRequest(
                    id=pending.request_id,
                    session_id=pending.session_id,
                    permission=cast(PermissionName, Constants.ToolPermissionMap.canonical_permission_name(pending.permission)),
                    patterns=list(pending.patterns),
                    metadata=dict(pending.metadata),
                    message=pending.message,
                    always=list(pending.always),
                ))
                await We0ProfilePermissionStore.add_allow_rules(allow_rules)
                await self._merge_owner_allow_rules_into_session_runtime(
                    project_dir=pending.project_dir,
                    session_id=pending.session_id,
                    allow_rules=allow_rules,
                )
                effective_reply = "once"
            else:
                effective_reply = reply
            await self._runtime.reply_permission(
                request_id,
                effective_reply,
                note,
                pending.project_dir,
            )

        await self._run_permission_reply_in_source_lane(
            pending=pending,
            current_execution_key=current_execution_key,
            operation=_apply_reply,
        )
        resolved = self._owner_pending_permissions.pop(request_id, None)
        if resolved is not None:
            source_key = str(resolved.metadata.get("source_conversation_key") or "").strip()
            if source_key:
                self._owner_permission_sources.pop(source_key, None)
        if resolved is not None:
            resolved_pending = self._resolve_pending(message.conversation.key())
            await self._delete_pending_prompt(channel, message.conversation, resolved_pending or resolved)
        return IMHandleResult(mode="permission_reply")

    async def _merge_owner_allow_rules_into_session_runtime(
            self,
            *,
            project_dir: str,
            session_id: str,
            allow_rules: Ruleset,
    ) -> None:
        from we0_agent.core.project.bootstrap import instance_bootstrap
        from we0_agent.core.storage import db as storage_db

        async def _run() -> None:
            await storage_db.init()
            current = Session.runtime_permission_rules(session_id) or []
            await Session.set_runtime_permission(
                session_id,
                PermissionNext.merge(current, allow_rules),
            )

        try:
            await Instance.provide(project_dir, _run, init=instance_bootstrap)
        except Exception:
            logger.exception(
                "failed to merge owner allow rules into IM session runtime session_id={}",
                session_id,
            )

    async def _build_owner_permission_prompt(
            self,
            *,
            target: _IMSessionTarget,
            payload: PermissionAskedPayload,
    ) -> _OwnerPermissionPrompt | None:
        routing = await self._resolve_telegram_permission_routing(target)
        if routing is None or routing.kind == "reject_non_owner_private":
            return None

        pending = IMPendingPermission(
            request_id=payload.id,
            session_id=payload.session_id,
            project_dir=target.project_dir,
            requester_id=routing.owner_id,
            requester_name="owner",
            expires_at=_expires_at(self._routing.pending_timeout_seconds),
            permission=payload.permission,
            patterns=list(payload.patterns),
            message=payload.message,
            always=list(payload.always),
            metadata={
                **dict(payload.metadata),
                "owner_routed": True,
                "source_platform": target.conversation.platform,
                "source_chat_id": target.conversation.chat_id,
                "source_thread_id": target.conversation.thread_id,
                "source_conversation_key": target.conversation.key(),
                "source_requester_name": target.requester_name or target.requester_id,
            },
        )
        return _OwnerPermissionPrompt(
            pending=pending,
            conversation=(
                target.conversation
                if routing.kind == "same_chat"
                else IMConversationRef(platform="telegram", chat_id=routing.owner_id)
            ),
            text=_owner_permission_prompt_text(target=target, payload=payload),
            actions=_owner_permission_actions(payload.id),
            source_requires_owner_block=routing.kind == "owner_private",
        )

    async def _resolve_telegram_permission_routing(
            self,
            target: _IMSessionTarget,
    ) -> _TelegramPermissionRouting | None:
        if target.conversation.platform != "telegram":
            return None
        owner_id = await self._owner_telegram_id()
        if not owner_id:
            return None

        source_chat_id = str(target.conversation.chat_id).strip()
        if source_chat_id == owner_id:
            return _TelegramPermissionRouting(kind="same_chat", owner_id=owner_id)
        if source_chat_id.startswith("-"):
            return _TelegramPermissionRouting(kind="owner_private", owner_id=owner_id)
        return _TelegramPermissionRouting(kind="reject_non_owner_private", owner_id=owner_id)

    async def _should_reject_non_owner_private_permission(
            self,
            target: _IMSessionTarget,
    ) -> bool:
        routing = await self._resolve_telegram_permission_routing(target)
        return routing is not None and routing.kind == "reject_non_owner_private"

    @staticmethod
    async def _owner_telegram_id() -> str | None:
        profile = await UserProfileStorage.read()
        owner_id = profile.frontmatter.get("telegram_id", "").strip()
        return owner_id or None

    def _maybe_owner_only_permission_text(self, message: IMInboundMessage) -> str | None:
        source_key = message.conversation.key()
        if source_key not in self._owner_permission_sources:
            return None
        if not _looks_like_manual_permission_reply(message.text):
            return None
        return "This step can only be approved from my owner's private-chat approval buttons."

    def _resolve_pending(
            self,
            conversation_key: str,
    ) -> IMPendingPermission | None:
        pending = self._pending.pop(conversation_key, None)
        self._cancel_pending_timeout(conversation_key)
        return pending

    def _arm_pending_timeout(
            self,
            conversation_key: str,
            pending: IMPendingPermission,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
    ) -> None:
        self._cancel_pending_timeout(conversation_key)
        seconds = self._routing.pending_timeout_seconds
        if seconds <= 0:
            return
        task = self._spawn(self._expire_pending_after_delay(
            conversation_key,
            pending,
            channel,
            target,
            seconds,
        ))
        self._pending_timeouts[conversation_key] = task

    def _cancel_pending_timeout(self, conversation_key: str) -> None:
        task = self._pending_timeouts.pop(conversation_key, None)
        if task is not None and not task.done():
            task.cancel()

    async def _expire_pending_after_delay(
            self,
            conversation_key: str,
            pending: IMPendingPermission,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            seconds: float,
    ) -> None:
        try:
            await asyncio.sleep(seconds)
            current = self._pending.get(conversation_key)
            if current is not pending:
                return
            self._pending.pop(conversation_key, None)
            self._pending_timeouts.pop(conversation_key)

            async def _reject_pending() -> None:
                await self._runtime.reply_permission(
                    pending.request_id,
                    "reject",
                    None,
                    pending.project_dir,
                )

            await self._run_permission_reply_in_source_lane(
                pending=pending,
                current_execution_key=None,
                operation=_reject_pending,
            )

            text = _pending_timeout_text(pending)
            await channel.send(IMOutboundMessage(
                conversation=target.conversation,
                text=text,
                reply_to_message_id=target.reply_to_message_id,
                metadata={"session_id": target.session_id, "request_id": pending.request_id},
            ))
        except asyncio.CancelledError:
            raise

    async def _run_permission_reply_in_source_lane(
            self,
            *,
            pending: IMPendingPermission,
            current_execution_key: str | None,
            operation: Callable[[], Awaitable[None]],
    ) -> None:
        source_conversation = self._pending_source_conversation(pending)
        if source_conversation is None:
            await operation()
            return
        if await self._runtime.is_session_active(
                project_dir=pending.project_dir,
                session_id=pending.session_id,
        ):
            await operation()
            return
        execution_key = self._execution_key(source_conversation)
        if current_execution_key is not None and execution_key == current_execution_key:
            await operation()
            return
        async with self._execution_lock(execution_key):
            await operation()

    @staticmethod
    def _pending_source_conversation(
            pending: IMPendingPermission,
    ) -> IMConversationRef | None:
        metadata = pending.metadata
        platform = str(metadata.get("source_platform") or "").strip()
        chat_id = str(metadata.get("source_chat_id") or "").strip()
        thread_id = str(metadata.get("source_thread_id") or "").strip() or None
        if platform and chat_id:
            return IMConversationRef(
                platform=platform,
                chat_id=chat_id,
                thread_id=thread_id,
            )
        source_key = str(metadata.get("source_conversation_key") or "").strip()
        if not source_key:
            return None
        return _parse_conversation_key(source_key)

    def _remember_pending_prompt_delivery(
            self,
            pending: IMPendingPermission,
            result: IMSendResult,
            *,
            replace: bool = False,
    ) -> None:
        message_ids = _merge_message_ids(
            [],
            result.message_ids,
        ) if replace else _merge_message_ids(
            pending.prompt_message_ids,
            result.message_ids,
        )
        pending.prompt_message_ids = message_ids

    async def _delete_pending_prompt(
            self,
            channel: BaseIMChannel,
            conversation: IMConversationRef,
            pending: IMPendingPermission | None,
    ) -> None:
        if pending is None or not pending.prompt_message_ids:
            return
        try:
            await channel.delete_messages(conversation, pending.prompt_message_ids)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to delete IM pending prompt messages conversation={} request_id={}",
                conversation.key(),
                pending.request_id,
            )

def _pending_permission_payload(pending: IMPendingPermission) -> PermissionAskedPayload:
    permission = Constants.ToolPermissionMap.canonical_permission_name(pending.permission)
    if permission not in Constants.ToolPermissionMap.PERMISSION_VALUES:
        raise ValueError(f"invalid permission name: {pending.permission}")
    return PermissionAskedPayload(
        id=pending.request_id,
        session_id=pending.session_id,
        permission=cast(PermissionName, permission),
        patterns=pending.patterns,
        metadata=pending.metadata,
        message=pending.message,
        always=pending.always,
    )


def _normalize_project_dir(project_dir: str) -> str:
    return os.path.abspath(os.path.expanduser(project_dir))


def _metadata_value(metadata: dict[str, Any], key: str) -> str | None:
    value = metadata.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _session_key(project_dir: str, session_id: str) -> tuple[str, str]:
    return _normalize_project_dir(project_dir), session_id


def _is_group_message(message: IMInboundMessage) -> bool:
    chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
    return chat_type in {"group", "supergroup"}


def _is_private_telegram_conversation(conversation: IMConversationRef) -> bool:
    return (
        conversation.platform == "telegram"
        and bool(str(conversation.chat_id or "").strip())
        and not str(conversation.chat_id).strip().startswith("-")
    )


def _is_callback_query(message: IMInboundMessage) -> bool:
    return message.metadata.get("telegram_update_type") == "callback_query"


def _is_telegram_reaction_update(message: IMInboundMessage) -> bool:
    return message.metadata.get("telegram_update_type") == "message_reaction"


def _is_telegram_system_event(message: IMInboundMessage) -> bool:
    return bool(str(message.metadata.get("telegram_system_event") or "").strip())


def _expires_at(timeout_seconds: float) -> float:
    return time.time() + max(timeout_seconds, 0.0)


def _minutes_since(now: float, timestamp: float) -> int | None:
    if timestamp <= 0:
        return None
    return max(0, int((now - timestamp) / 60))


def _telegram_rollover_title(message: IMInboundMessage) -> str:
    if _is_group_message(message):
        return "Telegram Group"
    sender = str(message.sender_name or "").strip()
    return f"Telegram: {sender}" if sender else "Telegram Chat"


def _telegram_recovery_prompt_text(text: str) -> str:
    prefix = (
        "[System: The previous Telegram session hit a context-length failure. "
        "Continue this request in a fresh recovery session instead of assuming the earlier one can resume.]"
    )
    normalized = str(text or "").strip()
    if not normalized:
        return prefix
    return f"{prefix}\n\n{normalized}"


def _telegram_stale_context_prompt_text(text: str) -> str:
    prefix = (
        "[System: The previous Telegram session hit stale remote context. "
        "Retry this message in a fresh session instead of trusting the broken remote conversation state.]"
    )
    normalized = str(text or "").strip()
    if not normalized:
        return prefix
    return f"{prefix}\n\n{normalized}"


def _telegram_user_facing_error_text(error: Exception, *, model_label: str | None = None) -> str:
    raw = str(error or "").splitlines()[0].strip()
    cleaned = _ERROR_PREFIX_RE.sub("", raw).strip()
    model_suffix = f" [model: {model_label}]" if model_label else ""
    if len(cleaned) > 150:
        cleaned = cleaned[:150].rstrip() + "..."
    if cleaned:
        return f"❌ Something went wrong{model_suffix}: {cleaned}"
    return f"❌ Something went wrong{model_suffix}."


def _is_completed_assistant_reply(message: AssistantMessage | None) -> bool:
    return bool(
        message
        and message.finish
        and message.finish not in ("tool_calls", "unknown")
    )


def _is_recoverable_assistant_reply(
        message: AssistantMessage | None,
        *,
        allow_incomplete: bool,
) -> bool:
    if _is_completed_assistant_reply(message):
        return True
    return bool(message and allow_incomplete)


def _collect_provider_item_state_keys(
        messages: list[MessageWithParts],
) -> tuple[str, ...]:
    provider_keys: set[str] = set()
    for message in messages:
        if isinstance(message.info, AssistantMessage):
            provider_keys.update(_provider_item_state_keys_from_metadata(message.info.metadata))
        for part in message.parts:
            if isinstance(part, (TextPart, ReasoningPart, ToolPart)):
                provider_keys.update(_provider_item_state_keys_from_metadata(part.metadata))
    return tuple(sorted(provider_keys))


def _provider_item_state_keys_from_metadata(metadata: Any) -> set[str]:
    if not isinstance(metadata, dict):
        return set()
    provider_keys: set[str] = set()
    for key, value in metadata.items():
        normalized_key = str(key or "").strip()
        if not normalized_key:
            continue
        if _contains_provider_item_state(value):
            provider_keys.add(normalized_key)
    return provider_keys


def _contains_provider_item_state(value: Any) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized_key = str(key or "").strip()
            if normalized_key in {"itemId", "item_id"}:
                return True
            if _contains_provider_item_state(child):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_provider_item_state(child) for child in value)
    return False


def _strip_provider_item_state_from_message(message: Message) -> tuple[Message, int]:
    if not isinstance(message, AssistantMessage):
        return message, 0
    metadata, stripped = _strip_provider_item_state(message.metadata)
    if stripped <= 0:
        return message, 0
    return message.model_copy(update={"metadata": metadata}), stripped


def _strip_provider_item_state_from_part(part: Part) -> tuple[Part, int]:
    if isinstance(part, (TextPart, ReasoningPart, ToolPart)):
        metadata, stripped = _strip_provider_item_state(part.metadata)
        if stripped <= 0:
            return part, 0
        return part.model_copy(update={"metadata": metadata}), stripped
    return part, 0


def _strip_provider_item_state(value: Any) -> tuple[Any, int]:
    if isinstance(value, dict):
        stripped = 0
        updated: dict[Any, Any] = {}
        for key, child in value.items():
            normalized_key = str(key or "").strip()
            if normalized_key in {"itemId", "item_id"}:
                stripped += 1
                continue
            cleaned_child, child_stripped = _strip_provider_item_state(child)
            updated[key] = cleaned_child
            stripped += child_stripped
        return updated, stripped
    if isinstance(value, list):
        stripped = 0
        updated_items: list[Any] = []
        for child in value:
            cleaned_child, child_stripped = _strip_provider_item_state(child)
            updated_items.append(cleaned_child)
            stripped += child_stripped
        return updated_items, stripped
    return value, 0


def _completion_recovery_attachments(parts: list[Any]) -> list[IMAttachment]:
    recovered: list[IMAttachment] = []
    for part in parts:
        if not isinstance(part, ToolPart):
            continue
        if not isinstance(part.state, ToolStateCompleted):
            continue
        for attachment in part.state.attachments or []:
            recovered.append(IMAttachment(
                kind=_completion_recovery_attachment_kind(attachment.mime),
                mime=attachment.mime,
                path=attachment.url,
                filename=attachment.filename,
            ))
    return recovered


def _completion_recovery_has_text_parts(parts: list[Any]) -> bool:
    return any(
        isinstance(part, TextPart) and bool(str(part.text or "").strip())
        for part in parts
    )


def _completion_recovery_attachment_kind(mime: str) -> Literal["image", "audio", "video", "voice", "file"]:
    normalized = str(mime or "").strip().lower()
    if normalized.startswith("image/"):
        return "image"
    if normalized.startswith("video/"):
        return "video"
    if normalized.startswith("audio/"):
        return "audio"
    return "file"


def _completion_recovery_log_text(attachments: list[IMAttachment]) -> str | None:
    if not attachments:
        return None
    first = attachments[0]
    if first.kind == "image":
        return "[image]"
    if first.kind == "video":
        return "[video]"
    if first.kind == "audio":
        return "[audio]"
    filename = str(first.filename or "").strip()
    return f"[file: {filename}]" if filename else "[file]"


def _normalize_group_recent_messages(
        messages: list[dict[str, object]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        sender = str(item.get("from") or "").strip() or "?"
        text = str(item.get("text") or "").strip()
        normalized.append({
            "from": sender,
            "text": text,
            "isBot": bool(item.get("isBot")),
        })
    return normalized[-20:]


def _display_requester_label(pending: IMPendingPermission) -> str:
    return pending.requester_name or pending.requester_id or "the original requester"


def _unauthorized_reply_text(pending: IMPendingPermission) -> str:
    return f"This request can only be answered by {_display_requester_label(pending)}."


def _pending_timeout_text(pending: IMPendingPermission) -> str:
    label = _display_requester_label(pending)
    return f"Permission request for {label} timed out and was rejected."


_OWNER_PERMISSION_PREFIX = "__owner_permission__:"


def _owner_permission_request_id(raw_text: str | None) -> str | None:
    text = str(raw_text or "").strip()
    if not text.startswith(_OWNER_PERMISSION_PREFIX):
        return None
    payload = text[len(_OWNER_PERMISSION_PREFIX):].strip()
    request_id, separator, _reply = payload.partition(":")
    if not separator:
        return None
    normalized_request_id = request_id.strip()
    return normalized_request_id or None


def _owner_permission_reply_text(raw_text: str | None) -> str:
    text = str(raw_text or "").strip()
    if text.startswith(_OWNER_PERMISSION_PREFIX):
        payload = text[len(_OWNER_PERMISSION_PREFIX):].strip()
        _request_id, separator, reply = payload.partition(":")
        if separator:
            return reply.strip()
    return text


def _looks_like_manual_permission_reply(raw_text: str | None) -> bool:
    text = str(raw_text or "").strip()
    if not text:
        return False
    normalized = _normalize_permission_reply_text(text)
    return normalized in {
        "once",
        "allow",
        "yes",
        "y",
        "always",
        "a",
        "reject",
        "deny",
        "no",
        "n",
        "同意",
        "允许",
        "可以",
        "好",
        "好的",
        "行",
        "always",
        "总是允许",
        "永久允许",
        "一直允许",
        "始终允许",
        "本项目总是允许",
        "本项目永久允许",
        "项目内总是允许",
        "项目内永久允许",
        "本档案总是允许",
        "本档案永久允许",
        "档案内总是允许",
        "档案内永久允许",
        "当前档案总是允许",
        "当前档案永久允许",
        "本profile总是允许",
        "本profile永久允许",
        "拒绝",
        "不同意",
        "不允许",
        "不要",
        "不行",
        "我同意",
    }


def _owner_permission_actions(request_id: str) -> list[IMAction]:
    return [
        IMAction(
            id=f"owner-permission:{request_id}:once",
            label="这次可以 / Allow once",
            value=f"{_OWNER_PERMISSION_PREFIX}{request_id}:once",
            style="primary",
        ),
        IMAction(
            id=f"owner-permission:{request_id}:always",
            label="以后默认可以 / Always for this profile",
            value=f"{_OWNER_PERMISSION_PREFIX}{request_id}:always",
        ),
        IMAction(
            id=f"owner-permission:{request_id}:reject",
            label="先不要 / Not now",
            value=f"{_OWNER_PERMISSION_PREFIX}{request_id}:reject",
            style="danger",
        ),
    ]


def _owner_permission_prompt_text(
        *,
        target: _IMSessionTarget,
        payload: PermissionAskedPayload,
) -> str:
    if str(target.conversation.chat_id).startswith("-"):
        source_label = f"group {target.conversation.chat_id}"
    elif target.requester_id == target.conversation.chat_id:
        source_label = "this private chat"
    else:
        source_label = "another private chat"
    requester = target.requester_name or target.requester_id or "someone"
    scope_lines = "\n".join(f"- {pattern}" for pattern in payload.patterns) or "- *"
    message_line = f"\n\nExtra note:\n{payload.message}" if payload.message else ""
    request_line = f"\n\nOriginal request:\n{target.request_text}" if target.request_text.strip() else ""
    return (
        "I need your approval before I continue.\n\n"
        f"Source:\n- {source_label}\n- requester: {requester}"
        f"{request_line}\n\n"
        f"Permission:\n- {str(payload.permission).replace('_', ' ')}\n\n"
        f"This would allow:\n{scope_lines}"
        f"{message_line}\n\n"
        "Choose one:\n"
        "- This time only\n"
        "- Always for this We0 profile\n"
        "- Not now"
    )


def _owner_approval_wait_text(source_text: str | None) -> str:
    text = str(source_text or "").strip()
    if re.search(r"[\u4e00-\u9fff]", text):
        return "这步我得先确认一下。"
    return "I need to confirm this step first."


def _non_owner_private_permission_text(source_text: str | None) -> str:
    text = str(source_text or "").strip()
    if re.search(r"[\u4e00-\u9fff]", text):
        return "这步我先不在这里做。"
    return "I can't take that step in this chat."


def _merge_message_ids(existing: list[str], new: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for message_id in [*existing, *new]:
        text = str(message_id).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(text)
    return merged


def _merge_attachments(attachments: Iterable[IMAttachment]) -> list[IMAttachment]:
    merged: list[IMAttachment] = []
    seen: set[str] = set()
    for attachment in attachments:
        path = attachment.path.strip()
        dedupe_key = path or f"{attachment.kind}:{attachment.filename or ''}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        merged.append(attachment.model_copy(deep=True))
    return merged


def _is_reply_context_attachment(attachment: IMAttachment) -> bool:
    origin = str(attachment.metadata.get("telegram_attachment_origin") or "").strip()
    return origin == "reply_context"


def _contains_we0_name_reference(message: IMInboundMessage) -> bool:
    text = str(message.text or "").strip()
    if not text:
        return False
    return bool(re.search(r"(?<![A-Za-z0-9_])we0(?![A-Za-z0-9_])", text, re.IGNORECASE))


def _render_detection_message_text(message: IMInboundMessage) -> str:
    return _merge_reply_context_text(
        reply_context=str(message.metadata.get("telegram_reply_context_text") or "").strip(),
        text=_render_group_history_message_text(message),
    )


def _merge_reply_context_text(*, reply_context: str, text: str) -> str:
    normalized_reply_context = " ".join(reply_context.split()).strip()
    normalized_text = text.strip()
    if not normalized_reply_context:
        return normalized_text
    if not normalized_text:
        return normalized_reply_context
    if normalized_text.startswith(normalized_reply_context):
        return normalized_text
    return f"{normalized_reply_context} {normalized_text}".strip()


def _merge_forward_prefix_text(*, forward_prefix: str, text: str) -> str:
    normalized_forward_prefix = " ".join(forward_prefix.split()).strip()
    normalized_text = text.strip()
    if not normalized_forward_prefix:
        return normalized_text
    if not normalized_text:
        return normalized_forward_prefix
    if normalized_text.startswith(normalized_forward_prefix):
        return normalized_text
    return f"{normalized_forward_prefix} {normalized_text}".strip()


def _suppress_telegram_status_reply_text(text: str | None) -> str:
    normalized_text = str(text or "").strip()
    if not normalized_text:
        return ""
    if normalized_text == "HEARTBEAT_OK":
        return ""

    lowered = re.sub(r"[()（）.*_~`]", "", normalized_text.lower()).strip()
    if re.fullmatch(r"(sent|done|已发送|已发|message sent|消息已发送)[.?!]?", lowered):
        return ""
    return normalized_text


def _parse_conversation_key(key: str) -> IMConversationRef | None:
    normalized = str(key or "").strip()
    if not normalized:
        return None
    parts = normalized.split(":", 2)
    if len(parts) < 2:
        return None
    platform = parts[0].strip()
    chat_id = parts[1].strip()
    thread_id = parts[2].strip() if len(parts) > 2 else ""
    if not platform or not chat_id:
        return None
    return IMConversationRef(
        platform=platform,
        chat_id=chat_id,
        thread_id=thread_id or None,
    )


def _collapse_duplicated_im_reply_text(text: str | None) -> str:
    normalized = str(text or "").strip()
    if len(normalized) < 24:
        return normalized

    collapsed = _collapse_exact_repeated_halves(normalized)
    if collapsed is not None:
        return collapsed

    sentences = [item.strip() for item in _REPEATED_SENTENCE_RE.findall(normalized) if item.strip()]
    if len(sentences) >= 2 and len(sentences) % 2 == 0:
        half = len(sentences) // 2
        if sentences[:half] == sentences[half:]:
            return "".join(sentences[:half]).strip()
    return normalized


def _collapse_exact_repeated_halves(text: str) -> str | None:
    midpoint = len(text) // 2
    for offset in range(-8, 9):
        cut = midpoint + offset
        if cut <= 0 or cut >= len(text):
            continue
        left = text[:cut].strip()
        right = text[cut:].strip()
        if left and left == right:
            return left
    return None


def _render_private_voice_transcription_text(transcript: str) -> str:
    normalized = " ".join(str(transcript).split()).strip()
    if not normalized:
        return "[Voice message transcription]"
    return f"[Voice message transcription] {normalized}"


def _render_direct_group_sender_header(message: IMInboundMessage) -> str:
    sender_username = str(message.metadata.get("telegram_sender_username") or "").strip().lstrip("@")
    fallback_name = f"@{sender_username}" if sender_username else ""
    sender_name = str(message.sender_name or fallback_name or message.sender_id or "Someone").strip()
    username_suffix = ""
    if sender_username and sender_name != f"@{sender_username}":
        username_suffix = f" (@{sender_username})"
    details: list[str] = []
    sender_id = str(message.sender_id or "").strip()
    if sender_id:
        details.append(f"[id:{sender_id}]")
    message_id = str(message.message_id or "").strip()
    if message_id:
        details.append(f"[msg:{message_id}]")
    suffix = f" {' '.join(details)}" if details else ""
    return f"[From: {sender_name}{username_suffix}{suffix}]"


def _should_prefix_direct_group_sender_header(message: IMInboundMessage) -> bool:
    primary_attachments = [
        attachment
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    ]
    if any(attachment.kind in {"audio", "voice"} for attachment in primary_attachments):
        return False
    raw_update = message.metadata.get("raw_update")
    raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None
    if not isinstance(raw_message, dict):
        return True
    return not (
        isinstance(raw_message.get("voice"), dict)
        or isinstance(raw_message.get("audio"), dict)
    )


def _merge_direct_group_sender_header(*, sender_header: str, text: str) -> str:
    normalized_sender_header = " ".join(str(sender_header).split()).strip()
    normalized_text = str(text or "").strip()
    if not normalized_sender_header:
        return normalized_text
    if not normalized_text:
        return normalized_sender_header
    if normalized_text.startswith(normalized_sender_header):
        return normalized_text
    return f"{normalized_sender_header} {normalized_text}".strip()


def _apply_direct_group_sender_header_for_prompt(message: IMInboundMessage) -> IMInboundMessage:
    sender_header = str(message.metadata.get("telegram_direct_sender_header") or "").strip()
    if not sender_header:
        return message
    merged_text = _merge_direct_group_sender_header(
        sender_header=sender_header,
        text=message.text,
    )
    if merged_text == str(message.text or "").strip():
        return message
    return message.model_copy(update={"text": merged_text})


def _render_private_sticker_prompt_text(message: IMInboundMessage) -> str | None:
    if not _is_private_sticker_message(message):
        return None
    emoji = str(message.metadata.get("telegram_sticker_emoji") or "").strip() or "?"
    set_name = str(message.metadata.get("telegram_sticker_set_name") or "").strip() or "unknown"
    file_id = str(message.metadata.get("telegram_sticker_file_id") or "").strip()
    attachment_path = _find_sticker_attachment_path(message.attachments)
    details: list[str] = [f"set: {set_name}"]
    if attachment_path:
        details.append(f"file: {attachment_path}")
    if file_id:
        details.append(f"file_id: {file_id}")
    return f"User sent a sticker: {emoji} ({', '.join(details)})"


def _render_private_attachment_prompt_text(
        message: IMInboundMessage,
        *,
        current_text: str,
) -> str | None:
    if _is_private_sticker_message(message):
        return current_text or None
    primary_attachments = [
        attachment
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    ]
    if not primary_attachments:
        return None

    first_attachment = primary_attachments[0]
    if bool(first_attachment.metadata.get("telegram_image_document")):
        return current_text or "User sent an image file"
    if first_attachment.kind == "image":
        album_size = _private_album_size(message)
        if album_size > 1:
            return current_text or f"User sent {album_size} photos"
        return current_text or "User sent a photo"
    if first_attachment.kind == "video":
        path = str(first_attachment.path or "").strip()
        suffix: str | None = None
        if path:
            suffix = (
                "[Video saved at: "
                f"{path}]\n"
                f"[System hint: To analyze this video, use `we0 video analyze \"{path}\" \"your prompt here\"` — "
                "this uses Gemini native video understanding. Do NOT use ffmpeg frame extraction.]"
            )
        if current_text and suffix:
            return f"{current_text}\n\n{suffix}"
        if current_text:
            return current_text
        if suffix:
            return (
                "User sent a video\n\n"
                f"[Video saved at: {path}]\n"
                f"[System hint: To analyze this video, use `we0 video analyze \"{path}\" \"your prompt here\"` — "
                "this uses Gemini native video understanding. Do NOT use ffmpeg frame extraction.]"
            )
        return "User sent a video"
    if first_attachment.kind == "file":
        filename = str(first_attachment.filename or "").strip()
        path = str(first_attachment.path or "").strip()
        if current_text and filename and path:
            return f"{current_text}\n\n[User sent a file: {filename}, saved to: {path}]"
        if current_text:
            return current_text
        if filename and path:
            return f"[User sent a file: {filename}, saved to: {path}]"
        if filename:
            return f"User sent a file: {filename}"
        return "User sent a file"
    if first_attachment.kind in {"audio", "voice"}:
        return current_text or "User sent an audio message"
    return None


def _render_direct_group_attachment_prompt_text(
        message: IMInboundMessage,
        *,
        current_text: str,
) -> str | None:
    primary_attachments = [
        attachment
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    ]
    raw_update = message.metadata.get("raw_update")
    raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None

    if not primary_attachments:
        if not isinstance(raw_message, dict):
            return None
        if isinstance(raw_message.get("photo"), list) and raw_message.get("photo"):
            return current_text or "[sent a photo but download failed]"
        if isinstance(raw_message.get("video"), dict) or isinstance(raw_message.get("video_note"), dict):
            return current_text or "[sent a video but download failed]"
        if isinstance(raw_message.get("voice"), dict) or isinstance(raw_message.get("audio"), dict):
            return current_text or "User sent a voice message"
        return None

    first_attachment = primary_attachments[0]
    if first_attachment.kind == "image" and not bool(first_attachment.metadata.get("telegram_image_document")):
        return current_text or "User sent a photo"
    if first_attachment.kind == "video":
        path = str(first_attachment.path or "").strip()
        if current_text and path:
            return f"{current_text}\n\n[Video saved at: {path}]"
        if current_text:
            return current_text
        if path:
            return f"User sent a video\n\n[Video saved at: {path}]"
        return "User sent a video"

    if first_attachment.kind == "file" or bool(first_attachment.metadata.get("telegram_image_document")):
        filename = str(first_attachment.filename or "").strip() or "file"
        path = str(first_attachment.path or "").strip()
        if current_text and path:
            return f"{current_text}\n\n[File saved at: `{path}`]"
        if current_text:
            return current_text
        if path:
            return f"User sent a file: {filename}\n\n[File saved at: `{path}`]"
        return f"User sent a file: {filename}"

    if first_attachment.kind in {"audio", "voice"}:
        return current_text or "User sent a voice message"
    return None


def _message_for_private_chat_log(message: IMInboundMessage) -> IMInboundMessage:
    rendered = _render_private_chat_log_text(message)
    if not rendered:
        return message
    current = " ".join(str(message.text or "").split()).strip()
    if rendered == current:
        return message
    return message.model_copy(update={"text": rendered})


def _render_private_chat_log_text(message: IMInboundMessage) -> str | None:
    current_text = " ".join(str(message.text or "").split()).strip()
    raw_text = _raw_private_caption_or_text(message)
    if str(message.metadata.get("telegram_voice_transcription") or "").strip():
        return current_text or None
    if sticker_marker := _render_private_sticker_log_text(message):
        return sticker_marker

    primary_attachments = [
        attachment
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    ]
    if not primary_attachments:
        return raw_text or current_text or None

    first_attachment = primary_attachments[0]
    if bool(first_attachment.metadata.get("telegram_image_document")):
        marker = _render_attachment_reference(
            first_attachment,
            default_label="file attached",
            label="file",
        )
    elif first_attachment.kind == "image":
        album_size = _private_album_size(message)
        if album_size > 1:
            marker = f"[album: {album_size} photos]"
        else:
            marker = _render_attachment_reference(
                first_attachment,
                default_label="photo attached",
                label="photo",
            )
    elif first_attachment.kind == "video":
        marker = _render_attachment_reference(
            first_attachment,
            default_label="video attached",
            label="video",
        )
    elif first_attachment.kind == "file":
        marker = _render_attachment_reference(
            first_attachment,
            default_label="file attached",
            label="file",
        )
    elif first_attachment.kind in {"audio", "voice"}:
        marker = "[voice]"
    else:
        return current_text or None

    if raw_text:
        return f"{marker} {raw_text}".strip()
    return marker


def _render_private_sticker_log_text(message: IMInboundMessage) -> str | None:
    if not _is_private_sticker_message(message):
        return None
    emoji = str(message.metadata.get("telegram_sticker_emoji") or "").strip() or "?"
    attachment_path = _find_sticker_attachment_path(message.attachments)
    if attachment_path:
        return f"[sticker: {emoji} file:{attachment_path}]"
    return f"[sticker: {emoji}]"


def _private_album_size(message: IMInboundMessage) -> int:
    raw_size = message.metadata.get("telegram_media_group_size")
    if isinstance(raw_size, int) and raw_size > 0:
        return raw_size
    if isinstance(raw_size, str):
        normalized = raw_size.strip()
        if normalized.isdigit():
            parsed = int(normalized)
            if parsed > 0:
                return parsed
    return 0


def _raw_private_caption_or_text(message: IMInboundMessage) -> str:
    raw_update = message.metadata.get("raw_update")
    raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None
    if not isinstance(raw_message, dict):
        return ""
    return " ".join(str(raw_message.get("caption") or raw_message.get("text") or "").split()).strip()


def _render_group_history_message_text(message: IMInboundMessage) -> str:
    text = " ".join(str(message.text or "").split()).strip()
    primary_attachments = [
        attachment
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    ]
    attachment_suffix = _render_primary_attachment_suffix(primary_attachments)
    if text:
        if attachment_suffix:
            return f"{text} {attachment_suffix}"
        return text
    if message.metadata.get("telegram_sticker_emoji"):
        return _render_sticker_history_text(message)
    raw_update = message.metadata.get("raw_update")
    raw_message = raw_update.get("message") if isinstance(raw_update, dict) else None
    if isinstance(raw_message, dict):
        if isinstance(raw_message.get("voice"), dict):
            return "[sent a voice message]"
        if isinstance(raw_message.get("audio"), dict):
            return "[sent an audio]"
    if primary_attachments:
        first_attachment = primary_attachments[0]
        if bool(first_attachment.metadata.get("telegram_sticker")):
            return _render_sticker_history_text(message)
        if bool(first_attachment.metadata.get("telegram_image_document")):
            first_name = str(first_attachment.filename or "").strip()
            return f"[sent a file: {first_name}]" if first_name else "[sent a file]"
        first_kind = first_attachment.kind
        if first_kind == "image":
            return _render_attachment_reference(first_attachment, default_label="sent a photo", label="image")
        if first_kind == "video":
            return _render_video_attachment_reference(first_attachment)
        if first_kind == "audio":
            return _render_attachment_reference(first_attachment, default_label="sent an audio", label="audio")
        if first_kind == "voice":
            return _render_attachment_reference(first_attachment, default_label="sent a voice message", label="audio")
        first_name = str(first_attachment.filename or "").strip()
        return f"[sent a file: {first_name}]" if first_name else "[sent a file]"
    if isinstance(raw_message, dict):
        photo_sizes = raw_message.get("photo")
        if isinstance(photo_sizes, list) and photo_sizes:
            return "[sent a photo]"
        if isinstance(raw_message.get("video"), dict) or isinstance(raw_message.get("video_note"), dict):
            return "[sent a video]"
        raw_document = raw_message.get("document")
        if isinstance(raw_document, dict):
            filename = str(raw_document.get("file_name") or "").strip()
            return f"[sent a file: {filename}]" if filename else "[sent a file]"
    return "[attachment]"


def _render_primary_attachment_suffix(attachments: list[IMAttachment]) -> str:
    if not attachments:
        return ""
    first_attachment = attachments[0]
    if bool(first_attachment.metadata.get("telegram_image_document")):
        attachment_path = str(first_attachment.path or "").strip()
        if attachment_path:
            return f"[file: {attachment_path}]"
        filename = str(first_attachment.filename or "").strip()
        if filename:
            return f"[file: {filename}]"
        return "[file attached]"
    if first_attachment.kind == "image":
        return _render_attachment_reference(first_attachment, default_label="photo attached", label="image")
    if first_attachment.kind == "video":
        return _render_attachment_reference(first_attachment, default_label="video attached", label="video")
    if first_attachment.kind in {"audio", "voice"}:
        return _render_attachment_reference(first_attachment, default_label="audio attached", label="audio")
    filename = str(first_attachment.filename or "").strip()
    if filename:
        return f"[file: {filename}]"
    return "[file attached]"


def _render_sticker_history_text(message: IMInboundMessage) -> str:
    emoji = str(message.metadata.get("telegram_sticker_emoji") or "").strip()
    set_name = str(message.metadata.get("telegram_sticker_set_name") or "").strip()
    fragments: list[str] = []
    if emoji:
        fragments.append(emoji)
    if set_name:
        fragments.append(f"set:{set_name}")
    sticker_attachment_path = _find_sticker_attachment_path(message.attachments)
    if sticker_attachment_path:
        fragments.append(f"file:{sticker_attachment_path}")
    if fragments:
        return f"[sent a sticker: {' '.join(fragments)}]"
    return "[sent a sticker]"


def _include_group_detection_attachment(attachment: IMAttachment) -> bool:
    return not bool(attachment.metadata.get("telegram_image_document"))


def _find_sticker_attachment_path(attachments: list[IMAttachment]) -> str | None:
    for attachment in attachments:
        if _is_reply_context_attachment(attachment):
            continue
        if bool(attachment.metadata.get("telegram_sticker")):
            path = str(attachment.path or "").strip()
            if path:
                return path
    return None


def _is_private_sticker_message(message: IMInboundMessage) -> bool:
    if _is_group_message(message):
        return False
    if str(message.metadata.get("telegram_sticker_file_id") or "").strip():
        return True
    return any(
        bool(attachment.metadata.get("telegram_sticker"))
        for attachment in message.attachments
        if not _is_reply_context_attachment(attachment)
    )


def _render_attachment_reference(
        attachment: IMAttachment,
        *,
        default_label: str,
        label: str,
) -> str:
    path = str(attachment.path or "").strip()
    if path:
        return f"[{label}: {path}]"
    file_path = str(attachment.metadata.get("telegram_file_path") or "").strip()
    if file_path:
        return f"[{label}: {Path(file_path).name}]"
    filename = str(attachment.filename or "").strip()
    if filename:
        return f"[{label}: {filename}]"
    return f"[{default_label}]"


def _render_video_attachment_reference(attachment: IMAttachment) -> str:
    path = str(attachment.path or "").strip()
    if path:
        return (
            f"[video: {path}] "
            f"[System hint: Use `we0 video analyze \"{path}\" \"your prompt here\"` for native video understanding, NOT ffmpeg]"
        )
    return _render_attachment_reference(
        attachment,
        default_label="sent a video",
        label="video",
    )
