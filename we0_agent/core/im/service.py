from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

try:
    from loguru import logger
except ModuleNotFoundError:
    logger = logging.getLogger(__name__)

from we0_agent.common.domain.entities.bus_message import MessageUpdatedPayload
from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.core.bus.bus import Bus, BusEvents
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
)
from we0_agent.core.im.render import (
    build_permission_actions,
    build_question_actions,
    format_permission_prompt,
    format_question_prompt,
    parse_permission_reply,
    render_assistant_text,
    should_reject_question_reply,
    parse_question_reply,
)
from we0_agent.core.im.runtime import BaseIMRuntime, We0AgentIMRuntime
from we0_agent.core.im.telegram_commands import TelegramCommandProcessor
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import AssistantMessage, TextPart
from we0_agent.core.session.session import MessageWithParts, Session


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
        self._channels: Dict[str, BaseIMChannel] = {}
        self._pending: Dict[str, IMPendingQuestion | IMPendingPermission] = {}
        self._pending_timeouts: Dict[str, asyncio.Task[Any]] = {}
        self._session_targets: Dict[tuple[str, str], _IMSessionTarget] = {}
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
            set_commands(self._telegram_commands.specs())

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

    async def handle_inbound(
        self,
        channel: BaseIMChannel,
        message: IMInboundMessage,
        *,
        project_dir: str | None = None,
        session_id: str | None = None,
    ) -> IMHandleResult:
        self._ensure_bus_subscriptions()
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
        if response_text:
            await channel.send(IMOutboundMessage(
                conversation=inbound.conversation,
                text=response_text,
                reply_to_message_id=inbound.message_id,
                metadata={
                    "session_id": route.session_id,
                    "project_dir": route.project_dir,
                },
            ))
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
                    self._resolve_pending(conversation_key)
                    await self._runtime.reject_question(
                        pending.request_id,
                        pending.project_dir,
                    )
                    return IMHandleResult(mode="question_reply")
                answers = parse_question_reply(pending, message.text)
                self._resolve_pending(conversation_key)
                await self._runtime.reply_question(
                    pending.request_id,
                    answers,
                    pending.project_dir,
                )
                return IMHandleResult(mode="question_reply")

            reply, note = parse_permission_reply(message.text)
            self._resolve_pending(conversation_key)
            await self._runtime.reply_permission(
                pending.request_id,
                reply,
                note,
                pending.project_dir,
            )
            return IMHandleResult(mode="permission_reply")
        except ValueError as exc:
            prompt_payload = (
                _pending_question_payload(pending)
                if isinstance(pending, IMPendingQuestion)
                else _pending_permission_payload(pending)
            )
            prompt = (
                format_question_prompt(prompt_payload)
                if isinstance(pending, IMPendingQuestion)
                else format_permission_prompt(prompt_payload)
            )
            actions = (
                build_question_actions(prompt_payload)
                if isinstance(pending, IMPendingQuestion)
                else build_permission_actions(prompt_payload)
            )
            text = f"{exc}\n\n{prompt}"
            await channel.send(IMOutboundMessage(
                conversation=message.conversation,
                text=text,
                actions=actions,
                reply_to_message_id=message.message_id,
            ))
            return IMHandleResult(mode="invalid_reply", response_text=text)

    def _ensure_bus_subscriptions(self) -> None:
        if self._bus_unsubscribers:
            return
        self._bus_unsubscribers.append(Bus.on_event(self._on_bus_message))

    def _on_bus_message(self, msg: Any) -> None:
        if msg.type not in {
            BusEvents.QuestionAsked.type,
            BusEvents.PermissionAsked.type,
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
            logger.debug("Skip IM bus dispatch without target project_dir={} session_id={}", project_dir, session_id)
            return
        channel = self.get_channel(target.channel_name)
        if channel is None:
            logger.debug("Skip IM bus dispatch without channel {}", target.channel_name)
            return
        if msg.type == BusEvents.QuestionAsked.type:
            await self._on_question_asked(channel, target, msg.payload)
            return
        if msg.type == BusEvents.MessageUpdated.type:
            await self._on_message_updated(channel, target, msg.payload)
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
        await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=format_question_prompt(payload),
            actions=build_question_actions(payload),
            reply_to_message_id=target.reply_to_message_id,
            metadata={"session_id": target.session_id, "request_id": payload.id},
        ))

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
        await channel.send(IMOutboundMessage(
            conversation=target.conversation,
            text=format_permission_prompt(payload),
            actions=build_permission_actions(payload),
            reply_to_message_id=target.reply_to_message_id,
            metadata={"session_id": target.session_id, "request_id": payload.id},
        ))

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

    def _spawn(self, coro) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

        def _log_failure(done: asyncio.Task[Any]) -> None:
            try:
                error = done.exception()
            except asyncio.CancelledError:
                return
            if error is not None:
                logger.error("IM service background task failed: {}", error)

        task.add_done_callback(_log_failure)
        return task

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


def _pending_question_payload(pending: IMPendingQuestion) -> QuestionAskedPayload:
    return QuestionAskedPayload(
        id=pending.request_id,
        session_id=pending.session_id,
        questions=pending.questions,
    )


def _pending_permission_payload(pending: IMPendingPermission) -> PermissionAskedPayload:
    return PermissionAskedPayload(
        id=pending.request_id,
        session_id=pending.session_id,
        permission=pending.permission,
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


def _display_requester_label(pending: IMPendingQuestion | IMPendingPermission) -> str:
    return pending.requester_name or pending.requester_id or "the original requester"


def _unauthorized_reply_text(pending: IMPendingQuestion | IMPendingPermission) -> str:
    return f"This request can only be answered by {_display_requester_label(pending)}."


def _pending_timeout_text(pending: IMPendingQuestion | IMPendingPermission) -> str:
    label = _display_requester_label(pending)
    if isinstance(pending, IMPendingQuestion):
        return f"Question request for {label} timed out and was rejected."
    return f"Permission request for {label} timed out and was rejected."
