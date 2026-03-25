from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, cast

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import MessageUpdatedPayload
from we0_agent.common.domain.entities.permission import PermissionAskedPayload, PermissionName
from we0_agent.common.domain.entities.question import QuestionAskedPayload, QuestionInfo
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.heartbeat.service import HeartbeatService
from we0_agent.core.im.background_tasks import BackgroundTaskTracker
from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.config import IMRoutingConfig
from we0_agent.core.im.models import (
    IMConversationRef,
    IMHandleResult,
    IMInboundMessage,
    IMOutboundMessage,
    IMPendingPermission,
    IMPendingQuestion,
    IMRoute,
    IMSendResult,
)
from we0_agent.core.im.render import (
    build_permission_actions,
    build_question_actions,
    extract_outbound_attachments,
    format_permission_prompt,
    format_question_prompt,
    parse_permission_reply,
    render_assistant_text,
    should_reject_question_reply,
    parse_question_reply,
)
from we0_agent.core.im.runtime import BaseIMRuntime, We0AgentIMRuntime
from we0_agent.core.im.telegram_commands import TelegramCommandProcessor
from we0_agent.core.im.telegram_native import TelegramNativeExperience
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import AssistantMessage, TextPart
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage.group_log_storage import GroupLogStorage


@dataclass(slots=True)
class _IMSessionTarget:
    project_dir: str
    session_id: str
    channel_name: str
    conversation: IMConversationRef
    reply_to_message_id: str | None
    requester_id: str
    requester_name: str | None
    restrict_to_requester: bool


@dataclass(slots=True)
class _IMGroupState:
    project_dir: str
    session_id: str
    platform: str
    chat_id: str
    recent_messages: list[dict[str, Any]]
    skipped_count: int = 0
    last_message_at: float = 0.0
    last_bot_reply_at: float = 0.0

    def record_inbound(self, *, sender: str | None, text: str, now: float) -> None:
        self.last_message_at = now
        self.skipped_count += 1
        self._append_message({
            "from": sender or "?",
            "text": text,
            "isBot": False,
        })

    def record_bot_reply(self, *, text: str, now: float) -> None:
        self.last_bot_reply_at = now
        self.skipped_count = 0
        self._append_message({
            "from": "Alma",
            "text": text,
            "isBot": True,
        })

    def clear_skipped(self) -> None:
        self.skipped_count = 0

    def snapshot(self, *, now: float) -> dict[str, Any]:
        return {
            "chatId": self.chat_id,
            "platform": self.platform,
            "recentMessages": list(self.recent_messages),
            "skippedCount": self.skipped_count,
            "minutesSinceLastMessage": _minutes_since(now, self.last_message_at),
            "minutesSinceLastBotReply": _minutes_since(now, self.last_bot_reply_at),
        }

    def _append_message(self, message: dict[str, Any]) -> None:
        self.recent_messages.append(message)
        if len(self.recent_messages) > 20:
            del self.recent_messages[:-20]


