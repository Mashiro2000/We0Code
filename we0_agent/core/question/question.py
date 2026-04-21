"""Question management and user interaction."""
import asyncio
from typing import Any, Callable, Dict, List, Optional, TypedDict

from loguru import logger

from we0_agent.common.domain.entities.question import (
    Answer,
    QuestionAskedPayload,
    QuestionInfo,
    QuestionRejectedPayload,
    QuestionRepliedPayload,
    QuestionToolRef,
)
from we0_agent.common.exceptions.exceptions import QuestionRejectedError
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.processor import ascending_id


class PendingQuestion(TypedDict):
    """待处理问题的内部状态结构"""
    payload: QuestionAskedPayload
    future: asyncio.Future[List[Answer]]


class QuestionState(TypedDict):
    """问题状态管理"""
    pending: Dict[str, PendingQuestion]


_state_getter_box: List[Optional[Callable[[], QuestionState]]] = [None]


def get_question_state() -> QuestionState:
    """返回当前 Instance 下的问题状态。"""
    if _state_getter_box[0] is None:
        def _init() -> QuestionState:
            return QuestionState(pending={})

        async def _dispose(state: QuestionState) -> None:
            for pending in list(state["pending"].values()):
                try:
                    if not pending["future"].done():
                        pending["future"].set_exception(QuestionRejectedError())
                except Exception:
                    pass
            state["pending"].clear()

        _state_getter_box[0] = Instance.state(_init, _dispose)

    return _state_getter_box[0]()


class Question:
    """Question management."""

    @staticmethod
    def _payload_metadata(session_id: str) -> dict[str, str]:
        try:
            from we0_agent.core.team.teammate_manager import teammate_manager

            teammate = teammate_manager.get_teammate(session_id)
            if teammate is None:
                return {}
            metadata = {
                "requesting_agent_name": teammate.agent_name,
                "team_name": teammate.team_name,
            }
            if teammate.color:
                metadata["requesting_agent_color"] = teammate.color
            return metadata
        except Exception:
            logger.exception("failed to enrich question metadata for {}", session_id)
            return {}

    @staticmethod
    async def ask(
            session_id: str,
            questions: List[QuestionInfo],
            tool: Optional[QuestionToolRef] = None,
            metadata: Optional[Dict[str, Any]] = None,
    ) -> List[Answer]:
        """Publish questions and wait for user answers."""

        qid = ascending_id("question")
        logger.info("Question.ask id={} count={}", qid, len(questions))
        resolved_scope = await PermissionScopeResolver.resolve(session_id)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[List[Answer]] = loop.create_future()

        payload = QuestionAskedPayload(
            id=qid,
            session_id=resolved_scope.scope_session_id or session_id,
            questions=questions,
            metadata={
                **Question._payload_metadata(session_id),
                **dict(metadata or {}),
            },
            tool=tool,
        )
        state = get_question_state()
        state["pending"][qid] = PendingQuestion(payload=payload, future=future)

        await Bus.publish(BusEvents.QuestionAsked, payload)

        return await future

    @staticmethod
    async def reply(request_id: str, answers: List[Answer]) -> None:
        """User answers questions."""
        state = get_question_state()
        existing = state["pending"].pop(request_id, None)
        if existing is None:
            logger.warning("Question.reply for unknown request id={}", request_id)
            return

        logger.info("Question.reply id={}", request_id)

        Bus.emit(BusEvents.QuestionReplied, QuestionRepliedPayload(
            session_id=existing["payload"].session_id,
            request_id=request_id,
            answers=answers,
        ))

        existing["future"].set_result(answers)

    @staticmethod
    async def reject(request_id: str) -> None:
        """User rejects answering."""
        state = get_question_state()
        existing = state["pending"].pop(request_id, None)
        if existing is None:
            logger.warning("Question.reject for unknown request id={}", request_id)
            return

        logger.info("Question.reject id={}", request_id)

        Bus.emit(BusEvents.QuestionRejected, QuestionRejectedPayload(
            session_id=existing["payload"].session_id,
            request_id=request_id,
        ))

        existing["future"].set_exception(QuestionRejectedError())

    @staticmethod
    def list_pending() -> List[QuestionAskedPayload]:
        """List all pending questions."""
        state = get_question_state()
        return [p["payload"] for p in state["pending"].values()]
