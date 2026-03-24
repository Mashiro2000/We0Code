from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import AgentMode
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.builtins.memory import operate_memory
from we0_agent.core.memory import reasoning as reasoning_module
from we0_agent.core.memory.identity import MemoryIdentityResolver
from we0_agent.core.memory.reasoning import MemoryDeleteResult, MemoryReasoningService
from we0_agent.core.memory.retrieval import MemoryRetrieval
from we0_agent.core.memory.service import MemoryEntry, MemoryMetadata, MemoryService


def _entry(
    memory_id: str,
    content: str,
    *,
    score: float = 0.0,
    durability: str = "permanent",
) -> MemoryEntry:
    return MemoryEntry(
        id=memory_id,
        content=content,
        metadata=MemoryMetadata(durability=durability),
        created_at="2026-03-17T00:00:00+00:00",
        updated_at="2026-03-17T00:00:00+00:00",
        score=score,
    )


@pytest.mark.asyncio
async def test_delete_by_description_uses_llm_selected_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [
        _entry("mem-1", "User's email is old@example.com", score=0.91),
        _entry("mem-2", "User likes dark mode", score=0.62),
        _entry("mem-3", "User previously worked at Google", score=0.55),
    ]
    captured: dict[str, object] = {}
    deleted_ids: list[str] = []

    async def _search(query: str, **kwargs):
        captured["query"] = query
        captured["kwargs"] = kwargs
        return candidates

    async def _delete(memory_id: str) -> bool:
        deleted_ids.append(memory_id)
        return True

    async def _completion(input):
        prompt = input.messages[0]["content"]
        assert "candidate memories from the database" in prompt
        return "[1, 3]"

    monkeypatch.setattr(MemoryService, "search", staticmethod(_search))
    monkeypatch.setattr(MemoryService, "delete", staticmethod(_delete))
    monkeypatch.setattr(reasoning_module, "completion", _completion)

    result = await MemoryReasoningService.delete_by_description(
        "forget my outdated personal info",
        user_id="telegram:42",
        user_ids=["telegram:42", "discord:42"],
        provider_id="openai",
        model_id="gpt-5-mini",
    )

    assert captured["query"] == "forget my outdated personal info"
    assert captured["kwargs"] == {
        "limit": 10,
        "threshold": 0.0,
        "user_id": "telegram:42",
        "user_ids": ["telegram:42", "discord:42"],
    }
    assert deleted_ids == ["mem-1", "mem-3"]
    assert [entry.id for entry in result.deleted] == ["mem-1", "mem-3"]


@pytest.mark.asyncio
async def test_memory_retrieval_search_uses_settings_defaults_and_query_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    settings = SimpleNamespace(
        memory=SimpleNamespace(
            max_retrieved_memories=7,
            similarity_threshold=0.42,
            query_rewriting=True,
        )
    )

    async def _rewrite_query(user_text: str, provider_id: str, model_id: str) -> str:
        captured["rewrite_args"] = (user_text, provider_id, model_id)
        return "rewritten memory query"

    async def _resolve(_user_id: str | None) -> list[str]:
        return ["telegram:42", "discord:42"]

    async def _search(query: str, **kwargs):
        captured["query"] = query
        captured["kwargs"] = kwargs
        return [_entry("mem-1", "User prefers concise replies", score=0.88)]

    monkeypatch.setattr(SettingsStore, "current", classmethod(lambda cls: settings))
    monkeypatch.setattr(MemoryService, "is_initialized", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryRetrieval, "_rewrite_query", staticmethod(_rewrite_query))
    monkeypatch.setattr(MemoryIdentityResolver, "resolve", staticmethod(_resolve))
    monkeypatch.setattr(MemoryService, "search", staticmethod(_search))
    monkeypatch.setattr(
        MemoryRetrieval,
        "_resolve_tool_model",
        staticmethod(lambda provider_id, model_id: (provider_id or "fast", model_id or "mini")),
    )

    results = await MemoryRetrieval.search(
        "介绍一下我",
        user_id="telegram:42",
    )

    assert captured["rewrite_args"] == ("介绍一下我", "fast", "mini")
    assert captured["query"] == "rewritten memory query"
    assert captured["kwargs"] == {
        "limit": 7,
        "threshold": 0.42,
        "user_id": "telegram:42",
        "user_ids": ["telegram:42", "discord:42"],
    }
    assert len(results) == 1
    assert results[0].content == "User prefers concise replies"


@pytest.mark.asyncio
async def test_operate_memory_delete_uses_reasoned_delete_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted_entry = _entry("mem-1", "User's old email is old@example.com", score=0.93)

    async def _delete_by_description(*args, **kwargs) -> MemoryDeleteResult:
        assert kwargs["user_id"] == "telegram:42"
        return MemoryDeleteResult(
            candidates=[deleted_entry],
            deleted=[deleted_entry],
        )

    monkeypatch.setattr(MemoryService, "is_initialized", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(
        MemoryReasoningService,
        "delete_by_description",
        staticmethod(_delete_by_description),
    )

    result = await operate_memory(
        "delete",
        "forget my old email",
        ctx=ToolContext(
            session_id="session-1",
            message_id="message-1",
            call_id="call-1",
            abort=__import__("asyncio").Event(),
            agent="main",
            mode=AgentMode.IM,
            user_id="telegram:42",
        ),
    )

    assert result.structured_content == {
        "operation": "delete",
        "deleted": 1,
        "contents": ["User's old email is old@example.com"],
    }
    first_content = result.content[0]
    text = getattr(first_content, "text", None)
    assert isinstance(text, str)
    assert "Forgot 1 memory(ies)" in text
