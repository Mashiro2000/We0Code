from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.memory.embedding import EmbeddingConfig, generate_embedding
from we0_agent.core.memory.service import MemoryEntry, MemoryMetadata
from we0_agent.core.memory import service as memory_service_module
from we0_agent.core.memory.service import MemoryService
from we0_agent.core.memory.retrieval import MemoryRetrieval
from we0_agent.core.storage import db as storage_db


def test_load_embedding_config_uses_models_toml_provider_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        embedding=SimpleNamespace(
            provider_id="openai-like",
            model_id="text-embedding-3-small",
            dimensions=1024,
            api_key=None,
            api_base=None,
        )
    )
    captured: dict[str, object] = {}

    def _get_active_provider(provider_id: str):
        captured["provider_id"] = provider_id
        return SimpleNamespace(
            family="openai",
            api_key="provider-key",
            base_url="https://embedding.example/v1",
        )

    def _find_model(model_id: str, provider_id: str, *, kind: str = "chat"):
        captured["find_model_args"] = (model_id, provider_id, kind)
        return SimpleNamespace(
            id=model_id,
            provider_id=provider_id,
        )

    monkeypatch.setattr(
        "we0_agent.core.memory.service.SettingsStore.current",
        classmethod(lambda cls: settings),
    )
    monkeypatch.setattr(
        "we0_agent.core.memory.service.model_card_manager",
        SimpleNamespace(
            get_active_provider=_get_active_provider,
            find_model=_find_model,
        ),
    )

    config = MemoryService._load_embedding_config()

    assert captured["provider_id"] == "openai-like"
    assert captured["find_model_args"] == ("text-embedding-3-small", "openai-like", "embedding")
    assert config.model == "openai/text-embedding-3-small"
    assert config.dimensions == 1024
    assert config.api_key == "provider-key"
    assert config.base_url == "https://embedding.example/v1"


def test_load_embedding_config_defaults_provider_to_openai(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        embedding=SimpleNamespace(
            provider_id=None,
            model_id="text-embedding-3-small",
            dimensions=1536,
            api_key=None,
            api_base=None,
        )
    )
    captured: dict[str, object] = {}

    def _get_active_provider(provider_id: str):
        captured["provider_id"] = provider_id
        return SimpleNamespace(
            family="openai",
            api_key="provider-key",
            base_url=None,
        )

    def _find_model(model_id: str, provider_id: str, *, kind: str = "chat"):
        captured["find_model_args"] = (model_id, provider_id, kind)
        return SimpleNamespace(
            id=model_id,
            provider_id=provider_id,
        )

    monkeypatch.setattr(
        "we0_agent.core.memory.service.SettingsStore.current",
        classmethod(lambda cls: settings),
    )
    monkeypatch.setattr(
        "we0_agent.core.memory.service.model_card_manager",
        SimpleNamespace(
            get_active_provider=_get_active_provider,
            find_model=_find_model,
        ),
    )

    config = MemoryService._load_embedding_config()

    assert captured["provider_id"] == "openai"
    assert captured["find_model_args"] == ("text-embedding-3-small", "openai", "embedding")
    assert config.model == "openai/text-embedding-3-small"
    assert config.base_url is None


def test_load_embedding_config_prefers_settings_level_embedding_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        embedding=SimpleNamespace(
            provider_id="openai-like",
            model_id="text-embedding-3-small",
            dimensions=768,
            api_key=SecretStr("settings-key"),
            api_base="https://settings-embedding.example/v1",
        )
    )

    def _get_active_provider(provider_id: str):  # noqa: ARG001
        return SimpleNamespace(
            family="openai",
            api_key="provider-key",
            base_url="https://provider-embedding.example/v1",
        )

    def _find_model(model_id: str, provider_id: str, *, kind: str = "chat"):  # noqa: ARG001
        return SimpleNamespace(
            id=model_id,
            provider_id=provider_id,
        )

    monkeypatch.setattr(
        "we0_agent.core.memory.service.SettingsStore.current",
        classmethod(lambda cls: settings),
    )
    monkeypatch.setattr(
        "we0_agent.core.memory.service.model_card_manager",
        SimpleNamespace(
            get_active_provider=_get_active_provider,
            find_model=_find_model,
        ),
    )

    config = MemoryService._load_embedding_config()

    assert config.model == "openai/text-embedding-3-small"
    assert config.dimensions == 768
    assert config.api_key == "settings-key"
    assert config.base_url == "https://settings-embedding.example/v1"


