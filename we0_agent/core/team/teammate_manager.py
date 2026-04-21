"""TeammateManager — 运行时 teammate 注册表."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel

if TYPE_CHECKING:
    from we0_agent.core.background.agent_manager import BackgroundAgent
    from we0_agent.core.storage.inbox_storage import InboxMessage
    from we0_agent.core.team.teammate_loop import TeammateLoopConfig


class TeamSessionInfo(BaseModel):
    session_id: str
    team_name: str
    agent_name: str
    color: Optional[str] = None
    hidden: bool = False
    is_lead: bool = False


class TeammateInfo(TeamSessionInfo):
    lead_session_id: str
    plan_mode_required: bool = False


class TeamLeadInfo(TeamSessionInfo):
    agent_name: str = "team-lead"
    is_lead: bool = True


class TeammateManager:
    """运行时 teammate 注册表（内存，进程生命周期内有效）。"""

    def __init__(self) -> None:
        self._by_session: Dict[str, TeamSessionInfo] = {}
        self._by_name: Dict[tuple[str, str], TeamSessionInfo] = {}
        self._leads: Dict[str, TeamLeadInfo] = {}
        self._stop_requests: set[str] = set()
        self._loop_tasks: Dict[str, asyncio.Task[None]] = {}
        self._mail_events: Dict[str, asyncio.Event] = {}
        self._claimed_messages: Dict[str, InboxMessage] = {}

    def register_lead(
            self,
            session_id: str,
            team_name: str,
            agent_name: str = "team-lead",
            color: Optional[str] = None,
    ) -> TeamLeadInfo:
        existing = self._by_name.get((team_name, agent_name))
        if existing is not None and existing.session_id != session_id:
            raise ValueError(f"Team lead '{agent_name}' already registered in team '{team_name}'")
        info = TeamLeadInfo(
            session_id=session_id,
            team_name=team_name,
            agent_name=agent_name,
            color=color,
        )
        self._leads[team_name] = info
        self._by_session[session_id] = info
        self._by_name[(team_name, agent_name)] = info
        self._mail_events.setdefault(session_id, asyncio.Event())
        for teammate in self.list_team(team_name):
            teammate.lead_session_id = session_id
            self._by_session[teammate.session_id] = teammate
            self._by_name[(team_name, teammate.agent_name)] = teammate
        logger.info(f"[TeammateManager] registered lead={agent_name} team={team_name} session={session_id}")
        return info

    def register(
            self,
            session_id: str,
            team_name: str,
            agent_name: str,
            color: Optional[str] = None,
            plan_mode_required: bool = False,
            hidden: bool = False,
    ) -> TeammateInfo:
        existing = self._by_name.get((team_name, agent_name))
        if existing is not None and existing.session_id != session_id:
            raise ValueError(f"Teammate '{agent_name}' already registered in team '{team_name}'")
        existing_session = self._by_session.get(session_id)
        if existing_session is not None and (
                existing_session.team_name != team_name or existing_session.agent_name != agent_name
        ):
            raise ValueError(f"Session '{session_id}' is already registered to a different team member")

        lead = self._leads.get(team_name)
        lead_session_id = lead.session_id if lead else ""

        info = TeammateInfo(
            session_id=session_id,
            team_name=team_name,
            agent_name=agent_name,
            color=color,
            hidden=hidden,
            lead_session_id=lead_session_id,
            plan_mode_required=plan_mode_required,
        )
        self._by_session[session_id] = info
        self._by_name[(team_name, agent_name)] = info
        self._mail_events.setdefault(session_id, asyncio.Event())
        logger.info(f"[TeammateManager] registered teammate={agent_name} team={team_name} session={session_id}")
        return info

    def unregister(self, session_id: str) -> None:
        info = self._by_session.pop(session_id, None)
        if info is None:
            return
        self._stop_requests.discard(session_id)
        self._loop_tasks.pop(session_id, None)
        self._mail_events.pop(session_id, None)
        self._claimed_messages.pop(session_id, None)
        self._by_name.pop((info.team_name, info.agent_name), None)
        if info.is_lead:
            from we0_agent.core.team.dispatcher import team_message_dispatcher

            team_message_dispatcher.stop_lead_idle_watch(session_id)
            self._leads.pop(info.team_name, None)
            for teammate in self.list_team(info.team_name):
                teammate.lead_session_id = ""
                self._by_session[teammate.session_id] = teammate
                self._by_name[(teammate.team_name, teammate.agent_name)] = teammate
            logger.info(f"[TeammateManager] unregistered lead={info.agent_name} team={info.team_name}")
            return
        logger.info(f"[TeammateManager] unregistered teammate={info.agent_name} team={info.team_name}")

    def unregister_team(self, team_name: str) -> None:
        to_remove = [sid for sid, info in self._by_session.items() if info.team_name == team_name]
        for sid in to_remove:
            self.unregister(sid)
        logger.info(f"[TeammateManager] unregistered team={team_name}")

    def get_by_session(self, session_id: str) -> Optional[TeamSessionInfo]:
        return self._by_session.get(session_id)

    def get_teammate(self, session_id: str) -> Optional[TeammateInfo]:
        info = self._by_session.get(session_id)
        return info if isinstance(info, TeammateInfo) else None

    def get_by_name(self, team_name: str, agent_name: str) -> Optional[TeamSessionInfo]:
        return self._by_name.get((team_name, agent_name))

    def get_lead(self, team_name: str) -> Optional[TeamLeadInfo]:
        return self._leads.get(team_name)

    def list_team(self, team_name: str) -> List[TeammateInfo]:
        return [
            info
            for info in self._by_session.values()
            if isinstance(info, TeammateInfo) and info.team_name == team_name
        ]

    def list_team_names(self) -> List[str]:
        return sorted(
            {
                info.team_name
                for info in self._by_session.values()
                if info.team_name
            }
        )

    def is_teammate(self, session_id: str) -> bool:
        return isinstance(self._by_session.get(session_id), TeammateInfo)

    def is_team_session(self, session_id: str) -> bool:
        return session_id in self._by_session

    def team_name_for_session(self, session_id: str) -> Optional[str]:
        info = self.get_by_session(session_id)
        return info.team_name if info else None

    def is_hidden_session(self, session_id: str) -> bool:
        info = self.get_by_session(session_id)
        return bool(info.hidden) if info is not None else False

    def is_hidden_identity(self, team_name: str, agent_name: str) -> bool:
        info = self.get_by_name(team_name, agent_name)
        return bool(info.hidden) if info is not None else False

    def set_hidden(self, session_id: str, hidden: bool) -> bool:
        info = self.get_teammate(session_id)
        if info is None:
            return False
        info.hidden = hidden
        self._by_session[session_id] = info
        self._by_name[(info.team_name, info.agent_name)] = info
        return True

    def set_hidden_by_name(self, team_name: str, agent_name: str, hidden: bool) -> bool:
        info = self.get_by_name(team_name, agent_name)
        if not isinstance(info, TeammateInfo):
            return False
        return self.set_hidden(info.session_id, hidden)

    def request_stop(self, session_id: str) -> None:
        self._stop_requests.add(session_id)

    def consume_stop_request(self, session_id: str) -> bool:
        if session_id not in self._stop_requests:
            return False
        self._stop_requests.discard(session_id)
        return True

    def set_loop_task(self, session_id: str, task: asyncio.Task[None]) -> None:
        self._loop_tasks[session_id] = task

    def clear_loop_task(self, session_id: str) -> None:
        self._loop_tasks.pop(session_id, None)

    def get_loop_task(self, session_id: str) -> Optional[asyncio.Task[None]]:
        return self._loop_tasks.get(session_id)

    def set_claimed_message(self, session_id: str, message: "InboxMessage") -> None:
        self._claimed_messages[session_id] = message

    def peek_claimed_message(self, session_id: str) -> Optional["InboxMessage"]:
        return self._claimed_messages.get(session_id)

    def pop_claimed_message(self, session_id: str) -> Optional["InboxMessage"]:
        return self._claimed_messages.pop(session_id, None)

    def clear_claimed_message(self, session_id: str) -> None:
        self._claimed_messages.pop(session_id, None)

    def notify_message(self, session_id: str) -> None:
        event = self._mail_events.get(session_id)
        if event is not None:
            event.set()

    async def wait_for_message(self, session_id: str, timeout: float) -> bool:
        event = self._mail_events.get(session_id)
        if event is None:
            await asyncio.sleep(timeout)
            return False
        if event.is_set():
            event.clear()
            return True
        try:
            await asyncio.wait_for(event.wait(), timeout=max(timeout, 0.0))
        except asyncio.TimeoutError:
            return False
        event.clear()
        return True

    # ------------------------------------------------------------------
    # Task 启动
    # ------------------------------------------------------------------

    @staticmethod
    async def _on_task_complete(agent: BackgroundAgent) -> None:
        from we0_agent.core.background.agent_manager import agent_manager

        agent_manager.remove(agent.id)

    async def start_task(
            self,
            *,
            parent_session_id: str,
            description: str,
            config: TeammateLoopConfig,
    ) -> None:
        from we0_agent.core.background.agent_manager import agent_manager
        from we0_agent.core.team.teammate_loop import TeammateLoopRunner

        agent_manager.register(
            agent_id=config.session_id,
            session_id=config.session_id,
            parent_session_id=parent_session_id,
            agent_type="teammate",
            description=description,
            on_complete=self._on_task_complete,
            visible_in_task_panel=True,
            persistent=True,
            team_name=config.team_name,
            teammate_name=config.agent_name,
        )

        start_result = await agent_manager.start(
            config.session_id,
            TeammateLoopRunner.run(config),
            enforce_limit=False,
        )
        if not start_result.success:
            agent_manager.remove(config.session_id)
            raise RuntimeError(start_result.error or "Failed to start teammate task")

        background_agent = agent_manager.get(config.session_id)
        if background_agent is None:
            raise RuntimeError(f"Teammate task {config.session_id} disappeared after start")
        loop_task = background_agent.get_task()
        if loop_task is None:
            raise RuntimeError(f"Teammate task {config.session_id} has no running loop task")
        self.set_loop_task(config.session_id, loop_task)


teammate_manager = TeammateManager()
