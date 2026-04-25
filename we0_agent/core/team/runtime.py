from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import aiofiles
from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel, UserMessage
from we0_agent.core.session.session import Session
from we0_agent.core.storage.inbox_storage import InboxStorage
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.core.utils.lock import Lock


class TeamRuntimeMember(BaseModel):
    session_id: str
    agent_name: str
    color: Optional[str] = None
    hidden: bool = False
    plan_mode_required: bool = False
    initial_prompt: str = ""
    initial_agent: str = "build"
    model_id: Optional[str] = None
    provider_id: Optional[str] = None
    mode: AgentMode = AgentMode.TUI
    source: Optional[ChannelSource] = None
    user_id: Optional[str] = None


class TeamRuntimeState(BaseModel):
    team_name: str
    lead_session_id: str
    teammates: list[TeamRuntimeMember] = Field(default_factory=list)


class TeamRuntimeStore:
    @staticmethod
    async def _read_path_unlocked(path: Path) -> Optional[TeamRuntimeState]:
        if not path.exists():
            return None
        async with aiofiles.open(path, "r", encoding="utf-8") as handle:
            raw = await handle.read()
        return TeamRuntimeState.model_validate_json(raw)

    @staticmethod
    async def _write_path_unlocked(path: Path, state: TeamRuntimeState) -> TeamRuntimeState:
        path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(path, "w", encoding="utf-8") as handle:
            await handle.write(
                json.dumps(state.model_dump(exclude_none=True), ensure_ascii=False, indent=2)
            )
        return state

    @staticmethod
    def runtime_path(team_name: str) -> Path:
        return Constants.PathConstants.team_runtime_path(team_name)

    @staticmethod
    async def read(team_name: str) -> Optional[TeamRuntimeState]:
        path = TeamRuntimeStore.runtime_path(team_name)
        if not path.exists():
            return None

        async with await Lock.read(path.as_posix()):
            return await TeamRuntimeStore._read_path_unlocked(path)

    @staticmethod
    async def write(state: TeamRuntimeState) -> TeamRuntimeState:
        path = TeamRuntimeStore.runtime_path(state.team_name)
        path.parent.mkdir(parents=True, exist_ok=True)

        async with await Lock.write(path.as_posix()):
            return await TeamRuntimeStore._write_path_unlocked(path, state)

    @staticmethod
    async def create(team_name: str, lead_session_id: str) -> TeamRuntimeState:
        state = TeamRuntimeState(team_name=team_name, lead_session_id=lead_session_id)
        return await TeamRuntimeStore.write(state)

    @staticmethod
    async def set_lead_session(team_name: str, lead_session_id: str) -> TeamRuntimeState:
        path = TeamRuntimeStore.runtime_path(team_name)
        async with await Lock.write(path.as_posix()):
            state = await TeamRuntimeStore._read_path_unlocked(path)
            if state is None:
                state = TeamRuntimeState(team_name=team_name, lead_session_id=lead_session_id)
            else:
                state = state.model_copy(update={"lead_session_id": lead_session_id})
            return await TeamRuntimeStore._write_path_unlocked(path, state)

    @staticmethod
    async def upsert_teammate(team_name: str, member: TeamRuntimeMember) -> TeamRuntimeState:
        path = TeamRuntimeStore.runtime_path(team_name)
        async with await Lock.write(path.as_posix()):
            state = await TeamRuntimeStore._read_path_unlocked(path)
            if state is None:
                state = TeamRuntimeState(team_name=team_name, lead_session_id="")

            updated = False
            teammates: list[TeamRuntimeMember] = []
            for existing in state.teammates:
                if existing.agent_name == member.agent_name or existing.session_id == member.session_id:
                    teammates.append(member)
                    updated = True
                else:
                    teammates.append(existing)
            if not updated:
                teammates.append(member)

            state = state.model_copy(update={"teammates": teammates})
            return await TeamRuntimeStore._write_path_unlocked(path, state)

    @staticmethod
    async def remove_teammate(team_name: str, agent_name: str) -> Optional[TeamRuntimeState]:
        path = TeamRuntimeStore.runtime_path(team_name)
        async with await Lock.write(path.as_posix()):
            state = await TeamRuntimeStore._read_path_unlocked(path)
            if state is None:
                return None

            next_teammates = [member for member in state.teammates if member.agent_name != agent_name]
            if len(next_teammates) == len(state.teammates):
                return state

            state = state.model_copy(update={"teammates": next_teammates})
            return await TeamRuntimeStore._write_path_unlocked(path, state)

    @staticmethod
    async def set_teammate_hidden(
            team_name: str,
            agent_name: str,
            hidden: bool,
    ) -> Optional[TeamRuntimeState]:
        path = TeamRuntimeStore.runtime_path(team_name)
        async with await Lock.write(path.as_posix()):
            state = await TeamRuntimeStore._read_path_unlocked(path)
            if state is None:
                return None

            teammates: list[TeamRuntimeMember] = []
            updated = False
            for existing in state.teammates:
                if existing.agent_name == agent_name:
                    teammates.append(existing.model_copy(update={"hidden": hidden}))
                    updated = True
                else:
                    teammates.append(existing)
            if not updated:
                return state

            state = state.model_copy(update={"teammates": teammates})
            return await TeamRuntimeStore._write_path_unlocked(path, state)

    @staticmethod
    async def find_by_lead_session(lead_session_id: str) -> Optional[TeamRuntimeState]:
        base = Path(Constants.PathConstants.teams_path)
        if not base.exists():
            return None

        for path in sorted(base.glob("*/.runtime.json")):
            try:
                async with await Lock.read(path.as_posix()):
                    async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                        raw = await handle.read()
                state = TeamRuntimeState.model_validate_json(raw)
            except Exception:
                logger.exception("[TeamRuntime] failed to read runtime file {}", path)
                continue
            if state.lead_session_id == lead_session_id:
                return state
        return None


