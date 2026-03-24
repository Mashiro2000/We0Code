from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.im.config import TelegramIMAppConfig


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _set_user_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    user_dir = tmp_path / ".we0claw-user"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(user_dir))
    return user_dir


def test_settings_store_reads_project_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName

    _write_json(settings_path, {
        "chat": {
            "default": {
                "provider": "openai",
                "model": "gpt-5",
            },
            "on_missing": "error",
            "reasoning": {
                "enabled": True,
                "budget_tokens": 3072,
                "verbosity": "high",
            },
            "tiers": {
                "fast": {
                    "provider": "openai",
                    "model": "gpt-5-mini",
                },
                "max": {
                    "provider": "anthropic",
                    "model": "claude-opus",
                },
            },
        },
        "agent": {"default_agent": "review"},
        "runtime": {"snapshot": False},
        "channels": {
            "routing": {
                "auto_create_session": False,
                "title_mode": "platform",
                "restrict_group_interactions_to_requester": True,
                "pending_timeout_seconds": 123,
            }
        },
    })
    SettingsStore.clear_cache()

    settings = SettingsStore.current(project_root, refresh=True)
    assert settings.chat.default is not None
    assert settings.chat.tiers.fast is not None
    assert settings.chat.tiers.max is not None
    assert settings.agent.default_agent == "review"
    assert settings.runtime.snapshot is False
    assert settings.chat.default.provider == "openai"
    assert settings.chat.default.model == "gpt-5"
    assert settings.chat.on_missing == "error"
    assert settings.chat.reasoning.enabled is True
    assert settings.chat.reasoning.budget_tokens == 3072
    assert settings.chat.tiers.fast.model == "gpt-5-mini"
    assert settings.chat.tiers.max.model == "claude-opus"
    assert settings.channels.routing.auto_create_session is False
    assert settings.channels.routing.title_mode == "platform"
    assert settings.channels.routing.restrict_group_interactions_to_requester is True
    assert settings.channels.routing.pending_timeout_seconds == 123


