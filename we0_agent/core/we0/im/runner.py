from __future__ import annotations

import asyncio

from loguru import logger

from we0_agent.common.constants.constants import AgentMode
from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.we0.im.adapters.telegram import TelegramIMChannel
from we0_agent.core.we0.im.runtime import DefaultRouteIMRuntime, We0AgentIMRuntime
from we0_agent.core.we0.im.service import IMService
from we0_agent.core.we0.im.telegram_polling_lock import TelegramPollingLock
from we0_agent.core.we0.im.telegram_profile_config import TelegramChannelProfileConfigLoader


def create_telegram_service() -> IMService:
    """Build one Telegram IM service from profile channel files."""

    skill_scanner.configure(mode=AgentMode.IM, cwd=None)
    settings = SettingsStore.current_profile()
    config = TelegramChannelProfileConfigLoader.load_runtime_config()
    bot_token = config.bot_token.get_secret_value().strip()
    project_dir = Constants.PathConstants.we0_config_path

    if not bot_token:
        raise RuntimeError(
            "Telegram bot token is empty in "
            f"{TelegramChannelProfileConfigLoader.env_path().as_posix()}"
        )

    runtime = DefaultRouteIMRuntime(
        We0AgentIMRuntime(routing=settings.we0.channels.routing),
        project_dir=project_dir,
        session_id=None,
        title="Telegram",
        resolver=lambda inbound: None,
    )
    service = IMService(
        runtime=runtime,
        routing=settings.we0.channels.routing,
        default_project_dir=project_dir,
    )
    service.register(TelegramIMChannel.from_config(config))
    return service


async def run_telegram_service() -> None:
    """Run Telegram IM service until interrupted."""

    service = create_telegram_service()
    telegram_channel = service.get_channel("telegram")
    if not isinstance(telegram_channel, TelegramIMChannel):
        raise RuntimeError("Telegram channel is not registered")
    lock = TelegramPollingLock(
        bot_token=telegram_channel.config.bot_token.get_secret_value(),
        profile=Constants.PathConstants.active_we0_profile(),
    )
    owner = lock.acquire()
    if owner is not None:
        raise RuntimeError(
            "Telegram bot is already running for this token "
            f"(pid={owner.pid}, profile={owner.profile}, lock={lock.path.as_posix()})"
        )
    logger.info("Starting Telegram IM service")
    try:
        await service.start_all()
        await telegram_channel.wait_until_fatal()
    finally:
        logger.info("Stopping Telegram IM service")
        lock.release()
        await service.stop_all()
