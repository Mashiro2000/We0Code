from __future__ import annotations

import re


class ExplicitWakeRequestService:
    """Detect direct human wake-up requests for fatigue state sync."""

    _WAKE_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"^\s*(?:we0[\s,:，]*)?(?:wake(?:\s+up)?|please\s+wake(?:\s+up)?|wake\s+up\s+please)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^\s*(?:we0[\s,:，]*)?(?:醒醒(?:呀|啦|吧)?|快醒醒|起床(?:了|吧)?|别睡了)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
    )

    @classmethod
    def is_explicit_wake_request(cls, text: str) -> bool:
        normalized = " ".join((text or "").split()).strip()
        if not normalized:
            return False
        return any(pattern.fullmatch(normalized) for pattern in cls._WAKE_PATTERNS)
