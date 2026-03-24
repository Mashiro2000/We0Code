from __future__ import annotations

import json
from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.provider.model_provider import ModelCardManager
from we0_agent.core.provider import shared_config as shared_config_module


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_models_toml(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_model_card_manager_uses_settings_json_for_default_selection(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_json(project_root / ".we0claw" / "settings.json", {
        "chat": {
            "default": {
                "provider": "anthropic",
                "model": "claude-sonnet"
            },
            "tiers": {
                "fast": {
                    "provider": "openai",
                    "model": "gpt-5-mini"
                }
            }
        }
    })
    models_path = tmp_path / "models.toml"
    _write_models_toml(models_path, """
[providers.openai]
id = "openai"
name = "OpenAI"
family = "openai"
enabled = true
priority = 10
[[providers.openai.models]]
id = "gpt-5-mini"
name = "gpt-5-mini"

[providers.anthropic]
id = "anthropic"
name = "Anthropic"
family = "anthropic"
enabled = true
priority = 20
[[providers.anthropic.models]]
id = "claude-sonnet"
name = "claude-sonnet"
""".strip())

    monkeypatch.setattr(Constants.PathConstants, "RootPath", str(project_root))
    SettingsStore.clear_cache()

    manager = ModelCardManager.parse_toml(models_path)

    assert manager.default_provider == "anthropic"
    assert manager.default_model == "claude-sonnet"
    assert manager.get_tier_model_ids("fast") == ("openai", "gpt-5-mini")


def test_model_card_manager_falls_back_to_first_enabled_model_when_settings_invalid(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_json(project_root / ".we0claw" / "settings.json", {
        "chat": {
            "default": {
                "provider": "missing",
                "model": "missing-model"
            },
            "on_missing": "fallback",
        }
    })
    models_path = tmp_path / "models.toml"
    _write_models_toml(models_path, """
[providers.openai]
id = "openai"
name = "OpenAI"
family = "openai"
enabled = true
priority = 10
[[providers.openai.models]]
id = "gpt-5-mini"
name = "gpt-5-mini"
""".strip())

    monkeypatch.setattr(Constants.PathConstants, "RootPath", str(project_root))
    SettingsStore.clear_cache()

    manager = ModelCardManager.parse_toml(models_path)

    assert manager.default_provider == "openai"
    assert manager.default_model == "gpt-5-mini"


def test_model_card_manager_raises_when_missing_strategy_is_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_json(project_root / ".we0claw" / "settings.json", {
        "chat": {
            "default": {
                "provider": "missing",
                "model": "missing-model"
            },
            "on_missing": "error"
        }
    })
    models_path = tmp_path / "models.toml"
    _write_models_toml(models_path, """
[providers.openai]
id = "openai"
name = "OpenAI"
family = "openai"
enabled = true
priority = 10
[[providers.openai.models]]
id = "gpt-5-mini"
name = "gpt-5-mini"
""".strip())

    monkeypatch.setattr(Constants.PathConstants, "RootPath", str(project_root))
    SettingsStore.clear_cache()

    manager = ModelCardManager.parse_toml(models_path)

    with pytest.raises(KeyError, match="configured model is unavailable"):
        _ = manager.default_provider


def test_model_card_manager_filters_embedding_models_from_chat_lists(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_json(project_root / ".we0claw" / "settings.json", {
        "chat": {
            "default": {
                "provider": "openai",
                "model": "gpt-5-mini"
            }
        }
    })
    models_path = tmp_path / "models.toml"
    _write_models_toml(models_path, """
[providers.openai]
id = "openai"
name = "OpenAI"
family = "openai"
enabled = true
priority = 10
[[providers.openai.models]]
id = "gpt-5-mini"
name = "gpt-5-mini"
[[providers.openai.models]]
id = "text-embedding-3-small"
name = "text-embedding-3-small"
kind = "embedding"
""".strip())

    monkeypatch.setattr(Constants.PathConstants, "RootPath", str(project_root))
    SettingsStore.clear_cache()

    manager = ModelCardManager.parse_toml(models_path)

    assert [model.id for model in manager.get_all_models()] == ["gpt-5-mini"]
    assert [model.id for model in manager.get_all_models(kind="embedding")] == ["text-embedding-3-small"]


def test_model_card_manager_resolves_embedding_model_by_kind(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_json(project_root / ".we0claw" / "settings.json", {
        "chat": {
            "default": {
                "provider": "openai",
                "model": "gpt-5-mini"
            }
        }
    })
    models_path = tmp_path / "models.toml"
    _write_models_toml(models_path, """
[providers.openai]
id = "openai"
name = "OpenAI"
family = "openai"
enabled = true
priority = 10
[[providers.openai.models]]
id = "gpt-5-mini"
name = "gpt-5-mini"
[[providers.openai.models]]
id = "text-embedding-3-small"
name = "text-embedding-3-small"
kind = "embedding"
""".strip())

    monkeypatch.setattr(Constants.PathConstants, "RootPath", str(project_root))
    SettingsStore.clear_cache()

    manager = ModelCardManager.parse_toml(models_path)

    provider_id, model_id = manager.resolve_model_ids("openai/text-embedding-3-small", kind="embedding")

    assert (provider_id, model_id) == ("openai", "text-embedding-3-small")


def test_shared_config_model_options_can_override_features_and_project_override(
    monkeypatch,
    tmp_path: Path,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    project_root = tmp_path / "project"
    _write_json(global_dir / "settings.json", {
        "providers": {
            "zenmux": {
                "enabled": True,
                "apiFormat": "anthropic",
                "models": ["claude-sonnet-4-6", "claude-haiku-4-5"],
                "modelOptions": {
                    "claude-sonnet-4-6": {"features": ["defer_loading"]},
                    "claude-haiku-4-5": {"features": []},
                },
            }
        }
    })
    _write_json(project_root / ".we0claw" / "settings.json", {
        "providers": {
            "zenmux": {
                "name": "Zenmux Project",
                "models": ["claude-sonnet-4-6"],
            }
        }
    })

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    monkeypatch.setattr(LayeredConfigHelper, "current_project_cwd", lambda: str(project_root / "src"))
    shared_config_module.invalidate_capabilities_cache()

    providers = shared_config_module.load_shared_config()

    assert providers is not None
    zenmux = providers["zenmux"]
    sonnet = next(model for model in zenmux.models if model.id == "claude-sonnet-4-6")
    assert zenmux.name == "Zenmux Project"
    assert [model.id for model in zenmux.models] == ["claude-sonnet-4-6"]
    assert sonnet.features == ["defer_loading"]


def test_layered_model_card_manager_uses_project_provider_override(
    monkeypatch,
    tmp_path: Path,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    project_root = tmp_path / "project"

    _write_json(global_dir / "settings.json", {
        "providers": {
            "openai": {
                "enabled": True,
                "models": ["gpt-5-mini"],
            }
        }
    })
    _write_json(project_root / ".we0claw" / "settings.json", {
        "providers": {
            "openai": {
                "models": ["gpt-5-pro"],
            }
        }
    })

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    monkeypatch.setattr(LayeredConfigHelper, "current_project_cwd", lambda: str(project_root / "src"))
    shared = shared_config_module.load_shared_config()

    assert shared is not None
    manager = ModelCardManager(providers=shared, provider_source="layered")
    models = manager.get_all_models()
    assert [model.id for model in models] == ["gpt-5-pro"]
