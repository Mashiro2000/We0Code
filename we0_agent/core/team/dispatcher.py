from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import BaseModel

from we0_agent.core.agent.agent import Agent as _Agent
from we0_agent.core.background.session_dispatcher import BaseSessionDispatcher
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel, TimeCreated, UserMessage
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session
from we0_agent.core.session.status import SessionStatus

if TYPE_CHECKING:
    from we0_agent.core.storage.inbox_storage import InboxMessage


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


class TeamMessageDispatcher(BaseSessionDispatcher[TeamMessageNotification]):
    def __init__(self) -> None:
        super().__init__("TeamMessage")
        self._lead_watchers: dict[str, asyncio.Task[None]] = {}
        self._dispatching: set[str] = set()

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
        if session_id in self._dispatching:
            await self.on_busy(session_id, payload)
            return
        self._dispatching.add(session_id)
        try:
            await self.inject_as_user_turn(session_id, payload)
        finally:
            self._dispatching.discard(session_id)

    async def push_or_resume(self, session_id: str, payload: TeamMessageNotification) -> None:
        if session_id in self._dispatching:
            await self.on_busy(session_id, payload)
            return
        await super().push_or_resume(session_id, payload)

    @staticmethod
    def _sender_from_unread(unread: list["InboxMessage"]) -> str:
        senders = {
            str(message.from_agent).strip()
            for message in unread
            if str(message.from_agent).strip() and str(message.from_agent).strip() != "team-lead"
        }
        if len(senders) == 1:
            return next(iter(senders))
        return "multiple teammates"

    async def _watch_lead_inbox(self, session_id: str, poll_interval_seconds: float) -> None:
        from we0_agent.core.storage.inbox_storage import InboxStorage
        from we0_agent.core.team.teammate_manager import teammate_manager

        try:
            while True:
                await asyncio.sleep(max(poll_interval_seconds, 0.05))

                info = teammate_manager.get_by_session(session_id)
                if info is None or not info.is_lead:
                    return
                if SessionStatus.get(session_id).type == "busy":
                    continue
                if session_id in self._dispatching:
                    continue
                if self.has_pending(session_id):
                    continue

                unread = await InboxStorage.read_unread(info.agent_name, info.team_name)
                if not unread:
                    continue

                await self.push_or_resume(
                    session_id,
                    TeamMessageNotification(
                        sender=self._sender_from_unread(unread),
                        team_name=info.team_name,
                        count=len(unread),
                    ),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[TeamMessage] lead idle watcher crashed -> session={}", session_id)
        finally:
            current = self._lead_watchers.get(session_id)
            if current is asyncio.current_task():
                self._lead_watchers.pop(session_id, None)

    def ensure_lead_idle_watch(
            self,
            session_id: str,
            *,
            poll_interval_seconds: float = 0.5,
    ) -> None:
        task = self._lead_watchers.get(session_id)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._lead_watchers[session_id] = loop.create_task(
            self._watch_lead_inbox(session_id, poll_interval_seconds)
        )

    def stop_lead_idle_watch(self, session_id: str) -> None:
        task = self._lead_watchers.pop(session_id, None)
        if task is not None:
            task.cancel()

    @staticmethod
    async def inject_as_user_turn(
            session_id: str,
            payload: TeamMessageNotification,
    ) -> None:
        logger.info(
            "[TeamMessage] session idle, injecting teammate turn -> session={} team={} count={}",
            session_id,
            payload.team_name,
            payload.count,
        )

        from we0_agent.core.team.mailbox import TeamMailbox

        attachment = await TeamMailbox.unread_attachment(session_id)
        if not attachment:
            logger.info(
                "[TeamMessage] no unread attachment to inject -> session={} team={}",
                session_id,
                payload.team_name,
            )
            return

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
            variant="team_message",
        )

        await Session.update_message(info)
        for part in TeamMailbox.build_injected_turn_parts(
                team_name=payload.team_name,
                sender=payload.sender,
                attachment=attachment,
                count=payload.count,
        ):
            await Session.update_part(part.model_copy(update={
                "id": ascending_id("part"),
                "message_id": msg_id,
                "session_id": session_id,
            }))

        if foreground_session_store.is_foreground(session_id):
            logger.info(
                "[TeamMessage] session already foreground, skipping auto-resume -> session={} team={}",
                session_id,
                payload.team_name,
            )
            return

        from we0_agent.common.domain.entities.loop_input import LoopInput
        from we0_agent.core.session.prompt import SessionPrompt

        await SessionPrompt.loop(LoopInput(
            session_id=session_id,
            resume_existing=False,
        ))


team_message_dispatcher = TeamMessageDispatcher()
