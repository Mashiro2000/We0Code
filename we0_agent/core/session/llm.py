import asyncio
import copy
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Literal, Optional, Protocol, Union, cast

import litellm
from litellm.types.llms.anthropic import AnthropicThinkingParam
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

litellm.drop_params = True


# ---------------------------------------------------------------------------
# Monkey-patch: litellm factory._build_anthropic_tool_response
# 使 tool_result content 里的 Anthropic 原生 block（如 tool_reference）
# 直接 passthrough，而不是被忽略。
# upstream PR: https://github.com/BerriAI/litellm/pull/18770
# ---------------------------------------------------------------------------
class _AnthropicToolResultConvertFn(Protocol):
    def __call__(self, message: Any, force_base64: bool = False) -> Any: ...


def _anthropic_tool_result_supports_passthrough(
        convert_fn: _AnthropicToolResultConvertFn,
) -> bool:
    probe_message: dict[str, Any] = {
        "role": "tool",
        "tool_call_id": "tool_probe",
        "content": [
            {"type": "text", "text": "probe"},
            {"type": "tool_reference", "tool_name": "probe_tool"},
        ],
    }
    try:
        converted = convert_fn(copy.deepcopy(probe_message), False)
    except Exception:
        return False

    if not isinstance(converted, Mapping):
        return False

    content = converted.get("content")
    if not isinstance(content, list):
        return False

    for block in content:
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "tool_reference" and block.get("tool_name") == "probe_tool":
            return True
    return False


def _build_litellm_tool_result_passthrough_wrapper(
        convert_fn: _AnthropicToolResultConvertFn,
) -> _AnthropicToolResultConvertFn:
    if _anthropic_tool_result_supports_passthrough(convert_fn):
        return convert_fn

    def _wrapped(message: Any, force_base64: bool = False) -> Any:
        content = message.get("content")
        if not isinstance(content, list):
            return convert_fn(message, force_base64=force_base64)

        from litellm.litellm_core_utils.prompt_templates.factory import (
            add_cache_control_to_content,
            create_anthropic_image_param,
        )

        anthropic_content_list: list[Any] = []
        for block in content:
            if not isinstance(block, Mapping):
                anthropic_content_list.append(block)
                continue

            ctype = block.get("type", "")
            if ctype == "text":
                text_block: dict[str, Any] = {
                    "type": "text",
                    "text": block["text"],
                }
                if block.get("cache_control") is not None:
                    text_block["cache_control"] = copy.deepcopy(block["cache_control"])
                anthropic_content_list.append(text_block)
            elif ctype == "image_url":
                img = create_anthropic_image_param(
                    block["image_url"],
                    format=None,
                    is_bedrock_invoke=force_base64,
                )
                img = add_cache_control_to_content(
                    anthropic_content_element=img,
                    original_content_element=block,
                )
                anthropic_content_list.append(img)
            else:
                anthropic_content_list.append(copy.deepcopy(block))

        shell_msg = {**message, "content": ""}
        result = convert_fn(shell_msg, force_base64=force_base64)
        if isinstance(result, Mapping):
            patched_result = dict(result)
            patched_result["content"] = anthropic_content_list
            return patched_result
        return result

    return _wrapped


def _patch_litellm_tool_result_passthrough():
    """
    litellm convert_to_anthropic_tool_result 处理 content list 时只认 text/image_url，
    其他类型（如 tool_reference）被丢弃。此 patch 加 else passthrough。
    upstream: https://github.com/BerriAI/litellm/pull/18770
    """
    try:
        from litellm.litellm_core_utils.prompt_templates import factory as _factory

        _orig = _factory.convert_to_anthropic_tool_result
        cast(Any, _factory).convert_to_anthropic_tool_result = _build_litellm_tool_result_passthrough_wrapper(_orig)
        logger.debug("litellm tool_result passthrough patch applied")
    except Exception as e:
        logger.warning(f"litellm tool_result passthrough patch failed: {e}")


_patch_litellm_tool_result_passthrough()

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import (
    ModelCard,
    ReasoningEffortSetting,
    Verbosity,
)
from we0_agent.common.exceptions.exceptions import InferenceAbortedError
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ChatHeadersHookInput,
    ChatHeadersHookOutput,
    ChatParamsHookInput,
    ChatParamsHookOutput,
    ExperimentalChatSystemTransformHookInput,
    ExperimentalChatSystemTransformHookOutput,
    ProviderContext,
    RuntimeModelRef,
    RuntimeUserMessage,
)
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.provider.transform import message as transform_message
from we0_agent.core.session.deferred_tool_search import DeferredToolSearchCodec

if TYPE_CHECKING:
    from litellm.types.utils import ChatCompletionDeltaToolCall, Delta, ModelResponseStream, StreamingChoices


