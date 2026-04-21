from __future__ import annotations

import re


class ExplicitSleepRequestService:
    """Detect direct human sleep requests for fatigue state sync."""

    _PRIVATE_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"^\s*(?:we0[\s,:，]*)?(?:sleep|go\s+to\s+sleep|please\s+sleep|sleep\s+please)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^\s*(?:we0[\s,:，]*)?(?:去睡觉|快睡觉|该睡了|去睡吧|睡吧|睡觉吧|你该睡了)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
    )
    _GROUP_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"^\s*we0[\s,:，]*(?:sleep|go\s+to\s+sleep)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"^\s*we0[\s,:，]*(?:去睡觉|快睡觉|该睡了|去睡吧|睡吧|睡觉吧)\s*[!！。,.~…]*\s*$",
            re.IGNORECASE,
        ),
    )

    @classmethod
    def is_explicit_sleep_request(
            cls,
            text: str,
            *,
            is_group_message: bool,
    ) -> bool:
        normalized = " ".join((text or "").split()).strip()
        if not normalized:
            return False
        patterns = cls._GROUP_PATTERNS if is_group_message else cls._PRIVATE_PATTERNS
        return any(pattern.fullmatch(normalized) for pattern in patterns)
