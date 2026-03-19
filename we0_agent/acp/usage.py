from __future__ import annotations

from acp.schema import Usage

from we0_agent.core.session.message import AssistantMessage, Tokens


def token_total(tokens: Tokens) -> int:
    total = tokens.total
    if total is not None:
        return max(int(total or 0), 0)

    return max(
        int(tokens.input or 0)
        + int(tokens.output or 0)
        + int(tokens.reasoning or 0)
        + int(tokens.cache.read or 0)
        + int(tokens.cache.write or 0),
        0,
    )


def build_prompt_usage(info: AssistantMessage) -> Usage | None:
    input_tokens = max(int(info.tokens.input or 0), 0)
    output_tokens = max(int(info.tokens.output or 0), 0)
    thought_tokens = max(int(info.tokens.reasoning or 0), 0)
    cached_read_tokens = max(int(info.tokens.cache.read or 0), 0)
    cached_write_tokens = max(int(info.tokens.cache.write or 0), 0)
    total_tokens = token_total(info.tokens)

    if (
            total_tokens <= 0
            and input_tokens <= 0
            and output_tokens <= 0
            and thought_tokens <= 0
            and cached_read_tokens <= 0
            and cached_write_tokens <= 0
    ):
        return None

    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        thought_tokens=thought_tokens if thought_tokens > 0 else None,
        cached_read_tokens=cached_read_tokens if cached_read_tokens > 0 else None,
        cached_write_tokens=cached_write_tokens if cached_write_tokens > 0 else None,
    )