class _OpenAIToolSearchBridgePatch:
    @staticmethod
    def _tool_search_arguments_object(arguments: Any) -> object:
        if isinstance(arguments, Mapping):
            return copy.deepcopy(dict(arguments))
        if isinstance(arguments, list):
            return copy.deepcopy(arguments)
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments)
            except json.JSONDecodeError:
                parsed = arguments
            if isinstance(parsed, Mapping):
                return copy.deepcopy(dict(parsed))
            if isinstance(parsed, list):
                return copy.deepcopy(parsed)
            if isinstance(parsed, str):
                return {"query": parsed}
            return {"value": parsed}
        if arguments is None:
            return {}
        return {"value": arguments}

    @staticmethod
    def _tool_search_call_to_function_item(item: Any) -> dict[str, Any] | None:
        if isinstance(item, Mapping):
            raw_item = dict(item)
        elif hasattr(item, "model_dump"):
            raw_item = cast(dict[str, Any], item.model_dump())
        else:
            return None

        if raw_item.get("type") != "tool_search_call":
            return None

        call_id = str(raw_item.get("call_id") or raw_item.get("id") or "tool_search")
        arguments_obj = _OpenAIToolSearchBridgePatch._tool_search_arguments_object(
            raw_item.get("arguments"),
        )
        return {
            "type": "function_call",
            "id": str(raw_item.get("id") or call_id),
            "call_id": call_id,
            "name": Constants.ToolNames.TOOL_SEARCH,
            "arguments": json.dumps(arguments_obj, ensure_ascii=False),
        }

    @staticmethod
    def _is_tool_search_output_item(item: Any) -> bool:
        if isinstance(item, Mapping):
            return item.get("type") == "tool_search_output"
        return getattr(item, "type", None) == "tool_search_output"

    @staticmethod
    def _is_tool_search_call_item(item: Any) -> bool:
        if isinstance(item, Mapping):
            return item.get("type") == "tool_search_call"
        return getattr(item, "type", None) == "tool_search_call"

    @staticmethod
    def _is_empty_tool_search_arguments(arguments: Any) -> bool:
        normalized = _OpenAIToolSearchBridgePatch._tool_search_arguments_object(arguments)
        return normalized == {}

    @staticmethod
    def _message_requires_patch(message: Mapping[str, Any]) -> bool:
        role = message.get("role")
        if role == "tool" and DeferredToolSearchCodec.find_output_block(message.get("content")) is not None:
            return True
        if role == "assistant":
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                return any(
                    isinstance(tool_call, Mapping)
                    and DeferredToolSearchCodec.get_tool_call_marker(tool_call) is not None
                    for tool_call in tool_calls
                )
        return False

    @staticmethod
    def requires_request_patch(messages: Sequence[Mapping[str, Any]]) -> bool:
        return any(_OpenAIToolSearchBridgePatch._message_requires_patch(message) for message in messages)

    @staticmethod
    def has_tool_search_response_items(output_items: Sequence[Any]) -> bool:
        return any(
            _OpenAIToolSearchBridgePatch._tool_search_call_to_function_item(item) is not None
            or _OpenAIToolSearchBridgePatch._is_tool_search_output_item(item)
            for item in output_items
        )

    @staticmethod
    def preprocess_response_output_items(
        output_items: list[Any],
    ) -> tuple[list[Any], bool]:
        normalized: list[Any] = []
        changed = False
        for item in output_items:
            mapped_tool_search = _OpenAIToolSearchBridgePatch._tool_search_call_to_function_item(item)
            if mapped_tool_search is not None:
                normalized.append(mapped_tool_search)
                changed = True
                continue

            if _OpenAIToolSearchBridgePatch._is_tool_search_output_item(item):
                changed = True
                continue

            normalized.append(item)
        return normalized, changed

    @staticmethod
    def preprocess_stream_chunk(
        parsed_chunk: dict[str, Any] | BaseModel,
    ) -> dict[str, Any] | BaseModel:
        if isinstance(parsed_chunk, BaseModel):
            original_chunk: dict[str, Any] | BaseModel = parsed_chunk
            chunk = cast(dict[str, Any], parsed_chunk.model_dump())
        elif isinstance(parsed_chunk, Mapping):
            original_chunk = parsed_chunk
            chunk = dict(parsed_chunk)
        else:
            return parsed_chunk

        event_type = chunk.get("type")
        if event_type in {"response.output_item.added", "response.output_item.done"}:
            raw_item = chunk.get("item")
            if (
                event_type == "response.output_item.added"
                and _OpenAIToolSearchBridgePatch._is_tool_search_call_item(raw_item)
                and _OpenAIToolSearchBridgePatch._is_empty_tool_search_arguments(
                    raw_item.get("arguments") if isinstance(raw_item, Mapping) else getattr(raw_item, "arguments", None)
                )
            ):
                return {"type": "we0.tool_search_call.pending"}

            mapped_item = _OpenAIToolSearchBridgePatch._tool_search_call_to_function_item(raw_item)
            if mapped_item is None:
                return original_chunk
            patched_chunk = copy.deepcopy(dict(chunk))
            if event_type == "response.output_item.done":
                patched_chunk["type"] = "response.output_item.added"
            patched_chunk["item"] = mapped_item
            if patched_chunk.get("type") == "response.output_item.added":
                patched_chunk["arguments"] = mapped_item.get("arguments", "")
            return patched_chunk

        if event_type == "response.completed":
            response = chunk.get("response")
            if not isinstance(response, Mapping):
                return original_chunk
            output_items = response.get("output")
            if not isinstance(output_items, list):
                return original_chunk
            patched_output, changed = _OpenAIToolSearchBridgePatch.preprocess_response_output_items(
                output_items,
            )
            if not changed:
                return original_chunk
            patched_chunk = copy.deepcopy(dict(chunk))
            patched_response = dict(response)
            patched_response["output"] = patched_output
            patched_chunk["response"] = patched_response
            return patched_chunk

        return original_chunk

    @staticmethod
    def _merge_instructions(
        existing: str | None,
        incoming: str | None,
    ) -> str | None:
        if not incoming:
            return existing
        if not existing:
            return incoming
        return f"{existing} {incoming}"

    @staticmethod
    def _extend_from_original_convert(
        self: Any,
        convert_fn: Any,
        *,
        message: Mapping[str, Any],
        input_items: list[Any],
        instructions: str | None,
    ) -> str | None:
        converted_items, converted_instructions = convert_fn(self, [copy.deepcopy(dict(message))])
        input_items.extend(converted_items)
        return _OpenAIToolSearchBridgePatch._merge_instructions(
            instructions,
            converted_instructions,
        )

    @staticmethod
    def _append_tool_result_message(
        self: Any,
        *,
        tool_call_id: Any,
        content: Any,
        input_items: list[Any],
    ) -> None:
        tool_search_output = DeferredToolSearchCodec.find_output_block(content)
        if tool_search_output is None:
            raise ValueError("tool_search_output block expected")

        loaded_tools = tool_search_output.get("tools")
        loaded_tools_list = [
            dict(tool)
            for tool in (loaded_tools or [])
            if isinstance(tool, Mapping)
        ]
        input_items.append(
            {
                "type": "tool_search_output",
                "call_id": tool_call_id,
                "execution": tool_search_output.get("execution", "client"),
                "status": tool_search_output.get("status", "completed"),
                "tools": self._convert_tools_to_responses_format(loaded_tools_list),
            }
        )
        remaining_content = DeferredToolSearchCodec.strip_output_block(content)
        if remaining_content:
            input_items.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": self._convert_content_to_responses_format(
                        remaining_content,
                        "assistant",
                    ),
                }
            )

    @staticmethod
    def _append_assistant_tool_calls(
        *,
        message: Mapping[str, Any],
        input_items: list[Any],
    ) -> None:
        from litellm.completion_extras.litellm_responses_transformation.transformation import (
            _get_reasoning_items,
            _reasoning_item_to_response_input,
        )

        for reasoning_item in _get_reasoning_items(cast(Any, message)):
            input_items.append(_reasoning_item_to_response_input(reasoning_item))

        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list):
            return

        for tool_call in tool_calls:
            if not isinstance(tool_call, Mapping):
                raise ValueError(f"tool call not supported: {tool_call}")
            marker = DeferredToolSearchCodec.get_tool_call_marker(tool_call)
            function = tool_call.get("function")
            if marker and function:
                input_items.append(
                    {
                        "type": "tool_search_call",
                        "call_id": tool_call["id"],
                        "arguments": _OpenAIToolSearchBridgePatch._tool_search_arguments_object(
                            function.get("arguments"),
                        ),
                        "execution": marker.get("execution", "client"),
                        "status": "completed",
                    }
                )
                continue
            if function:
                input_tool_call: Dict[str, Any] = {
                    "type": "function_call",
                    "call_id": tool_call["id"],
                }
                if "name" in function:
                    input_tool_call["name"] = function["name"]
                if "arguments" in function:
                    input_tool_call["arguments"] = function["arguments"]
                input_items.append(input_tool_call)
                continue
            raise ValueError(f"tool call not supported: {tool_call}")

    @staticmethod
    def wrap_request(convert_fn: Any) -> Any:
        def _wrapped(self, messages: list[dict[str, Any]]) -> tuple[list[Any], str | None]:
            if not _OpenAIToolSearchBridgePatch.requires_request_patch(messages):
                return convert_fn(self, messages)

            input_items: list[Any] = []
            instructions: str | None = None

            for message in messages:
                if not _OpenAIToolSearchBridgePatch._message_requires_patch(message):
                    instructions = _OpenAIToolSearchBridgePatch._extend_from_original_convert(
                        self,
                        convert_fn,
                        message=message,
                        input_items=input_items,
                        instructions=instructions,
                    )
                    continue

                role = message.get("role")
                if role == "tool":
                    _OpenAIToolSearchBridgePatch._append_tool_result_message(
                        self,
                        tool_call_id=message.get("tool_call_id"),
                        content=message.get("content"),
                        input_items=input_items,
                    )
                    continue

                if role == "assistant":
                    _OpenAIToolSearchBridgePatch._append_assistant_tool_calls(
                        message=message,
                        input_items=input_items,
                    )
                    continue

                instructions = _OpenAIToolSearchBridgePatch._extend_from_original_convert(
                    self,
                    convert_fn,
                    message=message,
                    input_items=input_items,
                    instructions=instructions,
                )

            return input_items, instructions

        return _wrapped

    @staticmethod
    def wrap_response(transform_fn: Any) -> Any:
        def _wrapped(self, *args, **kwargs):
            if "raw_response" in kwargs:
                raw_response = kwargs["raw_response"]
                output_items = getattr(raw_response, "output", None)
                if isinstance(output_items, list):
                    patched_output, changed = _OpenAIToolSearchBridgePatch.preprocess_response_output_items(
                        list(output_items),
                    )
                    if changed:
                        kwargs["raw_response"] = raw_response.model_copy(
                            update={"output": patched_output},
                        )
            elif len(args) >= 2:
                mutable_args = list(args)
                raw_response = mutable_args[1]
                output_items = getattr(raw_response, "output", None)
                if isinstance(output_items, list):
                    patched_output, changed = _OpenAIToolSearchBridgePatch.preprocess_response_output_items(
                        list(output_items),
                    )
                    if changed:
                        mutable_args[1] = raw_response.model_copy(
                            update={"output": patched_output},
                        )
                        args = tuple(mutable_args)
            return transform_fn(self, *args, **kwargs)

        return _wrapped

    @staticmethod
    def wrap_stream(translate_fn: Any) -> Any:
        def _wrapped(parsed_chunk: dict[str, Any] | BaseModel):
            return translate_fn(
                _OpenAIToolSearchBridgePatch.preprocess_stream_chunk(parsed_chunk),
            )

        return _wrapped


