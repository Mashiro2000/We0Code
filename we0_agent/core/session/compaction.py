"""Session compaction for context management."""
from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any, List, Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import SessionCompactedPayload
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.agent.agent import Agent
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ExperimentalChatMessagesTransformHookInput,
    ExperimentalChatMessagesTransformHookOutput,
    ExperimentalSessionCompactingHookInput,
    ExperimentalSessionCompactingHookOutput,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.llm import StreamInput
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeStart,
    Tokens,
    ToolPart,
    ToolStateCompleted,
    UserMessage,
)
from we0_agent.core.session.processor import SessionProcessor, ascending_id, _now

if TYPE_CHECKING:
    from we0_agent.core.session.session import MessageWithParts

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

COMPACTION_BUFFER = 20_000
PRUNE_MINIMUM = 20_000
PRUNE_PROTECT = 40_000
PRUNE_PROTECTED_TOOLS = {
    Constants.ToolNames.SKILL,
    Constants.ToolNames.SKILL.lower(),
}

from we0_agent.common.constants.constants import Constants as _C
from we0_agent.core.session.prompt_registry import prompts

_COMPACTION_PROMPT = prompts.get(_C.PromptKeys.COMPACTION_SUMMARY)


def _compaction_settings():
    return SettingsStore.current().runtime.compaction


def _build_compaction_prompt(custom_prompt: str | None) -> str:
    extra = (custom_prompt or "").strip()
    if not extra:
        return _COMPACTION_PROMPT
    return (
        f"{_COMPACTION_PROMPT}\n\n"
        "Additional instructions for this summary:\n"
        f"{extra}"
    )


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------