def test_set_default_chat_model_selection_preserves_project_unknown_sections_and_secrets(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_dir = _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    user_settings_path = user_dir / Constants.PathConstants.SettingsFileName

    _write_json(user_settings_path, {
        "runtime": {
            "prompt_suggestions": False,
        }
    })
    _write_json(settings_path, {
        "chat": {
            "default": {"provider": "openai", "model": "gpt-5-mini"}
        },
        "custom": {
            "keep": True,
        },
        "providers": {
            "zenmux": {
                "enabled": True,
                "models": ["claude-sonnet-4-6"],
            }
        },
        "mcpServers": {
            "context7": {
                "enabled": True,
                "command": "npx",
                "args": ["-y", "@upstash/context7-mcp"],
            }
        },
        "plugins": {
            "debug-trace": {
                "enabled": True,
                "module": "we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
            }
        },
        "lspServers": {
            "pyright": {
                "command": ["pyright-langserver", "--stdio"],
            }
        },
        "services": {
            "jina": {
                "apiKey": "jina-project-key",
            }
        },
        "channels": {
            "telegram": {
                "enabled": True,
                "bot_token": "123:secret",
                "project_dir": "/tmp/project",
            }
        },
    })
    SettingsStore.clear_cache()

    SettingsStore.set_default_chat_model_selection("anthropic", "claude-sonnet", project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert payload["chat"]["default"] == {
        "provider": "anthropic",
        "model": "claude-sonnet",
    }
    assert payload["custom"]["keep"] is True
    assert payload["channels"]["telegram"]["bot_token"] == "123:secret"
    assert payload["providers"]["zenmux"]["models"] == ["claude-sonnet-4-6"]
    assert payload["mcpServers"]["context7"]["enabled"] is True
    assert payload["plugins"]["debug-trace"]["enabled"] is True
    assert payload["lspServers"]["pyright"]["command"] == ["pyright-langserver", "--stdio"]
    assert payload["services"]["jina"]["apiKey"] == "jina-project-key"
    assert "runtime" not in payload


def test_save_settings_writes_nested_models_without_copying_user_defaults(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_dir = _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    user_settings_path = user_dir / Constants.PathConstants.SettingsFileName

    _write_json(user_settings_path, {
        "runtime": {
            "prompt_suggestions": False,
        }
    })
    SettingsStore.clear_cache()

    settings = SettingsStore.current(project_root, refresh=True)
    settings.channels.telegram = TelegramIMAppConfig(
        enabled=True,
        bot_token=SecretStr("abc"),
        project_dir="/tmp/app",
        bindings=[],
    )

    path = SettingsStore.save(settings, project_root)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["channels"]["telegram"]["bot_token"] == "abc"
    assert payload["channels"]["telegram"]["enabled"] is True
    assert "runtime" not in payload


def test_set_chat_model_tier_selection_persists_to_project_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    _write_json(settings_path, {})
    SettingsStore.clear_cache()

    settings = SettingsStore.set_chat_model_tier_selection("fast", "openai", "gpt-5-mini", project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings.chat.tiers.fast is not None
    assert settings.chat.tiers.fast.provider == "openai"
    assert settings.chat.tiers.fast.model == "gpt-5-mini"
    assert payload["chat"]["tiers"]["fast"] == {
        "provider": "openai",
        "model": "gpt-5-mini",
    }


def test_set_chat_reasoning_enabled_persists_to_project_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    _write_json(settings_path, {})
    SettingsStore.clear_cache()

    settings = SettingsStore.set_chat_reasoning_enabled(True, project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert settings.chat.reasoning.enabled is True
    assert payload["chat"]["reasoning"]["enabled"] is True


def test_set_acp_runtime_settings_persist_to_project_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    _write_json(settings_path, {})
    SettingsStore.clear_cache()

    SettingsStore.set_acp_permission_mode("bypass", project_root)
    SettingsStore.set_acp_reasoning_visibility("hide", project_root)
    settings = SettingsStore.set_acp_usage_updates("off", project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert settings.runtime.acp.permission_mode == "bypass"
    assert settings.runtime.acp.reasoning_visibility == "hide"
    assert settings.runtime.acp.usage_updates == "off"
    assert payload["runtime"]["acp"] == {
        "permission_mode": "bypass",
        "reasoning_visibility": "hide",
        "usage_updates": "off",
    }


def test_settings_store_reads_lsp_flags_from_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName

    _write_json(settings_path, {
        "lsp": {
            "disable_download": True,
            "experimental_ty": True,
        },
        "runtime": {
            "prompt_suggestions": False,
        },
    })
    SettingsStore.clear_cache()

    settings = SettingsStore.current(project_root, refresh=True)

    assert settings.lsp.disable_download is True
    assert settings.lsp.experimental_ty is True
    assert settings.lsp_disable_download is True
    assert settings.lsp_experimental_ty is True
    assert settings.runtime.prompt_suggestions is False


def test_set_permission_rules_persists_to_project_settings_json(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    SettingsStore.clear_cache()

    settings = SettingsStore.set_permission_rules([
        PermissionRule(
            permission=Constants.PermissionNames.BASH,
            pattern="pytest",
            action="allow",
        )
    ], project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert payload["permission"] == {
        "bash": {
            "pytest": "allow",
        }
    }
    assert settings.permission_rules[-1].permission == Constants.PermissionNames.BASH
    assert settings.permission_rules[-1].pattern == "pytest"
    assert settings.permission_rules[-1].action == "allow"


@pytest.mark.asyncio
async def test_settings_store_preload_infers_and_persists_project_workdir(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    workdir = project_root / "apps" / "api"
    workdir.mkdir(parents=True)
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    SettingsStore.clear_cache()

    settings = await SettingsStore.preload(workdir, project_root=project_root)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert settings.workdir == str(workdir.resolve())
    assert payload["paths"]["workdir"] == "apps/api"


@pytest.mark.asyncio
async def test_settings_store_resolves_preloaded_project_root_for_nested_directory(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    workdir = project_root / "apps" / "api"
    workdir.mkdir(parents=True)
    SettingsStore.clear_cache()

    await SettingsStore.preload(workdir, project_root=project_root)
    settings = SettingsStore.current(workdir)

    assert settings.project_root == str(project_root.resolve())
    assert settings.workdir == str(workdir.resolve())
