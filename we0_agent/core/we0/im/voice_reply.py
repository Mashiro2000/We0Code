from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.models import IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver

TelegramVoiceReplyAutoMode = Literal["off", "inbound", "smart", "always"]


class TelegramVoiceReplyDecision(BaseModel):
    model_config = ConfigDict()

    should_send_voice: bool = False
    used_smart_classifier: bool = False


class TelegramVoiceReplyDecisionService:
    _CLASSIFIER_MAX_TOKENS = 24
    _EMOJI_ONLY_RE = re.compile(
        r"^[\s\u200d\ufe0f\U0001F300-\U0001FAFF\U00002700-\U000027BF\U00002600-\U000026FF]+$"
    )

    @classmethod
    def is_voice_input(cls, inbound: IMInboundMessage) -> bool:
        if str(inbound.metadata.get("telegram_voice_transcription") or "").strip():
            return True
        raw_update = inbound.metadata.get("raw_update")
        if not isinstance(raw_update, dict):
            return False
        message = raw_update.get("message")
        if not isinstance(message, dict):
            return False
        return isinstance(message.get("voice"), dict)

    @classmethod
    def should_send_voice_reply(
        cls,
        *,
        auto_mode: TelegramVoiceReplyAutoMode,
        is_voice_input: bool,
    ) -> Literal[False, True, "smart"]:
        if auto_mode == "always":
            return True
        if auto_mode == "off":
            return False
        if auto_mode == "smart":
            return "smart"
        return bool(is_voice_input)

    @classmethod
    def is_speakable(cls, text: str) -> bool:
        normalized = str(text or "").strip()
        if not normalized or len(normalized) <= 2:
            return False
        return cls._EMOJI_ONLY_RE.fullmatch(normalized) is None

    @classmethod
    async def decide(
        cls,
        *,
        auto_mode: TelegramVoiceReplyAutoMode,
        inbound: IMInboundMessage,
        response_text: str,
        recent_context: tuple[str, ...] = (),
    ) -> TelegramVoiceReplyDecision:
        is_voice_input = cls.is_voice_input(inbound)
        mode = cls.should_send_voice_reply(
            auto_mode=auto_mode,
            is_voice_input=is_voice_input,
        )
        if mode is False:
            return TelegramVoiceReplyDecision()
        if mode is True:
            return TelegramVoiceReplyDecision(should_send_voice=True)
        return await cls._decide_smart(
            inbound=inbound,
            response_text=response_text,
            is_voice_input=is_voice_input,
            recent_context=recent_context,
        )

    @classmethod
    async def _decide_smart(
        cls,
        *,
        inbound: IMInboundMessage,
        response_text: str,
        is_voice_input: bool,
        recent_context: tuple[str, ...],
    ) -> TelegramVoiceReplyDecision:
        if is_voice_input:
            return TelegramVoiceReplyDecision(
                should_send_voice=True,
                used_smart_classifier=True,
            )
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return TelegramVoiceReplyDecision(should_send_voice=False, used_smart_classifier=True)

        chat_kind = "Group chat" if str(inbound.conversation.chat_id).startswith("-") else "Private chat"
        prompt = (
            f"{chat_kind}. User sent text.\n"
            + (f"Recent context:\n{'\n'.join(recent_context)}\n\n" if recent_context else "")
            + f'We0\'s reply: "{response_text[:200]}"\n\nVOICE or TEXT?'
        )
        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.telegram_voice_reply_system_prompt()],
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=cls._CLASSIFIER_MAX_TOKENS,
            ))
        except Exception:
            return TelegramVoiceReplyDecision(
                should_send_voice=False,
                used_smart_classifier=True,
            )
        return TelegramVoiceReplyDecision(
            should_send_voice=raw.strip().upper().startswith("VOICE"),
            used_smart_classifier=True,
        )
