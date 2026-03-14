import asyncio
import copy
import json
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Literal, Optional, Union

import litellm
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Monkey-patch: litellm factory._build_anthropic_tool_response
# 使 tool_result content 里的 Anthropic 原生 block（如 tool_reference）
# 直接 passthrough，而不是被忽略。
# upstream PR: https://github.com/BerriAI/litellm/pull/18770
# ---------------------------------------------------------------------------
def _patch_litellm_tool_result_passthrough():
    """
    litellm convert_to_anthropic_tool_result 处理 content list 时只认 text/image_url，
    其他类型（如 tool_reference）被丢弃。此 patch 加 else passthrough。
    upstream: https://github.com/BerriAI/litellm/pull/18770
    """
    try:
        from litellm.litellm_core_utils.prompt_templates import factory as _factory

        _orig = _factory.convert_to_anthropic_tool_result

        def _patched(message, force_base64=False):  # type: ignore[override]
            if not isinstance(message.get("content"), list):
                return _orig(message, force_base64=force_base64)

            from litellm.litellm_core_utils.prompt_templates.factory import (
                create_anthropic_image_param,
                add_cache_control_to_content,
            )

            content_list = message["content"]
            anthropic_content_list = []
            for content in content_list:
                ctype = content.get("type", "") if isinstance(content, dict) else ""
                if ctype == "text":
                    text_block: dict = {"type": "text", "text": content["text"]}
                    if content.get("cache_control") is not None:
                        text_block["cache_control"] = content["cache_control"]
                    anthropic_content_list.append(text_block)
                elif ctype == "image_url":
                    img = create_anthropic_image_param(content["image_url"], format=None, is_bedrock_invoke=force_base64)
                    img = add_cache_control_to_content(anthropic_content_element=img, original_content_element=content)
                    anthropic_content_list.append(img)
                else:
                    # Anthropic 原生 block（tool_reference 等）直接 passthrough
                    anthropic_content_list.append(content)

            shell_msg = {**message, "content": ""}
            result = _orig(shell_msg, force_base64=force_base64)
            result["content"] = anthropic_content_list  # type: ignore[index]
            return result

        _factory.convert_to_anthropic_tool_result = _patched
        logger.debug("litellm tool_result passthrough patch applied")
    except Exception as e:
        logger.warning(f"litellm tool_result passthrough patch failed: {e}")

_patch_litellm_tool_result_passthrough()

from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.common.exceptions.exceptions import InferenceAbortedError
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    LLMHeadersHookInput,
    LLMHeadersHookOutput,
    LLMParamsHookInput,
    LLMParamsHookOutput,
)
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.provider.transform import message as transform_message

if TYPE_CHECKING:
    from litellm.types.utils import ChatCompletionDeltaToolCall, Delta, ModelResponseStream, StreamingChoices


# ---------------------------------------------------------------------------
# Provider / model resolution
# ---------------------------------------------------------------------------

class LLMParams(BaseModel):
    """litellm.acompletion 所需的最小参数集"""
    model: str                  # e.g. "openai/gpt-4o" or "anthropic/claude-sonnet-4-5-20250929"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    max_tokens: Optional[int] = None


def resolve_llm_params(model_card: ModelCard) -> LLMParams:
    """ModelCard → litellm 调用参数。"""
    provider_card = model_card_manager.get_active_provider(model_card.provider_id)
    litellm_model = f"{provider_card.family}/{model_card.id}"
    return LLMParams(
        model=litellm_model,
        api_key=provider_card.api_key or None,
        base_url=provider_card.base_url or None,
        max_tokens=model_card.max_tokens,
    )
class StreamInput(BaseModel):
    provider_id: str
    model_id: str
    messages: List[Dict[str, Any]]
    session_id: str
    abort: asyncio.Event
    agent: Optional[str] = None
    # system: list of system prompt strings, prepended as role="system" messages
    system: Optional[List[str]] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[str] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    max_tokens: Optional[int] = None
    reasoning_effort: Optional[
        Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"]
    ] = None
    verbosity: Optional[Literal["low", "medium", "high"]] = None
    thinking: Optional[Dict[str, Any]] = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_body: Optional[Dict[str, Any]] = None
    cache_strategy: Literal["default", "off", "last_user_only"] = "default"

    model_config = ConfigDict(arbitrary_types_allowed=True)


# ---------------------------------------------------------------------------
# Semantic stream events
# (tool-result / tool-error 由外层 loop 注入，不在此产生)
# ---------------------------------------------------------------------------

class EventStart(BaseModel):
    type: Literal["start"] = "start"

