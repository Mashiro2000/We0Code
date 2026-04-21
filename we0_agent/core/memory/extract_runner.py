"""Path 1 — Extract Memories Agent.

1:1 with Claude Code's ``Zi1()`` / ``initExtractMemories()``
(binary offset ~78946889).

After each assistant turn, fork a background agent session that reads the
recent conversation and autonomously decides whether to create/update memory
files using Read/Write/Bash tools.

Usage::

    runner = ExtractMemoriesRunner()

    # called at the end of each turn inside SessionPrompt.loop()
    asyncio.ensure_future(runner.execute(session_id, messages))
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.memory.constants import (
    EXTRACT_DEFAULT_TURN_THRESHOLD,
    EXTRACT_FORK_LABEL,
)
from we0_agent.core.memory.fork_launcher import MemoryForkLauncher
from we0_agent.core.memory.memory_scan import MemoryManifestScanner
from we0_agent.core.memory.session_gate import AutoMemorySessionGate
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.session.helper.loop_helper import CompactionModelHistoryBuilder, messages_to_model
from we0_agent.core.session.message import (
    AssistantMessage,
    ToolPart,
)
from we0_agent.core.session.runtime_lane import RuntimeGate
from we0_agent.core.session.session import MessageWithParts, Session

# ---------------------------------------------------------------------------
# CC K19() — extract agent instruction prefix
# ---------------------------------------------------------------------------

_EXTRACT_AGENT_PREFIX = (
    "You are now acting as the memory extraction subagent. Any prior "
    "instruction to not write memory files applies to the main conversation "
    "— in this role, writing is your job. Analyze the most recent ~{msg_count} "
    "messages above and use them to update your persistent memory systems."
)


class StashedExtractContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    messages: List[MessageWithParts]
    memory_dir: str


class ExtractMemoriesRunner:
    """Per-turn memory extraction via fork-agent.

    Instantiate once per :meth:`SessionPrompt.loop` invocation and call
    :meth:`execute` after each completed assistant turn.
    """

    def __init__(self) -> None:
        self._last_uuid: str | None = None
        self._turn_count: int = 0
        self._threshold: int = EXTRACT_DEFAULT_TURN_THRESHOLD
        self._running: bool = False
        self._stashed: StashedExtractContext | None = None

    async def execute(
        self,
        session_id: str,
        messages: List[MessageWithParts],
        memory_dir: str,
        *,
        is_trailing_run: bool = False,
    ) -> None:
        """Check conditions and fork an extract-memories agent if appropriate.

        This method is fire-and-forget safe — all exceptions are caught and logged.
        """
        started_run = False
        try:
            if self._running:
                logger.info("[ExtractMemories] extraction in progress — stashing trailing run")
                self._stashed = StashedExtractContext(
                    session_id=session_id,
                    messages=messages,
                    memory_dir=memory_dir,
                )
                return

            self._running = True
            started_run = True
            await self._execute_inner(
                session_id, messages, memory_dir, is_trailing_run=is_trailing_run,
            )
        except Exception as exc:
            logger.warning("[ExtractMemories] failed: {}", exc)
        finally:
            if not started_run:
                return
            self._running = False
            stashed = self._stashed
            if stashed is not None:
                self._stashed = None
                logger.info("[ExtractMemories] running trailing extraction for stashed context")
                await self.execute(
                    stashed.session_id,
                    stashed.messages,
                    stashed.memory_dir,
                    is_trailing_run=True,
                )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _execute_inner(
        self,
        session_id: str,
        messages: List[MessageWithParts],
        memory_dir: str,
        *,
        is_trailing_run: bool = False,
    ) -> None:
        if not messages:
            return

        row = await Session.get(session_id)
        decision = await RuntimeGate.auto_memory_decision(
            session_id,
            session_row=row,
        )
        if decision is not None:
            logger.debug("[ExtractMemories] skip — {}", decision.code)
            return
        if not AutoMemorySessionGate.is_enabled(session_id, row):
            logger.debug("[ExtractMemories] skip — session {} is not auto-memory eligible", session_id)
            return
        session_history = await Session.stream_messages(session_id)
        messages = CompactionModelHistoryBuilder.build(
            current_messages=messages,
            session_messages=session_history,
        )

        # ① Skip if conversation already wrote memory files (CC Gi1())
        if self._conversation_wrote_memory_files(messages, memory_dir):
            logger.info("[ExtractMemories] skip — conversation already wrote to memory files")
            self._update_last_uuid(messages)
            return

        # ② Turn-count threshold (CC tengu_bramble_lintel)
        if not is_trailing_run:
            self._turn_count += 1
            if self._turn_count < self._threshold:
                return
        self._turn_count = 0

        # ③ Build extract prompt (CC K19 + O19 style — user message only)
        new_msg_count = self._count_new_messages(messages)
        existing_memories = MemoryManifestScanner.format_manifest(
            await MemoryManifestScanner.scan(memory_dir)
        )
        prompt = _build_extract_prompt(
            memory_dir,
            new_msg_count,
            existing_memories=existing_memories,
        )

        # ④ Fork background agent session
        # Serialize parent messages → fork_context_messages (CC's cacheSafeParams.forkContextMessages)
        # The fork agent sees the parent conversation so it can analyze "messages above".
        fork_context_messages = messages_to_model(messages)

        logger.info(
            "[ExtractMemories] forking agent — {} new messages",
            new_msg_count,
        )
        await _fork_memory_agent(
            parent_session_id=session_id,
            memory_dir=memory_dir,
            prompt=prompt,
            fork_label=EXTRACT_FORK_LABEL,
            fork_context_messages=fork_context_messages,
            runtime_label=RuntimeLabel.EXTRACT_MEMORY,
        )

        self._update_last_uuid(messages)

    def _count_new_messages(self, messages: List[MessageWithParts]) -> int:
        """Count messages since ``_last_uuid``."""
        if self._last_uuid is None:
            return len(messages)
        for i, mwp in enumerate(messages):
            if mwp.info.id == self._last_uuid:
                return len(messages) - i - 1
        return len(messages)

    def _update_last_uuid(self, messages: List[MessageWithParts]) -> None:
        if messages:
            self._last_uuid = messages[-1].info.id

    def _conversation_wrote_memory_files(
        self,
        messages: List[MessageWithParts],
        memory_dir: str,
    ) -> bool:
        """Check if recent tool-use Write calls targeted the memory directory.

        1:1 with CC's ``Gi1()`` — if the main conversation already wrote to
        memory files, the extract agent should not duplicate that work.
        """
        cursor_found = self._last_uuid is None
        for mwp in messages:
            if not cursor_found:
                if mwp.info.id == self._last_uuid:
                    cursor_found = True
                continue
            if not isinstance(mwp.info, AssistantMessage):
                continue
            for part in mwp.parts:
                if not isinstance(part, ToolPart):
                    continue
                if part.tool not in (Constants.ToolNames.EDIT, Constants.ToolNames.WRITE):
                    continue
                tool_input = part.state.input if part.state else {}
                file_path = tool_input.get("filepath", tool_input.get("file_path", ""))
                if isinstance(file_path, str) and MemoryToolFilter.is_path_within_memory_dir(
                    file_path, memory_dir,
                ):
                    return True
        return False


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------


def _build_extract_prompt(
    memory_dir: str,  # noqa: ARG001 — reserved for future use
    new_msg_count: int,
    *,
    existing_memories: str = "",
) -> str:
    """Build the user-message prompt sent to the extract fork-agent.

    1:1 with CC's ``O19(msg_count)`` which returns:
      K19(msg_count) + save_instruction + memory_types + what_not_to_save + how_to_save

    NOTE: In CC, the fork agent inherits the parent session's system prompt
    (which already contains the full auto-memory section via cacheSafeParams).
    The extract prompt is just a *user message* with instructions. In our
    current architecture (Session.create fork), the child session also gets
    the auto-memory system prompt, so we keep this prompt concise.
    """
    from we0_agent.core.memory.memory_types import (
        HOW_TO_SAVE_PROMPT,
        MEMORY_TYPES_PROMPT,
        WHAT_NOT_TO_SAVE_PROMPT,
    )

    manifest = (
        "\n\n## Existing memory files\n\n"
        f"{existing_memories}\n\n"
        "Check this list before writing — update an existing file rather than creating a duplicate."
        if existing_memories.strip()
        else ""
    )
    parts = [
        _EXTRACT_AGENT_PREFIX.format(msg_count=new_msg_count),
        "",
        "Available tools: Read, Grep, Glob, read-only Bash (ls/find/cat/stat/wc/head/tail "
        "and similar), and Edit/Write for paths inside the memory directory only. "
        "All other tools will be denied.",
        "",
        "You have a limited turn budget. Edit requires a prior Read of the same file, "
        "so the efficient strategy is: first issue all reads for files you might update, "
        "then issue all writes/edits in parallel. Do not interleave reads and writes "
        "across multiple turns.",
        "",
        "You MUST only use content from the last "
        f"~{new_msg_count} messages to update your persistent memories. "
        "Do not waste turns investigating or verifying that content further — "
        "no source-code grepping, no repo exploration, no git commands."
        f"{manifest}",
        "",
        "If the user explicitly asks you to remember something, save it immediately "
        "as whichever type fits best. If they ask you to forget something, find and "
        "remove the relevant entry.",
        "",
        MEMORY_TYPES_PROMPT,
        WHAT_NOT_TO_SAVE_PROMPT,
        "",
        HOW_TO_SAVE_PROMPT,
    ]
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Fork agent helper
# ---------------------------------------------------------------------------


async def _fork_memory_agent(
    *,
    parent_session_id: str,
    memory_dir: str,
    prompt: str,
    fork_label: str,
    fork_context_messages: Optional[List[Dict[str, Any]]] = None,
    runtime_label: RuntimeLabel,
) -> Optional[Any]:
    """Fork a restricted child session for memory operations.

    *fork_context_messages* are pre-serialized model messages from the parent
    session. They are prepended to every API call inside the fork's loop,
    giving the extract agent visibility into the parent conversation (1:1 with
    CC's ``cacheSafeParams.forkContextMessages``). No DB writes, no system
    prompt changes — cache-safe.
    """
    prepared = await MemoryForkLauncher.prepare(
        parent_session_id=parent_session_id,
        memory_dir=memory_dir,
        prompt=prompt,
        fork_label=fork_label,
        runtime_label=runtime_label,
    )
    try:
        result = await MemoryForkLauncher.run(
            prepared,
            fork_context_messages=fork_context_messages,
        )
        logger.info("[ExtractMemories] fork-agent completed session={}", prepared.session_id)
        return result
    except Exception as exc:
        logger.warning("[ExtractMemories] fork-agent failed: {}", exc)
        return None
