from __future__ import annotations

import json
import re
from http.client import responses
from typing import Optional, TypedDict, Any

from loguru import logger


class ContextOverflowClassifier:
    _PATTERNS = [
        re.compile(r"prompt is too long", re.IGNORECASE),  # Anthropic
        re.compile(r"input is too long for requested model", re.IGNORECASE),  # Amazon Bedrock
        re.compile(r"exceeds the context window", re.IGNORECASE),  # OpenAI
        re.compile(r"input token count.*exceeds the maximum", re.IGNORECASE),  # Google Gemini
        re.compile(r"maximum prompt length is \d+", re.IGNORECASE),  # xAI Grok
        re.compile(r"reduce the length of the messages", re.IGNORECASE),  # Groq
        re.compile(r"maximum context length is \d+ tokens", re.IGNORECASE),  # OpenRouter, DeepSeek
        re.compile(r"exceeds the limit of \d+", re.IGNORECASE),  # GitHub Copilot
        re.compile(r"exceeds the available context size", re.IGNORECASE),  # llama.cpp
        re.compile(r"greater than the context length", re.IGNORECASE),  # LM Studio
        re.compile(r"context window exceeds limit", re.IGNORECASE),  # MiniMax
        re.compile(r"exceeded model token limit", re.IGNORECASE),  # Kimi/Moonshot
        re.compile(r"context[_ ]length[_ ]exceeded", re.IGNORECASE),  # Generic fallback
    ]
    _MARKERS = (
        "context length exceeded",
        "maximum context length",
        "max_tokens",
        "token limit",
        "tokens exceed",
        "input is too long",
        "request too large",
        "exceeds the model",
        "reduce your prompt",
        "too many tokens",
        "content_too_large",
        "request_too_large",
        "max_context_length",
        "input_too_long",
        "string too long",
        "maximum length",
    )

    @staticmethod
    def matches(message: str) -> bool:
        if any(pattern.search(message) for pattern in ContextOverflowClassifier._PATTERNS):
            return True
        normalized = message.lower()
        if any(marker in normalized for marker in ContextOverflowClassifier._MARKERS):
            return True
        return bool(re.match(r"^4(00|13)\s*(status code)?\s*\(no body\)", message, re.IGNORECASE))


class APICallError:
    """提取 litellm 异常中的字段"""

    def __init__(
            self,
            message: str,
            status_code: Optional[int] = None,
            is_retryable: bool = False,
            response_headers: Optional[dict] = None,
            response_body: Optional[str] = None,
            url: Optional[str] = None,
    ):
        self.message = message
        self.status_code = status_code
        self.is_retryable = is_retryable
        self.response_headers = response_headers
        self.response_body = response_body
        self.url = url

    @classmethod
    def from_exception(cls, e: Exception) -> "APICallError":
        """从 litellm/httpx 异常提取字段"""

        status_code: Optional[int] = getattr(e, "status_code", None)
        response_body: Optional[str] = None
        response_headers: Optional[dict] = None
        url: Optional[str] = None
        is_retryable = False

        # litellm 的各类 APIError 子类
        resp = getattr(e, "response", None)
        if resp is not None:
            try:
                response_body = getattr(resp, "text")
            except Exception:
                pass
            try:
                response_headers = dict(getattr(resp, "headers"))
            except Exception:
                pass
            try:
                url = str(getattr(resp, "url"))
            except Exception:
                pass

        # litellm 直接暴露的字段
        if hasattr(e, "llm_provider"):
            pass
        import litellm.exceptions as _lex
        if isinstance(e, (_lex.RateLimitError, _lex.ServiceUnavailableError,
                          _lex.InternalServerError, _lex.BadGatewayError,
                          _lex.APIConnectionError)):
            is_retryable = True

        return cls(
            message=str(e),
            status_code=status_code,
            is_retryable=is_retryable,
            response_headers=response_headers,
            response_body=response_body,
            url=url,
        )


