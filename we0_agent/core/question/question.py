"""Question management and user interaction."""
import asyncio
from typing import Dict, List, Optional, TypedDict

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
from we0_agent.core.session.processor import ascending_id


class PendingQuestion(TypedDict):
    """待处理问题的内部状态结构"""
    payload: QuestionAskedPayload
    future: asyncio.Future[List[Answer]]


class Question:
    """Question management."""

    pending: Dict[str, PendingQuestion] = {}

    @staticmethod
    async def ask(
            session_id: str,
            questions: List[QuestionInfo],
            tool: Optional[QuestionToolRef] = None,
    ) -> List[Answer]:
        """Publish questions and wait for user answers."""

        qid = ascending_id("question")
        logger.info("Question.ask id={} count={}", qid, len(questions))

        loop = asyncio.get_running_loop()
        future: asyncio.Future[List[Answer]] = loop.create_future()

        payload = QuestionAskedPayload(
            id=qid,
            session_id=session_id,
            questions=questions,
            tool=tool,
        )
        Question.pending[qid] = PendingQuestion(payload=payload, future=future)

        await Bus.publish(BusEvents.QuestionAsked, payload)

        return await future

    @staticmethod
    async def reply(request_id: str, answers: List[Answer]) -> None:
        """User answers questions."""
        existing = Question.pending.pop(request_id, None)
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
        existing = Question.pending.pop(request_id, None)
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
        return [p["payload"] for p in Question.pending.values()]
