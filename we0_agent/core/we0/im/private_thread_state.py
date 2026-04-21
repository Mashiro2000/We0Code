from __future__ import annotations

import re
from typing import Sequence

from we0_agent.core.we0.storage.chat_log_storage import ChatLogEntry


class PrivateThreadStateAnalyzer:
    _WE0_COMMITMENT_RE = re.compile(
        r"\b(?:i(?:'|’)ll|i will|let me|i can|i'm going to|i am going to|i'll check|i'll look|"
        r"i'll send|i'll reply|i'll get back|i'll handle|i'll do it)\b|"
        r"我(?:去|来)(?:查|看|处理|跟进|弄|做)|"
        r"我(?:晚点|等会|待会|一会|回头)(?:发你|给你|回复你|处理)|"
        r"我(?:帮你|给你)(?:查|看|问|弄)|"
        r"我(?:马上|现在就)(?:去|来|处理|发你|回复你)",
        re.IGNORECASE,
    )
    _WE0_CLOSURE_RE = re.compile(
        r"\b(?:sent|replied|handled|done|fixed|finished|checked|looked|updated)\b|"
        r"已经(?:发你|回复你|处理了|弄好了|看完了|搞定了)|"
        r"(?:发你了|回复你了|处理好了|弄好了|看完了|搞定了|做好了|修好了)",
        re.IGNORECASE,
    )
    _PENDING_ASK_RE = re.compile(
        r"\?$|？$|"
        r"\b(?:can you|could you|will you|did you|any update|when|what about|remind me|tell me|send me|show me|check|look at)\b|"
        r"(?:吗|呢|什么时候|咋样了|怎么样了|进展呢|看了吗|弄好没|提醒我|告诉我|发我|给我|帮我看看|帮我查一下|看一下|看下)",
        re.IGNORECASE,
    )

    @classmethod
    def latest_open_commitment(
            cls,
            history: Sequence[ChatLogEntry],
    ) -> ChatLogEntry | None:
        latest_commitment_index: int | None = None
        for index in range(len(history) - 1, -1, -1):
            entry = history[index]
            if not cls._is_we0(entry):
                continue
            if cls._WE0_CLOSURE_RE.search(entry.text):
                return None
            if cls._WE0_COMMITMENT_RE.search(entry.text):
                latest_commitment_index = index
                break
        if latest_commitment_index is None:
            return None
        for later_entry in history[latest_commitment_index + 1:]:
            if cls._is_we0(later_entry) and cls._WE0_CLOSURE_RE.search(later_entry.text):
                return None
        return history[latest_commitment_index]

    @classmethod
    def latest_pending_ask(
            cls,
            history: Sequence[ChatLogEntry],
    ) -> ChatLogEntry | None:
        if not history:
            return None
        last_entry = history[-1]
        if cls._is_we0(last_entry):
            return None
        if not cls._PENDING_ASK_RE.search(last_entry.text.strip()):
            return None
        return last_entry

    @classmethod
    def latest_outstanding_ask(
            cls,
            history: Sequence[ChatLogEntry],
    ) -> ChatLogEntry | None:
        candidate_index: int | None = None
        for index in range(len(history) - 1, -1, -1):
            entry = history[index]
            if cls._is_we0(entry):
                continue
            if not cls._PENDING_ASK_RE.search(entry.text.strip()):
                continue
            candidate_index = index
            break
        if candidate_index is None:
            return None
        for later_entry in history[candidate_index + 1:]:
            if cls._is_we0(later_entry) and cls._WE0_CLOSURE_RE.search(later_entry.text):
                return None
        return history[candidate_index]

    @staticmethod
    def _is_we0(entry: ChatLogEntry) -> bool:
        return entry.sender_name == "We0"
