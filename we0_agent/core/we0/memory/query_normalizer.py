from __future__ import annotations

import re


class MemoryQueryNormalizer:
    """Normalize CJK query blocks into space-separated characters like Alma's helper."""

    _CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]")
    _CJK_BLOCK_RE = re.compile(r"([\u4e00-\u9fff\u3400-\u4dbf\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]+)")

    @classmethod
    def normalize_cjk_query(cls, value: str) -> str:
        text = str(value or "")
        if not text or cls._CJK_RE.search(text) is None:
            return text

        pieces: list[str] = []
        cursor = 0
        for match in cls._CJK_BLOCK_RE.finditer(text):
            start, end = match.span()
            if start > cursor:
                pieces.append(text[cursor:start])
            pieces.append(" ".join(match.group(0)))
            cursor = end
        if cursor < len(text):
            pieces.append(text[cursor:])
        return " ".join(piece.strip() for piece in pieces if piece.strip())