class EventStartStep(BaseModel):
    type: Literal["start-step"] = "start-step"

class EventReasoningStart(BaseModel):
    type: Literal["reasoning-start"] = "reasoning-start"
    id: str
    provider_metadata: Optional[Any] = None

class EventReasoningDelta(BaseModel):
    type: Literal["reasoning-delta"] = "reasoning-delta"
    id: str
    text: str
    provider_metadata: Optional[Any] = None

class EventReasoningEnd(BaseModel):
    type: Literal["reasoning-end"] = "reasoning-end"
    id: str
    provider_metadata: Optional[Any] = None

class EventTextStart(BaseModel):
    type: Literal["text-start"] = "text-start"
    id: str
    provider_metadata: Optional[Any] = None

class EventTextDelta(BaseModel):
    type: Literal["text-delta"] = "text-delta"
    id: str
    text: str
    provider_metadata: Optional[Any] = None

class EventTextEnd(BaseModel):
    type: Literal["text-end"] = "text-end"
    id: str
    provider_metadata: Optional[Any] = None

class EventToolInputStart(BaseModel):
    type: Literal["tool-input-start"] = "tool-input-start"
    id: str
    tool_name: str
    provider_metadata: Optional[Any] = None

class EventToolInputDelta(BaseModel):
    type: Literal["tool-input-delta"] = "tool-input-delta"
    id: str
    delta: str
    provider_metadata: Optional[Any] = None

class EventToolInputEnd(BaseModel):
    type: Literal["tool-input-end"] = "tool-input-end"
    id: str
    provider_metadata: Optional[Any] = None

class EventToolCall(BaseModel):
    type: Literal["tool-call"] = "tool-call"
    tool_call_id: str
    tool_name: str
    input: Dict[str, Any]
    provider_metadata: Optional[Any] = None

class ToolOutput(BaseModel):
    """Tool execution output structure"""
    output: str = ""
    title: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)
    attachments: Optional[List[Any]] = None  # List[FilePart]，避免循环 import


class EventToolResult(BaseModel):
    type: Literal["tool-result"] = "tool-result"
    tool_call_id: str
    tool_name: str
    input: Optional[Dict[str, Any]] = None
    output: ToolOutput

class EventToolError(BaseModel):
    type: Literal["tool-error"] = "tool-error"
    tool_call_id: str
    tool_name: str
    input: Optional[Dict[str, Any]] = None
    error: Exception

    model_config = ConfigDict(arbitrary_types_allowed=True)

class EventFinishStep(BaseModel):
    type: Literal["finish-step"] = "finish-step"
    finish_reason: str
    usage: Optional[Dict[str, Any]] = None
    provider_metadata: Optional[Any] = None

class EventFinish(BaseModel):
    type: Literal["finish"] = "finish"
    finish_reason: str
    total_usage: Optional[Dict[str, Any]] = None

class EventError(BaseModel):
    type: Literal["error"] = "error"
    error: Exception

    model_config = ConfigDict(arbitrary_types_allowed=True)


StreamEvent = Union[
    EventStart,
    EventStartStep,
    EventReasoningStart,
    EventReasoningDelta,
    EventReasoningEnd,
    EventTextStart,
    EventTextDelta,
    EventTextEnd,
    EventToolInputStart,
    EventToolInputDelta,
    EventToolInputEnd,
    EventToolCall,
    EventToolResult,
    EventToolError,
    EventFinishStep,
    EventFinish,
    EventError,
]


# ---------------------------------------------------------------------------
# Low-level raw chunk stream (保留原语)
# ---------------------------------------------------------------------------

