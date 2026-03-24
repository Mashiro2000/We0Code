from __future__ import annotations

import json

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.lsp.builtin_registry import BuiltinLSPRegistry
from we0_agent.core.lsp import lsp_config_loader as lsp_loader_module
from we0_agent.core.lsp.lsp_config_loader import get_lsp_config_loader
from we0_agent.core.log import current_log_file
from we0_agent.core.mcp import mcp_config_loader as mcp_loader_module
from we0_agent.core.mcp.mcp_config_loader import EnhancedStdioMCPServer, get_mcp_config_loader
from we0_agent.core.mcp.project_config_store import MCPProjectConfigStore


@pytest.mark.asyncio
async def test_lsp_runtime_loader_merges_global_and_project_runtime(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    project_dir = tmp_path / "repo"
    (project_dir / ".we0claw").mkdir(parents=True)

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    monkeypatch.setattr(LayeredConfigHelper, "current_project_cwd", lambda: str(project_dir / "src"))
    lsp_loader_module.clear_lsp_config_loader_cache()

    (global_dir / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (global_dir / "settings.json").write_text(
        json.dumps({
            "lspServers": {
                "pyright": {
                    "command": ["pyright-langserver", "--stdio"],
                    "env": {"PYRIGHT_GLOBAL": "1"},
                },
                "ruff": {
                    "command": ["ruff", "server"],
                    "extensions": [".py"],
                },
            }
        }),
        encoding="utf-8",
    )
    (project_dir / ".we0claw" / "settings.json").write_text(
        json.dumps({
            "lspServers": {
                "pyright": {
                    "env": {"PYRIGHT_PROJECT": "1"},
                },
                "ruff": {
                    "enabled": False,
                },
                "ts": {
                    "command": ["typescript-language-server", "--stdio"],
                    "extensions": [".ts", ".tsx"],
                },
            }
        }),
        encoding="utf-8",
    )

    config = await get_lsp_config_loader()

    assert set(config.get_enabled_servers().keys()) == {"pyright", "ts"}
    pyright = config.get_enabled_servers()["pyright"]
    assert pyright.command == ["pyright-langserver", "--stdio"]
    assert pyright.env == {
        "PYRIGHT_GLOBAL": "1",
        "PYRIGHT_PROJECT": "1",
    }
    assert config.is_server_disabled("ruff") is True


def test_builtin_lsp_registry_lists_all_servers_as_default_entries() -> None:
    assert BuiltinLSPRegistry.default_entries() == {
        "pyright": {"enabled": False},
        "ty": {"enabled": False},
        "bash": {"enabled": False},
        "dockerfile": {"enabled": False},
        "typescript": {"enabled": False},
        "vue": {"enabled": False},
        "oxlint": {"enabled": False},
        "eslint": {"enabled": False},
        "gopls": {"enabled": False},
        "jdtls": {"enabled": False},
    }


@pytest.mark.asyncio
async def test_lsp_runtime_loader_accepts_builtin_server_without_extensions(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    monkeypatch.setattr(LayeredConfigHelper, "current_project_cwd", lambda: str(tmp_path / "repo"))
    lsp_loader_module.clear_lsp_config_loader_cache()

    (global_dir / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (global_dir / "settings.json").write_text(
        json.dumps({
            "lspServers": {
                "bash": {
                    "enabled": True,
                }
            }
        }),
        encoding="utf-8",
    )

    config = await get_lsp_config_loader()

    assert set(config.get_enabled_servers().keys()) == {"bash"}


def test_mcp_runtime_loader_merges_global_and_project_runtime(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    project_dir = tmp_path / "repo"
    (project_dir / ".we0claw").mkdir(parents=True)

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    monkeypatch.setattr(LayeredConfigHelper, "current_project_cwd", lambda: str(project_dir / "src"))
    mcp_loader_module.clear_mcp_config_loader_cache()

    (global_dir / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (global_dir / "settings.json").write_text(
        json.dumps({
            "mcpServers": {
                "context7": {
                    "command": "npx",
                    "args": ["-y", "@upstash/context7-mcp"],
                    "enabled": True,
                    "tool_filters": {"allowed": ["query-docs"]},
                },
                "deepwiki": {
                    "url": "https://example.com/mcp",
                    "enabled": True,
                },
            }
        }),
        encoding="utf-8",
    )
    (project_dir / ".we0claw" / "settings.json").write_text(
        json.dumps({
            "mcpServers": {
                "context7": {
                    "enabled": False,
                },
                "deepwiki": {
                    "prefix": "wiki",
                },
                "builtin-read": {
                    "type": "builtin",
                    "module": "we0_agent.core.mcp.builtins.read:mcp",
                    "enabled": True,
                },
            }
        }),
        encoding="utf-8",
    )

    config = get_mcp_config_loader()

    assert set(config.get_enabled_servers().keys()) == {"deepwiki", "builtin-read"}
    context7 = config.get_server("context7")
    assert context7 is not None
    assert context7.enabled is False
    deepwiki = config.get_server("deepwiki")
    assert deepwiki is not None
    assert deepwiki.prefix == "wiki"


def test_mcp_stdio_runtime_loader_routes_transport_stderr_to_log(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_dir = tmp_path / ".we0claw-global"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_dir))
    mcp_loader_module.clear_mcp_config_loader_cache()

    (global_dir / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (global_dir / "settings.json").write_text(
        json.dumps({
            "mcpServers": {
                "context7": {
                    "command": "npx",
                    "args": ["-y", "@upstash/context7-mcp"],
                    "enabled": True,
                },
            }
        }),
        encoding="utf-8",
    )

    config = get_mcp_config_loader()
    server = config.get_server("context7")

    assert server is not None
    assert isinstance(server, EnhancedStdioMCPServer)
    transport = server.to_transport()
    assert transport.log_file == current_log_file()


def test_mcp_project_config_store_persists_project_override(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("we0_agent.core.mcp.project_config_store.Instance.worktree", lambda: str(tmp_path))

    path = MCPProjectConfigStore.set_server_enabled("context7", False)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert path == tmp_path / ".we0claw" / "settings.json"
    assert payload == {
        "mcpServers": {
            "context7": {
                "enabled": False,
            }
        }
    }
