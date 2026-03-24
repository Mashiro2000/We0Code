"""
对比两个端点的 stream 事件格式：
1. OpenAI 端点: litellm.acompletion (OpenAI 格式)
2. Anthropic 端点: litellm.anthropic_interface.messages.acreate (Anthropic 原生格式)
"""
import asyncio
from collections.abc import AsyncIterator
import json
import os

API_KEY = "sk-ss-v1-f0a08d8b1e4b0dfd684fa0f7094810102ca73d50391594767375b2bea7621852"
OPENAI_BASE = "https://zenmux.ai/api/v1"
ANTHROPIC_BASE = "https://zenmux.ai/api/anthropic"
MODEL = "claude-sonnet-4-6"

MESSAGES = [{"role": "user", "content": "hi, reply in one sentence"}]


async def test_openai_stream():
    import litellm
    print("\n" + "=" * 60)
    print("OpenAI endpoint (litellm.acompletion)")
    print("=" * 60)

    response = await litellm.acompletion(
        model=f"openai/{MODEL}",
        api_key=API_KEY,
        api_base=OPENAI_BASE,
        messages=MESSAGES,
        stream=True,
        stream_options={"include_usage": True},
        max_tokens=100,
    )

    i = 0
    async for chunk in response:
        if i < 5:
            print(f"chunk[{i}]: {chunk}")
        elif i == 5:
            print("... (truncated)")
        i += 1

    print(f"Total chunks: {i}")


async def test_anthropic_stream():
    from litellm.anthropic_interface.messages import acreate
    print("\n" + "=" * 60)
    print("Anthropic endpoint (litellm.anthropic_interface.messages.acreate)")
    print("=" * 60)

    response = await acreate(
        model=MODEL,
        api_key=API_KEY,
        api_base=ANTHROPIC_BASE,
        messages=MESSAGES,
        stream=True,
        max_tokens=100,
    )

    i = 0
    assert isinstance(response, AsyncIterator)
    async for chunk in response:
        if i < 10:
            print(f"event[{i}]: type={getattr(chunk, 'type', '?')}  raw={chunk}")
        elif i == 10:
            print("... (truncated)")
        i += 1

    print(f"Total events: {i}")


if __name__ == "__main__":
    async def main():
        await test_openai_stream()
        await test_anthropic_stream()

    asyncio.run(main())