def _patch_litellm_openai_tool_search_bridge() -> None:
    try:
        from litellm.completion_extras.litellm_responses_transformation import transformation as _tx

        if getattr(_tx.LiteLLMResponsesTransformationHandler, "_we0_tool_search_patch", False):
            return

        cast(Any, _tx.LiteLLMResponsesTransformationHandler).convert_chat_completion_messages_to_responses_api = (
            _OpenAIToolSearchBridgePatch.wrap_request(
                _tx.LiteLLMResponsesTransformationHandler.convert_chat_completion_messages_to_responses_api
            )
        )
        cast(Any, _tx.LiteLLMResponsesTransformationHandler).transform_response = (
            _OpenAIToolSearchBridgePatch.wrap_response(
                _tx.LiteLLMResponsesTransformationHandler.transform_response
            )
        )
        cast(Any, _tx.OpenAiResponsesToChatCompletionStreamIterator).translate_responses_chunk_to_openai_stream = staticmethod(
            _OpenAIToolSearchBridgePatch.wrap_stream(
                _tx.OpenAiResponsesToChatCompletionStreamIterator.translate_responses_chunk_to_openai_stream
            )
        )
        cast(Any, _tx.LiteLLMResponsesTransformationHandler)._we0_tool_search_patch = True
        logger.debug("litellm openai tool_search bridge patch applied")
    except Exception as e:
        logger.warning(f"litellm openai tool_search bridge patch failed: {e}")


