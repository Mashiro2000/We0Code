"""
验证 defer_loading + tool_reference 配合机制的最小 demo

流程：
1. 工具库里有很多工具，全部标记 defer_loading=True
2. 提供一个自定义 search_tool（普通工具，不 deferred），用我们自己的算法计算相关性
3. Claude 调用 search_tool(query=...) 时，我们在 tool_result 里返回 tool_reference blocks
4. API 自动把对应的 deferred 工具定义展开给 Claude，Claude 再去调用真实工具

使用 resources/models.toml 里的 anthropic-like provider:
  base_url = https://zenmux.ai/api/anthropic
  api_key   = sk-ss-v1-...
  model     = anthropic/claude-sonnet-4.6
"""

import json
import httpx

# ── 配置 ──────────────────────────────────────────────────────────────────────
BASE_URL = "https://zenmux.ai/api/anthropic"
API_KEY  = "sk-ss-v1-f0a08d8b1e4b0dfd684fa0f7094810102ca73d50391594767375b2bea7621852"
MODEL    = "anthropic/claude-sonnet-4.6"

HEADERS = {
    "x-api-key": API_KEY,
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}

# ── 工具库（全部 deferred） ───────────────────────────────────────────────────
TOOL_CATALOG: list[dict] = [
    {
        "name": "get_weather",
        "description": "Get current weather at a specific city",
        "input_schema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name"},
                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
            },
            "required": ["city"],
        },
        "defer_loading": True,
    },
    {
        "name": "search_files",
        "description": "Search files in the workspace by keyword",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
            },
            "required": ["query"],
        },
        "defer_loading": True,
    },
    {
        "name": "calculate_tax",
        "description": "Calculate income tax for a given amount",
        "input_schema": {
            "type": "object",
            "properties": {
                "income": {"type": "number"},
                "country": {"type": "string"},
            },
            "required": ["income"],
        },
        "defer_loading": True,
    },
    {
        "name": "send_email",
        "description": "Send an email to a recipient",
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["to", "subject", "body"],
        },
        "defer_loading": True,
    },
]

# 自定义搜索工具（不 deferred，Claude 初始可见）
SEARCH_TOOL = {
    "name": "search_tools",
    "description": (
        "Search the tool catalog to find relevant tools for a task. "
        "Call this first when you need to use a capability. "
        "Supports two query modes:\n"
        "  1. Keyword search: natural language, e.g. 'get weather for a city'\n"
        "  2. Direct select: exact tool name prefixed with 'select:', e.g. 'select:calculate_tax'"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Search query. Use natural language keywords, "
                    "or 'select:<tool_name>' to load a specific tool by exact name."
                ),
            }
        },
        "required": ["query"],
    },
    # 注意：search_tools 本身 不能 有 defer_loading
}

ALL_TOOLS = [SEARCH_TOOL] + TOOL_CATALOG


# ── 搜索算法（1:1 复刻 test.ts 逻辑） ─────────────────────────────────────────
def my_search_algorithm(query: str, top_k: int = 5) -> list[str]:
    """
    支持两种模式（同 test.ts MCPSearchTool）：

    1. select:tool_name  — 精确选取单个工具（存在则返回，不存在返回空）
    2. 关键词搜索        — 评分规则：
         名称完全匹配 +10 / 名称包含关键词 +5 / 描述包含关键词 +2
       按分数降序，返回前 top_k 个
    """
    # ── 模式 1：select: 语法 ──────────────────────────────────────────────────
    import re
    select_match = re.match(r'^select:(.+)$', query, re.IGNORECASE)
    if select_match:
        tool_name = select_match.group(1).strip()
        for tool in TOOL_CATALOG:
            if tool["name"] == tool_name:
                return [tool_name]
        return []  # 工具不存在

    # ── 模式 2：关键词搜索 ────────────────────────────────────────────────────
    keywords = [k for k in query.lower().split() if k]
    scores: list[tuple[int, str]] = []

    for tool in TOOL_CATALOG:
        name = tool["name"]
        # 把 __ / _ 替换为空格，方便关键词命中（同 ts 里的 replace(/__/g, ' ')）
        searchable_name = name.lower().replace("__", " ").replace("_", " ")
        searchable_desc = tool["description"].lower()

        score = 0
        for kw in keywords:
            if searchable_name == kw:
                score += 10          # 完全匹配工具名
            elif kw in searchable_name:
                score += 5           # 工具名包含关键词
            if kw in searchable_desc:
                score += 2           # 描述包含关键词

        if score > 0:
            scores.append((score, name))

    scores.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in scores[:top_k]]


