from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Optional, cast

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.bus_message import AgentRuntimeClosedPayload
from we0_agent.common.domain.entities.runtime_context import RuntimeExecutionContext, RuntimeLabel
from we0_agent.core.bus.runtime_events import RuntimeEventPublisher
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.storage.inbox_storage import InboxMessage
from we0_agent.core.session.helper.loop_helper import PromptInput, PromptPartInput
from we0_agent.core.session.message import MessageModel, TextPart
from we0_agent.core.session.runtime_lane import RuntimeLaneRegistry
from we0_agent.core.team.mailbox import TeamMailbox
from we0_agent.core.team.runtime import TeamRuntimeStore
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import teammate_manager


class TeammateStartupError(RuntimeError):
    pass


class TeammateLoopConfig(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    team_name: str
    agent_name: str
    initial_prompt: str
    initial_agent: str
    initial_model: MessageModel | object
    mode: AgentMode
    source: Optional[ChannelSource]
    user_id: Optional[str]
    poll_interval_seconds: float = 0.5
    startup_barrier: asyncio.Future[None] | None = None
    runtime_context: RuntimeExecutionContext = Field(
        default_factory=lambda: RuntimeLaneRegistry.for_label(RuntimeLabel.TEAMMATE)
    )


class TeammateLoopRunner:
    @staticmethod
    def signal_startup_ready(startup_barrier: asyncio.Future[None] | None) -> None:
        if startup_barrier is not None and not startup_barrier.done():
            startup_barrier.set_result(None)

    @staticmethod
    def signal_startup_failed(
            startup_barrier: asyncio.Future[None] | None,
            *,
            agent_name: str,
            error: BaseException,
    ) -> None:
        if startup_barrier is None or startup_barrier.done():
            return
        reason = str(error).strip() or error.__class__.__name__
        startup_barrier.set_exception(
            TeammateStartupError(f"Teammate '{agent_name}' failed during startup: {reason}")
        )

    @staticmethod
    def consume_stop_after_turn(session_id: str) -> bool:
        if not teammate_manager.consume_stop_request(session_id):
            return False
        logger.info("[TeammateLoop] stop requested after turn session={}", session_id)
        return True

    @staticmethod
    async def publish_closed_event(
            config: TeammateLoopConfig,
            *,
            close_reason: str,
            final_status: str,
    ) -> None:
        teammate = teammate_manager.get_teammate(config.session_id)
        await RuntimeEventPublisher.publish_agent_runtime_closed(
            AgentRuntimeClosedPayload(
                session_id=config.session_id,
                parent_session_id=teammate.lead_session_id if teammate is not None else None,
                kind="teammate",
                persistent=True,
                reason=close_reason,
                final_status=final_status,
                teammate_name=config.agent_name,
                team_name=config.team_name,
            )
        )

    @staticmethod
    def build_wake_turn_payload(
            *,
            team_name: str,
            next_message: InboxMessage,
            session_id: str,
    ) -> tuple[list[TextPart], str | None, str | None]:
        if (next_message.from_agent or "").strip() == "user":
            return (
                [
                    TextPart(
                        id="",
                        session_id="",
                        message_id="",
                        text=next_message.text,
                    )
                ],
                None,
                None,
            )
        wake_prompt = TeamMailbox.build_wake_prompt(session_id, [next_message])
        return (
            TeamMailbox.build_injected_turn_parts(
                team_name=team_name,
                sender=next_message.from_agent,
                attachment=TeamMailbox.render_messages([next_message]),
                wake_prompt=wake_prompt.prompt,
            ),
            wake_prompt.agent,
            "team_message",
        )

    @staticmethod
    async def run_turn(
            *,
            session_id: str,
            parts: list[TextPart],
            agent: Optional[str],
            model: Optional[MessageModel | object],
            mode: AgentMode,
            source: Optional[ChannelSource],
            user_id: Optional[str],
            runtime_context: RuntimeExecutionContext,
            variant: str | None = None,
    ):
        from we0_agent.core.session.prompt import SessionPrompt

        prompt_model = model if isinstance(model, MessageModel) else None
        return await SessionPrompt.prompt(
            PromptInput(
                session_id=session_id,
                model=prompt_model,
                agent=agent,
                mode=mode,
                source=source,
                user_id=user_id,
                variant=variant,
                parts=cast(list[PromptPartInput], parts),
                runtime_context=runtime_context,
            )
        )

    @staticmethod
    async def run(config: TeammateLoopConfig) -> None:
        logger.info(
            "[TeammateLoop] start session={} team={} agent={} mode={} source={}",
            config.session_id,
            config.team_name,
            config.agent_name,
            config.mode,
            config.source,
        )

        close_reason = "stopped"
        final_status = "completed"
        startup_ready = False
        try:
            if config.initial_prompt.strip():
                initial_result = await TeammateLoopRunner.run_turn(
                    session_id=config.session_id,
                    parts=[TextPart(id="", session_id="", message_id="", text=config.initial_prompt)],
                    agent=config.initial_agent,
                    model=config.initial_model,
                    mode=config.mode,
                    source=config.source,
                    user_id=config.user_id,
                    runtime_context=config.runtime_context,
                )
                if TeammateLoopRunner.consume_stop_after_turn(config.session_id):
                    close_reason = "shutdown_requested"
                    return
                await TeamMailbox.send_idle_notification(config.session_id, initial_result)
                TeammateLoopRunner.signal_startup_ready(config.startup_barrier)
                startup_ready = True
            else:
                TeammateLoopRunner.signal_startup_ready(config.startup_barrier)
                startup_ready = True

            while True:
                if teammate_manager.consume_stop_request(config.session_id):
                    logger.info("[TeammateLoop] stop requested session={}", config.session_id)
                    close_reason = "shutdown_requested"
                    break

                next_message = await TeamMailbox.claim_next_teammate_message(config.session_id)
                if next_message is None:
                    await teammate_manager.wait_for_message(
                        config.session_id,
                        config.poll_interval_seconds,
                    )
                    continue

                turn_parts, wake_agent, turn_variant = TeammateLoopRunner.build_wake_turn_payload(
                    team_name=config.team_name,
                    next_message=next_message,
                    session_id=config.session_id,
                )
                try:
                    turn_result = await TeammateLoopRunner.run_turn(
                        session_id=config.session_id,
                        parts=turn_parts,
                        agent=wake_agent,
                        model=None,
                        mode=config.mode,
                        source=config.source,
                        user_id=config.user_id,
                        runtime_context=config.runtime_context,
                        variant=turn_variant,
                    )
                finally:
                    teammate_manager.clear_claimed_message(config.session_id)
                if TeammateLoopRunner.consume_stop_after_turn(config.session_id):
                    close_reason = "shutdown_requested"
                    break
                await TeamMailbox.send_idle_notification(config.session_id, turn_result)
        except asyncio.CancelledError:
            if not startup_ready:
                TeammateLoopRunner.signal_startup_failed(
                    config.startup_barrier,
                    agent_name=config.agent_name,
                    error=RuntimeError("startup cancelled"),
                )
            logger.info("[TeammateLoop] cancelled session={}", config.session_id)
            close_reason = "cancelled"
            final_status = "cancelled"
            raise
        except Exception as exc:
            if not startup_ready:
                TeammateLoopRunner.signal_startup_failed(
                    config.startup_barrier,
                    agent_name=config.agent_name,
                    error=exc,
                )
            else:
                with suppress(Exception):
                    await TeamMailbox.send_failure_notification(
                        config.session_id,
                        str(exc).strip() or exc.__class__.__name__,
                    )
            close_reason = "failed"
            final_status = "failed"
            logger.exception(
                "[TeammateLoop] crashed session={} team={} agent={}",
                config.session_id,
                config.team_name,
                config.agent_name,
            )
        finally:
            MCPServerManager.clear_session_overlay(config.session_id)
            await TeammateLoopRunner.publish_closed_event(
                config,
                close_reason=close_reason,
                final_status=final_status,
            )
            teammate_manager.clear_loop_task(config.session_id)
            with suppress(Exception):
                await TeamRuntimeStore.remove_teammate(config.team_name, config.agent_name)
            with suppress(Exception):
                await TeamConfigStore.remove_member(config.team_name, config.agent_name)
            teammate_manager.unregister(config.session_id)
            logger.info(
                "[TeammateLoop] exited session={} team={} agent={}",
                config.session_id,
                config.team_name,
                config.agent_name,
            )