_patch_litellm_openai_tool_search_bridge()


# ---------------------------------------------------------------------------
# Provider / model resolution
# ---------------------------------------------------------------------------

class LLMParams(BaseModel):
    """litellm.acompletion 所需的最小参数集"""
    model: str  # e.g. "openai/gpt-4o" or "anthropic/claude-sonnet-4-5-20250929"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    max_tokens: Optional[int] = None


def resolve_llm_params(model_card: ModelCard) -> LLMParams:
    """ModelCard → litellm 调用参数。"""
    provider_family = model_card.provider_family
    api_key = model_card.provider_api_key
    base_url = model_card.provider_base_url

    if provider_family is None:
        provider_card = model_card_manager.get_active_provider(model_card.provider_id)
        provider_family = provider_card.family
        api_key = provider_card.api_key or None
        base_url = provider_card.base_url or None

    litellm_model = _build_litellm_model(
        provider_family=provider_family,
        model_card=model_card,
    )
    logger.debug(f"litellm model: {litellm_model}")
    return LLMParams(
        model=litellm_model,
        api_key=api_key or None,
        base_url=base_url or None,
        max_tokens=model_card.get_max_tokens(),
    )


@lru_cache(maxsize=256)
def _supports_responses_api(provider_family: str, model_id: str) -> bool:
    normalized_provider = provider_family.strip().lower()
    if not normalized_provider:
        return False

    try:
        provider_enum = litellm.LlmProviders(normalized_provider)
    except Exception:
        return False

    try:
        responses_api_provider_config = litellm.ProviderConfigManager.get_provider_responses_api_config(
            provider=provider_enum,
            model=model_id,
        )
    except Exception:
        return False

    return responses_api_provider_config is not None


