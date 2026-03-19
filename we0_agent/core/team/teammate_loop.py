from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.storage.inbox_storage import InboxStorage
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import teammate_manager


async def _run_turn(
        *,
        session_id: str,
        prompt: str,
        agent: Optional[str],
        model: Optional[MessageModel],
        mode: AgentMode,
        source: Optional[ChannelSource],
        user_id: Optional[str],
):
    from we0_agent.core.session.prompt import SessionPrompt

    return await SessionPrompt.prompt(
        PromptInput(
            session_id=session_id,
            model=model,
            agent=agent,
            mode=mode,
            source=source,
            user_id=user_id,
            parts=[TextPart(id="", session_id="", message_id="", text=prompt)],
        )
    )


def _consume_stop_after_turn(session_id: str) -> bool:
    if not teammate_manager.consume_stop_request(session_id):
        return False
    logger.info("[TeammateLoop] stop requested after turn session={}", session_id)
    return True


async def run_teammate_loop(
        *,
        session_id: str,
        team_name: str,
        agent_name: str,
        initial_prompt: str,
        initial_agent: str,
        initial_model: MessageModel,
        mode: AgentMode,
        source: Optional[ChannelSource],
        user_id: Optional[str],
        poll_interval_seconds: float = 1.0,
) -> None:
    logger.info(
        "[TeammateLoop] start session={} team={} agent={} mode={} source={}",
        session_id,
        team_name,
        agent_name,
        mode,
        source,
    )

    try:
        if initial_prompt.strip():
            initial_result = await _run_turn(
                session_id=session_id,
                prompt=initial_prompt,
                agent=initial_agent,
                model=initial_model,
                mode=mode,
                source=source,
                user_id=user_id,
            )
            if _consume_stop_after_turn(session_id):
                return
            await TeamMailbox.send_idle_notification(session_id, initial_result)

        while True:
            if teammate_manager.consume_stop_request(session_id):
                logger.info("[TeammateLoop] stop requested session={}", session_id)
                break

            unread = await InboxStorage.read_unread(agent_name, team_name)
            if not unread:
                await asyncio.sleep(poll_interval_seconds)
                continue

            wake_prompt = TeamMailbox.build_wake_prompt(session_id, unread)
            turn_result = await _run_turn(
                session_id=session_id,
                prompt=wake_prompt.prompt,
                agent=wake_prompt.agent,
                model=None,
                mode=mode,
                source=source,
                user_id=user_id,
            )
            if _consume_stop_after_turn(session_id):
                break
            await TeamMailbox.send_idle_notification(session_id, turn_result)
    except asyncio.CancelledError:
        logger.info("[TeammateLoop] cancelled session={}", session_id)
        raise
    except Exception:
        logger.exception("[TeammateLoop] crashed session={} team={} agent={}", session_id, team_name, agent_name)
    finally:
        teammate_manager.clear_loop_task(session_id)
        with suppress(Exception):
            await TeamRuntimeStore.remove_teammate(team_name, agent_name)
        with suppress(Exception):
            await TeamConfigStore.remove_member(team_name, agent_name)
        teammate_manager.unregister(session_id)
        logger.info("[TeammateLoop] exited session={} team={} agent={}", session_id, team_name, agent_name)