async def stream(stream_input: StreamInput):
    """Yield raw litellm ModelResponseStream chunks."""
    logger.info(f"stream, session_id={stream_input.session_id}")

    # System prompts as role="system" messages
    system_msgs: List[Dict[str, Any]] = [
        {"role": "system", "content": s}
        for s in (stream_input.system or [])
    ]
    all_messages = system_msgs + stream_input.messages

    # Message transformation: normalize content/tool ids and optionally inject prompt-cache markers.
    all_messages = transform_message(
        all_messages,
        stream_input.provider_id,
        stream_input.model_id,
        stream_input.cache_strategy,
    )

    model_card = model_card_manager.find_model(stream_input.model_id, stream_input.provider_id)
    llm_params = resolve_llm_params(model_card)

    provider_family: Optional[str] = None
    extra_headers: Dict[str, str] = dict(stream_input.extra_headers or {})
    try:
        provider = model_card_manager.get_active_provider(stream_input.provider_id)
        provider_family = provider.family
        if provider.family == "anthropic":
            extra_headers.setdefault(
                "anthropic-beta",
                ",".join([
                    "claude-code-20250219",
                    "interleaved-thinking-2025-05-14",
                    "prompt-caching-scope-2026-01-05",
                    "advanced-tool-use-2025-11-20",
                    "effort-2025-11-24",
                ]),
            )
    except Exception as e:
        logger.error(f"{type(e).__name__}: {e}")

    llm_request = await PluginManager.trigger(
        "llm.params",
        LLMParamsHookInput(
            session_id=stream_input.session_id,
            provider_id=stream_input.provider_id,
            provider_family=provider_family,
            model_id=stream_input.model_id,
            agent=stream_input.agent,
            stream=stream_input,
            messages=all_messages,
        ),
        LLMParamsHookOutput(
            temperature=stream_input.temperature,
            top_p=stream_input.top_p,
            max_tokens=stream_input.max_tokens,
            tools=copy.deepcopy(stream_input.tools),
            tool_choice=stream_input.tool_choice,
            reasoning_effort=stream_input.reasoning_effort,
            verbosity=stream_input.verbosity,
            thinking=copy.deepcopy(stream_input.thinking),
            extra_body=copy.deepcopy(stream_input.extra_body or {}),
        ),
    )

    llm_headers = await PluginManager.trigger(
        "llm.headers",
        LLMHeadersHookInput(
            session_id=stream_input.session_id,
            provider_id=stream_input.provider_id,
            provider_family=provider_family,
            model_id=stream_input.model_id,
            agent=stream_input.agent,
            stream=stream_input,
            messages=all_messages,
        ),
        LLMHeadersHookOutput(headers=extra_headers),
    )

    response = await litellm.acompletion(
        model=llm_params.model,
        api_key=llm_params.api_key,
        base_url=llm_params.base_url,
        messages=all_messages,
        tools=llm_request.tools,
        tool_choice=llm_request.tool_choice,
        temperature=llm_request.temperature,
        top_p=llm_request.top_p,
        max_tokens=llm_request.max_tokens,
        reasoning_effort=llm_request.reasoning_effort,
        verbosity=llm_request.verbosity,
        thinking=llm_request.thinking,
        extra_headers=llm_headers.headers,
        extra_body=llm_request.extra_body,
        stream=True,
        stream_options={"include_usage": True},
    )

    # Race with abort: abort_task created once (permanently ready after Event set),
    # each chunk creates new next_task to avoid duplicate abort coroutines
    llm_aiter = response.__aiter__()  # type: ignore[union-attr]
    abort_task = asyncio.ensure_future(stream_input.abort.wait())
    try:
        while True:
            next_task = asyncio.ensure_future(llm_aiter.__anext__())
            done, _ = await asyncio.wait(
                {next_task, abort_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if abort_task in done:
                next_task.cancel()
                await asyncio.gather(next_task, return_exceptions=True)
                raise InferenceAbortedError()
            try:
                yield next_task.result()
            except StopAsyncIteration:
                break
    finally:
        abort_task.cancel()
        await asyncio.gather(abort_task, return_exceptions=True)


def _extract_reasoning_signal(delta: Any) -> tuple[bool, str]:
    reasoning_content = getattr(delta, "reasoning_content", None)
    if isinstance(reasoning_content, str) and reasoning_content:
        return True, reasoning_content

    thinking_blocks = getattr(delta, "thinking_blocks", None)
    if thinking_blocks is None:
        return False, ""
    if not isinstance(thinking_blocks, list):
        thinking_blocks = [thinking_blocks]

    texts: list[str] = []
    saw_block = False
    for block in thinking_blocks:
        if block is None:
            continue
        saw_block = True
        if isinstance(block, dict):
            candidates = (
                block.get("thinking"),
                block.get("text"),
                block.get("delta"),
                block.get("content"),
            )
        else:
            candidates = (
                getattr(block, "thinking", None),
                getattr(block, "text", None),
                getattr(block, "delta", None),
                getattr(block, "content", None),
            )
        for candidate in candidates:
            if isinstance(candidate, str) and candidate:
                texts.append(candidate)
                break
    return saw_block, "".join(texts)


# ---------------------------------------------------------------------------
# Semantic event stream
# Translates raw litellm chunks → typed StreamEvent objects
# ---------------------------------------------------------------------------

async def full_stream(stream_input: StreamInput) -> AsyncGenerator[StreamEvent, None]:
    """
    Wraps raw litellm chunks and emits typed semantic events,
    following AI SDK fullStream event sequence:

      start → start-step
      → (reasoning-start → reasoning-delta* → reasoning-end)*
      → (text-start → text-delta* → text-end)*
      → (tool-input-start → tool-input-delta* → tool-input-end → tool-call)*
      → finish-step → finish
    """
    # State for deriving semantic events
    reasoning_active = False
    reasoning_id = ""
    text_active = False
    text_id = ""
    # tool accumulator: call_id → raw arguments string
    tool_raw: Dict[str, str] = {}
    # index → call_id (for litellm delta index-based tracking)
    index_to_id: Dict[int, str] = {}
    # call_id → tool_name
    tool_names: Dict[str, str] = {}

    finish_reason: Optional[str] = None
    usage: Optional[Dict[str, Any]] = None

    yield EventStart()
    yield EventStartStep()

    try:
        async for chunk in stream(stream_input):
            chunk: ModelResponseStream
            choice: StreamingChoices = chunk.choices[0]
            delta: Delta = choice.delta
            chunk_finish_reason: Optional[str] = choice.finish_reason
            provider_meta: Optional[Dict[str, Any]] = chunk.provider_specific_fields
            chunk_id: str = chunk.id or ""

            # usage: dynamically attached in ModelResponseStream.__init__, need getattr for safety
            chunk_usage = getattr(chunk, "usage", None)
            if chunk_usage is not None:
                usage = chunk_usage.model_dump()

            # --- reasoning ---
            # Delta uses SafeAttributeModel.__delattr__ to remove this field on providers without reasoning support
            # Must use getattr for safe access
            has_reasoning_signal, reasoning_content = _extract_reasoning_signal(delta)
            if has_reasoning_signal:
                if not reasoning_active:
                    reasoning_active = True
                    reasoning_id = chunk_id
                    yield EventReasoningStart(id=reasoning_id, provider_metadata=provider_meta)
                if reasoning_content:
                    yield EventReasoningDelta(
                        id=reasoning_id,
                        text=reasoning_content,
                        provider_metadata=provider_meta,
                    )

            elif reasoning_active:
                reasoning_active = False
                yield EventReasoningEnd(id=reasoning_id, provider_metadata=provider_meta)

            # --- text ---
            if delta.content:
                if not text_active:
                    text_active = True
                    text_id = chunk_id
                    yield EventTextStart(id=text_id, provider_metadata=provider_meta)
                yield EventTextDelta(id=text_id, text=delta.content, provider_metadata=provider_meta)

            # --- tool calls ---
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    tc: ChatCompletionDeltaToolCall
                    tc_index: int = tc.index
                    tc_id: Optional[str] = tc.id
                    tc_name: Optional[str] = tc.function.name if tc.function else None
                    tc_args: Optional[str] = tc.function.arguments if tc.function else None

                    if tc_id:
                        index_to_id[tc_index] = tc_id
                        if tc_id not in tool_raw:
                            tool_raw[tc_id] = ""
                            tool_names[tc_id] = tc_name or ""
                            yield EventToolInputStart(
                                id=tc_id,
                                tool_name=tc_name or "",
                                provider_metadata=provider_meta,
                            )

                    resolved_id = tc_id or index_to_id.get(tc_index)
                    if resolved_id and tc_args:
                        tool_raw[resolved_id] = tool_raw.get(resolved_id, "") + tc_args
                        yield EventToolInputDelta(id=resolved_id, delta=tc_args)

            # --- finish ---
            if chunk_finish_reason:
                finish_reason = chunk_finish_reason

                # text-end
                if text_active:
                    text_active = False
                    yield EventTextEnd(id=text_id or "", provider_metadata=provider_meta)

                # reasoning-end (if still active at finish)
                if reasoning_active:
                    reasoning_active = False
                    yield EventReasoningEnd(id=reasoning_id, provider_metadata=provider_meta)

                # tool-input-end + tool-call (for each accumulated tool call)
                if chunk_finish_reason == "tool_calls":
                    for call_id, raw_args in tool_raw.items():
                        yield EventToolInputEnd(id=call_id)
                        try:
                            parsed = json.loads(raw_args) if raw_args else {}
                        except json.JSONDecodeError:
                            parsed = {}
                        yield EventToolCall(
                            tool_call_id=call_id,
                            tool_name=tool_names.get(call_id, ""),
                            input=parsed,
                            provider_metadata=provider_meta,
                        )

                yield EventFinishStep(
                    finish_reason=chunk_finish_reason,
                    usage=usage,
                    provider_metadata=provider_meta,
                )

    except InferenceAbortedError:
        raise
    except Exception as e:
        yield EventError(error=e)
        return

    yield EventFinish(finish_reason=finish_reason or "stop", total_usage=usage)