class ParsedContextOverflow(TypedDict):
    type: str  # "context_overflow"
    message: str
    response_body: Optional[str]


class ParsedAPIError(TypedDict):
    type: str  # "api_error"
    message: str
    status_code: Optional[int]
    is_retryable: bool
    response_headers: Optional[dict]
    response_body: Optional[str]
    metadata: Optional[dict]


def _is_overflow(message: str) -> bool:
    return ContextOverflowClassifier.matches(message)


def _is_openai_retryable(e: APICallError) -> bool:
    if not e.status_code:
        return e.is_retryable
    return e.status_code == 404 or e.is_retryable


def _error_message(provider_id: str, e: APICallError) -> str:
    """生成错误消息"""
    if "github-copilot" in provider_id and e.status_code == 403:
        return "Please reauthenticate with the copilot provider to ensure your credentials work properly with We0."
    return e.message


def _message(provider_id: str, e: APICallError) -> str:
    """获取错误消息"""
    msg = e.message
    if not msg:
        if e.response_body:
            return e.response_body
        if e.status_code:
            return responses.get(e.status_code, "Unknown error")
        return "Unknown error"

    transformed = _error_message(provider_id, e)
    if transformed != msg:
        return transformed.strip()

    if not e.response_body or (e.status_code and msg != responses.get(e.status_code)):
        return msg.strip()

    try:
        body = json.loads(e.response_body)
        err_msg = body.get("message") or body.get("error") or (body.get("error") or {}).get("message")
        if err_msg and isinstance(err_msg, str):
            return f"{msg}: {err_msg}".strip()
    except Exception as exc:
        logger.error(f"{type(exc).__name__}: {exc}")

    return f"{msg}: {e.response_body}".strip()


def _json(_input: Any) -> Optional[dict]:
    """解析 JSON 对象"""
    if isinstance(_input, str):
        try:
            result = json.loads(_input)
            if result and isinstance(result, dict):
                return result
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
        return None
    if isinstance(_input, dict):
        return _input
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_stream_error(_input: Any) -> Optional[dict]:
    body = _json(_input)
    if not body:
        return None
    if body.get("type") != "error":
        return None

    response_body = json.dumps(body)
    code = (body.get("error") or {}).get("code")
    err_msg = (body.get("error") or {}).get("message")

    if isinstance(code, str) and ContextOverflowClassifier.matches(code):
        return {
            "type": "context_overflow",
            "message": err_msg if isinstance(err_msg, str) and err_msg else "Input exceeds context window of this model",
            "response_body": response_body,
        }
    if isinstance(err_msg, str) and ContextOverflowClassifier.matches(err_msg):
        return {
            "type": "context_overflow",
            "message": err_msg,
            "response_body": response_body,
        }
    if code == "insufficient_quota":
        return {"type": "api_error", "message": "Quota exceeded. Check your plan and billing details.",
                "is_retryable": False, "response_body": response_body}
    if code == "usage_not_included":
        return {"type": "api_error",
                "message": "To use Codex with your ChatGPT plan, upgrade to Plus: https://chatgpt.com/explore/plus.",
                "is_retryable": False, "response_body": response_body}
    if code == "invalid_prompt":
        return {"type": "api_error", "message": err_msg if isinstance(err_msg, str) else "Invalid prompt.",
                "is_retryable": False, "response_body": response_body}

    return None


def parse_api_call_error(provider_id: str, error: APICallError) -> dict:
    m = _message(provider_id, error)
    if _is_overflow(m):
        return {
            "type": "context_overflow",
            "message": m,
            "response_body": error.response_body,
        }

    metadata = {"url": error.url} if error.url else None
    is_retryable = _is_openai_retryable(error) if provider_id.startswith("openai") else error.is_retryable

    return {
        "type": "api_error",
        "message": m,
        "status_code": error.status_code,
        "is_retryable": is_retryable,
        "response_headers": error.response_headers,
        "response_body": error.response_body,
        "metadata": metadata,
    }
