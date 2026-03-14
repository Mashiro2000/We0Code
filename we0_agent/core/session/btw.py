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

from loguru import logger

from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.session.helper.loop_helper import messages_to_model
from we0_agent.core.session.llm import EventTextDelta, StreamInput, full_stream
from we0_agent.core.session.message import AssistantMessage
from we0_agent.core.session.session import MessageWithParts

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


# ── 核心函数 ─────────────────────────────────────────────────────────────────

async def ask_btw(
    question: str,
    session_id: str,
    history: list[MessageWithParts],
    *,
    abort: asyncio.Event | None = None,
) -> str | None:
    """
    发起一次 /btw 旁路提问，返回模型的文本回答。

    - 复用 history 中最后一条 AssistantMessage 的 provider/model（与主线程一致）
    - cache_strategy="last_user_only" 构建 cached_history，命中主线程已有 prompt cache
    - 追加一条 user message：system-reminder + 用户问题
    - cache_strategy="off"：不新建缓存点，不污染主对话
    - 不写入 session history（调用方负责展示结果即可）

    返回 None 表示没有可用的上下文（history 太短）或请求被 abort。
    """
    if abort is None:
        abort = asyncio.Event()

    # 找最后一条 AssistantMessage，取其 provider/model（与主线程完全一致以命中 cache）
    last_assistant: AssistantMessage | None = None
    for mwp in reversed(history):
        if isinstance(mwp.info, AssistantMessage):
            last_assistant = mwp.info
            break

    if last_assistant is None:
        logger.debug("[btw] no assistant message in history, skipping session_id={}", session_id)
        return None

    provider_id = last_assistant.provider_id
    model_id = last_assistant.model_id

    # 构建 cached_history（复用主线程 cache）
    model_messages = messages_to_model(history)
    if not model_messages:
        return None

    cached_history = transform_message(
        model_messages,
        provider_id,
        model_id,
        cache_strategy="last_user_only",
    )

    # 追加 side-question user message
    prompt_content = f"{_BTW_SYSTEM_REMINDER}\n{question}"
    request_messages = [
        *cached_history,
        {"role": "user", "content": prompt_content},
    ]

    stream_input = StreamInput(
        provider_id=provider_id,
        model_id=model_id,
        messages=request_messages,
        session_id=session_id,
        abort=abort,
        max_tokens=2048,
        cache_strategy="off",   # 不新建缓存点
    )

    response_text = ""
    try:
        async for event in full_stream(stream_input):
            if abort.is_set():
                return None
            if isinstance(event, EventTextDelta):
                response_text += event.text
    except Exception as exc:
        logger.debug("[btw] request failed session_id={} error={} {}", session_id, type(exc).__name__, exc)
        return None

    return response_text.strip() or None