# ── 构造 tool_result（含 tool_reference blocks） ──────────────────────────────
def make_tool_result_with_references(tool_use_id: str, tool_names: list[str]) -> dict:
    """
    自定义搜索工具的返回值。
    content 里放 tool_reference blocks，API 会自动把对应 deferred 工具定义展开给 Claude。
    """
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": [
            {"type": "tool_reference", "tool_name": name}
            for name in tool_names
        ],
    }


# ── 模拟真实工具执行 ──────────────────────────────────────────────────────────
def execute_tool(name: str, input_: dict) -> str:
    if name == "get_weather":
        return f"Weather in {input_['city']}: 22°C, sunny"
    if name == "search_files":
        return f"Found 3 files matching '{input_['query']}': a.py, b.py, c.py"
    if name == "calculate_tax":
        return f"Tax for {input_['income']} income: {input_['income'] * 0.2:.2f}"
    if name == "send_email":
        return f"Email sent to {input_['to']} with subject '{input_['subject']}'"
    return "Unknown tool"


# ── 主循环 ────────────────────────────────────────────────────────────────────
def call_api(messages: list[dict]) -> dict:
    payload = {
        "model": MODEL,
        "max_tokens": 1024,
        "tools": ALL_TOOLS,
        "messages": messages,
    }
    resp = httpx.post(
        f"{BASE_URL}/v1/messages",
        headers=HEADERS,
        json=payload,
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def run(user_message: str):
    print(f"\n{'='*60}")
    print(f"User: {user_message}")
    print("="*60)

    messages: list[dict] = [
        {"role": "user", "content": user_message}
    ]

    for turn in range(10):  # 最多 10 轮防止死循环
        response = call_api(messages)
        stop_reason = response["stop_reason"]
        content = response["content"]

        print(f"\n[Turn {turn+1}] stop_reason={stop_reason}")

        # 把 assistant 消息加入历史
        messages.append({"role": "assistant", "content": content})

        # 收集需要回复的 tool_use
        tool_uses = [block for block in content if block["type"] == "tool_use"]

        if not tool_uses:
            # 没有工具调用，打印最终文本回复
            for block in content:
                if block["type"] == "text":
                    print(f"\nAssistant: {block['text']}")
            break

        # 处理每个 tool_use
        tool_results = []
        for block in tool_uses:
            tool_name = block["name"]
            tool_input = block["input"]
            tool_use_id = block["id"]

            print(f"  → Tool call: {tool_name}({json.dumps(tool_input, ensure_ascii=False)})")

            if tool_name == "search_tools":
                # 自定义搜索：用我们自己的算法
                query = tool_input["query"]
                found = my_search_algorithm(query)
                print(f"    [search] query='{query}' → found={found}")

                if found:
                    result = make_tool_result_with_references(tool_use_id, found)
                    print(f"    [search] returning tool_reference blocks: {found}")
                else:
                    # 没找到，返回普通文本
                    result = {
                        "type": "tool_result",
                        "tool_use_id": tool_use_id,
                        "content": "No matching tools found.",
                    }
            else:
                # 真实工具执行
                output = execute_tool(tool_name, tool_input)
                print(f"    [exec] result: {output}")
                result = {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": output,
                }

            tool_results.append(result)

        # 把 tool results 作为 user 消息回复
        messages.append({"role": "user", "content": tool_results})

        if stop_reason == "end_turn" and not tool_uses:
            break

    print("\n" + "="*60)


if __name__ == "__main__":
    # 测试 1：关键词搜索，天气 → 应命中 get_weather（名称/描述含 weather/city）
    run("What's the weather like in Tokyo?")

    # 测试 2：关键词搜索，文件 → 应命中 search_files
    run("Help me find files related to authentication")

    # 测试 3：select: 精确选取 → 直接拿到 calculate_tax
    run("Calculate tax for income 100000. Use select:calculate_tax to find the tool.")

    # 测试 4：完全不相关 → 搜不到工具，Claude 自行回答
    run("Tell me a joke")