def _estimate_tokens(text: str) -> int:
    """Estimate token count (~4 chars/token)."""
    return max(1, len(text) // 4)


def _estimate_payload_tokens(payload: Any) -> int:
    """Estimate tokens for arbitrary model input payloads."""
    if payload is None:
        return 0
    if isinstance(payload, str):
        return _estimate_tokens(payload)
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        serialized = str(payload)
    return _estimate_tokens(serialized)


# ---------------------------------------------------------------------------
# SessionCompaction
# ---------------------------------------------------------------------------

class SessionCompaction:
    @staticmethod
    def _model_context_window(model_card: Any) -> int | None:
        if hasattr(model_card, "get_context_window"):
            return model_card.get_context_window()
        return getattr(model_card, "context_window", None)

    @staticmethod
    def _model_max_tokens(model_card: Any) -> int | None:
        if hasattr(model_card, "get_max_tokens"):
            return model_card.get_max_tokens()
        return getattr(model_card, "max_tokens", None)

    @staticmethod
    def _usable_context(provider_id: str, model_id: str) -> Optional[int]:
        try:
            model_card = model_card_manager.find_model_with_fallback(model_id, provider_id)
        except KeyError:
            return None

        context = SessionCompaction._model_context_window(model_card) or 0
        if context == 0:
            return None

        max_output = SessionCompaction._model_max_tokens(model_card) or COMPACTION_BUFFER
        compaction = _compaction_settings()
        if compaction.reserved is not None:
            return int(context * (1.0 - compaction.reserved))
        reserved = min(COMPACTION_BUFFER, max_output)
        return context - reserved

    @staticmethod
    async def is_overflow(tokens: Tokens, provider_id: str, model_id: str) -> bool:
        """Check if token usage exceeds model context limit."""
        if _compaction_settings().auto is False:
            return False

        usable = SessionCompaction._usable_context(provider_id, model_id)
        if usable is None:
            return False

        count = (
                tokens.total
                or tokens.input + tokens.output
                + (tokens.cache.read if tokens.cache else 0)
                + (tokens.cache.write if tokens.cache else 0)
        )
        return count >= usable

    @staticmethod
    async def is_input_overflow(
            messages: List[dict[str, Any]],
            provider_id: str,
            model_id: str,
            system: Optional[List[Any]] = None,
    ) -> bool:
        """Estimate whether the next model request would exceed usable context."""
        if _compaction_settings().auto is False:
            return False

        usable = SessionCompaction._usable_context(provider_id, model_id)
        if usable is None:
            return False

        estimated = sum(_estimate_payload_tokens(item) for item in (system or []))
        estimated += sum(_estimate_payload_tokens(message) for message in messages)
        return estimated >= usable

    @staticmethod
    async def prune(session_id: str) -> None:
        """Mark old tool outputs as compacted to reduce context."""
        from we0_agent.core.session.session import Session

        if _compaction_settings().prune is False:
            return
        logger.info("[compaction] pruning session={}", session_id)

        msgs = await Session.stream_messages(session_id)
        total = 0
        pruned = 0
        to_prune: List[ToolPart] = []
        turns = 0

        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage):
                turns += 1
            if turns < 2:
                continue
            if isinstance(mwp.info, AssistantMessage) and mwp.info.summary:
                break
            found_compacted = False
            for part in reversed(mwp.parts):
                if not isinstance(part, ToolPart):
                    continue
                if not isinstance(part.state, ToolStateCompleted):
                    continue
                if part.tool in PRUNE_PROTECTED_TOOLS:
                    continue
                if part.state.time.compacted is not None:
                    found_compacted = True
                    break
                estimate = _estimate_tokens(part.state.output or "")
                total += estimate
                if total > PRUNE_PROTECT:
                    pruned += estimate
                    to_prune.append(part)
            if found_compacted:
                break

        logger.info("[compaction] prune scan: total={} pruned={}", total, pruned)

        if pruned > PRUNE_MINIMUM:
            for part in to_prune:
                if isinstance(part.state, ToolStateCompleted):
                    part.state.time.compacted = _now()
                    await Session.update_part(part)
            logger.info("[compaction] pruned {} tool parts", len(to_prune))

    @staticmethod
    async def process(
            messages: "List[MessageWithParts]",
            parent_id: str,
            session_id: str,
            abort,
            auto: bool,
            prompt: str | None = None,
    ) -> str:
        """Generate summary via LLM and return "stop" or "continue"."""
        from we0_agent.core.session.session import Session
        from we0_agent.core.session.helper.loop_helper import messages_to_model

        parent_mwp = next((m for m in reversed(messages) if m.info.id == parent_id), None)
        if parent_mwp is None or not isinstance(parent_mwp.info, UserMessage):
            logger.error("[compaction] parent UserMessage not found id={}", parent_id)
            return "stop"
        user_message = parent_mwp.info

        agent = await Agent.get("compaction")
        if agent and agent.model:
            provider_id = agent.model.provider_id
            model_id = agent.model.model_id
        else:
            provider_id = user_message.model.provider_id
            model_id = user_message.model.model_id

        assistant_msg = AssistantMessage(
            id=ascending_id("message"),
            session_id=session_id,
            parent_id=parent_id,
            provider_id=provider_id,
            model_id=model_id,
            agent="compaction",
            mode="compaction",
            summary=True,
            variant=user_message.variant,
            path=MessagePath(cwd=Instance.directory(), root=Instance.worktree()),
            time=TimeCreatedCompleted(created=_now()),
            cost=0.0,
            tokens=Tokens(),
        )
        await Session.update_message(assistant_msg)

        processor = SessionProcessor(
            assistant_message=assistant_msg,
            session_id=session_id,
            abort=abort,
        )

        compacting = await PluginManager.trigger(
            "experimental.session.compacting",
            ExperimentalSessionCompactingHookInput(sessionID=session_id),
            ExperimentalSessionCompactingHookOutput(context=[], prompt=None),
        )
        prompt_text = compacting.prompt or _build_compaction_prompt(prompt)
        if compacting.prompt is None and compacting.context:
            prompt_text = "\n\n".join([prompt_text, *compacting.context])

        transformed_history = await PluginManager.trigger(
            "experimental.chat.messages.transform",
            ExperimentalChatMessagesTransformHookInput(),
            ExperimentalChatMessagesTransformHookOutput(
                messages=copy.deepcopy(messages),
            ),
        )
        model_messages = messages_to_model(
            transformed_history.messages,
            include_tool_references=False,
        )
        model_messages = model_messages + [
            {"role": "user", "content": [{"type": "text", "text": prompt_text}]},
        ]

        stream_input = StreamInput(
            provider_id=provider_id,
            model_id=model_id,
            messages=model_messages,
            session_id=session_id,
            abort=abort,
            # Anthropic rejects histories containing tool blocks when the request
            # omits the `tools` param entirely. Compaction replays full history,
            # so pass an explicit empty tools list.
            tools=[],
        )

        result = await processor.process(stream_input)

        if result == "continue" and auto:
            continue_msg_id = ascending_id("message")
            continue_msg = UserMessage(
                id=continue_msg_id,
                session_id=session_id,
                time=TimeCreated(created=_now()),
                agent=user_message.agent,
                model=user_message.model,
            )
            await Session.update_message(continue_msg)
            now = _now()
            await Session.update_part(TextPart(
                id=ascending_id("part"),
                message_id=continue_msg_id,
                session_id=session_id,
                text="Continue if you have next steps, or stop and ask for clarification if you are unsure how to proceed.",
                synthetic=True,
                time=TimeStart(start=now, end=now),
            ))

        if processor.message.error:
            return "stop"

        await Bus.publish(BusEvents.SessionCompacted, SessionCompactedPayload(session_id=session_id))
        logger.info("[compaction] compacted session={}", session_id)
        return "continue"

    @staticmethod
    async def create(
            session_id: str,
            agent: str,
            model: MessageModel,
            auto: bool,
    ) -> None:
        """Write UserMessage + CompactionPart for next loop iteration."""
        from we0_agent.core.session.session import Session

        msg_id = ascending_id("message")
        msg = UserMessage(
            id=msg_id,
            session_id=session_id,
            time=TimeCreated(created=_now()),
            agent=agent,
            model=model,
        )
        await Session.update_message(msg)
        await Session.update_part(CompactionPart(
            id=ascending_id("part"),
            message_id=msg_id,
            session_id=session_id,
            auto=auto,
        ))
