from __future__ import annotations

import asyncio
import os

from loguru import logger

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.im.adapters.telegram import TelegramIMChannel
from we0_agent.core.im.config import TelegramIMBindingConfig
from we0_agent.core.im.models import IMInboundMessage, IMRouteOverride
from we0_agent.core.im.runtime import DefaultRouteIMRuntime, We0AgentIMRuntime
from we0_agent.core.im.service import IMService


def create_telegram_service() -> IMService:
    """Build one Telegram IM service from static app config."""

    settings = SettingsStore.current()
    config = settings.channels.telegram
    bot_token = config.bot_token.get_secret_value().strip()
    project_dir = _normalize_project_dir(config.project_dir)

    if not config.enabled:
        raise RuntimeError("Telegram IM is disabled in settings.channels.telegram.enabled")
    if not bot_token:
        raise RuntimeError("Telegram bot token is empty in settings.channels.telegram.bot_token")
    if not project_dir and not config.bindings:
        raise RuntimeError(
            "Telegram routing is empty. Set settings.channels.telegram.project_dir or add bindings."
        )

    runtime = DefaultRouteIMRuntime(
        We0AgentIMRuntime(routing=settings.channels.routing),
        project_dir=project_dir,
        session_id=(config.session_id.strip() if config.session_id else None),
        title=config.session_title.strip() or "Telegram",
        resolver=lambda inbound: _resolve_telegram_binding(inbound, config.bindings),
    )
    service = IMService(runtime=runtime, routing=settings.channels.routing)
    service.register(TelegramIMChannel.from_config(config))
    return service


async def run_telegram_service() -> None:
    """Run Telegram IM service until interrupted."""

    service = create_telegram_service()
    logger.info("Starting Telegram IM service")
    await service.start_all()
    try:
        await asyncio.Event().wait()
    finally:
        logger.info("Stopping Telegram IM service")
        await service.stop_all()


def _resolve_telegram_binding(
        inbound: IMInboundMessage,
        bindings: list[TelegramIMBindingConfig],
) -> IMRouteOverride | None:
    conversation = inbound.conversation
    fallback: TelegramIMBindingConfig | None = None
    for binding in bindings:
        if conversation.chat_id != binding.chat_id.strip():
            continue
        if binding.thread_id:
            if conversation.thread_id != binding.thread_id.strip():
                continue
            return IMRouteOverride(
                project_dir=_normalize_project_dir(binding.project_dir),
                session_id=binding.session_id.strip() if binding.session_id else None,
                title=(binding.session_title.strip() if binding.session_title else None),
            )
        if fallback is None:
            fallback = binding

    if fallback is None:
        return None
    return IMRouteOverride(
        project_dir=_normalize_project_dir(fallback.project_dir),
        session_id=fallback.session_id.strip() if fallback.session_id else None,
        title=(fallback.session_title.strip() if fallback.session_title else None),
    )


def _normalize_project_dir(raw: str) -> str | None:
    value = raw.strip()
    if not value:
        return None
    return os.path.abspath(os.path.expanduser(value))
