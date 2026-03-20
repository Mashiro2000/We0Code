"""Memory tools — Recall + OperateMemory.

Recall: LLM can actively search past conversations and stored knowledge.
OperateMemory: LLM can explicitly store or delete memories on user request.

1:1 with Alma's Recall and OperateMemory tools.
"""
from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.memory.reasoning import MemoryReasoningService
from we0_agent.core.memory.retrieval import MemoryRetrieval
from we0_agent.core.memory.service import MemoryService
from we0_agent.core.session.session import Session

mcp = FastMCP()


async def _is_incognito(ctx: ToolContext | None) -> bool:
    if ctx is None:
        return False
    try:
        row = await Session.get(ctx.tool_session_id)
    except LookupError:
        logger.debug("[MemoryTool] skipped incognito lookup without Instance context")
        return False
    except Exception as exc:
        logger.debug("[MemoryTool] incognito lookup failed: {}", exc)
        return False
    return bool(row and getattr(row, "is_incognito", False))


def _incognito_disabled_result() -> ToolResult:
    return ToolResult(
        content=[TextContent(
            type="text",
            text="Memory is disabled in this session because incognito mode is on.",
        )],
    )


# ---------------------------------------------------------------------------
# Recall — LLM actively searches memories
# ---------------------------------------------------------------------------

recall_description = dedent("""\
Search your memory for information from past conversations, user preferences, or stored knowledge.

Use this tool when:
- The user asks about something discussed in a previous conversation
- You need to recall user preferences, habits, or personal information
- The user asks "do you remember...", "what did I say about...", "my name is..."
- You want to check if you have relevant context before answering

The search uses semantic similarity — describe what you're looking for in natural language.

Parameters:
- query: What to search for (natural language, English recommended for best results)
- limit: Maximum number of memories to return (default: use configured memory.maxRetrievedMemories)
""").strip()


@mcp.tool(name="Recall", description=recall_description)
async def recall(
        query: str,
        limit: int | None = None,
        ctx: ToolContext | None = None,
) -> ToolResult:
    """Search semantic memory for relevant past information."""
    if await _is_incognito(ctx):
        return _incognito_disabled_result()

    if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
        return ToolResult(
            content=[TextContent(type="text",
                                 text="Memory system is not enabled. Set settings.memory.enabled=true in ~/.we0claw/config.json.")],
        )

    if limit is not None and limit < 1:
        limit = None

    results = await MemoryRetrieval.search(
        query,
        limit=limit,
        user_id=ctx.tool_user_id if ctx else None,
    )

    if not results:
        return ToolResult(
            content=[TextContent(type="text", text=f"No memories found for: {query}")],
            structured_content={"memories": [], "query": query},
        )

    memories = []
    lines = [f"Found {len(results)} relevant memories:\n"]
    for i, entry in enumerate(results, 1):
        durability = entry.metadata.durability
        tag = f" [{durability}]" if durability == "temporary" else ""
        lines.append(f"{i}. {entry.content}{tag} (score: {entry.score:.2f})")
        memories.append({
            "id": entry.id,
            "content": entry.content,
            "score": round(entry.score, 3),
            "durability": durability,
            "created_at": entry.created_at,
        })

    return ToolResult(
        content=[TextContent(type="text", text="\n".join(lines))],
        structured_content={"memories": memories, "query": query},
    )


# ---------------------------------------------------------------------------
# OperateMemory — LLM explicitly stores or deletes memories
# ---------------------------------------------------------------------------

operate_memory_description = dedent("""\
Store or delete a memory based on explicit user request.

Use this tool ONLY when the user explicitly asks you to remember or forget something:
- "Remember that I prefer dark mode"
- "Forget my old email address"
- "Save this: my project deadline is March 30th"
- "Don't remember that anymore"

Do NOT use this tool for automatic memory extraction — that happens automatically after conversations.

Parameters:
- operation: "add" or "delete"
- content: The memory text to store, or a description of what to delete
- durability: "permanent" or "temporary" (only for "add", default: "permanent")

For corrections or updates, delete the outdated fact first, then add the new fact.
""").strip()


@mcp.tool(name="OperateMemory", description=operate_memory_description)
async def operate_memory(
        operation: str,
        content: str,
        durability: str = "permanent",
        ctx: ToolContext | None = None,
) -> ToolResult:
    """Store or delete a memory based on user request."""
    if await _is_incognito(ctx):
        return _incognito_disabled_result()

    if not MemoryService.is_initialized() or not MemoryService._is_memory_enabled():
        return ToolResult(
            content=[TextContent(type="text",
                                 text="Memory system is not enabled. Set settings.memory.enabled=true in ~/.we0claw/config.json.")],
        )

    content = content.strip()
    if not content:
        return ToolResult(
            content=[TextContent(type="text", text="Content cannot be empty.")],
        )

    if operation == "add":
        entry = await MemoryService.add(
            content,
            session_id=ctx.tool_session_id if ctx else None,
            user_id=ctx.tool_user_id if ctx else None,
            metadata={"source": "explicit", "durability": durability},
        )
        return ToolResult(
            content=[TextContent(type="text", text=f"Remembered: {content}")],
            structured_content={"operation": "add", "id": entry.id, "content": content},
        )

    elif operation == "delete":
        delete_result = await MemoryReasoningService.delete_by_description(
            content,
            user_id=ctx.tool_user_id if ctx else None,
        )
        if not delete_result.candidates:
            return ToolResult(
                content=[TextContent(type="text", text=f"No matching memories found for: {content}")],
                structured_content={"operation": "delete", "deleted": 0},
            )

        if not delete_result.deleted:
            return ToolResult(
                content=[TextContent(type="text",
                                     text=f"Found similar memories but none were selected as precise matches. Memories found:\n" +
                                          "\n".join(
                                              f"- {candidate.content} (score: {candidate.score:.2f})"
                                              for candidate in delete_result.candidates
                                          ))],
                structured_content={"operation": "delete", "deleted": 0},
            )

        deleted_contents = [entry.content for entry in delete_result.deleted]
        return ToolResult(
            content=[TextContent(type="text", text=f"Forgot {len(delete_result.deleted)} memory(ies):\n" +
                                                   "\n".join(f"- {c}" for c in deleted_contents))],
            structured_content={
                "operation": "delete",
                "deleted": len(delete_result.deleted),
                "contents": deleted_contents,
            },
        )

    else:
        return ToolResult(
            content=[TextContent(
                type="text",
                text=(
                    f"Unknown operation: {operation}. Use 'add' or 'delete'. "
                    "For corrections, delete the old fact and add the new one."
                ),
            )],
        )
