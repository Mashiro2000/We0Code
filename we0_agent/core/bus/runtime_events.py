from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeClosedPayload,
    AgentRuntimeModeChangedPayload,
    AgentRuntimeSpawnedPayload,
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.core.bus.bus import Bus, BusEventDef, BusEvents


class TeamMessageInspection(BaseModel):
    structured: bool = False
    message_type: str | None = None


class RuntimeEventPublisher:
    @staticmethod
    async def publish_or_emit(def_: BusEventDef[Any], payload: Any) -> None:
        try:
            await Bus.publish(def_, payload)
        except LookupError:
            Bus.emit(def_, payload)

    @staticmethod
    def inspect_team_message(text: str) -> TeamMessageInspection:
        try:
            payload = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            return TeamMessageInspection()

        if not isinstance(payload, dict):
            return TeamMessageInspection()

        message_type = payload.get("type")
        if not isinstance(message_type, str) or not message_type.strip():
            return TeamMessageInspection(structured=True)
        return TeamMessageInspection(
            structured=True,
            message_type=message_type.strip(),
        )

    @staticmethod
    async def publish_agent_runtime_spawned(payload: AgentRuntimeSpawnedPayload) -> None:
        await RuntimeEventPublisher.publish_or_emit(BusEvents.AgentRuntimeSpawned, payload)

    @staticmethod
    async def publish_agent_runtime_closed(payload: AgentRuntimeClosedPayload) -> None:
        await RuntimeEventPublisher.publish_or_emit(BusEvents.AgentRuntimeClosed, payload)

    @staticmethod
    async def publish_agent_runtime_mode_changed(payload: AgentRuntimeModeChangedPayload) -> None:
        await RuntimeEventPublisher.publish_or_emit(BusEvents.AgentRuntimeModeChanged, payload)

    @staticmethod
    async def publish_team_message_sent(payload: TeamMessageSentPayload) -> None:
        await RuntimeEventPublisher.publish_or_emit(BusEvents.TeamMessageSent, payload)

    @staticmethod
    async def publish_team_message_received(payload: TeamMessageReceivedPayload) -> None:
        await RuntimeEventPublisher.publish_or_emit(BusEvents.TeamMessageReceived, payload)