class TeamRuntimeRecovery:
    @staticmethod
    def _lead_unread_sender(team_name: str, unread: list) -> str:
        senders = {
            str(message.from_agent).strip()
            for message in unread
            if str(message.from_agent).strip() and str(message.from_agent).strip() != "team-lead"
        }
        if len(senders) == 1:
            return next(iter(senders))
        logger.info(
            "[TeamRuntime] multiple unread teammate senders recovered -> team={} count={}",
            team_name,
            len(unread),
        )
        return "multiple teammates"

    @staticmethod
    async def _apply_unread_lead_protocol_effects(team_name: str):
        unread = await InboxStorage.read_unread("team-lead", team_name)
        if not unread:
            return []

        from we0_agent.core.team.mailbox import TeamMailbox

        await TeamMailbox.apply_lead_protocol_effects(team_name, unread)
        return unread

    @staticmethod
    async def _enqueue_unread_lead_delivery(
            session_id: str,
            team_name: str,
            unread: list,
    ) -> None:
        if not unread:
            return

        from we0_agent.core.team.dispatcher import TeamMessageNotification, team_message_dispatcher

        await team_message_dispatcher.push_or_resume(
            session_id,
            TeamMessageNotification(
                sender=TeamRuntimeRecovery._lead_unread_sender(team_name, unread),
                team_name=team_name,
                count=len(unread),
            ),
        )
        logger.info(
            "[TeamRuntime] queued unread teammate delivery after recovery -> team={} session={} count={}",
            team_name,
            session_id,
            len(unread),
        )

    @staticmethod
    async def _drop_stale_teammate(
            team_name: str,
            agent_name: str,
            *,
            remove_config_member: bool,
    ) -> None:
        await TeamRuntimeStore.remove_teammate(team_name, agent_name)
        if remove_config_member:
            await TeamConfigStore.remove_member(team_name, agent_name)
        InboxStorage.delete_inbox(agent_name, team_name)

    @staticmethod
    async def _resolve_model(member: TeamRuntimeMember) -> MessageModel:
        if member.provider_id and member.model_id:
            return MessageModel(provider_id=member.provider_id, model_id=member.model_id)

        try:
            return await Session.get_last_model(member.session_id)
        except Exception:
            default_model = model_card_manager.default_model_card()
            return MessageModel(
                provider_id=default_model.provider_id or model_card_manager.default_provider,
                model_id=default_model.id,
            )

    @staticmethod
    async def _needs_initial_prompt(session_id: str) -> bool:
        messages = await Session.stream_messages(session_id)
        return not any(isinstance(mwp.info, UserMessage) for mwp in messages)

    @staticmethod
    async def recover_for_session(session_id: str) -> bool:
        from we0_agent.core.team.mailbox import TeamMailbox
        from we0_agent.core.team.teammate_loop import TeammateLoopConfig

        if teammate_manager.get_by_session(session_id) is not None:
            return False

        state = await TeamRuntimeStore.find_by_lead_session(session_id)
        if state is None:
            return False

        config = await TeamConfigStore.read(state.team_name)
        if config is None:
            return False

        lead_member = next((member for member in config.members if member.name == "team-lead"), None)
        teammate_manager.register_lead(
            session_id=session_id,
            team_name=state.team_name,
            agent_name="team-lead",
            color=lead_member.color if lead_member is not None else None,
        )
        await TeamRuntimeStore.set_lead_session(state.team_name, session_id)

        unread_lead_messages = await TeamRuntimeRecovery._apply_unread_lead_protocol_effects(
            state.team_name
        )
        state = await TeamRuntimeStore.read(state.team_name) or state
        config = await TeamConfigStore.read(state.team_name) or config

        configured_names = {member.name for member in config.members}
        for member in state.teammates:
            if member.agent_name not in configured_names:
                await TeamRuntimeRecovery._drop_stale_teammate(
                    state.team_name,
                    member.agent_name,
                    remove_config_member=False,
                )
                continue
            if await Session.get(member.session_id) is None:
                await TeamRuntimeRecovery._drop_stale_teammate(
                    state.team_name,
                    member.agent_name,
                    remove_config_member=True,
                )
                continue
            if teammate_manager.get_by_session(member.session_id) is not None:
                continue

            teammate_manager.register(
                session_id=member.session_id,
                team_name=state.team_name,
                agent_name=member.agent_name,
                color=member.color,
                plan_mode_required=member.plan_mode_required,
                hidden=member.hidden,
            )
            await Session.set_runtime_permission(
                member.session_id,
                TeamMailbox.build_plan_mode_permission_rules()
                if member.plan_mode_required
                else TeamMailbox.build_bypass_permission_rules(),
            )

            initial_prompt = ""
            if member.initial_prompt.strip() and await TeamRuntimeRecovery._needs_initial_prompt(member.session_id):
                initial_prompt = member.initial_prompt

            await teammate_manager.start_task(
                parent_session_id=session_id,
                description=f"{member.agent_name}@{state.team_name} teammate",
                config=TeammateLoopConfig(
                    session_id=member.session_id,
                    team_name=state.team_name,
                    agent_name=member.agent_name,
                    initial_prompt=initial_prompt,
                    initial_agent=member.initial_agent,
                    initial_model=await TeamRuntimeRecovery._resolve_model(member),
                    mode=member.mode,
                    source=member.source,
                    user_id=member.user_id,
                ),
            )

        await TeamRuntimeRecovery._enqueue_unread_lead_delivery(
            session_id,
            state.team_name,
            unread_lead_messages,
        )

        logger.info(
            "[TeamRuntime] recovered team={} lead_session={} teammates={}",
            state.team_name,
            session_id,
            len(state.teammates),
        )
        return True
