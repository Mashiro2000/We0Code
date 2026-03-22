from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class TeamMember(BaseModel):
    name: str
    agentId: str
    agentType: str
    color: Optional[str] = None
    joinedAt: int


class TeamConfig(BaseModel):
    teamName: str
    description: Optional[str] = None
    createdAt: int
    lead: str
    members: list[TeamMember] = Field(default_factory=list)


class TeamConfigStore:
    @staticmethod
    async def _read_path_unlocked(path: Path) -> Optional[TeamConfig]:
        if not path.exists():
            return None
        async with aiofiles.open(path, "r", encoding="utf-8") as handle:
            raw = await handle.read()
        return TeamConfig.model_validate_json(raw)

    @staticmethod
    async def _write_path_unlocked(path: Path, config: TeamConfig) -> TeamConfig:
        path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(path, "w", encoding="utf-8") as handle:
            await handle.write(
                json.dumps(config.model_dump(exclude_none=True), ensure_ascii=False, indent=2)
            )
        return config

    @staticmethod
    def team_dir(team_name: str) -> Path:
        return Constants.PathConstants.team_dir(team_name)

    @staticmethod
    def team_config_path(team_name: str) -> Path:
        return Constants.PathConstants.team_config_path(team_name)

    @staticmethod
    def team_tasks_dir(team_name: str) -> Path:
        return Constants.PathConstants.team_tasks_dir(team_name)

    @staticmethod
    def normalize_team_name(team_name: str) -> str:
        return team_name.strip()

    @staticmethod
    def agent_id(agent_name: str, team_name: str) -> str:
        return f"{agent_name}@{team_name}"

    @staticmethod
    async def read(team_name: str) -> Optional[TeamConfig]:
        path = TeamConfigStore.team_config_path(team_name)
        if not path.exists():
            return None

        async with await Lock.read(str(path)):
            return await TeamConfigStore._read_path_unlocked(path)

    @staticmethod
    async def write(config: TeamConfig) -> TeamConfig:
        path = TeamConfigStore.team_config_path(config.teamName)
        path.parent.mkdir(parents=True, exist_ok=True)

        async with await Lock.write(str(path)):
            return await TeamConfigStore._write_path_unlocked(path, config)

    @staticmethod
    async def create(
            *,
            team_name: str,
            description: Optional[str] = None,
            lead_agent_name: str = "team-lead",
            lead_agent_type: str = "team-lead",
            lead_color: Optional[str] = None,
    ) -> TeamConfig:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        config = TeamConfig(
            teamName=team_name,
            description=description,
            createdAt=now_ms,
            lead=TeamConfigStore.agent_id(lead_agent_name, team_name),
            members=[
                TeamMember(
                    name=lead_agent_name,
                    agentId=TeamConfigStore.agent_id(lead_agent_name, team_name),
                    agentType=lead_agent_type,
                    color=lead_color,
                    joinedAt=now_ms,
                )
            ],
        )
        return await TeamConfigStore.write(config)

    @staticmethod
    async def upsert_member(
            *,
            team_name: str,
            agent_name: str,
            agent_type: str,
            color: Optional[str] = None,
    ) -> TeamConfig:
        path = TeamConfigStore.team_config_path(team_name)
        async with await Lock.write(str(path)):
            config = await TeamConfigStore._read_path_unlocked(path)
            if config is None:
                raise FileNotFoundError(f"Team config not found: {team_name}")

            member_id = TeamConfigStore.agent_id(agent_name, team_name)
            for index, member in enumerate(config.members):
                if member.name == agent_name or member.agentId == member_id:
                    config.members[index] = member.model_copy(
                        update={"agentType": agent_type, "color": color}
                    )
                    return await TeamConfigStore._write_path_unlocked(path, config)

            config.members.append(
                TeamMember(
                    name=agent_name,
                    agentId=member_id,
                    agentType=agent_type,
                    color=color,
                    joinedAt=int(datetime.now(timezone.utc).timestamp() * 1000),
                )
            )
            return await TeamConfigStore._write_path_unlocked(path, config)

    @staticmethod
    async def remove_member(team_name: str, agent_name: str) -> TeamConfig | None:
        path = TeamConfigStore.team_config_path(team_name)
        async with await Lock.write(str(path)):
            config = await TeamConfigStore._read_path_unlocked(path)
            if config is None:
                return None

            next_members = [member for member in config.members if member.name != agent_name]
            if len(next_members) == len(config.members):
                return config

            config.members = next_members
            return await TeamConfigStore._write_path_unlocked(path, config)

    @staticmethod
    def delete_team_dir(team_name: str) -> None:
        path = TeamConfigStore.team_dir(team_name)
        if path.exists():
            shutil.rmtree(path)

    @staticmethod
    def delete_team_tasks_dir(team_name: str) -> None:
        path = TeamConfigStore.team_tasks_dir(team_name)
        if path.exists():
            shutil.rmtree(path)
