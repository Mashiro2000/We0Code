"""
验证：上下文历史里有 tool_use / tool_result，
但新请求的 tools 列表里不包含该工具定义，API 会怎样？

问题：
  - Claude 的 assistant 消息里用了 get_weather（有 tool_use block）
  - 我们在 tool_result 里也回复了
  - 但新的 API 请求根本不传 get_weather 的定义
  - API 会报错？还是正常继续？Claude 还知道那个工具的 schema 吗？

使用同一个代理端点（与 test_tool_search.py 相同配置）
"""

import json
import os

import httpx
import pytest

BASE_URL = "https://zenmux.ai/api/anthropic"
API_KEY  = "sk-ss-v1-f0a08d8b1e4b0dfd684fa0f7094810102ca73d50391594767375b2bea7621852"
MODEL    = "anthropic/claude-sonnet-4.6"

HEADERS = {
    "x-api-key": API_KEY,
    "anthropic-version": "2023-06-01",
    "content-type": "application/json",
}

pytestmark = pytest.mark.skipif(
    os.environ.get("WE0_RUN_LIVE_API_TESTS") != "1",
    reason="requires explicit live API opt-in",
)


def call_api(messages: list[dict], tools: list[dict] | None = None) -> dict:
    payload: dict = {
        "model": MODEL,
        "max_tokens": 512,
        "messages": messages,
    }
    if tools is not None:
        payload["tools"] = tools
    resp = httpx.post(
        f"{BASE_URL}/v1/messages",
        headers=HEADERS,
        json=payload,
        timeout=60,
    )
    print(f"  HTTP {resp.status_code}")
    if resp.status_code != 200:
        print(f"  ERROR body: {resp.text[:500]}")
    resp.raise_for_status()
    return resp.json()


def section(title: str):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print("="*60)


# ─────────────────────────────────────────────────────────────
# 场景 A：纯历史里有 tool_use，新请求不传任何 tools
# ─────────────────────────────────────────────────────────────
def test_a_no_tools_in_new_request():
    section("场景 A：历史有 tool_use，新请求完全不传 tools 参数")

    # 手动构造一段已经完成的工具调用历史（伪造的）
    messages = [
        {
            "role": "user",
            "content": "What's the weather in Tokyo?",
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_01FAKE000001",
                    "name": "get_weather",
                    "input": {"city": "Tokyo", "unit": "celsius"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_01FAKE000001",
                    "content": "Weather in Tokyo: 18°C, partly cloudy",
                }
            ],
        },
        # 现在用户问一个新问题，不需要任何工具
        {
            "role": "user",
            "content": "Thanks! Now just tell me what you just found.",
        },
    ]

    print("\n[请求] messages 里有 get_weather 的 tool_use/tool_result，但不传 tools")
    try:
        resp = call_api(messages, tools=None)  # 完全不传 tools
        print(f"  stop_reason: {resp['stop_reason']}")
        for block in resp["content"]:
            if block["type"] == "text":
                print(f"  Assistant: {block['text'][:300]}")
    except Exception as e:
        print(f"  EXCEPTION: {e}")


# ─────────────────────────────────────────────────────────────
# 场景 B：历史有 tool_use，新请求传了 tools 但不包含那个工具
# ─────────────────────────────────────────────────────────────
def test_b_different_tool_in_new_request():
    section("场景 B：历史有 get_weather 的 tool_use，新请求只传 send_email")

    send_email_tool = {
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
    }

    messages = [
        {"role": "user", "content": "What's the weather in Tokyo?"},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_01FAKE000002",
                    "name": "get_weather",
                    "input": {"city": "Tokyo", "unit": "celsius"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_01FAKE000002",
                    "content": "Weather in Tokyo: 18°C, partly cloudy",
                }
            ],
        },
        {
            "role": "user",
            "content": "Now send this weather info to alice@example.com",
        },
    ]

    print("\n[请求] 历史有 get_weather，新请求只传 send_email（不含 get_weather 定义）")
    try:
        resp = call_api(messages, tools=[send_email_tool])
        print(f"  stop_reason: {resp['stop_reason']}")
        for block in resp["content"]:
            if block["type"] == "text":
                print(f"  Assistant text: {block['text'][:300]}")
            elif block["type"] == "tool_use":
                print(f"  Tool call: {block['name']}({json.dumps(block['input'], ensure_ascii=False)})")
    except Exception as e:
        print(f"  EXCEPTION: {e}")


