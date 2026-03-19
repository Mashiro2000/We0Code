from __future__ import annotations

from loguru import logger
from pydantic import BaseModel

from we0_agent.core.agent.agent import Agent as _Agent
from we0_agent.core.background.session_dispatcher import BaseSessionDispatcher
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel, TextPart, TimeCreated, UserMessage
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session


class TeamMessageNotification(BaseModel):
    sender: str
    team_name: str
    count: int = 1

    def merge(self, other: "TeamMessageNotification") -> "TeamMessageNotification":
        if other.sender == self.sender and other.team_name == self.team_name:
            return TeamMessageNotification(
                sender=self.sender,
                team_name=self.team_name,
                count=self.count + other.count,
            )
        return TeamMessageNotification(
            sender="multiple teammates",
            team_name=self.team_name,
            count=self.count + other.count,
        )

    def wake_text(self) -> str:
        sender_text = self.sender
        plural = "message" if self.count == 1 else "messages"
        return (
            f"You received {self.count} teammate {plural} from {sender_text} "
            f"in team '{self.team_name}'. Review the injected teammate messages and respond if needed."
        )


class TeamMessageDispatcher(BaseSessionDispatcher[TeamMessageNotification]):
    def __init__(self) -> None:
        super().__init__("TeamMessage")

    def push(self, session_id: str, payload: TeamMessageNotification) -> None:
        existing = self._pending.get(session_id, [])
        if existing:
            existing[-1] = existing[-1].merge(payload)
            logger.info(
                "[TeamMessage] merged pending payload -> session={} team={} count={}",
                session_id,
                payload.team_name,
                existing[-1].count,
            )
            return
        super().push(session_id, payload)

    async def dispatch_now(self, session_id: str, payload: TeamMessageNotification) -> None:
        await self.inject_as_user_message(session_id, payload)

    @staticmethod
    async def inject_as_user_message(
            session_id: str,
            payload: TeamMessageNotification,
    ) -> None:
        logger.info(
            "[TeamMessage] session idle, injecting wake message -> session={} team={} count={}",
            session_id,
            payload.team_name,
            payload.count,
        )

        try:
            model = await Session.get_last_model(session_id)
        except Exception:
            model = MessageModel(
                provider_id=model_card_manager.default_provider,
                model_id=model_card_manager.default_model,
            )

        agent_name = await _Agent.default_agent()

        msg_id = ascending_id("message")
        info = UserMessage(
            id=msg_id,
            session_id=session_id,
            time=TimeCreated(created=_now()),
            agent=agent_name,
            model=model,
        )
        part = TextPart(
            id=ascending_id("part"),
            message_id=msg_id,
            session_id=session_id,
            text=payload.wake_text(),
            synthetic=True,
            metadata={
                "source": "team_message",
                "team_name": payload.team_name,
                "sender": payload.sender,
                "count": payload.count,
            },
        )

        await Session.update_message(info)
        await Session.update_part(part)

        from we0_agent.common.domain.entities.loop_input import LoopInput
        from we0_agent.core.session.prompt import SessionPrompt

        await SessionPrompt.loop(LoopInput(
            session_id=session_id,
            resume_existing=False,
        ))


team_message_dispatcher = TeamMessageDispatcher()
