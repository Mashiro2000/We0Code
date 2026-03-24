import pytest

from we0_agent.core.memory.cleanup import MemoryCleanup, MemoryCleanupRecord, MemoryCleanupResult
from we0_agent.core.memory.service import MemoryEntry, MemoryMetadata, MemoryService


def _entry(
    memory_id: str,
    content: str,
    *,
    durability: str = "temporary",
    score: float = 0.0,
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
async def test_memory_cleanup_returns_deleted_records(
    monkeypatch,
) -> None:
    deleted_ids: list[str] = []

    async def _search(query: str, **kwargs):
        assert query == "user: moved on\n\nassistant: sounds good"
        return [
            _entry("mem-1", "User is preparing for interview tomorrow"),
            _entry("mem-2", "User likes Python", durability="permanent"),
            _entry("mem-3", "User is planning trip next week"),
        ]

    async def _delete(memory_id: str) -> bool:
        deleted_ids.append(memory_id)
        return True

    async def _completion(_input):
        return '["mem-1", "mem-3"]'

    monkeypatch.setattr(MemoryService, "is_initialized", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "search", staticmethod(_search))
    monkeypatch.setattr(MemoryService, "delete", staticmethod(_delete))
    monkeypatch.setattr(
        MemoryCleanup,
        "_resolve_tool_model",
        staticmethod(lambda provider_id, model_id: (provider_id or "fast", model_id or "mini")),
    )
    monkeypatch.setattr("we0_agent.core.memory.cleanup.completion", _completion)

    result = await MemoryCleanup.run_detailed(
        context="user: moved on\n\nassistant: sounds good",
        user_id="telegram:42",
    )

    assert deleted_ids == ["mem-1", "mem-3"]
    assert isinstance(result, MemoryCleanupResult)
    assert result.deleted_count == 2
    assert [(record.id, record.content) for record in result.deleted] == [
        ("mem-1", "User is preparing for interview tomorrow"),
        ("mem-3", "User is planning trip next week"),
    ]


@pytest.mark.asyncio
async def test_memory_cleanup_run_returns_deleted_count(monkeypatch) -> None:
    async def _run_detailed(**kwargs) -> MemoryCleanupResult:
        assert kwargs["context"] == "conversation"
        return MemoryCleanupResult(
            deleted=[
                MemoryCleanupRecord(id="mem-1", content="one"),
                MemoryCleanupRecord(id="mem-2", content="two"),
            ]
        )

    monkeypatch.setattr(MemoryCleanup, "run_detailed", staticmethod(_run_detailed))

    deleted = await MemoryCleanup.run(context="conversation", user_id="telegram:42")

    assert deleted == 2
