from __future__ import annotations

import json
import re

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage


class TelegramGroupRuleCaptureRequest(BaseModel):
    model_config = ConfigDict()

    project_dir: str
    chat_id: str
    user_text: str
    assistant_text: str
    existing_rules: list[str] = Field(default_factory=list)


class TelegramGroupRuleCaptureDecision(BaseModel):
    model_config = ConfigDict()

    action: str = "skip"
    rule: str | None = None


class TelegramGroupRuleCaptureResult(BaseModel):
    model_config = ConfigDict()

    action: str = "skip"
    rule: str | None = None
    reason: str = "skip"
    appended: bool = False


class TelegramGroupRuleCaptureService:
    _JSON_OBJECT_RE = re.compile(r"\{[\s\S]*\}")
    _RULE_REQUEST_RE = re.compile(
        r"记住|规则|规矩|约定|以后|下次|今后|在这个群|这个群里|别再|不要|请别|请不要|"
        r"必须|只能|统一|记得|麻烦你|rule|rules|convention|from now on|next time|"
        r"please\s+don't|do\s+not|always|never|in this group",
        re.IGNORECASE,
    )
    _AGREEMENT_RE = re.compile(
        r"^(?:"
        r"ok(?:ay)?|sure|got it|will do|noted|understood|deal|"
        r"好的?(?:呀|啦|哦)?|行(?:的|吧|呀)?|收到(?:了)?|明白了|知道了|记住了|"
        r"没问题|会的|会注意|我会|"
        r"好(?:呀|的)?(?:[,， ]+(?:我)?记住了|[,， ]+我会|[,， ]+按这个来|[,， ]+照这个来)?|"
        r"按这个来|照这个来"
        r")(?:[.!。！~～ ]|$)",
        re.IGNORECASE,
    )

    async def capture_turn(
            self,
            *,
            project_dir: str,
            chat_id: str,
            user_text: str,
            assistant_text: str,
    ) -> TelegramGroupRuleCaptureResult:
        normalized_user_text = self._normalize_text(user_text)
        normalized_assistant_text = self._normalize_text(assistant_text)
        if not normalized_user_text or not normalized_assistant_text:
            return TelegramGroupRuleCaptureResult(reason="empty")
        if not self._looks_like_candidate(
                user_text=normalized_user_text,
                assistant_text=normalized_assistant_text,
        ):
            return TelegramGroupRuleCaptureResult(reason="not_candidate")

        document = await GroupRulesStorage.read(chat_id)
        request = TelegramGroupRuleCaptureRequest(
            project_dir=project_dir,
            chat_id=chat_id,
            user_text=normalized_user_text,
            assistant_text=normalized_assistant_text,
            existing_rules=document.rules,
        )
        decision = await self._decide(request)
        normalized_rule = self._normalize_text(decision.rule)
        if decision.action != "append" or not normalized_rule:
            return TelegramGroupRuleCaptureResult(reason="model_skip")

        appended = await GroupRulesStorage.add(chat_id, normalized_rule)
        reason = "append_success" if appended else "duplicate"
        if appended:
            logger.info("[GroupRuleCapture] appended rule for {}: {}", chat_id, normalized_rule)
        return TelegramGroupRuleCaptureResult(
            action="append" if appended else "skip",
            rule=normalized_rule,
            reason=reason,
            appended=appended,
        )

    async def _decide(
            self,
            request: TelegramGroupRuleCaptureRequest,
    ) -> TelegramGroupRuleCaptureDecision:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids(
                "fast",
                project_root=request.project_dir,
            )
        except Exception:
            return TelegramGroupRuleCaptureDecision()

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.group_rule_capture_system_prompt()],
                messages=[{"role": "user", "content": self._user_prompt(request)}],
                temperature=0.0,
                max_tokens=120,
            ))
        except Exception as exc:
            logger.debug("[GroupRuleCapture] completion failed for {}: {}", request.chat_id, exc)
            return TelegramGroupRuleCaptureDecision()

        parsed = self._parse_decision(raw)
        if parsed is None:
            return TelegramGroupRuleCaptureDecision()
        return parsed

    @classmethod
    def _looks_like_candidate(
            cls,
            *,
            user_text: str,
            assistant_text: str,
    ) -> bool:
        if len(user_text) > 400 or len(assistant_text) > 160:
            return False
        if not cls._RULE_REQUEST_RE.search(user_text):
            return False
        return bool(cls._AGREEMENT_RE.search(assistant_text))

    @staticmethod
    def _system_prompt() -> str:
        return We0IMRuntimePrompts.group_rule_capture_system_prompt()

    @classmethod
    def _user_prompt(cls, request: TelegramGroupRuleCaptureRequest) -> str:
        existing_rules = "\n".join(f"- {rule}" for rule in request.existing_rules) or "- none"
        return We0IMRuntimePrompts.group_rule_capture_user_prompt(
            request=request,
            existing_rules=existing_rules,
        )

    @classmethod
    def _parse_decision(cls, raw: str) -> TelegramGroupRuleCaptureDecision | None:
        text = raw.strip()
        if not text or text.upper().startswith("SKIP"):
            return TelegramGroupRuleCaptureDecision()
        match = cls._JSON_OBJECT_RE.search(text)
        if match is None:
            return None
        try:
            payload = json.loads(match.group())
        except (json.JSONDecodeError, ValueError):
            return None
        try:
            return TelegramGroupRuleCaptureDecision.model_validate(payload)
        except Exception:
            return None

    @staticmethod
    def _normalize_text(text: str | None) -> str:
        normalized = " ".join((text or "").split()).strip().strip('"').strip("'").strip()
        if normalized.startswith("- "):
            normalized = normalized[2:].strip()
        return normalized
