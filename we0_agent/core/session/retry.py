"""Session retry logic with backoff."""
from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Optional

from loguru import logger

from we0_agent.core.session.message import APIError, ContextOverflowError, MessageError


class SessionRetry:
    RETRY_INITIAL_DELAY = 2000           # ms
    RETRY_BACKOFF_FACTOR = 2
    RETRY_MAX_DELAY_NO_HEADERS = 30_000  # ms
    RETRY_MAX_DELAY = 2_147_483_647      # max 32-bit signed int

    @staticmethod
    async def sleep(ms: float, signal: asyncio.Event) -> None:
        """Sleep with interruption support via asyncio.Event."""
        seconds = min(ms, SessionRetry.RETRY_MAX_DELAY) / 1000
        try:
            await asyncio.wait_for(signal.wait(), timeout=seconds)
            raise asyncio.CancelledError("Aborted")
        except asyncio.TimeoutError:
            pass

    @staticmethod
    def delay(attempt: int, error: Optional[APIError] = None) -> float:
        """Calculate retry delay with exponential backoff."""
        if error and error.response_headers:
            headers = error.response_headers

            # retry-after-ms（毫秒）
            retry_after_ms = headers.get("retry-after-ms")
            if retry_after_ms is not None:
                try:
                    parsed = float(retry_after_ms)
                    if not math.isnan(parsed):
                        return parsed
                except (ValueError, TypeError):
                    pass

            # retry-after（秒 或 HTTP date）
            retry_after = headers.get("retry-after")
            if retry_after is not None:
                try:
                    parsed_seconds = float(retry_after)
                    if not math.isnan(parsed_seconds):
                        return math.ceil(parsed_seconds * 1000)
                except (ValueError, TypeError):
                    pass
                # 尝试解析 HTTP date 格式
                try:
                    import email.utils
                    parsed_date = email.utils.parsedate_to_datetime(retry_after)
                    diff = (parsed_date.timestamp() - time.time()) * 1000
                    if not math.isnan(diff) and diff > 0:
                        return math.ceil(diff)
                except Exception as e:
                    logger.error(f"{type(e).__name__}: {e}")
                    pass

            return SessionRetry.RETRY_INITIAL_DELAY * (SessionRetry.RETRY_BACKOFF_FACTOR ** (attempt - 1))
        return min(
            SessionRetry.RETRY_INITIAL_DELAY * (SessionRetry.RETRY_BACKOFF_FACTOR ** (attempt - 1)),
            SessionRetry.RETRY_MAX_DELAY_NO_HEADERS,
        )

    @staticmethod
    def retryable(error: MessageError) -> Optional[str]:
        """Determine if error is retryable and return user message."""
        if isinstance(error, ContextOverflowError):
            return None

        if isinstance(error, APIError):
            if not error.is_retryable:
                return None
            return "Provider is overloaded" if "Overloaded" in error.message else error.message
        try:
            msg = error.message
            if not isinstance(msg, str):
                return None
            parsed = json.loads(msg)
        except (ValueError, TypeError):
            return None

        try:
            if not isinstance(parsed, dict):
                return None
            code = parsed.get("code", "")
            if not isinstance(code, str):
                code = ""

            if parsed.get("type") == "error" and (parsed.get("error") or {}).get("type") == "too_many_requests":
                return "Too Many Requests"
            if "exhausted" in code or "unavailable" in code:
                return "Provider is overloaded"
            if parsed.get("type") == "error" and "rate_limit" in ((parsed.get("error") or {}).get("code") or ""):
                return "Rate Limited"
            return json.dumps(parsed)
        except Exception as error:
            logger.error(f"{type(error).__name__}: {error}")
            return None
