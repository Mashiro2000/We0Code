import asyncio
from textwrap import dedent

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from loguru import logger
from mcp.types import TextContent

from we0_agent.common.client.jina.client import JinaAsyncClient
from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.agent.agent import Agent
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.web_permission_scope import WebPermissionScope
from we0_agent.core.session.llm import StreamInput, stream as llm_stream
from we0_agent.core.session.message import UserMessage
from we0_agent.core.session.runtime_lane import RuntimeLaneRegistry
from we0_agent.core.session.session import Session

mcp = FastMCP()

MAX_CONTENT_LENGTH = 25_000

description = dedent("""\
- Fetches content from a specified URL and processes it using an AI model
- Takes a URL and a prompt as input
- Fetches the URL content, converts HTML to markdown
- Processes the content with the prompt using a small, fast model
- Returns the model's response about the content
- Use this tool when you need to retrieve and analyze web content

Usage notes:
  - The URL must be a fully-formed valid URL
  - HTTP URLs will be automatically upgraded to HTTPS
  - The prompt should describe what information you want to extract from the page
  - This tool is read-only and does not modify any files
  - Results may be summarized if the content is very large""").strip()


async def analyze_with_llm(
        content: str,
        prompt: str,
        url: str,
        provider_id: str,
        model_id: str,
        session_id: str,
) -> str:
    """用 url_analyzer agent 的 prompt 通过 llm_stream 分析网页内容"""
    agent = await Agent.get("url_analyzer")
    system_prompt = agent.prompt if agent else ""

    messages = [
        {"role": "user", "content": f"Here is the content from {url}:\n\n{content}\n\nUser request: {prompt}"},
    ]

    abort = asyncio.Event()
    stream_input = StreamInput(
        provider_id=provider_id,
        model_id=model_id,
        system=[system_prompt] if system_prompt else None,
        messages=messages,
        session_id=session_id,
        abort=abort,
        temperature=agent.temperature if agent else 0.3,
        top_p=agent.top_p if agent else None,
    )

    text = ""
    try:
        with RuntimeLaneRegistry.enter(label=RuntimeLabel.URL_ANALYZER):
            async for chunk in llm_stream(stream_input):
                delta = chunk.choices[0].delta
                if delta.content:
                    text += delta.content
    except Exception as e:
        logger.error(f"[WebFetch] LLM analysis failed: {type(e).__name__}: {e}")
        return content  # fallback: 返回原始内容

    return text or content


@mcp.tool(name=Constants.ToolNames.WEB_FETCH, description=description)
async def web_fetch(url: str, prompt: str, ctx: ToolContext) -> ToolResult:
    normalized_url = WebPermissionScope.normalize_url(url)

    # permission check
    await ctx.tool_ask(
        permission=Constants.PermissionNames.WEB_FETCH,
        patterns=[normalized_url],
        always=WebPermissionScope.always_patterns(normalized_url),
        metadata={"url": normalized_url, "prompt": prompt[:100]},
    )

    # validate url
    if not normalized_url:
        raise ToolError("URL cannot be empty")
    url_lower = normalized_url.lower()
    if not (url_lower.startswith("http://") or url_lower.startswith("https://")):
        raise ToolError("URL must start with http:// or https://")

    # validate prompt
    if not prompt or not prompt.strip():
        raise ToolError("Prompt cannot be empty")

    api_key = SettingsStore.current().common.services.jina.api_key
    if not api_key:
        raise ToolError("Jina API key not configured in ~/.we0claw/settings.json common.services.jina.apiKey")

    try:
        # 1. Jina Reader 抓取网页 → markdown
        async with JinaAsyncClient(api_key=api_key) as client:
            response = await client.read.read_url(
                url=normalized_url,
                return_format="markdown",
                no_cache=True,
                timeout_seconds=30,
                with_links_summary=False,
                with_images_summary=False,
            )

            content = ""
            if isinstance(response, dict):
                data = response.get("data", response)
                if isinstance(data, dict):
                    content = data.get("content", "") or data.get("text", "") or data.get("markdown", "")
                elif isinstance(data, str):
                    content = data
                if not content:
                    content = response.get("content", "") or response.get("text", "") or response.get("markdown", "")
            else:
                content = str(response)

        if not content:
            return ToolResult(content=[TextContent(type="text", text="No content could be extracted from the URL.")])

        await ctx.tool_metadata(title=f"{normalized_url}")

        # truncate before LLM analysis
        if len(content) > MAX_CONTENT_LENGTH:
            content = content[:MAX_CONTENT_LENGTH] + "\n\n[Content truncated due to length]"

        logger.info(f"[WebFetch] Fetched {len(content)} chars from {normalized_url}, analyzing with LLM...")

        # 2. LLM 分析 — 从 ctx 获取当前 session 的 provider/model 信息

        session_id = ctx.tool_session_id
        msgs = await Session.stream_messages(session_id)

        provider_id, model_id = "", ""
        for mwp in reversed(msgs):
            if isinstance(mwp.info, UserMessage) and mwp.info.model:
                provider_id = mwp.info.model.provider_id
                model_id = mwp.info.model.model_id
                break

        if provider_id and model_id:
            analysis = await analyze_with_llm(content=content, prompt=prompt, url=normalized_url, provider_id=provider_id,
                                              model_id=model_id, session_id=session_id)
        else:
            # fallback: 无法获取 model 信息，直接返回原始内容
            logger.warning("[WebFetch] Could not determine model info, returning raw content")
            analysis = f"Content from {normalized_url}:\n\n{content}"

        return ToolResult(content=[TextContent(type="text", text=analysis)])

    except ToolError:
        raise
    except Exception as e:
        logger.error(f"[WebFetch] Failed to fetch {normalized_url}: {type(e).__name__}: {e}")
        raise ToolError(f"Failed to fetch URL: {type(e).__name__}: {e}")