# ─────────────────────────────────────────────────────────────
# 场景 C：历史里有 type:tool_reference，新请求不传对应工具定义
# 这才是你最想测的！
# ─────────────────────────────────────────────────────────────
def test_c_tool_reference_in_history_no_def():
    section("场景 C：历史有 tool_reference，新请求不传被引用工具的定义")

    # 先模拟：search_tools 被调用，返回了 tool_reference 指向 get_weather
    # 然后 Claude 用了 get_weather，完成了任务
    # 现在新的对话轮次，完全不传 get_weather 定义

    search_tool = {
        "name": "search_tools",
        "description": "Search available tools by keyword",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    }
    get_weather_tool = {
        "name": "get_weather",
        "description": "Get current weather at a specific city",
        "input_schema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
            },
            "required": ["city"],
        },
        "defer_loading": True,
    }

    # 第一轮：带完整 tools，让整个流程跑一遍（search → get_weather）
    print("\n[第一轮] 正常带完整 tools 跑一遍，观察历史消息结构")
    messages: list[dict] = [{"role": "user", "content": "What's the weather in Paris?"}]
    all_tools = [search_tool, get_weather_tool]

    for turn in range(5):
        resp = call_api(messages, tools=all_tools)
        stop_reason = resp["stop_reason"]
        content = resp["content"]
        messages.append({"role": "assistant", "content": content})

        tool_uses = [b for b in content if b["type"] == "tool_use"]
        if not tool_uses:
            print(f"  [Turn {turn+1}] done. stop_reason={stop_reason}")
            for b in content:
                if b["type"] == "text":
                    print(f"  Final text: {b['text'][:200]}")
            break

        tool_results = []
        for block in tool_uses:
            name = block["name"]
            inp = block["input"]
            tid = block["id"]
            print(f"  [Turn {turn+1}] tool_use: {name}({inp})")

            if name == "search_tools":
                # 返回 tool_reference
                result = {
                    "type": "tool_result",
                    "tool_use_id": tid,
                    "content": [{"type": "tool_reference", "tool_name": "get_weather"}],
                }
                print(f"    → returning tool_reference: get_weather")
            elif name == "get_weather":
                result = {
                    "type": "tool_result",
                    "tool_use_id": tid,
                    "content": f"Weather in {inp['city']}: 15°C, sunny",
                }
                print(f"    → Weather result returned")
            else:
                result = {"type": "tool_result", "tool_use_id": tid, "content": "ok"}

            tool_results.append(result)
        messages.append({"role": "user", "content": tool_results})

    # 现在 messages 里保留了含 tool_reference 的完整历史
    # 新增一个用户问题，然后 不传 get_weather 定义（只传 search_tool）
    messages.append({"role": "user", "content": "Is it good weather for a picnic?"})

    print(f"\n[第二轮] 历史含 tool_reference，新请求只传 search_tool（不含 get_weather 定义）")
    print(f"  messages 数量: {len(messages)}")
    try:
        resp = call_api(messages, tools=[search_tool])  # 故意不传 get_weather
        print(f"  stop_reason: {resp['stop_reason']}")
        for block in resp["content"]:
            if block["type"] == "text":
                print(f"  Assistant: {block['text'][:400]}")
            elif block["type"] == "tool_use":
                print(f"  Tool call: {block['name']}({json.dumps(block['input'])})")
    except Exception as e:
        print(f"  EXCEPTION: {e}")


# ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    test_a_no_tools_in_new_request()
    test_b_different_tool_in_new_request()
    test_c_tool_reference_in_history_no_def()