def _build_litellm_model(provider_family: str, model_card: ModelCard) -> str:
    model_id = _normalize_model_id_for_provider(provider_family, model_card)
    if model_id.startswith("responses/"):
        return f"{provider_family}/{model_id}"

    if model_card.get_mode() == "responses" and _supports_responses_api(provider_family, model_id):
        return f"{provider_family}/responses/{model_id}"

    return f"{provider_family}/{model_id}"


def _normalize_model_id_for_provider(provider_family: str, model_card: ModelCard) -> str:
    normalized = model_card.id.strip().lstrip("/")
    provider_prefix = f"{provider_family.strip().lower()}/"
    provider_id = str(model_card.provider_id or "").strip().lower()
    if (
        provider_family.strip().lower() == "anthropic"
        and provider_id
        and provider_id != "anthropic"
        and normalized.lower().startswith(provider_prefix)
    ):
        return normalized
    if normalized.lower().startswith(provider_prefix):
        normalized = normalized[len(provider_prefix):]
    return normalized


class LLMInput(BaseModel):
    """Base input shared by streaming and non-streaming LLM calls."""

    provider_id: str
    model_id: str
    messages: List[Dict[str, Any]]
    system: Optional[List[str]] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    max_tokens: Optional[int] = None
    user_message: Optional[Any] = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class StreamInput(LLMInput):
    """Input for streaming LLM calls (main agent loop)."""

    session_id: str
    abort: asyncio.Event
    agent: Optional[str] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[str] = None
    apply_reasoning_defaults: bool = True
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None
    thinking: AnthropicThinkingParam | None = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_body: Optional[Dict[str, Any]] = None
    cache_strategy: Literal["default", "off", "last_user_only"] = "default"


class CompletionInput(LLMInput):
    """Input for non-streaming LLM calls (memory extraction, title gen, etc.)."""
    session_id: str = "completion"
    agent: Optional[str] = None
    apply_reasoning_defaults: bool = True
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None
    thinking: AnthropicThinkingParam | None = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_body: Optional[Dict[str, Any]] = None
    cache_strategy: Literal["default", "off", "last_user_only"] = "off"


class CompletionOutput(BaseModel):
    text: str = ""
    usage: Optional[Dict[str, Any]] = None
    provider_metadata: Optional[Any] = None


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

    prepared = await _prepare_call(stream_input)

    request_kwargs: dict[str, Any] = {
        "model": prepared.model,
        "api_key": prepared.api_key,
        "base_url": prepared.base_url,
        "messages": prepared.messages,
        "temperature": prepared.temperature,
        "top_p": prepared.top_p,
        "max_tokens": prepared.max_tokens,
        "reasoning_effort": _serialize_reasoning_effort(prepared.reasoning_effort),
        "verbosity": prepared.verbosity,
        "thinking": cast(Any, prepared.thinking),
        "extra_headers": prepared.extra_headers,
        "extra_body": prepared.extra_body,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if prepared.tools is not None:
        request_kwargs["tools"] = prepared.tools
    if prepared.tool_choice is not None and prepared.tools:
        request_kwargs["tool_choice"] = prepared.tool_choice
    if prepared.top_k is not None:
        request_kwargs["top_k"] = prepared.top_k

    await _apply_chat_request_hooks(prepared, request_kwargs)
    _drop_empty_extra_body(request_kwargs)
    response = await litellm.acompletion(**request_kwargs)

    # Race with abort: abort_task created once (permanently ready after Event set),
    # each chunk creates new next_task to avoid duplicate abort coroutines
    llm_aiter = cast(AsyncIterator[Any], response).__aiter__()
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


class PreparedLLMCall(BaseModel):
    model: str
    session_id: str
    messages: List[Dict[str, Any]]
    runtime_model: RuntimeModelRef
    runtime_provider: ProviderContext
    runtime_message: RuntimeUserMessage
    agent: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    max_tokens: Optional[int] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[str] = None
    reasoning_effort: ReasoningEffortSetting | None = None
    verbosity: Verbosity | None = None
    thinking: AnthropicThinkingParam | None = None
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_body: Dict[str, Any] = Field(default_factory=dict)


def _drop_empty_extra_body(request_kwargs: dict[str, Any]) -> None:
    extra_body = request_kwargs.get("extra_body")
    if not isinstance(extra_body, dict) or extra_body:
        return
    request_kwargs.pop("extra_body", None)


def _serialize_reasoning_effort(
        value: ReasoningEffortSetting | Mapping[str, Any] | None,
) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value) or None
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(exclude_none=True)
        if isinstance(dumped, Mapping):
            return dict(dumped) or None
    return value


