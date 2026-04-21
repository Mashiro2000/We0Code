"""
/btw side-question handler — core layer (no UI).

原理与 Claude Code 二进制完全对齐：
- 复用主线程的 cache_strategy="last_user_only" 构建 cached_history
- 追加一条 user message（system-reminder + 问题文字）
- cache_strategy="off" 发起请求，不写新缓存点
- maxTurns=1，工具全部 deny，结果不写回 session history
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from loguru import logger

from we0_agent.common.exceptions.exceptions import InferenceAbortedError
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.session.helper.loop_helper import CompactionModelHistoryBuilder, messages_to_model
from we0_agent.core.session.llm import EventError, EventTextDelta, StreamInput, full_stream
from we0_agent.core.session.message import AssistantMessage, UserMessage
from we0_agent.core.session.runtime_lane import RuntimeGate, RuntimeLaneRegistry
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.core.team.message_visibility import TeamMessageVisibility

# ── system-reminder（1:1 对齐二进制内容）─────────────────────────────────────

_BTW_SYSTEM_REMINDER = """\
<system-reminder>This is a side question from the user. You must answer this question directly in a single response.
IMPORTANT CONTEXT:
- You are a separate, lightweight agent spawned to answer this one question
- The main agent is NOT interrupted - it continues working independently in the background
- You share the conversation context but are a completely separate instance
- Do NOT reference being interrupted or what you were "previously doing" - that framing is incorrect
CRITICAL CONSTRAINTS:
- You have NO tools available - you cannot read files, run commands, search, or take any actions
- This is a one-off response - there will be no follow-up turns
- You can ONLY provide information based on what you already know from the conversation context
- NEVER say things like "Let me try...", "I'll now...", "Let me check...", or promise to take any action
- If you don't know the answer, say so - do not offer to look it up or investigate
Simply answer the question with the information you have.</system-reminder>"""


@dataclass(slots=True)
class BtwResult:
    answer: str | None = None
    error: str | None = None


def _stable_history_for_btw(history: list[MessageWithParts]) -> list[MessageWithParts]:
    stable = list(history)
    while stable:
        last = stable[-1].info
        if isinstance(last, AssistantMessage) and last.finish is None:
            stable.pop()
            continue
        break
    return stable


def _provider_label(provider_id: str) -> str:
    provider = (provider_id or "").lower()
    if "anthropic" in provider or "claude" in provider:
        return "Anthropic"
    if "openai" in provider or provider == "openai-like":
        return "OpenAI"
    return provider_id or "Provider"


def _format_btw_error(exc: Exception, *, provider_id: str) -> str:
    message = str(exc).strip()
    message_lower = message.lower()
    exc_name = type(exc).__name__
    provider = _provider_label(provider_id)

    if "500" in message_lower or "provider_internal_server_error" in message_lower or "internalservererror" in exc_name.lower():
        return f"{provider} temporary error (500). Try /btw again."
    if "timeout" in message_lower:
        return f"{provider} timed out. Try /btw again."
    if message:
        first_line = message.splitlines()[0].strip()
        return f"{provider} error: {first_line}"
    return f"{provider} error. Try /btw again."


def _resolve_btw_model(
        history: list[MessageWithParts],
        stable_history: list[MessageWithParts],
) -> tuple[str, str] | None:
    for mwp in reversed(history):
        if isinstance(mwp.info, AssistantMessage):
            return mwp.info.provider_id, mwp.info.model_id

    for mwp in reversed(stable_history):
        if isinstance(mwp.info, UserMessage):
            return mwp.info.model.provider_id, mwp.info.model.model_id

    for mwp in reversed(history):
        if isinstance(mwp.info, UserMessage):
            return mwp.info.model.provider_id, mwp.info.model.model_id

    return None


def _filter_history_for_btw(history: list[MessageWithParts]) -> list[MessageWithParts]:
    team_message_turn_ids = TeamMessageVisibility.collect_turn_ids(history)
    if not team_message_turn_ids:
        return history
    return [
        message
        for message in history
        if not TeamMessageVisibility.is_team_message_turn(message)
           and not TeamMessageVisibility.is_team_message_reply(message, team_message_turn_ids)
    ]


# ── 核心函数 ─────────────────────────────────────────────────────────────────

async def ask_btw(
        question: str,
        session_id: str,
        history: list[MessageWithParts],
        *,
        abort: asyncio.Event | None = None,
) -> BtwResult:
    """
    发起一次 /btw 旁路提问，返回模型的文本回答。

    - 复用 history 中最后一条 AssistantMessage 的 provider/model（与主线程一致）
    - cache_strategy="last_user_only" 构建 cached_history，命中主线程已有 prompt cache
    - 追加一条 user message：system-reminder + 用户问题
    - cache_strategy="off"：不新建缓存点，不污染主对话
    - 不写入 session history（调用方负责展示结果即可）

    返回结构化结果，避免把上游错误和“无稳定上下文”混成同一个空值。
    """
    if abort is None:
        abort = asyncio.Event()
    decision = await RuntimeGate.main_agent_only_decision(
        session_id,
        action="/btw",
    )
    if decision is not None:
        return BtwResult(error=decision.message)

    session_history = await Session.stream_messages(session_id)
    compaction_history = CompactionModelHistoryBuilder.build(
        current_messages=history,
        session_messages=session_history,
    )

    stable_history = _stable_history_for_btw(compaction_history)
    if len(stable_history) != len(compaction_history):
        logger.debug(
            "[btw] trimmed {} trailing unfinished history item(s) session_id={}",
            len(compaction_history) - len(stable_history),
            session_id,
        )

    model_history = _filter_history_for_btw(stable_history) or stable_history

    resolved_model = _resolve_btw_model(model_history, model_history)
    if resolved_model is None:
        resolved_model = _resolve_btw_model(compaction_history, stable_history)
    if resolved_model is None:
        logger.debug("[btw] no model context in history, skipping session_id={}", session_id)
        return BtwResult(error="No conversation context yet. Try /btw again in a moment.")
    provider_id, model_id = resolved_model

    with RuntimeLaneRegistry.enter(label=RuntimeLabel.BTW):
        # 构建 cached_history（复用主线程 cache）
        model_messages = messages_to_model(model_history)

        cached_history = transform_message(
            model_messages,
            provider_id,
            model_id,
            cache_strategy="last_user_only",
        )

        request_messages = [
            *cached_history,
            {"role": "user", "content": f"{_BTW_SYSTEM_REMINDER}\n\n{question}"},
        ]
        side_request_tools = await ToolResolver.resolve_side_request_tools(
            session_id=session_id,
            provider_id=provider_id,
            model_id=model_id,
            messages=model_history,
        )

        stream_input = StreamInput(
            provider_id=provider_id,
            model_id=model_id,
            messages=request_messages,
            session_id=session_id,
            abort=abort,
            max_tokens=2048,
            cache_strategy="off",  # 不新建缓存点
            tools=side_request_tools,
            tool_choice="none" if side_request_tools else None,
        )

        response_text = ""
        try:
            async for event in full_stream(stream_input):
                if abort.is_set():
                    return BtwResult(error="Cancelled.")
                if isinstance(event, EventError):
                    raise event.error
                if isinstance(event, EventTextDelta):
                    response_text += event.text
        except InferenceAbortedError:
            return BtwResult(error="Cancelled.")
        except Exception as exc:
            logger.debug("[btw] request failed session_id={} error={} {}", session_id, type(exc).__name__, exc)
            return BtwResult(error=_format_btw_error(exc, provider_id=provider_id))

    answer = response_text.strip()
    if not answer:
        logger.debug("[btw] empty text response session_id={} provider={} model={}", session_id, provider_id, model_id)
        return BtwResult(error="The side answer came back empty. Try /btw again.")
    return BtwResult(answer=answer)
