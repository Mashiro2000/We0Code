import re
from textwrap import dedent
from typing import List, Optional, Dict, Tuple

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.mcp_manager import MCPServerManager

mcp = FastMCP()

DEFAULT_MAX_RESULTS = 3

description = dedent("""\
Fetches full schema definitions for deferred tools so they can be called.

Deferred tools appear by name in <available-deferred-tools> messages. Until fetched, only the name is known — there is no parameter schema, so the tool cannot be invoked. This tool takes a query, matches it against the deferred tool list, and returns the matched tools' complete JSONSchema definitions inside a <functions> block. Once a tool's schema appears in that result, it is callable exactly like any tool defined at the top of the prompt.

Result format: each matched tool appears as one <function>{"description": "...", "name": "...", "parameters": {...}}</function> line inside the <functions> block — the same encoding as the tool list at the top of this prompt.

Query forms:
- "select:Read,Edit,Grep" — fetch these exact tools by name
- "notebook jupyter" — keyword search, up to max_results best matches
- "+slack send" — require "slack" in the name, rank by remaining terms

IMPORTANT rules — minimize context usage:
- If you know the tool name(s), you MUST use "select:Name1,Name2" — never use keyword search as a substitute.
- Keyword search is only for discovery when the name is unknown. Fetch at most 1-2 tools at a time; fetch more only if clearly needed.
- max_results is capped at 3. Never request more than you immediately need.""").strip()


async def get_deferred_tools(ctx: ToolContext | None = None) -> Dict[str, str]:
    from we0_agent.core.session.tool_resolver import ToolResolver

    session_id = ctx.tool_session_id if ctx is not None else None
    mode = ctx.tool_mode if ctx is not None else AgentMode.TUI
    source = ctx.tool_source if ctx is not None else None
    all_tools = ToolResolver.filter_tools_for_mode(
        await MCPServerManager.get_tools(session_id=session_id),
        mode=mode,
        source=source,
    )
    lazy_names = MCPServerManager.get_lazy_tool_names(all_tools, session_id=session_id)
    return {t.name: (t.description or "") for t in all_tools if t.name in lazy_names}


def keyword_search(deferred: Dict[str, str], query: str, max_results: int) -> List[str]:
    tokens = [k for k in query.lower().split() if k]

    required: List[str] = []
    keywords: List[str] = []
    for t in tokens:
        if t.startswith("+") and len(t) > 1:
            required.append(t[1:])
        else:
            keywords.append(t)

    results: List[Tuple[int, str]] = []
    for tool_name, tool_desc in deferred.items():
        searchable_name = " ".join(
            w for w in tool_name.lower().replace("_", " ").split()
            if w not in ("mcp", "tool")
        )
        searchable_desc = tool_desc.lower()

        if any(r not in searchable_name for r in required):
            continue

        score = 0
        for kw in keywords:
            if searchable_name == kw:
                score += 10
            elif kw in searchable_name:
                score += 5
            if kw in searchable_desc:
                score += 2

        for _ in required:
            score += 5

        if score > 0 or required:
            results.append((score, tool_name))

    results.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in results[:max_results]]


@mcp.tool(name=Constants.ToolNames.TOOL_SEARCH, description=description)
async def tool_search(
        query: str,
        ctx: ToolContext,
        max_results: Optional[int] = DEFAULT_MAX_RESULTS,
) -> ToolResult:
    await ctx.tool_ask(
        permission=Constants.PermissionNames.TOOL_SEARCH,
        patterns=[query],
        always=["*"],
        metadata={"query": query},
    )
    await ctx.tool_metadata(
        title="ToolSearch" if ctx.tool_source == ChannelSource.ACP else f"Tool search: {query}"
    )

    deferred = await get_deferred_tools(ctx)
    effective_max = min(max_results or DEFAULT_MAX_RESULTS, DEFAULT_MAX_RESULTS)

    select_match = re.match(r'^select:(.+)$', query, re.IGNORECASE)
    if select_match:
        names = [n.strip() for n in select_match.group(1).split(",") if n.strip()]
        found = [n for n in names if n in deferred]
        not_found = [n for n in names if n not in deferred]

        parts: List[str] = []
        if not_found:
            available = "\n".join(sorted(deferred)) or "(none)"
            parts.append(
                f'Not found: {", ".join(not_found)}\n\nAvailable deferred tools:\n{available}'
            )
        output = "\n\n".join(parts) if parts else ""
        return ToolResult(
            content=[TextContent(type="text", text=output)],
            structured_content={"tool_references": found} if found else None,
        )

    matches = keyword_search(deferred, query, effective_max)

    if not matches:
        available = "\n".join(sorted(deferred)) or "(none)"
        output = (
            f'No deferred tools matched "{query}".\n\n'
            f"Available deferred tools:\n{available}"
        )
        return ToolResult(content=[TextContent(type="text", text=output)])

    lines = [f'{i + 1}. {name}' for i, name in enumerate(matches)]
    return ToolResult(
        content=[],
        structured_content={"tool_references": matches},
    )
