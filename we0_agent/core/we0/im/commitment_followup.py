from __future__ import annotations

from typing import Literal

from loguru import logger
from pydantic import BaseModel

from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts


class CommitmentFollowupRequest(BaseModel):
    project_dir: str
    response_text: str
    had_tool_calls: bool = False
    user_variant: str | None = None


class CommitmentFollowupDecision(BaseModel):
    action: Literal["skip", "followup"] = "skip"
    reason: str = "skip"


class CommitmentFollowupService:
    """Post-reply commitment detection for IM turns."""

    _CLASSIFIER_MAX_TOKENS = 24
    FOLLOWUP_VARIANT = "system_commitment_followup"
    FOLLOWUP_DELAY_SECONDS = 0.8
    FOLLOWUP_INSTRUCTION = (
        "[System: You just promised to do something in your last message. "
        "Execute it NOW using your tools. Do not reply with more text about what you "
        "will do — just do it. After completing, send a brief confirmation of what you did.]"
    )

    async def decide(self, request: CommitmentFollowupRequest) -> CommitmentFollowupDecision:
        normalized_text = self._normalize_text(request.response_text)
        if request.had_tool_calls:
            return CommitmentFollowupDecision(reason="had_tool_calls")
        if request.user_variant == self.FOLLOWUP_VARIANT:
            return CommitmentFollowupDecision(reason="already_followup")
        if not normalized_text:
            return CommitmentFollowupDecision(reason="empty")

        detected = await self._detect_commitment(
            project_dir=request.project_dir,
            response_text=normalized_text,
        )
        if detected:
            return CommitmentFollowupDecision(action="followup", reason="commitment_detected")
        return CommitmentFollowupDecision(reason="no_commitment")

    async def _detect_commitment(
            self,
            *,
            project_dir: str,
            response_text: str,
    ) -> bool:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids(
                "fast",
                project_root=project_dir,
            )
        except Exception:
            return False

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                messages=[{"role": "user", "content": self._classifier_prompt(response_text)}],
                temperature=0.0,
                max_tokens=self._CLASSIFIER_MAX_TOKENS,
            ))
        except Exception as exc:
            logger.debug("[CommitmentFollowup] classifier failed: {}", exc)
            return False

        answer = raw.strip().upper()
        logger.debug(
            "[CommitmentFollowup] classifier={} text={}",
            answer,
            response_text[:80],
        )
        return answer.startswith("YES")

    @classmethod
    def _classifier_prompt(cls, response_text: str) -> str:
        excerpt = response_text[:300]
        return We0IMRuntimePrompts.commitment_followup_classifier_prompt(excerpt)

    @staticmethod
    def _normalize_text(text: str | None) -> str:
        return " ".join((text or "").split()).strip()
