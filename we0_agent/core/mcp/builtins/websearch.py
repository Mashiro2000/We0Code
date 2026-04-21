from textwrap import dedent
from typing import Dict, Any, List

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.client.jina.client import JinaAsyncClient
from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.mcp.context import ToolContext

mcp = FastMCP()

description = dedent("""\
- Allows the agent to search the web and use the results to inform responses
- Provides up-to-date information for current events and recent data
- Returns search result information formatted as search result blocks
- Use this tool for accessing information beyond the knowledge cutoff
- Searches are performed automatically within a single API call

Usage notes:
  - Domain filtering is supported to include or block specific websites""").strip()


def _format_results(results: List[Dict[str, Any]]) -> str:
    if not results:
        return "No results found."

    lines = [f"Found {len(results)} search results:\n"]
    for i, item in enumerate(results, 1):
        title = item.get("title", "")
        snippet = item.get("snippet", "")
        link = item.get("link", "")
        lines.append(f"{i}. **{title}**")
        lines.append(f"   {snippet}")
        lines.append(f"   Link: {link}\n")

    return "\n".join(lines)


@mcp.tool(name=Constants.ToolNames.WEB_SEARCH, description=description)
async def web_search(query: str, ctx: ToolContext) -> ToolResult:
    # permission check
    await ctx.tool_ask(
        permission=Constants.PermissionNames.WEB_SEARCH,
        patterns=[query],
        always=[query],
        metadata={"query": query},
    )

    await ctx.tool_metadata(title=f"Web search: {query}")

    # validate
    if not query or not query.strip():
        raise ToolError("Search query cannot be empty")
    if len(query) > 500:
        raise ToolError("Search query is too long (max 500 characters)")

    api_key = SettingsStore.current().common.services.jina.api_key
    if not api_key:
        raise ToolError("Jina API key not configured in ~/.we0claw/settings.json common.services.jina.apiKey")

    try:
        async with JinaAsyncClient(api_key=api_key) as client:
            response = await client.search.search(
                query=query,
                num=5,
                with_links_summary=True,
                with_images_summary=False,
                return_format="markdown",
                no_cache=True,
            )

        # extract results
        results: List[Dict[str, Any]] = []
        if isinstance(response, dict):
            data = response.get("data", [])
            if not isinstance(data, list):
                data = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                snippet = item.get("description", "") or item.get("content", "")
                if len(snippet) > 200:
                    snippet = snippet[:197] + "..."
                results.append({
                    "title": item.get("title", ""),
                    "snippet": snippet,
                    "link": item.get("url", ""),
                })

        formatted = _format_results(results)
        logger.info(f"[WebSearch] Query '{query}' returned {len(results)} results")

        return ToolResult(content=[TextContent(type="text", text=formatted)])

    except ToolError:
        raise
    except Exception as e:
        logger.error(f"[WebSearch] Search failed for '{query}': {type(e).__name__}: {e}")
        raise ToolError(f"Search failed: {type(e).__name__}: {e}")
