"""Shared launcher for CC-style memory fork sessions.

Extract and dream both run as restricted child sessions with the same setup:
create a child session, install the runtime ``can_use_tool`` overlay, write
the fork prompt as a user message, then run the loop with optional parent
``fork_context_messages`` prepended to model history.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import AgentMode
from we0_agent.common.domain.entities.runtime_context import RuntimeExecutionContext, RuntimeLabel
from we0_agent.core.memory.tool_filter import MemoryToolFilter
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.session.runtime_lane import RuntimeLaneRegistry
from we0_agent.core.session.session import Session


class PreparedMemoryFork(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    prompt: str
    runtime_context: RuntimeExecutionContext


class MemoryForkLauncher:
    @staticmethod
    async def prepare(
        *,
        parent_session_id: str,
        memory_dir: str,
        prompt: str,
        fork_label: str,
        runtime_label: RuntimeLabel,
        trusted_roots: Sequence[str] | None = None,
    ) -> PreparedMemoryFork:
        session = await Session.create(
            parent_id=parent_session_id,
            title=f"[{fork_label}]",
            is_incognito=True,
        )
        overlay = MemoryToolFilter.build_overlay(memory_dir)
        overlay.trusted_roots = MemoryToolFilter.build_trusted_roots(
            memory_dir,
            *(trusted_roots or ()),
        )
        MCPServerManager.set_session_overlay(session.id, overlay)
        return PreparedMemoryFork(
            session_id=session.id,
            prompt=prompt,
            runtime_context=RuntimeLaneRegistry.for_label(runtime_label),
        )

    @staticmethod
    async def run(
        prepared: PreparedMemoryFork,
        *,
        fork_context_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Any]:
        from we0_agent.common.domain.entities.loop_input import LoopInput
        from we0_agent.core.session.helper.loop_helper import PromptInput
        from we0_agent.core.session.message import TextPart
        from we0_agent.core.session.prompt import SessionPrompt

        prompt_input = PromptInput(
            session_id=prepared.session_id,
            agent="build",
            parts=[TextPart(id="", message_id="", session_id="", text=prepared.prompt)],
            mode=AgentMode.TUI,
            no_reply=True,
            runtime_context=prepared.runtime_context,
        )
        try:
            await SessionPrompt.prompt(prompt_input)
            return await SessionPrompt.loop(LoopInput(
                session_id=prepared.session_id,
                mode=AgentMode.TUI,
                fork_context_messages=fork_context_messages,
                runtime_context=prepared.runtime_context,
            ))
        finally:
            await MemoryForkLauncher.cleanup(prepared.session_id)

    @staticmethod
    def clear(session_id: str) -> None:
        MCPServerManager.clear_session_overlay(session_id)

    @staticmethod
    async def cleanup(session_id: str) -> None:
        MemoryForkLauncher.clear(session_id)
        await Session.delete(session_id)
