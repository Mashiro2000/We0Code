from __future__ import annotations

import asyncio
import os
import re
import time

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.exceptions.exceptions import InferenceAbortedError
from we0_agent.core.config.config import Config
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.question.question import Question
from we0_agent.core.session.helper.loop_helper import messages_to_model
from we0_agent.core.session.llm import StreamInput, stream as llm_stream
from we0_agent.core.session.message import AssistantMessage
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.session.status import SessionStatus

SUGGESTION_SYSTEM_PROMPT = """[SUGGESTION MODE: Suggest what the user might naturally type next into Claude Code.]

FIRST: Look at the user's recent messages and original request.

Your job is to predict what THEY would type - not what you think they should do.

THE TEST: Would they think "I was just about to type that"?

EXAMPLES:
User asked "fix the bug and run tests", bug is fixed -> "run the tests"
After code written -> "try it out"
Claude offers options -> suggest the one the user would likely pick, based on conversation
Claude asks to continue -> "yes" or "go ahead"
Task complete, obvious follow-up -> "commit this" or "push it"
After error or misunderstanding -> silence (let them assess/correct)

Be specific: "run the tests" beats "continue".

NEVER SUGGEST:
- Evaluative ("looks good", "thanks")
- Questions ("what about...?")
- Claude-voice ("Let me...", "I'll...", "Here's...")
- New ideas they didn't ask about
- Multiple sentences

Stay silent if the next step isn't obvious from what the user said.

Format: 2-12 words, match the user's style. Or nothing.

Reply with ONLY the suggestion, no quotes or explanation."""

_HIGH_FREQUENCY_SINGLE_WORD_SUGGESTIONS = {
    "yes",
    "yeah",
    "yep",
    "yea",
    "yup",
    "sure",
    "ok",
    "okay",
    "push",
    "commit",
    "deploy",
    "stop",
    "continue",
    "check",
    "exit",
    "quit",
    "no",
}

_META_TEXT_PATTERNS = (
    "nothing found",
    "nothing to suggest",
    "no suggestion",
    "silence is",
    "stays silent",
)

_ERROR_PREFIXES = (
    "api error:",
    "prompt is too long",
    "request timed out",
    "invalid api key",
    "image was too large",
)

_EVALUATIVE_PATTERNS = (
    "thanks",
    "thank you",
    "looks good",
    "sounds good",
    "that works",
    "that worked",
    "that's all",
    "nice",
    "great",
    "perfect",
    "makes sense",
    "awesome",
    "excellent",
)

_CLAUDE_VOICE_PREFIXES = (
    "let me",
    "i'll",
    "i’ve",
    "i've",
    "i'm",
    "i can",
    "i would",
    "i think",
    "i notice",
    "here's",
    "here is",
    "here are",
    "that's",
    "this is",
    "this will",
    "you can",
    "you should",
    "you could",
    "sure,",
    "of course",
    "certainly",
)

_META_WRAPPED_RE = re.compile(r"^(?:\(.*\)|\[.*\])$", re.DOTALL)
_PREFIXED_LABEL_RE = re.compile(r"^\w+:\s")
_MULTIPLE_SENTENCES_RE = re.compile(r"[.!?]\s+[A-Z]")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _now_ms() -> int:
    return int(time.time() * 1000)


class PromptSuggestionState(BaseModel):
    text: str | None = None
    prompt_id: str | None = None
    shown_at: int = 0
    accepted_at: int = 0
    generation_request_id: str | None = None


class PromptSuggestionResult(BaseModel):
    suggestion: str
    generation_request_id: str | None = None


