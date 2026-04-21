from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Iterator, Optional, TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from we0_agent.common.domain.entities.runtime_context import (
    RuntimeExecutionContext,
    RuntimeLabel,
    RuntimeLane,
)
from we0_agent.core.team.teammate_manager import teammate_manager

if TYPE_CHECKING:
    from we0_agent.core.storage.schema import SessionRow


class RuntimeGateCode(StrEnum):
    SIDE_RUNTIME = "side_runtime"
    CHILD_SESSION = "child_session"
    TEAMMATE_SESSION = "teammate_session"
    INCOGNITO_SESSION = "incognito_session"


class RuntimeGateDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: RuntimeGateCode
    message: str


class SessionRuntimeTraits(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str
    is_root_session: bool = True
    is_child_session: bool = False
    is_team_session: bool = False
    is_teammate_session: bool = False
    is_incognito_session: bool = False


class RuntimeLaneRegistry:
    _DEFAULT = RuntimeExecutionContext()
    _CURRENT: ContextVar[RuntimeExecutionContext] = ContextVar(
        "runtime_execution_context",
        default=_DEFAULT,
    )
    _BY_LABEL: dict[RuntimeLabel, RuntimeLane] = {
        RuntimeLabel.MAIN_LOOP: RuntimeLane.MAIN,
        RuntimeLabel.SUBAGENT: RuntimeLane.SIDE_AGENT,
        RuntimeLabel.TEAMMATE: RuntimeLane.SIDE_AGENT,
        RuntimeLabel.EXTRACT_MEMORY: RuntimeLane.SIDE_AGENT,
        RuntimeLabel.DREAM: RuntimeLane.SIDE_AGENT,
        RuntimeLabel.COMPACTION: RuntimeLane.SIDE_LLM,
        RuntimeLabel.PROMPT_SUGGESTION: RuntimeLane.SIDE_LLM,
        RuntimeLabel.BTW: RuntimeLane.SIDE_LLM,
        RuntimeLabel.TITLE: RuntimeLane.SIDE_LLM,
        RuntimeLabel.IM_TOOL_SELECTION: RuntimeLane.SIDE_LLM,
        RuntimeLabel.IM_SKILL_SELECTION: RuntimeLane.SIDE_LLM,
        RuntimeLabel.MEMORY_EXTRACTION: RuntimeLane.SIDE_LLM,
        RuntimeLabel.MEMORY_CLEANUP: RuntimeLane.SIDE_LLM,
        RuntimeLabel.URL_ANALYZER: RuntimeLane.SIDE_LLM,
    }

    @staticmethod
    def current() -> RuntimeExecutionContext:
        return RuntimeLaneRegistry._CURRENT.get()

    @staticmethod
    def resolve(context: Optional[RuntimeExecutionContext]) -> RuntimeExecutionContext:
        return context or RuntimeLaneRegistry.current()

    @staticmethod
    def for_label(label: RuntimeLabel) -> RuntimeExecutionContext:
        return RuntimeExecutionContext(
            lane=RuntimeLaneRegistry._BY_LABEL[label],
            label=label,
        )

    @staticmethod
    def is_main() -> bool:
        return RuntimeLaneRegistry.current().lane == RuntimeLane.MAIN

    @staticmethod
    @contextmanager
    def enter(
            context: Optional[RuntimeExecutionContext] = None,
            *,
            label: Optional[RuntimeLabel] = None,
    ) -> Iterator[RuntimeExecutionContext]:
        target = (
            context
            or (RuntimeLaneRegistry.for_label(label) if label is not None else None)
            or RuntimeLaneRegistry.current()
        )
        token = RuntimeLaneRegistry._CURRENT.set(target)
        try:
            yield target
        finally:
            RuntimeLaneRegistry._CURRENT.reset(token)


class SessionRuntimeTraitsResolver:
    @staticmethod
    def _row_parent_id(session_row: object | None) -> str:
        if session_row is None:
            return ""
        # Test shims sometimes use SimpleNamespace instead of SessionRow.
        return str(getattr(session_row, "parent_id", "") or "").strip()

    @staticmethod
    def _row_is_incognito(session_row: object | None) -> bool:
        if session_row is None:
            return False
        # Test shims sometimes use SimpleNamespace instead of SessionRow.
        return bool(getattr(session_row, "is_incognito", False))

    @staticmethod
    async def resolve(
            session_id: str,
            *,
            session_row: Optional["SessionRow"] = None,
    ) -> SessionRuntimeTraits:
        is_teammate_session = teammate_manager.get_teammate(session_id) is not None
        is_team_session = teammate_manager.get_by_session(session_id) is not None
        row = session_row
        if row is None:
            try:
                from we0_agent.core.session.session import Session

                row = await Session.get(session_id)
            except Exception:
                row = None

        is_child_session = bool(SessionRuntimeTraitsResolver._row_parent_id(row))
        return SessionRuntimeTraits(
            session_id=session_id,
            is_root_session=not is_child_session,
            is_child_session=is_child_session,
            is_team_session=is_team_session,
            is_teammate_session=is_teammate_session,
            is_incognito_session=SessionRuntimeTraitsResolver._row_is_incognito(row),
        )


class RuntimeGate:
    @staticmethod
    async def main_agent_only_decision(
            session_id: str,
            *,
            action: str,
            session_row: Optional["SessionRow"] = None,
    ) -> Optional[RuntimeGateDecision]:
        execution = RuntimeLaneRegistry.current()
        if execution.lane != RuntimeLane.MAIN:
            return RuntimeGateDecision(
                code=RuntimeGateCode.SIDE_RUNTIME,
                message=(
                    f"{action} is only available to the main agent runtime. "
                    f"Current runtime: {execution.label}."
                ),
            )
        if teammate_manager.get_teammate(session_id) is not None:
            return RuntimeGateDecision(
                code=RuntimeGateCode.TEAMMATE_SESSION,
                message=f"{action} is not available in teammate sessions.",
            )

        traits = await SessionRuntimeTraitsResolver.resolve(
            session_id,
            session_row=session_row,
        )
        if traits.is_child_session:
            return RuntimeGateDecision(
                code=RuntimeGateCode.CHILD_SESSION,
                message=f"{action} is not available in child sessions.",
            )
        return None

    @staticmethod
    async def auto_memory_decision(
            session_id: str,
            *,
            session_row: Optional["SessionRow"] = None,
    ) -> Optional[RuntimeGateDecision]:
        base = await RuntimeGate.main_agent_only_decision(
            session_id,
            action="Auto-memory",
            session_row=session_row,
        )
        if base is not None:
            return base

        traits = await SessionRuntimeTraitsResolver.resolve(
            session_id,
            session_row=session_row,
        )
        if traits.is_incognito_session:
            return RuntimeGateDecision(
                code=RuntimeGateCode.INCOGNITO_SESSION,
                message="Auto-memory is not available in incognito sessions.",
            )
        return None
