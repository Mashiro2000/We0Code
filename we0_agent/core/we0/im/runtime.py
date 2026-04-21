from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Awaitable, Callable, cast

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.permission import Reply
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.core.agent.agent import Agent
from we0_agent.core.we0.im.commitment_followup import CommitmentFollowupService
from we0_agent.core.we0.im.config import IMRoutingConfig
from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery, CurrentChatToolDeliveryInspector
from we0_agent.core.we0.im.models import (
    IMConversationRef,
    IMInboundMessage,
    IMPromptTurnSummary,
    IMRoute,
    IMRouteOverride,
)
from we0_agent.core.we0.im.render import build_im_context_text, render_assistant_text
from we0_agent.core.we0.im.router import IMRouter
from we0_agent.core.we0.storage.profile_permission_store import We0ProfilePermissionStore
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.question.question import Question
from we0_agent.core.session.helper.loop_helper import PromptInput, PromptPartInput
from we0_agent.core.session.message import AssistantMessage, FilePart, MessageModel, TextPart, ToolPart, UserMessage
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db

RouteOverrideResolver = Callable[[IMInboundMessage], IMRouteOverride | None | Awaitable[IMRouteOverride | None]]


class BaseIMRuntime(ABC):
    """Runtime bridge between generic IM service and a concrete agent loop."""

    @abstractmethod
    async def bind_conversation(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        """Bind one IM conversation to a project/session."""

    @abstractmethod
    async def start_new_session(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        """Create and bind a new session for an existing IM conversation."""

    @abstractmethod
    async def resolve_route(
            self,
            inbound: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        """Resolve one inbound IM message into a project/session route."""

    @abstractmethod
    async def run_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        """Run one prompt through the agent loop and return the final assistant text."""

    @abstractmethod
    async def enqueue_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        """Append one prompt to a running session without waiting for a direct reply."""

    @abstractmethod
    async def is_session_active(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        """Return whether one session is already running inside the target project."""

    @abstractmethod
    async def cancel_session(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        """Cancel one active session if it is currently running."""

    @abstractmethod
    async def reply_question(
            self,
            request_id: str,
            answers: list[list[str]],
            project_dir: str,
    ) -> None:
        """Continue one blocked question interaction."""

    @abstractmethod
    async def reply_permission(
            self,
            request_id: str,
            reply: Reply,
            note: str | None,
            project_dir: str,
    ) -> None:
        """Continue one blocked permission interaction."""

    @abstractmethod
    async def reject_question(
            self,
            request_id: str,
            project_dir: str,
    ) -> None:
        """Reject one blocked question interaction."""

    async def detect_current_chat_tool_delivery(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        return CurrentChatToolDelivery()

    async def summarize_last_turn(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> IMPromptTurnSummary:
        return IMPromptTurnSummary()

    async def run_commitment_followup(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        return None

    async def retry_last_turn(
            self,
            route: IMRoute,
            *,
            retry_of_message_id: str | None = None,
    ) -> str | None:
        del retry_of_message_id
        return None


class We0AgentIMRuntime(BaseIMRuntime):
    """Default IM runtime bridge for we0-agent sessions."""

    def __init__(
            self,
            *,
            router: IMRouter | None = None,
            project_resolver=None,
            routing: IMRoutingConfig | None = None,
    ) -> None:
        self._router = router or IMRouter(project_resolver=project_resolver, routing=routing)

    async def bind_conversation(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._router.bind(
            conversation=conversation,
            project_dir=project_dir,
            session_id=session_id,
            title=title,
        )

    async def start_new_session(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._router.start_new_session(
            conversation=conversation,
            project_dir=project_dir,
            title=title,
        )

    async def resolve_route(
            self,
            inbound: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._router.resolve(
            inbound,
            project_dir=project_dir,
            session_id=session_id,
            title=title,
        )

    async def run_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        async def _run() -> str | None:
            await self._prime_im_runtime_permissions(route.session_id)
            prompt_input = await self._build_prompt_input(route, inbound)
            return await self._run_prompt_input(route, prompt_input)

        return await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def run_commitment_followup(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        async def _run() -> str | None:
            prompt_input = await self._build_commitment_followup_prompt_input(route, inbound)
            return await self._run_prompt_input(route, prompt_input)

        return await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def retry_last_turn(
            self,
            route: IMRoute,
            *,
            retry_of_message_id: str | None = None,
    ) -> str | None:
        async def _run() -> str | None:
            await self._prime_im_runtime_permissions(route.session_id)
            response = await SessionPrompt.loop(LoopInput(
                session_id=route.session_id,
                retry_of_message_id=retry_of_message_id,
                mode=AgentMode.IM,
            ))
            if response is None:
                return None
            text = render_assistant_text(response)
            return text or None

        return await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def detect_current_chat_tool_delivery(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        async def _run() -> CurrentChatToolDelivery:
            messages = await Session.stream_messages(route.session_id)
            return CurrentChatToolDeliveryInspector.collect(messages, inbound)

        return await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def summarize_last_turn(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> IMPromptTurnSummary:
        async def _run() -> IMPromptTurnSummary:
            messages = await Session.stream_messages(route.session_id)
            return self._summarize_messages(messages)

        return await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def enqueue_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        async def _run() -> None:
            await storage_db.init()
            await self._prime_im_runtime_permissions(route.session_id)
            prompt_input = await self._build_prompt_input(route, inbound)
            await SessionPrompt.prompt(prompt_input.model_copy(update={"no_reply": True}))

        await Instance.provide(route.project_dir, _run, init=instance_bootstrap)

    async def is_session_active(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        async def _run() -> bool:
            return SessionPrompt.is_active(session_id)

        return await Instance.provide(project_dir, _run, init=instance_bootstrap)

    async def cancel_session(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        async def _run() -> bool:
            active = SessionPrompt.is_active(session_id)
            if active:
                SessionPrompt.cancel(session_id)
            return active

        return await Instance.provide(project_dir, _run, init=instance_bootstrap)

    async def reply_question(
            self,
            request_id: str,
            answers: list[list[str]],
            project_dir: str,
    ) -> None:
        async def _run() -> None:
            await Question.reply(request_id, answers)

        await Instance.provide(project_dir, _run, init=instance_bootstrap)

    async def reply_permission(
            self,
            request_id: str,
            reply: Reply,
            note: str | None,
            project_dir: str,
    ) -> None:
        async def _run() -> None:
            await PermissionNext.reply(request_id, reply, note)

        await Instance.provide(project_dir, _run, init=instance_bootstrap)

    async def reject_question(
            self,
            request_id: str,
            project_dir: str,
    ) -> None:
        async def _run() -> None:
            await Question.reject(request_id)

        await Instance.provide(project_dir, _run, init=instance_bootstrap)

    async def _prime_im_runtime_permissions(self, session_id: str) -> None:
        profile_rules = await We0ProfilePermissionStore.read_rules()
        if not profile_rules:
            return
        current = Session.runtime_permission_rules(session_id) or []
        merged = PermissionNext.merge(current, profile_rules)
        from we0_agent.core.session.runtime_permission import SessionRuntimePermissionStore

        SessionRuntimePermissionStore.set(session_id, merged)

    async def _build_prompt_input(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> PromptInput:
        model = await self._resolve_model(route.session_id)
        agent = await self._resolve_agent(route.session_id)
        parts: list[PromptPartInput] = [self._build_im_context_part(inbound)]

        text = (inbound.text or "").strip()
        if text or not inbound.attachments:
            parts.append(TextPart(
                id="",
                message_id="",
                session_id="",
                text=text or "[empty IM message]",
            ))

        for attachment in inbound.attachments:
            parts.append(FilePart(
                id="",
                message_id="",
                session_id="",
                mime=attachment.mime,
                filename=attachment.filename,
                url=attachment.path if attachment.path.startswith("data:") else _to_file_url(attachment.path),
            ))

        return PromptInput(
            session_id=route.session_id,
            model=model,
            agent=agent,
            parts=parts,
            mode=AgentMode.IM,
            source=self._resolve_channel_source(inbound),
            user_id=self._build_user_id(inbound),
        )

    async def _build_commitment_followup_prompt_input(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> PromptInput:
        model = await self._resolve_model(route.session_id)
        agent = await self._resolve_agent(route.session_id)
        return PromptInput(
            session_id=route.session_id,
            model=model,
            agent=agent,
            variant=CommitmentFollowupService.FOLLOWUP_VARIANT,
            parts=[
                self._build_im_context_part(inbound),
                TextPart(
                    id="",
                    message_id="",
                    session_id="",
                    text=CommitmentFollowupService.FOLLOWUP_INSTRUCTION,
                    synthetic=True,
                ),
            ],
            mode=AgentMode.IM,
            source=self._resolve_channel_source(inbound),
            user_id=self._build_user_id(inbound),
        )

    async def _run_prompt_input(
            self,
            route: IMRoute,
            prompt_input: PromptInput,
    ) -> str | None:
        await storage_db.init()
        response = await SessionPrompt.prompt(prompt_input)
        if response is None:
            return None
        text = render_assistant_text(response)
        return text or None

    @staticmethod
    def _build_im_context_part(inbound: IMInboundMessage) -> TextPart:
        return TextPart(
            id="",
            message_id="",
            session_id="",
            text=build_im_context_text(
                platform=inbound.conversation.platform,
                chat_id=inbound.conversation.chat_id,
                thread_id=inbound.conversation.thread_id,
                sender_id=inbound.sender_id,
                sender_name=inbound.sender_name,
                sender_username=str(inbound.metadata.get("telegram_sender_username") or "").strip() or None,
                message_id=inbound.message_id,
                chat_type=str(inbound.metadata.get("telegram_chat_type") or "").strip() or None,
                mentions_bot=bool(inbound.metadata.get("telegram_mentions_bot")),
                reply_to_bot=bool(inbound.metadata.get("telegram_reply_to_bot")),
                command_name=str(inbound.metadata.get("telegram_command_name") or "").strip() or None,
                sticker_emoji=str(inbound.metadata.get("telegram_sticker_emoji") or "").strip() or None,
                attachment_count=len(inbound.attachments),
            ),
            synthetic=True,
        )

    @staticmethod
    def _build_user_id(inbound: IMInboundMessage) -> str | None:
        if not inbound.sender_id:
            return None
        platform = inbound.conversation.platform or "telegram"
        return f"{platform}:{inbound.sender_id}"

    @staticmethod
    def _summarize_messages(messages) -> IMPromptTurnSummary:
        last_user_idx = CurrentChatToolDeliveryInspector.last_user_message_index(messages)
        if last_user_idx < 0:
            return IMPromptTurnSummary()
        last_user = messages[last_user_idx].info
        user_variant = last_user.variant if isinstance(last_user, UserMessage) else None
        had_tool_calls = any(
            isinstance(message.info, AssistantMessage)
            and any(isinstance(part, ToolPart) for part in message.parts)
            for message in messages[last_user_idx + 1:]
        )
        return IMPromptTurnSummary(
            had_tool_calls=had_tool_calls,
            user_variant=user_variant,
        )

    async def _resolve_model(self, session_id: str) -> MessageModel:
        try:
            return await Session.get_last_model(session_id)
        except Exception:
            return MessageModel(
                provider_id=model_card_manager.default_provider,
                model_id=model_card_manager.default_model,
            )

    async def _resolve_agent(self, session_id: str) -> str:
        last_agent = await Session.get_last_user_agent(session_id)
        if last_agent:
            return last_agent
        return await Agent.default_agent()

    @staticmethod
    def _resolve_channel_source(inbound: IMInboundMessage) -> ChannelSource:
        platform = inbound.conversation.platform.lower()
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        is_group = chat_type in {"group", "supergroup"} or inbound.conversation.chat_id.startswith("-")
        match platform:
            case "telegram" if is_group:
                return ChannelSource.TELEGRAM_GROUP
            case "telegram":
                return ChannelSource.TELEGRAM
            case "discord":
                return ChannelSource.DISCORD
            case "feishu":
                return ChannelSource.FEISHU
            case _:
                return ChannelSource.TELEGRAM


def _to_file_url(path: str) -> str:
    return Path(path).resolve().as_uri()


class DefaultRouteIMRuntime(BaseIMRuntime):
    """Runtime wrapper that applies fixed default route values."""

    def __init__(
            self,
            runtime: BaseIMRuntime,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
            title: str | None = None,
            resolver: RouteOverrideResolver | None = None,
    ) -> None:
        self._runtime = runtime
        self._project_dir = project_dir
        self._session_id = session_id
        self._title = title
        self._resolver = resolver

    async def bind_conversation(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._runtime.bind_conversation(
            conversation,
            project_dir=project_dir,
            session_id=session_id,
            title=title,
        )

    async def start_new_session(
            self,
            conversation: IMConversationRef,
            *,
            project_dir: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        return await self._runtime.start_new_session(
            conversation,
            project_dir=project_dir or self._project_dir,
            title=title or self._title,
        )

    async def resolve_route(
            self,
            inbound: IMInboundMessage,
            *,
            project_dir: str | None = None,
            session_id: str | None = None,
            title: str | None = None,
    ) -> IMRoute:
        override = await self._resolve_override(inbound)
        return await self._runtime.resolve_route(
            inbound,
            project_dir=project_dir or (override.project_dir if override else None) or self._project_dir,
            session_id=session_id or (override.session_id if override else None) or self._session_id,
            title=title or (override.title if override else None) or self._title,
        )

    async def run_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        return await self._runtime.run_prompt(route, inbound)

    async def run_commitment_followup(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> str | None:
        return await self._runtime.run_commitment_followup(route, inbound)

    async def detect_current_chat_tool_delivery(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        return await self._runtime.detect_current_chat_tool_delivery(route, inbound)

    async def enqueue_prompt(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> None:
        await self._runtime.enqueue_prompt(route, inbound)

    async def is_session_active(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        return await self._runtime.is_session_active(project_dir=project_dir, session_id=session_id)

    async def cancel_session(
            self,
            *,
            project_dir: str,
            session_id: str,
    ) -> bool:
        return await self._runtime.cancel_session(project_dir=project_dir, session_id=session_id)

    async def reply_question(
            self,
            request_id: str,
            answers: list[list[str]],
            project_dir: str,
    ) -> None:
        await self._runtime.reply_question(request_id, answers, project_dir)

    async def reply_permission(
            self,
            request_id: str,
            reply: Reply,
            note: str | None,
            project_dir: str,
    ) -> None:
        await self._runtime.reply_permission(request_id, reply, note, project_dir)

    async def reject_question(
            self,
            request_id: str,
            project_dir: str,
    ) -> None:
        await self._runtime.reject_question(request_id, project_dir)

    async def summarize_last_turn(
            self,
            route: IMRoute,
            inbound: IMInboundMessage,
    ) -> IMPromptTurnSummary:
        return await self._runtime.summarize_last_turn(route, inbound)

    async def _resolve_override(self, inbound: IMInboundMessage) -> IMRouteOverride | None:
        if self._resolver is None:
            return None
        result = self._resolver(inbound)
        if inspect.isawaitable(result):
            result = await result
        return cast(IMRouteOverride | None, result)