async def _apply_chat_request_hooks(
        prepared: PreparedLLMCall,
        request_kwargs: dict[str, Any],
) -> None:
    # Run transport-level hooks against the fully assembled outbound request,
    # so plugins observe and mutate the closest-to-wire baseline.
    chat_params = await PluginManager.trigger(
        "chat.params",
        ChatParamsHookInput(
            sessionID=prepared.session_id,
            agent=prepared.agent,
            model=prepared.runtime_model,
            provider=prepared.runtime_provider,
            message=prepared.runtime_message,
        ),
        ChatParamsHookOutput(
            temperature=cast(Optional[float], request_kwargs.get("temperature")),
            topP=cast(Optional[float], request_kwargs.get("top_p")),
            topK=cast(Optional[int], request_kwargs.get("top_k")),
            options=copy.deepcopy(cast(dict[str, Any], request_kwargs.get("extra_body") or {})),
        ),
    )

    chat_headers = await PluginManager.trigger(
        "chat.headers",
        ChatHeadersHookInput(
            sessionID=prepared.session_id,
            agent=prepared.agent,
            model=prepared.runtime_model,
            provider=prepared.runtime_provider,
            message=prepared.runtime_message,
        ),
        ChatHeadersHookOutput(
            headers=dict(cast(dict[str, str], request_kwargs.get("extra_headers") or {})),
        ),
    )

    request_kwargs["temperature"] = chat_params.temperature
    request_kwargs["top_p"] = chat_params.topP
    request_kwargs["extra_headers"] = chat_headers.headers
    request_kwargs["extra_body"] = copy.deepcopy(chat_params.options)
    _drop_empty_extra_body(request_kwargs)
    if chat_params.topK is None:
        request_kwargs.pop("top_k", None)
    else:
        request_kwargs["top_k"] = chat_params.topK