class IMService:
    """IM integration entrypoint for we0_agent.

    This layer turns IM conversations into project/session-scoped prompt flows.
    Concrete platform adapters only need to normalize inbound/outbound messages.
    """

    def __init__(
            self,
            *,
            runtime: BaseIMRuntime | None = None,
            project_resolver=None,
            routing: IMRoutingConfig | None = None,
            telegram_commands: TelegramCommandProcessor | None = None,
    ) -> None:
        self._runtime = runtime or We0AgentIMRuntime(project_resolver=project_resolver)
        self._routing = routing or IMRoutingConfig()
        self._telegram_commands = telegram_commands or TelegramCommandProcessor()
        self._telegram_native = TelegramNativeExperience()
        self._channels: Dict[str, BaseIMChannel] = {}
        self._pending: Dict[str, IMPendingQuestion | IMPendingPermission] = {}
        self._pending_timeouts: Dict[str, asyncio.Task[Any]] = {}
        self._session_targets: Dict[tuple[str, str], _IMSessionTarget] = {}
        self._group_states: Dict[tuple[str, str], _IMGroupState] = {}
        self._active_runs: set[tuple[str, str]] = set()
        self._forwarded_assistant_messages: set[tuple[str, str]] = set()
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
        await asyncio.gather(*(channel.start() for channel in self._channels.values()))

    async def stop_all(self) -> None:
        await asyncio.gather(*(channel.stop() for channel in self._channels.values()))
        for unsubscribe in self._bus_unsubscribers:
            unsubscribe()
        self._bus_unsubscribers.clear()
        for task in self._pending_timeouts.values():
            task.cancel()
        self._pending_timeouts.clear()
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
        self._forwarded_assistant_messages.clear()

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
            is_admin: bool,
    ) -> bool:
        if is_admin or not _is_group_message(message):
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
        self._ensure_bus_subscriptions()
        if channel.name == "telegram":
            await self._telegram_native.observe_inbound(message)
        command_result = await self._handle_telegram_command(
            channel,
            message,
            project_dir=project_dir,
            session_id=session_id,
        )
        if command_result is not None:
            return command_result
        conversation_key = message.conversation.key()
        if pending := self._pending.get(conversation_key):
            return await self._handle_pending_reply(channel, message, pending)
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
        self._remember_session_target(channel, route, message)
        self._configure_heartbeat(channel, route)
        await self._record_group_inbound(route, message)
        session_key = _session_key(route.project_dir, route.session_id)
        if session_key in self._active_runs or await self._runtime.is_session_active(
                project_dir=route.project_dir,
                session_id=route.session_id,
        ):
            await self._runtime.enqueue_prompt(route, message)
            return IMHandleResult(route=route, mode="message")

        self._active_runs.add(session_key)
        try:
            response_text = await self._run_prompt(channel, route, message)
            return IMHandleResult(route=route, mode="message", response_text=response_text)
        finally:
            self._active_runs.discard(session_key)

    async def _run_prompt(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        response_text = await self._runtime.run_prompt(route, inbound)
        if channel.name == "telegram":
            tool_delivery = await self._runtime.detect_current_chat_tool_delivery(route, inbound)
            if tool_delivery.suppress_direct_reply:
                if tool_delivery.group_log_text:
                    await self._record_group_reply(route, inbound, tool_delivery.group_log_text)
                return None
        if response_text:
            response_text, attachments = extract_outbound_attachments(response_text)
            visible_reply = response_text or (
                f"[{len(attachments)} attachment(s)]" if attachments else ""
            )
            if visible_reply:
                await self._record_group_reply(route, inbound, visible_reply)
            metadata = {
                "session_id": route.session_id,
                "project_dir": route.project_dir,
            }
            if channel.name == "telegram":
                metadata.update((await self._telegram_native.plan_reply(
                    inbound=inbound,
                    response_text=response_text,
                )).metadata())
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=response_text,
                attachments=attachments,
                reply_to_message_id=inbound.message_id,
                metadata=metadata,
            ))
            return visible_reply or None
        return response_text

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

    async def _handle_pending_reply(
            self,
            channel: BaseIMChannel,
            message: IMInboundMessage,
            pending: IMPendingQuestion | IMPendingPermission,
    ) -> IMHandleResult:
        conversation_key = message.conversation.key()
        try:
            if pending.requester_id and message.sender_id != pending.requester_id:
                text = _unauthorized_reply_text(pending)
                await channel.send(IMOutboundMessage(
                    conversation=message.conversation,
                    text=text,
                    reply_to_message_id=message.message_id,
                ))
                return IMHandleResult(mode="invalid_reply", response_text=text)
            if isinstance(pending, IMPendingQuestion):
                if should_reject_question_reply(message.text):
                    resolved = self._resolve_pending(conversation_key)
                    await self._runtime.reject_question(
                        pending.request_id,
                        pending.project_dir,
                    )
                    await self._delete_pending_prompt(channel, message.conversation, resolved)
                    return IMHandleResult(mode="question_reply")
                answers = parse_question_reply(pending, message.text)
                resolved = self._resolve_pending(conversation_key)
                await self._runtime.reply_question(
                    pending.request_id,
                    answers,
                    pending.project_dir,
                )
                await self._delete_pending_prompt(channel, message.conversation, resolved)
                return IMHandleResult(mode="question_reply")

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
            if isinstance(pending, IMPendingQuestion):
                prompt_payload = _pending_question_payload(pending)
                prompt = format_question_prompt(prompt_payload)
                actions = build_question_actions(prompt_payload)
            else:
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
            BusEvents.QuestionAsked.type,
            BusEvents.PermissionAsked.type,
            BusEvents.PermissionReplied.type,
            BusEvents.MessageUpdated.type,
        }:
            return
        try:
            project_dir = _normalize_project_dir(Instance.directory())
        except LookupError:
            return
        self._spawn(self._dispatch_bus_message(project_dir, msg))

    async def _dispatch_bus_message(self, project_dir: str, msg: Any) -> None:
        if msg.type == BusEvents.MessageUpdated.type:
            session_id = getattr(msg.payload.info, "session_id", None)
        else:
            session_id = getattr(msg.payload, "session_id", None)
        if not session_id:
            return
        target = self._session_targets.get((project_dir, session_id))
        if target is None:
            logger.debug(
                f"Skip IM bus dispatch without target project_dir={project_dir} "
                f"session_id={session_id}"
            )
            return
        channel = self.get_channel(target.channel_name)
        if channel is None:
            logger.debug(f"Skip IM bus dispatch without channel {target.channel_name}")
            return
        if msg.type == BusEvents.QuestionAsked.type:
            await self._on_question_asked(channel, target, msg.payload)
            return
        if msg.type == BusEvents.MessageUpdated.type:
            await self._on_message_updated(channel, target, msg.payload)
            return
        if msg.type == BusEvents.PermissionReplied.type:
            await self._on_permission_replied(channel, target, msg.payload)
            return
        await self._on_permission_asked(channel, target, msg.payload)

    async def _on_question_asked(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: QuestionAskedPayload,
    ) -> None:
        if payload.session_id != target.session_id:
            return
        pending = IMPendingQuestion(
            request_id=payload.id,
            session_id=payload.session_id,
            project_dir=target.project_dir,
            requester_id=target.requester_id if target.restrict_to_requester else None,
            requester_name=target.requester_name if target.restrict_to_requester else None,
            expires_at=_expires_at(self._routing.pending_timeout_seconds),
            questions=[question.model_dump(mode="json") for question in payload.questions],
        )
        self._set_pending(target.conversation.key(), pending, channel, target)
        result = await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=format_question_prompt(payload),
            actions=build_question_actions(payload),
            reply_to_message_id=target.reply_to_message_id,
            metadata={"session_id": target.session_id, "request_id": payload.id},
        ))
        self._remember_pending_prompt_delivery(pending, result, replace=True)

    async def _on_permission_asked(
            self,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
            payload: PermissionAskedPayload,
    ) -> None:
        if payload.session_id != target.session_id:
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
        if info.time.completed is None or not info.finish or info.finish in {"tool_calls", "unknown"}:
            return

        delivery_key = (_normalize_project_dir(target.project_dir), info.id)
        if delivery_key in self._forwarded_assistant_messages:
            return
        if not await self._is_cron_reply(info.parent_id):
            return

        parts = await Session.parts(info.id)
        text = render_assistant_text(MessageWithParts(info=info, parts=parts))
        if not text:
            return

        self._forwarded_assistant_messages.add(delivery_key)
        await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=text,
            reply_to_message_id=target.reply_to_message_id,
            metadata={"session_id": target.session_id, "message_id": info.id},
        ))

    def _remember_session_target(
            self,
            channel: BaseIMChannel,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> None:
        self._session_targets[_session_key(route.project_dir, route.session_id)] = _IMSessionTarget(
            project_dir=_normalize_project_dir(route.project_dir),
            session_id=route.session_id,
            channel_name=channel.name,
            conversation=message.conversation,
            reply_to_message_id=message.message_id,
            requester_id=message.sender_id,
            requester_name=message.sender_name,
            restrict_to_requester=self._routing.restrict_group_interactions_to_requester and _is_group_message(message),
        )
        if _is_group_message(message):
            self._group_states.setdefault(
                _session_key(route.project_dir, route.session_id),
                _IMGroupState(
                    project_dir=_normalize_project_dir(route.project_dir),
                    session_id=route.session_id,
                    platform=message.conversation.platform,
                    chat_id=message.conversation.chat_id,
                    recent_messages=[],
                ),
            )

    def _configure_heartbeat(self, channel: BaseIMChannel, route: IMRoute) -> None:
        heartbeat = HeartbeatService.get_or_create(project_dir=route.project_dir, session_id=route.session_id)
        session_key = _session_key(route.project_dir, route.session_id)

        heartbeat.set_get_group_status(lambda: self._heartbeat_group_status(session_key))
        heartbeat.set_clear_group_skipped(
            lambda chat_id: self._clear_group_skipped(session_key, chat_id)
        )

        if channel.name == "telegram":
            heartbeat.set_send_to_telegram(
                lambda chat_id, text: self._send_heartbeat_alert(channel, chat_id, text)
            )

    def _heartbeat_group_status(self, session_key: tuple[str, str]) -> list[dict[str, Any]]:
        state = self._group_states.get(session_key)
        if state is None:
            return []
        return [state.snapshot(now=time.time())]

    def _clear_group_skipped(self, session_key: tuple[str, str], chat_id: str) -> None:
        state = self._group_states.get(session_key)
        if state is None or state.chat_id != str(chat_id):
            return
        state.clear_skipped()

    async def _send_heartbeat_alert(
            self,
            channel: BaseIMChannel,
            chat_id: str,
            text: str,
    ) -> None:
        await channel.send(IMOutboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id=str(chat_id)),
            text=text,
            metadata={"source": "heartbeat"},
        ))

    async def _record_group_inbound(self, route: IMRoute, message: IMInboundMessage) -> None:
        if not self._should_track_group_message(message):
            return
        state = self._group_states.get(_session_key(route.project_dir, route.session_id))
        if state is None:
            return
        state.record_inbound(
            sender=message.sender_name or message.sender_id,
            text=message.text.strip() or "[attachment]",
            now=time.time(),
        )
        try:
            await GroupLogStorage.record_inbound(message)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist inbound Telegram group log for chat {}",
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
        state = self._group_states.get(_session_key(route.project_dir, route.session_id))
        if state is None:
            return
        state.record_bot_reply(text=response_text.strip(), now=time.time())
        try:
            await GroupLogStorage.record_outbound(message.conversation, response_text)
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist outbound Telegram group log for chat {}",
                message.conversation.chat_id,
            )

    @staticmethod
    def _should_track_group_message(message: IMInboundMessage) -> bool:
        if not _is_group_message(message):
            return False
        if _is_callback_query(message):
            return False
        return not bool(message.metadata.get("telegram_command_name"))

    def _spawn(self, coro) -> asyncio.Task[Any]:
        return BackgroundTaskTracker.spawn(
            coro,
            tasks=self._tasks,
            scope="IM service",
        )

    async def _is_cron_reply(self, parent_message_id: str) -> bool:
        for part in await Session.parts(parent_message_id):
            if isinstance(part, TextPart) and (part.metadata or {}).get("source") == "cron":
                return True
        return False

    def _set_pending(
            self,
            conversation_key: str,
            pending: IMPendingQuestion | IMPendingPermission,
            channel: BaseIMChannel,
            target: _IMSessionTarget,
    ) -> None:
        self._pending[conversation_key] = pending
        self._arm_pending_timeout(conversation_key, pending, channel, target)

    def _resolve_pending(
            self,
            conversation_key: str,
    ) -> IMPendingQuestion | IMPendingPermission | None:
        pending = self._pending.pop(conversation_key, None)
        self._cancel_pending_timeout(conversation_key)
        return pending

    def _arm_pending_timeout(
            self,
            conversation_key: str,
            pending: IMPendingQuestion | IMPendingPermission,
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
            pending: IMPendingQuestion | IMPendingPermission,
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
            self._pending_timeouts.pop(conversation_key, None)

            if isinstance(pending, IMPendingQuestion):
                await self._runtime.reject_question(pending.request_id, pending.project_dir)
            else:
                await self._runtime.reply_permission(
                    pending.request_id,
                    "reject",
                    None,
                    pending.project_dir,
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

    def _remember_pending_prompt_delivery(
            self,
            pending: IMPendingQuestion | IMPendingPermission,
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
            pending: IMPendingQuestion | IMPendingPermission | None,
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


def _pending_question_payload(pending: IMPendingQuestion) -> QuestionAskedPayload:
    return QuestionAskedPayload(
        id=pending.request_id,
        session_id=pending.session_id,
        questions=[QuestionInfo.model_validate(question) for question in pending.questions],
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


def _session_key(project_dir: str, session_id: str) -> tuple[str, str]:
    return _normalize_project_dir(project_dir), session_id


def _is_group_message(message: IMInboundMessage) -> bool:
    chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
    return chat_type in {"group", "supergroup"}


def _is_callback_query(message: IMInboundMessage) -> bool:
    return message.metadata.get("telegram_update_type") == "callback_query"


def _expires_at(timeout_seconds: float) -> float:
    return time.time() + max(timeout_seconds, 0.0)


def _minutes_since(now: float, timestamp: float) -> int | None:
    if timestamp <= 0:
        return None
    return max(0, int((now - timestamp) / 60))


def _display_requester_label(pending: IMPendingQuestion | IMPendingPermission) -> str:
    return pending.requester_name or pending.requester_id or "the original requester"


def _unauthorized_reply_text(pending: IMPendingQuestion | IMPendingPermission) -> str:
    return f"This request can only be answered by {_display_requester_label(pending)}."


def _pending_timeout_text(pending: IMPendingQuestion | IMPendingPermission) -> str:
    label = _display_requester_label(pending)
    if isinstance(pending, IMPendingQuestion):
        return f"Question request for {label} timed out and was rejected."
    return f"Permission request for {label} timed out and was rejected."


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
