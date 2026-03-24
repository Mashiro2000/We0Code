"""
基于项目的 ToolSearch 集成 debug 脚本

流程：
1. 初始化 MCPServerManager（加载所有 builtin，含 ToolSearch）
2. 调用 ToolResolver.resolve() 构建工具列表
3. 打印 litellm_tools：确认 lazy 工具有 defer_loading=True，ToolSearch 没有
4. 模拟调用 ToolSearch，打印 ToolExecutionResult
5. 模拟 prompt.py 里的 tool_reference 构建逻辑，打印最终 content

直接用 IDE 打断点 debug。
"""
import asyncio
import json

# ── 项目初始化 ─────────────────────────────────────────────────────────────────

async def _test_body():
    from we0_agent.core.mcp.mcp_manager import MCPServerManager
    from we0_agent.core.session.tool_resolver import ToolResolver
    from we0_agent.common.constants.constants import Constants

    # Step 2: 确认 provider_id / model_id
    provider_id = "anthropic-like"
    model_id = "anthropic/claude-sonnet-4.6"

    print(f"\n{'='*60}")
    print(f"provider_id={provider_id}  model_id={model_id}")
    print(f"supports defer_loading: {ToolResolver.supports_feature(provider_id, model_id, 'defer_loading')}")
    print(f"provider family: {ToolResolver.get_provider_family(provider_id)}")

    # Step 3: 构建工具列表，检查 defer_loading 分布
    all_tools = await MCPServerManager.get_tools()
    lazy_names = MCPServerManager.get_lazy_tool_names(all_tools)

    print(f"\n{'='*60}")
    print(f"Total tools: {len(all_tools)}")
    print(f"Lazy tool names ({len(lazy_names)}): {sorted(lazy_names)}")
    print(f"ToolSearch in lazy_names: {Constants.ToolNames.TOOL_SEARCH in lazy_names}")

    # Step 4: 模拟 ToolResolver.resolve() 里的 build_tool_schema
    supports_defer = ToolResolver.supports_feature(provider_id, model_id, "defer_loading")
    schemas = [
        ToolResolver.build_tool_schema(t, "agent desc", supports_defer, lazy_names)
        for t in all_tools
        if supports_defer or t.name != Constants.ToolNames.TOOL_SEARCH
    ]

    deferred = [s for s in schemas if s.get("defer_loading")]
    not_deferred = [s for s in schemas if not s.get("defer_loading")]

    print(f"\n{'='*60}")
    print(f"Schemas with defer_loading=True ({len(deferred)}):")
    for s in deferred:
        print(f"  - {s['function']['name']}")
    print(f"\nSchemas without defer_loading ({len(not_deferred)}):")
    for s in not_deferred:
        print(f"  - {s['function']['name']}")

    # Step 5: 直接调用 keyword_search 伪造 ToolResult，跳过权限
    print(f"\n{'='*60}")
    print("Simulating ToolSearch (bypassing permission)...")

    from fastmcp.tools.tool import ToolResult
    from mcp.types import TextContent
    from we0_agent.core.mcp.builtins.tool_search import keyword_search, get_deferred_tools

    query = "read file"
    deferred = await get_deferred_tools()
    matches = keyword_search(deferred, query, 5)

    if matches:
        lines = [f"{i + 1}. {name}" for i, name in enumerate(matches)]
        output_text = (
            f'Found {len(matches)} deferred tool{"s" if len(matches) != 1 else ""} '
            f'matching "{query}":\n\n' + "\n".join(lines)
        )
        result = ToolResult(
            content=[TextContent(type="text", text="")],
            structured_content={"tool_references": matches},
        )
    else:
        available = "\n".join(sorted(deferred)) or "(none)"
        output_text = f'No deferred tools matched "{query}".\n\nAvailable deferred tools:\n{available}'
        result = ToolResult(content=[TextContent(type="text", text=output_text)])

    print(f"query: {query!r}")
    print(f"keyword_search matches: {matches}")
    print(f"content: {[c.text for c in result.content if hasattr(c, 'text')]}")
    print(f"structured_content: {result.structured_content}")

    tool_references = None
    if isinstance(result.structured_content, dict):
        sc = dict(result.structured_content)
        tool_references = sc.pop("tool_references", None)
    print(f"tool_references: {tool_references}")

    # Step 6: 模拟 prompt.py 里 tool_reference content 构建
    print(f"\n{'='*60}")
    print("Simulating prompt.py _run_one content building...")

    output_for_model = "".join(
        text
        for c in result.content
        if isinstance((text := getattr(c, "text", None)), str)
    )

    if tool_references and ToolResolver.supports_feature(provider_id, model_id, "defer_loading"):
        match ToolResolver.get_provider_family(provider_id):
            case "anthropic":
                content = [
                    {"type": "tool_reference", "tool_name": n}
                    for n in tool_references
                ]
                if output_for_model:
                    content.append({"type": "text", "text": output_for_model})
            case _:
                content = output_for_model
    else:
        content = output_for_model

    print(f"Final content to send to Anthropic:")
    print(json.dumps(content, indent=2, ensure_ascii=False))

    # Step 7: 用 litellm 打真实请求，验证 defer_loading + tool_reference 端到端
    print(f"\n{'='*60}")
    print("Step 7: Real litellm completion with defer_loading...")

    import litellm

    # 从 models.toml 里读取 provider 配置
    from we0_agent.core.provider.model_provider import model_card_manager
    provider = model_card_manager.get_active_provider(provider_id)

    litellm_model = model_id  # "anthropic/claude-sonnet-4.6"
    litellm_api_base = getattr(provider, "base_url", None)
    litellm_api_key = getattr(provider, "api_key", None)

    print(f"model: {litellm_model}")
    print(f"api_base: {litellm_api_base}")

    # 构建 tools：ToolSearch (not deferred) + 几个 deferred 工具
    sample_tools = []
    not_deferred_count = 0
    deferred_count = 0
    for s in schemas:
        fname = s["function"]["name"]
        is_deferred = s.get("defer_loading", False)
        if is_deferred:
            if deferred_count < 5:  # 只取5个 deferred，避免 token 太多
                sample_tools.append(s)
                deferred_count += 1
        else:
            sample_tools.append(s)
            not_deferred_count += 1

    print(f"Sending {len(sample_tools)} tools ({not_deferred_count} not-deferred, {deferred_count} deferred)")

    response = await litellm.acompletion(
        model=litellm_model,
        api_base=litellm_api_base,
        api_key=litellm_api_key,
        messages=[{"role": "user", "content": "Please read the file README.md"}],
        tools=sample_tools,
        extra_headers={"anthropic-beta": "advanced-tool-use-2025-11-20"},
    )

    print(f"\nResponse stop_reason: {response.choices[0].finish_reason}")
    msg = response.choices[0].message
    print(f"Response content: {msg.content}")
    print(f"Response tool_calls: {msg.tool_calls}")


if __name__ == "__main__":
    import os
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.project.bootstrap import instance_bootstrap

    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    asyncio.run(Instance.provide(cwd, _test_body, init=instance_bootstrap))