async def _prepare_call(
        llm_input: Union[StreamInput, CompletionInput],
) -> PreparedLLMCall:
    def _downgrade_deferred_tool_context(
            messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        downgraded = copy.deepcopy(messages)
        rebuilt_messages: list[dict[str, Any]] = []
        pending_search_summaries: dict[str, str] = {}
        pending_group_summaries: list[str] = []
        inside_tool_group = False

        def flush_pending_group_summaries() -> None:
            nonlocal inside_tool_group
            if pending_search_summaries:
                pending_group_summaries.extend(
                    summary
                    for summary in pending_search_summaries.values()
                    if summary
                )
                pending_search_summaries.clear()
            for summary in pending_group_summaries:
                rebuilt_messages.append(
                    {
                        "role": "assistant",
                        "content": summary,
                    }
                )
            pending_group_summaries.clear()
            inside_tool_group = False

        for message in downgraded:
            if message.get("role") != "tool" and (
                    inside_tool_group or pending_group_summaries or pending_search_summaries
            ):
                flush_pending_group_summaries()

            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, list):
                inside_tool_group = True
                kept_tool_calls: list[Any] = []
                for tool_call in tool_calls:
                    if not isinstance(tool_call, Mapping):
                        kept_tool_calls.append(tool_call)
                        continue

                    stripped_tool_call = DeferredToolSearchCodec.strip_tool_call_marker(tool_call)
                    if DeferredToolSearchCodec.is_tool_search_tool_call(stripped_tool_call):
                        call_id = DeferredToolSearchCodec.tool_call_id(stripped_tool_call)
                        if call_id:
                            pending_search_summaries[call_id] = DeferredToolSearchCodec.build_search_summary(
                                DeferredToolSearchCodec.tool_search_query(stripped_tool_call),
                            )
                        continue
                    kept_tool_calls.append(stripped_tool_call)

                if kept_tool_calls:
                    message["tool_calls"] = kept_tool_calls
                    rebuilt_messages.append(message)
                    continue
                message.pop("tool_calls", None)

            if message.get("role") == "tool":
                tool_call_id = str(message.get("tool_call_id") or "").strip()
                plain_result_summary = DeferredToolSearchCodec.build_plain_text_result_summary(
                    message.get("content"),
                )
                search_summary = pending_search_summaries.pop(tool_call_id, "")
                if search_summary or DeferredToolSearchCodec.is_deferred_tool_result_content(message.get("content")):
                    # notes: unsupported targets get a pure assistant-text reconstruction here,
                    # while the persisted ToolPart metadata remains untouched for later restore.
                    # The summary is flushed after the current tool-result group, so surviving
                    # non-search tool calls keep their normal assistant -> tool adjacency.
                    combined_summary = "\n\n".join(
                        part for part in [search_summary, plain_result_summary] if part
                    )
                    if combined_summary:
                        pending_group_summaries.append(combined_summary)
                    continue

            content = message.get("content")
            if not isinstance(content, list):
                if isinstance(content, str) and not content.strip() and message.get("role") == "assistant":
                    continue
                rebuilt_messages.append(message)
                continue
            referenced_tools: list[str] = []
            kept_blocks: list[Any] = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "tool_reference":
                        tool_name = str(block.get("tool_name") or "").strip()
                        if tool_name:
                            referenced_tools.append(tool_name)
                        continue
                    if block.get("type") == DeferredToolSearchCodec.OUTPUT_BLOCK_TYPE:
                        summary = DeferredToolSearchCodec.build_activated_summary(
                            loaded_tools=[
                                dict(tool)
                                for tool in (block.get("tools") or [])
                                if isinstance(tool, Mapping)
                            ],
                        )
                        if summary:
                            kept_blocks.append({"type": "text", "text": summary})
                        continue
                kept_blocks.append(block)
            if not referenced_tools:
                if kept_blocks is not content:
                    message["content"] = kept_blocks
                rebuilt_messages.append(message)
                continue

            plain_summary = "\n\n".join(
                part for part in [
                    DeferredToolSearchCodec.build_activated_summary(references=referenced_tools),
                    DeferredToolSearchCodec.build_plain_text_result_summary(kept_blocks),
                ] if part
            )
            if plain_summary:
                rebuilt_messages.append(
                    {
                        "role": "assistant",
                        "content": plain_summary,
                    }
                )

        for summary in pending_search_summaries.values():
            rebuilt_messages.append(
                {
                    "role": "assistant",
                    "content": summary,
                }
                )

        if inside_tool_group or pending_group_summaries or pending_search_summaries:
            flush_pending_group_summaries()

        return rebuilt_messages

    model_card = model_card_manager.find_model(llm_input.model_id, llm_input.provider_id)
    llm_params = resolve_llm_params(model_card)

    session_id = llm_input.session_id
    agent = llm_input.agent
    provider_family: Optional[str] = None
    provider = None
    extra_headers = model_card.resolve_extra_headers(llm_input.extra_headers)
    try:
        provider = model_card_manager.get_active_provider(llm_input.provider_id)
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

    runtime_model = RuntimeModelRef.from_model_card(
        provider_id=llm_input.provider_id,
        model_id=llm_input.model_id,
        model_card=model_card,
        provider_family=provider_family,
    )
    runtime_message = RuntimeUserMessage.from_user_message(
        llm_input.user_message,
        session_id=session_id,
        agent=agent,
        provider_id=llm_input.provider_id,
        model_id=llm_input.model_id,
    )
    runtime_provider = ProviderContext.from_provider_card(provider)
    active_deferred_transport = DeferredToolSearchCodec.transport_for_model(
        provider_family=provider_family,
        model_mode=model_card.get_mode(),
        model_id=model_card.id,
        supports_defer=model_card.supports("defer_loading"),
    )

    transformed_system = await PluginManager.trigger(
        "experimental.chat.system.transform",
        ExperimentalChatSystemTransformHookInput(
            sessionID=session_id,
            model=runtime_model,
        ),
        ExperimentalChatSystemTransformHookOutput(system=list(llm_input.system or [])),
    )

    system_msgs: List[Dict[str, Any]] = [
        {"role": "system", "content": s}
        for s in transformed_system.system
    ]
    all_messages = system_msgs + llm_input.messages
    all_messages = transform_message(
        all_messages,
        llm_input.provider_id,
        llm_input.model_id,
        llm_input.cache_strategy,
    )
    if active_deferred_transport == "none":
        all_messages = _downgrade_deferred_tool_context(all_messages)

    if llm_input.apply_reasoning_defaults:
        reasoning_effort = copy.deepcopy(
            model_card.resolve_reasoning_effort(llm_input.reasoning_effort)
        )
        verbosity = model_card.resolve_verbosity(llm_input.verbosity)
        thinking = copy.deepcopy(model_card.resolve_thinking(llm_input.thinking))
    else:
        reasoning_effort = copy.deepcopy(llm_input.reasoning_effort)
        verbosity = llm_input.verbosity
        thinking = copy.deepcopy(llm_input.thinking)
    tools = llm_input.tools if isinstance(llm_input, StreamInput) else None
    tool_choice = llm_input.tool_choice if isinstance(llm_input, StreamInput) else None

    return PreparedLLMCall(
        model=llm_params.model,
        session_id=session_id,
        messages=all_messages,
        runtime_model=runtime_model,
        runtime_provider=runtime_provider,
        runtime_message=runtime_message,
        agent=agent,
        api_key=llm_params.api_key,
        base_url=llm_params.base_url,
        temperature=llm_input.temperature,
        top_p=llm_input.top_p,
        top_k=None,
        max_tokens=llm_input.max_tokens,
        tools=copy.deepcopy(tools),
        tool_choice=tool_choice,
        reasoning_effort=reasoning_effort,
        verbosity=verbosity,
        thinking=thinking,
        extra_headers=dict(extra_headers),
        extra_body=copy.deepcopy(llm_input.extra_body or {}),
    )


