from __future__ import annotations

from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.memory import extraction as extraction_module
from we0_agent.core.memory.extraction import MemoryExtraction
from we0_agent.core.memory.reasoning import MemoryDeleteResult
from we0_agent.core.memory.service import MemoryEntry, MemoryMetadata, MemoryService


@pytest.mark.asyncio
async def test_group_chat_extraction_prompt_includes_owner_identification(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        'name: "Feng"\n'
        'telegram_username: "fhlin"\n'
        "---\n\n"
        "# About My Human\n",
        encoding="utf-8",
    )

    settings = SimpleNamespace(memory=SimpleNamespace(auto_summarize=True))

    async def _completion(input):  # noqa: ANN001
        captured["system"] = input.system[0]
        return '["NO_MEMORY"]'

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(SettingsStore, "current", classmethod(lambda cls: settings))
    monkeypatch.setattr(MemoryService, "is_initialized", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(
        extraction_module.MemoryReasoningService,
        "resolve_tool_model",
        staticmethod(lambda provider_id, model_id: ("openai", "gpt-5-mini")),
    )
    monkeypatch.setattr(extraction_module, "completion", _completion)

    added = await MemoryExtraction.extract(
        [
            {"role": "user", "content": "[From: Alice] hi"},
            {"role": "assistant", "content": "hello"},
        ],
        session_id="session-1",
        user_id="telegram:1886879689",
        is_group=True,
    )

    assert added == 0
    system = str(captured["system"])
    assert "GROUP CHAT CONTEXT" in system
    assert "OWNER IDENTIFICATION" in system
    assert "Feng or @fhlin" in system
    assert 'use "NO_MEMORY" for the User field but still extract PERSON entries for others' in system


@pytest.mark.asyncio
async def test_extract_detailed_returns_created_and_deleted_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(memory=SimpleNamespace(auto_summarize=True))

    async def _completion(input):  # noqa: ANN001
        return (
            '[{"operation":"add","content":"User prefers Python","durability":"permanent"},'
            '{"operation":"delete","content":"old email"}]'
        )

    async def _generate_embedding(text, config):  # noqa: ANN001
        return [0.1, 0.2, 0.3]

    async def _is_duplicate(*args, **kwargs):  # noqa: ANN001
        return False

    async def _add(*args, **kwargs):  # noqa: ANN001
        return MemoryEntry(
            id="mem-created-1",
            content="User prefers Python",
            metadata=MemoryMetadata(source="auto", tags=["conversation-summary"]),
            created_at="2026-03-17T00:00:00+00:00",
            updated_at="2026-03-17T00:00:00+00:00",
        )

    async def _delete_by_description(*args, **kwargs):  # noqa: ANN001
        return MemoryDeleteResult(
            deleted=[
                MemoryEntry(
                    id="mem-deleted-1",
                    content="User old email was foo@example.com",
                    metadata=MemoryMetadata(source="auto"),
                    created_at="2026-03-16T00:00:00+00:00",
                    updated_at="2026-03-16T00:00:00+00:00",
                )
            ]
        )

    monkeypatch.setattr(SettingsStore, "current", classmethod(lambda cls: settings))
    monkeypatch.setattr(MemoryService, "is_initialized", staticmethod(lambda: True))
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(
        extraction_module.MemoryReasoningService,
        "resolve_tool_model",
        staticmethod(lambda provider_id, model_id: ("openai", "gpt-5-mini")),
    )
    monkeypatch.setattr(extraction_module, "completion", _completion)
    monkeypatch.setattr(extraction_module, "generate_embedding", _generate_embedding)
    monkeypatch.setattr(
        extraction_module.MemoryReasoningService,
        "is_duplicate",
        staticmethod(_is_duplicate),
    )
    monkeypatch.setattr(MemoryService, "_load_embedding_config", staticmethod(lambda: object()))
    monkeypatch.setattr(MemoryService, "add", staticmethod(_add))
    monkeypatch.setattr(
        extraction_module.MemoryReasoningService,
        "delete_by_description",
        staticmethod(_delete_by_description),
    )

    result = await MemoryExtraction.extract_detailed(
        [
            {"role": "user", "content": "remember I prefer Python"},
            {"role": "assistant", "content": "noted"},
        ],
        session_id="session-1",
        user_id="telegram:123",
    )

    assert [record.model_dump() for record in result.created] == [
        {"id": "mem-created-1", "content": "User prefers Python"}
    ]
    assert [record.model_dump() for record in result.deleted] == [
        {"id": "mem-deleted-1", "content": "User old email was foo@example.com"}
    ]
