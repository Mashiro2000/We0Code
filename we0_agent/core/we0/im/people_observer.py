from __future__ import annotations

import json
import re
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.models import IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.storage.people_storage import PeopleStorage


class PeopleObservationRequest(BaseModel):
    project_dir: str
    profile_name: str
    channel_kind: Literal["private", "group"]
    sender_id: str
    sender_name: str | None = None
    sender_username: str | None = None
    text: str = ""
    attachment_count: int = 0
    recent_self_messages: tuple[str, ...] = ()
    existing_observations: list[str] = Field(default_factory=list)


class PeopleObservationDecision(BaseModel):
    action: Literal["skip", "append"] = "skip"
    fact: str | None = None


class PeopleObservationResult(BaseModel):
    action: Literal["skip", "append"] = "skip"
    fact: str | None = None
    reason: str = "skip"
    appended: bool = False


class PeopleObservationService:
    _JSON_OBJECT_RE = re.compile(r"\{[\s\S]*\}")
    _TRIVIAL_ACK_RE = re.compile(
        r"^(?:ok|okay|k|kk|嗯+|哦+|噢+|好+|收到|1|6|66+|666+|nb|nice|哈哈+|hhh+|lol+|😂+|🤣+|😭+|👌+|👍+|牛逼|厉害)$",
        re.IGNORECASE,
    )
    _SYMBOL_ONLY_RE = re.compile(r"^[\W_]+$", re.UNICODE)

    async def observe_message(
            self,
            *,
            project_dir: str,
            profile_name: str,
            channel_kind: Literal["private", "group"],
            message: IMInboundMessage,
            recent_self_messages: tuple[str, ...] = (),
    ) -> PeopleObservationResult:
        skip_reason = self._skip_reason(message)
        if skip_reason is not None:
            return PeopleObservationResult(reason=skip_reason)

        profile = await PeopleStorage.read(profile_name)
        existing_observations = []
        if profile is not None:
            existing_observations = PeopleStorage.as_document(profile).observations()[-6:]

        request = PeopleObservationRequest(
            project_dir=project_dir,
            profile_name=profile_name,
            channel_kind=channel_kind,
            sender_id=message.sender_id,
            sender_name=message.sender_name,
            sender_username=str(message.metadata.get("telegram_sender_username") or "").strip() or None,
            text=self._normalize_text(message.text),
            attachment_count=len(message.attachments),
            recent_self_messages=self._normalize_recent_self_messages(recent_self_messages),
            existing_observations=existing_observations,
        )

        decision = await self._decide(request)
        normalized_fact = self._normalize_fact(decision.fact)
        if decision.action != "append" or not normalized_fact:
            return PeopleObservationResult(reason="model_skip")

        if self._is_duplicate_observation(normalized_fact, existing_observations):
            return PeopleObservationResult(
                action="skip",
                fact=normalized_fact,
                reason="duplicate",
            )

        appended = await PeopleStorage.append_fact(profile_name, normalized_fact)
        if appended:
            logger.info(
                "[PeopleObserver] appended {} fact for {}: {}",
                channel_kind,
                profile_name,
                normalized_fact,
            )
            return PeopleObservationResult(
                action="append",
                fact=normalized_fact,
                reason="append_success",
                appended=True,
            )
        return PeopleObservationResult(
            action="skip",
            fact=normalized_fact,
            reason="append_duplicate",
            appended=False,
        )

    async def _decide(self, request: PeopleObservationRequest) -> PeopleObservationDecision:
        try:
            provider_id, model_id = model_card_manager.get_tier_model_ids(
                "fast",
                project_root=request.project_dir,
            )
        except Exception:
            return PeopleObservationDecision()

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.people_observer_system_prompt()],
                messages=[{"role": "user", "content": self._user_prompt(request)}],
                temperature=0.0,
                max_tokens=120,
            ))
        except Exception as exc:
            logger.debug("[PeopleObserver] observation model failed for {}: {}", request.profile_name, exc)
            return PeopleObservationDecision()

        parsed = self._parse_decision(raw)
        if parsed is None:
            return PeopleObservationDecision()
        return parsed

    @classmethod
    def _system_prompt(cls) -> str:
        return We0IMRuntimePrompts.people_observer_system_prompt()

    @classmethod
    def _user_prompt(cls, request: PeopleObservationRequest) -> str:
        channel_note = (
            "This is a private 1:1 chat, so direct self-disclosure is common."
            if request.channel_kind == "private"
            else "This is a group chat, so infer only from what this sender themselves said or clearly revealed."
        )
        existing = "\n".join(f"- {line}" for line in request.existing_observations) or "- none"
        recent_self = (
            "\n".join(f"- {line}" for line in request.recent_self_messages)
            or "- none"
        )
        message_text = request.text or "[no text]"
        return We0IMRuntimePrompts.people_observer_user_prompt(
            request=request,
            channel_note=channel_note,
            existing=existing,
            recent_self=recent_self,
            message_text=message_text,
        )

    @classmethod
    def _parse_decision(cls, raw: str) -> PeopleObservationDecision | None:
        text = raw.strip()
        if not text or text.upper().startswith("SKIP"):
            return PeopleObservationDecision()
        match = cls._JSON_OBJECT_RE.search(text)
        if match is None:
            return None
        try:
            payload = json.loads(match.group())
        except (json.JSONDecodeError, ValueError):
            return None
        try:
            return PeopleObservationDecision.model_validate(payload)
        except Exception:
            return None

    @classmethod
    def _skip_reason(cls, message: IMInboundMessage) -> str | None:
        update_type = str(message.metadata.get("telegram_update_type") or "").strip().lower()
        if update_type == "callback_query":
            return "callback_query"
        if update_type == "message_reaction":
            return "message_reaction"
        if bool(message.metadata.get("telegram_sender_is_bot")):
            return "bot_sender"
        if str(message.metadata.get("telegram_command_name") or "").strip():
            return "command"

        normalized_text = cls._normalize_text(message.text)
        if not normalized_text:
            if message.attachments:
                return "attachment_only"
            return "empty"
        if cls._TRIVIAL_ACK_RE.fullmatch(normalized_text):
            return "trivial"
        if cls._SYMBOL_ONLY_RE.fullmatch(normalized_text):
            return "trivial"
        return None

    @staticmethod
    def _normalize_text(text: str | None) -> str:
        return " ".join((text or "").split()).strip()

    @staticmethod
    def _normalize_fact(fact: str | None) -> str:
        normalized = " ".join((fact or "").split()).strip().strip('"').strip("'").strip()
        if normalized.startswith("- "):
            normalized = normalized[2:].strip()
        return normalized

    @classmethod
    def _normalize_recent_self_messages(cls, messages: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        seen: set[str] = set()
        for message in messages:
            candidate = cls._normalize_text(message)
            if not candidate:
                continue
            lowered = candidate.casefold()
            if lowered in seen:
                continue
            seen.add(lowered)
            normalized.append(candidate)
        return tuple(normalized[-4:])

    @staticmethod
    def _is_duplicate_observation(fact: str, observations: list[str]) -> bool:
        wanted = fact.casefold()
        return any(" ".join(item.split()).strip().casefold() == wanted for item in observations)