# ---------------------------------------------------------------------------
# Non-streaming completion (for tool-model tasks: memory extraction, etc.)
# ---------------------------------------------------------------------------

async def completion_full(completion_input: CompletionInput) -> CompletionOutput:
    """Non-streaming completion with usage/metadata preserved."""
    prepared = await _prepare_call(completion_input)

    request_kwargs: dict[str, Any] = {
        "model": prepared.model,
        "api_key": prepared.api_key,
        "base_url": prepared.base_url,
        "messages": prepared.messages,
        "temperature": prepared.temperature,
        "top_p": prepared.top_p,
        "max_tokens": prepared.max_tokens,
        "reasoning_effort": _serialize_reasoning_effort(prepared.reasoning_effort),
        "verbosity": prepared.verbosity,
        "thinking": cast(Any, prepared.thinking),
        "extra_headers": prepared.extra_headers,
        "extra_body": prepared.extra_body,
        "stream": False,
    }
    if prepared.top_k is not None:
        request_kwargs["top_k"] = prepared.top_k

    await _apply_chat_request_hooks(prepared, request_kwargs)
    _drop_empty_extra_body(request_kwargs)
    response = await litellm.acompletion(**request_kwargs)

    response_obj = cast(Any, response)
    choice_message = response_obj.choices[0].message
    content = choice_message.content or ""
    if isinstance(content, list):
        text_parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str):
                    text_parts.append(text)
        content = "".join(text_parts)

    response_usage = getattr(response, "usage", None)
    usage = response_usage.model_dump() if response_usage is not None else None
    provider_metadata = (
            getattr(choice_message, "provider_specific_fields", None)
            or getattr(response, "provider_specific_fields", None)
    )
    return CompletionOutput(
        text=content,
        usage=usage,
        provider_metadata=provider_metadata,
    )


async def completion(completion_input: CompletionInput) -> str:
    """Non-streaming completion — same provider routing as ``stream()``.

    Returns the assistant's text content.
    """
    result = await completion_full(completion_input)
    return result.text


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
            chunk_usage = getattr(chunk, "usage", None)
            if chunk_usage is not None:
                usage = chunk_usage.model_dump()

            chunk_choices = getattr(chunk, "choices", None) or []
            if not chunk_choices:
                continue

            choice: StreamingChoices = chunk_choices[0]
            delta: Delta = choice.delta
            chunk_finish_reason: Optional[str] = choice.finish_reason
            provider_meta: Optional[Dict[str, Any]] = (
                    getattr(delta, "provider_specific_fields", None)
                    or getattr(chunk, "provider_specific_fields", None)
            )
            chunk_id: str = chunk.id or ""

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
                    if resolved_id and tc_name:
                        tool_names[resolved_id] = tc_name
                    if resolved_id and tc_args:
                        tool_raw[resolved_id] = tool_raw.get(resolved_id, "") + tc_args
                        yield EventToolInputDelta(
                            id=resolved_id,
                            delta=tc_args,
                            provider_metadata=provider_meta,
                        )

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
                        yield EventToolInputEnd(id=call_id, provider_metadata=provider_meta)
                        if raw_args:
                            try:
                                parsed = json.loads(raw_args)
                            except json.JSONDecodeError as e:
                                raise ValueError(
                                    f"Invalid streamed tool input for {tool_names.get(call_id) or call_id}: {raw_args}"
                                ) from e
                        else:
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