@pytest.mark.asyncio
async def test_generate_embedding_maps_provider_base_url_to_litellm_api_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _aembedding(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(data=[{"embedding": [0.1, 0.2, 0.3]}])

    monkeypatch.setitem(
        sys.modules,
        "litellm",
        SimpleNamespace(aembedding=_aembedding),
    )

    result = await generate_embedding(
        "hello",
        EmbeddingConfig(
            model="openai/text-embedding-3-small",
            dimensions=3,
            api_key="provider-key",
            base_url="https://embedding.example/v1",
        ),
    )

    assert result == [0.1, 0.2, 0.3]
    assert captured == {
        "model": "openai/text-embedding-3-small",
        "input": ["hello"],
        "api_key": "provider-key",
        "api_base": "https://embedding.example/v1",
        "dimensions": 3,
    }


@pytest.mark.asyncio
async def test_memory_service_init_persists_current_embedding_model_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []

    async def _storage_init() -> None:
        return None

    async def _vec_exec(sql: str, params: tuple = ()) -> None:
        return None

    async def _read_dimensions() -> int | None:
        return 1536

    async def _stored_model() -> None:
        return None

    async def _set_stored_model(model: str) -> None:
        captured.append(model)

    monkeypatch.setattr("we0_agent.core.memory.service.storage_db.init", _storage_init)
    monkeypatch.setattr("we0_agent.core.memory.service._vec_exec", _vec_exec)
    monkeypatch.setattr("we0_agent.core.memory.service._db_path", lambda: "/tmp/test-memory.db")
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))
    monkeypatch.setattr(
        MemoryService,
        "_load_embedding_config",
        staticmethod(lambda: EmbeddingConfig(model="openai/text-embedding-3-small", dimensions=1536)),
    )
    monkeypatch.setattr(MemoryService, "_read_table_dimensions", staticmethod(_read_dimensions))
    monkeypatch.setattr(MemoryService, "get_stored_embedding_model", staticmethod(_stored_model))
    monkeypatch.setattr(MemoryService, "set_stored_embedding_model", staticmethod(_set_stored_model))

    await MemoryService.init()

    assert captured == ["openai/text-embedding-3-small"]


@pytest.mark.asyncio
async def test_memory_service_search_updates_access_metadata(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    we0claw_root = tmp_path / ".we0claw"
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", we0claw_root.as_posix())
    monkeypatch.setattr(
        MemoryService,
        "_load_embedding_config",
        staticmethod(lambda: EmbeddingConfig(model="openai/test-embedding", dimensions=3)),
    )
    monkeypatch.setattr(MemoryService, "_is_memory_enabled", staticmethod(lambda: True))

    async def _run() -> None:
        db_path = memory_service_module._db_path()

        try:
            await MemoryService.init()
            entry = await MemoryService.add(
                "User likes tea",
                user_id="telegram:42",
                metadata={"source": "auto"},
                embedding=[1.0, 0.0, 0.0],
            )

            results = await MemoryService.search(
                "tea",
                user_id="telegram:42",
                embedding=[1.0, 0.0, 0.0],
            )
            stored = await MemoryService.get(entry.id, user_id="telegram:42")

            assert len(results) == 1
            assert results[0].id == entry.id
            assert results[0].metadata.access_count == 1
            assert results[0].metadata.last_accessed_at is not None
            assert stored is not None
            assert stored.metadata.access_count == 1
            assert stored.metadata.last_accessed_at == results[0].metadata.last_accessed_at
        finally:
            conn = memory_service_module._vec_connections.pop(db_path, None)
            if conn is not None:
                conn.close()
            await storage_db.close()

    await Instance.provide(project_dir.as_posix(), _run, init=storage_db.init)


def test_memory_retrieval_formats_temporary_memory_timestamp_for_context() -> None:
    context = MemoryRetrieval._format([
        MemoryEntry(
            id="mem-1",
            content="User is preparing for an interview",
            metadata=MemoryMetadata(tags=["conversation-summary"], durability="temporary"),
            session_id=None,
            user_id=None,
            created_at="2026-03-17T08:30:00+00:00",
            updated_at="2026-03-17T08:30:00+00:00",
            score=0.0,
        )
    ])

    assert "## Relevant Memories" in context
    assert "temporary, created: 2026-03-17" in context
    assert "use them with appropriate caution" in context
