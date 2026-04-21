from __future__ import annotations

import asyncio
import re
from weakref import WeakKeyDictionary

from pydantic import BaseModel

from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts


class OwnerOnboardingReplyUpdate(BaseModel):
    preferred_name: str | None = None
    language: str | None = None
    onboarding_complete: bool = True


class OwnerProfileUpdateRegistry:
    _updated_sessions_by_loop: WeakKeyDictionary[
        asyncio.AbstractEventLoop,
        set[str],
    ] = WeakKeyDictionary()

    @classmethod
    def mark_updated(cls, session_id: str) -> None:
        normalized = str(session_id or "").strip()
        if not normalized:
            return
        cls._state().add(normalized)

    @classmethod
    def consume_updated(cls, session_id: str) -> bool:
        normalized = str(session_id or "").strip()
        if not normalized:
            return False
        state = cls._state()
        if normalized not in state:
            return False
        state.remove(normalized)
        return True

    @classmethod
    def clear(cls) -> None:
        cls._updated_sessions_by_loop.clear()

    @classmethod
    def _state(cls) -> set[str]:
        loop = asyncio.get_running_loop()
        return cls._updated_sessions_by_loop.setdefault(loop, set())


class OwnerOnboardingReplyInspector:
    _ASSISTANT_CUE_RE = re.compile(
        r"怎么称呼|叫什么|preferred language|哪种语言|用中文|english|语言跟你说|先认识一下",
        re.IGNORECASE,
    )
    _VOICE_TRANSCRIPTION_PREFIX_RE = re.compile(
        r"^\[Voice message transcription\]\s*",
        re.IGNORECASE,
    )
    _PRIORITY_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"(?:叫我|喊我|称呼我|可以叫我|就叫我|以后叫我|直接叫我)\s*[\"“”']?([^\s，。！？,.!?\"“”']{1,24})"),
        re.compile(r"\bcall me\s+([A-Za-z][A-Za-z0-9_\- ]{0,31})", re.IGNORECASE),
    )
    _FALLBACK_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"(?:我叫|我是)\s*([^\s，。！？,.!?]{1,24})"),
        re.compile(r"\bmy name is\s+([A-Za-z][A-Za-z0-9_\- ]{0,31})", re.IGNORECASE),
        re.compile(r"\bi am\s+([A-Za-z][A-Za-z0-9_\- ]{0,31})", re.IGNORECASE),
        re.compile(r"\bi'm\s+([A-Za-z][A-Za-z0-9_\- ]{0,31})", re.IGNORECASE),
    )
    _LANGUAGE_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
        ("中文", (
            re.compile(r"中文"),
            re.compile(r"汉语"),
            re.compile(r"\bchinese\b", re.IGNORECASE),
        )),
        ("English", (
            re.compile(r"英语"),
            re.compile(r"英文"),
            re.compile(r"\benglish\b", re.IGNORECASE),
        )),
        ("日本語", (
            re.compile(r"日语"),
            re.compile(r"日文"),
            re.compile(r"日本語"),
            re.compile(r"\bjapanese\b", re.IGNORECASE),
        )),
    )
    _FILLER_ONLY_RE = re.compile(
        r"^(?:就好|就行|都行|都可以|可以|好的|好呀|好哦|吧|呀|啦|哦|呢)+$",
        re.IGNORECASE,
    )

    @classmethod
    def last_assistant_requested_onboarding(cls, messages: list[MessageWithParts]) -> bool:
        for message in reversed(messages):
            if isinstance(message.info, AssistantMessage):
                return cls.assistant_text_requested_onboarding(cls._assistant_text(message))
            if isinstance(message.info, UserMessage):
                return False
        return False

    @classmethod
    def assistant_text_requested_onboarding(cls, text: str) -> bool:
        return bool(cls._ASSISTANT_CUE_RE.search(str(text or "")))

    @classmethod
    def parse_reply(cls, text: str) -> OwnerOnboardingReplyUpdate:
        normalized = cls._normalize_text(text)
        language = cls._extract_language(normalized)
        preferred_name = cls._extract_name(normalized, language=language)
        return OwnerOnboardingReplyUpdate(
            preferred_name=preferred_name,
            language=language,
            onboarding_complete=True,
        )

    @classmethod
    def _assistant_text(cls, message: MessageWithParts) -> str:
        parts: list[str] = []
        for part in message.parts:
            if isinstance(part, TextPart):
                normalized = str(part.text or "").strip()
                if normalized:
                    parts.append(normalized)
        return "\n".join(parts)

    @classmethod
    def _normalize_text(cls, text: str) -> str:
        normalized = cls._VOICE_TRANSCRIPTION_PREFIX_RE.sub("", str(text or "").strip())
        normalized = normalized.replace("\u3000", " ")
        return " ".join(normalized.split()).strip()

    @classmethod
    def _extract_language(cls, text: str) -> str | None:
        for canonical, patterns in cls._LANGUAGE_PATTERNS:
            if any(pattern.search(text) for pattern in patterns):
                return canonical
        return None

    @classmethod
    def _extract_name(cls, text: str, *, language: str | None) -> str | None:
        for pattern in cls._PRIORITY_NAME_PATTERNS:
            if match := pattern.search(text):
                candidate = cls._normalize_name(match.group(1))
                if candidate:
                    return candidate
        for pattern in cls._FALLBACK_NAME_PATTERNS:
            if match := pattern.search(text):
                candidate = cls._normalize_name(match.group(1))
                if candidate:
                    return candidate

        remainder = text
        if language:
            remainder = cls._strip_language_keywords(remainder, language=language)
        remainder = re.sub(r"[，。！？,.!?/|]+", " ", remainder)
        remainder = re.sub(
            r"\b(?:please|thanks|thank you|use|speak|reply|call|me|in)\b",
            " ",
            remainder,
            flags=re.IGNORECASE,
        )
        remainder = " ".join(remainder.split()).strip(" '\"“”")
        if not remainder or cls._FILLER_ONLY_RE.fullmatch(remainder):
            return None
        if " " in remainder:
            return None
        return cls._normalize_name(remainder)

    @classmethod
    def _strip_language_keywords(cls, text: str, *, language: str) -> str:
        for canonical, patterns in cls._LANGUAGE_PATTERNS:
            if canonical != language:
                continue
            stripped = text
            for pattern in patterns:
                stripped = pattern.sub(" ", stripped)
            return stripped
        return text

    @staticmethod
    def _normalize_name(raw: str) -> str | None:
        normalized = str(raw or "").strip(" '\"“”。，,!?！？")
        normalized = " ".join(normalized.split())
        if not normalized:
            return None
        if len(normalized) > 24:
            return None
        return normalized