class PromptSuggestionRuntime(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    suggestions: dict[str, PromptSuggestionState] = Field(default_factory=dict)
    aborts: dict[str, asyncio.Event] = Field(default_factory=dict)


async def _dispose_prompt_suggestions(runtime: PromptSuggestionRuntime) -> None:
    for abort in runtime.aborts.values():
        abort.set()
    runtime.aborts.clear()
    runtime.suggestions.clear()


_state = Instance.state(
    init=PromptSuggestionRuntime,
    dispose=_dispose_prompt_suggestions,
)


def init_prompt_suggestion_enabled() -> bool:
    override = os.getenv("CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION")
    if override is not None:
        lowered = override.strip().lower()
        if lowered in {"0", "false", "no"}:
            return False
        if lowered in {"1", "true", "yes"}:
            return True
    return bool(getattr(Config, "prompt_suggestions", False))


def get_prompt_suggestion(session_id: str | None) -> PromptSuggestionState | None:
    if not session_id:
        return None
    return _state().suggestions.get(session_id)


def set_prompt_suggestion(
    session_id: str,
    *,
    text: str,
    prompt_id: str | None = None,
    generation_request_id: str | None = None,
) -> None:
    _state().suggestions[session_id] = PromptSuggestionState(
        text=text,
        prompt_id=prompt_id,
        shown_at=0,
        accepted_at=0,
        generation_request_id=generation_request_id,
    )


def begin_prompt_suggestion_request(
    session_id: str | None,
    *,
    prompt_id: str | None = None,
) -> asyncio.Event | None:
    if not session_id:
        return None
    runtime = _state()
    previous = runtime.aborts.pop(session_id, None)
    if previous is not None:
        previous.set()
    abort = asyncio.Event()
    runtime.aborts[session_id] = abort
    runtime.suggestions[session_id] = PromptSuggestionState(
        text=None,
        prompt_id=prompt_id,
        shown_at=0,
        accepted_at=0,
        generation_request_id=None,
    )
    return abort


def clear_prompt_suggestion(session_id: str | None) -> None:
    if not session_id:
        return
    _state().suggestions.pop(session_id, None)


def cancel_prompt_suggestion_request(session_id: str | None, *, clear_state: bool = False) -> None:
    if not session_id:
        return
    abort = _state().aborts.pop(session_id, None)
    if abort is not None:
        abort.set()
    if clear_state:
        clear_prompt_suggestion(session_id)


def mark_prompt_suggestion_shown(session_id: str | None) -> None:
    if not session_id:
        return
    state = _state().suggestions.get(session_id)
    if state is None or not state.text or state.shown_at > 0:
        return
    state.shown_at = _now_ms()


def mark_prompt_suggestion_accepted(session_id: str | None) -> None:
    if not session_id:
        return
    state = _state().suggestions.get(session_id)
    if state is None or not state.text or state.accepted_at > 0:
        return
    state.accepted_at = _now_ms()


def is_cache_cold(last_assistant: AssistantMessage | None) -> bool:
    if last_assistant is None:
        return False
    cache = last_assistant.tokens.cache
    total = (
        int(last_assistant.tokens.input or 0)
        + int(getattr(cache, "read", 0) or 0)
        + int(getattr(cache, "write", 0) or 0)
    )
    if total == 0:
        return False
    return (int(getattr(cache, "write", 0) or 0) / total) > 0.5


def is_suggestion_invalid(text: str) -> tuple[bool, str]:
    candidate = (text or "").strip()
    lowered = candidate.lower()
    if not candidate:
        return True, "empty"
    if lowered == "done":
        return True, "done"
    if any(lowered.startswith(prefix) or prefix in lowered for prefix in _META_TEXT_PATTERNS):
        return True, "meta_text"
    if _META_WRAPPED_RE.match(candidate):
        return True, "meta_wrapped"
    if any(lowered.startswith(prefix) for prefix in _ERROR_PREFIXES):
        return True, "error_message"
    if _PREFIXED_LABEL_RE.match(candidate):
        return True, "prefixed_label"

    words = re.findall(r"[^\s]+", candidate)
    has_cjk = bool(_CJK_CHAR_RE.search(candidate))
    if (
        len(words) < 2
        and not candidate.startswith("/")
        and lowered not in _HIGH_FREQUENCY_SINGLE_WORD_SUGGESTIONS
        and not has_cjk
    ):
        return True, "too_few_words"
    if len(words) > 12:
        return True, "too_many_words"
    if len(candidate) >= 100:
        return True, "too_long"
    if _MULTIPLE_SENTENCES_RE.search(candidate):
        return True, "multiple_sentences"
    if "\n" in candidate or "*" in candidate:
        return True, "has_formatting"
    if any(pattern in lowered for pattern in _EVALUATIVE_PATTERNS):
        return True, "evaluative"
    if any(lowered.startswith(prefix) for prefix in _CLAUDE_VOICE_PREFIXES):
        return True, "claude_voice"
    return False, ""


def _check_suggestion_state(
    session_id: str,
    *,
    last_assistant: AssistantMessage | None,
) -> str | None:
    if not init_prompt_suggestion_enabled():
        return "disabled"
    if any(request.session_id == session_id for request in PermissionNext.list_pending()):
        return "pending_permission"
    if any(question.session_id == session_id for question in Question.list_pending()):
        return "elicitation_active"
    if (last_assistant is not None and last_assistant.agent == "plan"):
        return "plan_mode"
    if SessionStatus.get(session_id).type == "retry":
        return "rate_limit"
    return None


def _extract_request_id(chunk: object) -> str | None:
    for attr in ("id", "request_id", "response_id"):
        value = getattr(chunk, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def fetch_prompt_suggestion(
    session_id: str,
    history: list[MessageWithParts],
    *,
    abort: asyncio.Event,
) -> PromptSuggestionResult | None:
    if abort.is_set():
        return None

    assistant_messages = [
        mwp.info for mwp in history if isinstance(mwp.info, AssistantMessage)
    ]
    if len(assistant_messages) < 2:
        logger.debug("[prompt_suggestion] suppressed early_conversation session_id={}", session_id)
        return None

    last_assistant = assistant_messages[-1]
    if last_assistant.error is not None:
        logger.debug("[prompt_suggestion] suppressed last_response_error session_id={}", session_id)
        return None
    if is_cache_cold(last_assistant):
        logger.debug("[prompt_suggestion] suppressed cache_cold session_id={}", session_id)
        return None

    state_reason = _check_suggestion_state(session_id, last_assistant=last_assistant)
    if state_reason is not None:
        logger.debug("[prompt_suggestion] suppressed {} session_id={}", state_reason, session_id)
        return None

    model_messages = messages_to_model(history)
    if not model_messages:
        return None

    cached_history = transform_message(
        model_messages,
        last_assistant.provider_id,
        last_assistant.model_id,
        cache_strategy="last_user_only",
    )

    request_messages = [
        *cached_history,
        {"role": "user", "content": SUGGESTION_SYSTEM_PROMPT},
    ]

    stream_input = StreamInput(
        provider_id=last_assistant.provider_id,
        model_id=last_assistant.model_id,
        messages=request_messages,
        session_id=session_id,
        abort=abort,
        max_tokens=64,
        cache_strategy="off",
    )

    response_text = ""
    generation_request_id: str | None = None
    async for chunk in llm_stream(stream_input):
        if generation_request_id is None:
            generation_request_id = _extract_request_id(chunk)
        choices = getattr(chunk, "choices", None)
        if not choices:
            continue
        delta = getattr(choices[0], "delta", None)
        content = getattr(delta, "content", None)
        if isinstance(content, str) and content:
            response_text += content

    suggestion = response_text.strip()
    invalid, reason = is_suggestion_invalid(suggestion)
    if invalid:
        logger.debug(
            "[prompt_suggestion] suppressed invalid reason={} session_id={} suggestion={!r}",
            reason,
            session_id,
            suggestion,
        )
        return None

    return PromptSuggestionResult(
        suggestion=suggestion,
        generation_request_id=generation_request_id,
    )


async def trigger_prompt_suggestion(
    session_id: str,
    history: list[MessageWithParts],
    *,
    abort: asyncio.Event | None = None,
    prompt_id: str | None = None,
) -> None:
    if not session_id:
        return

    runtime = _state()
    current_abort = abort or begin_prompt_suggestion_request(session_id, prompt_id=prompt_id)
    if current_abort is None:
        return

    try:
        if current_abort.is_set():
            return
        result = await fetch_prompt_suggestion(session_id, history, abort=current_abort)
        if current_abort.is_set() or result is None or not result.suggestion:
            return
        state = runtime.suggestions.get(session_id)
        if state is None or state.prompt_id != prompt_id or runtime.aborts.get(session_id) is not current_abort:
            logger.debug(
                "[prompt_suggestion] dropped stale result session_id={} prompt_id={}",
                session_id,
                prompt_id,
            )
            return
        set_prompt_suggestion(
            session_id,
            text=result.suggestion,
            prompt_id=prompt_id,
            generation_request_id=result.generation_request_id,
        )
    except InferenceAbortedError:
        pass
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(
            "[prompt_suggestion] generation failed session_id={} error={} {}",
            session_id,
            type(exc).__name__,
            exc,
        )
    finally:
        current = runtime.aborts.get(session_id)
        if current is current_abort:
            runtime.aborts.pop(session_id, None)
