from __future__ import annotations

import json
from pathlib import Path

from we0_agent.core.plugins.builtins.debug_trace import DebugTracePlugin
from we0_agent.core.plugins import plugin_config_loader as loader_module
from we0_agent.core.plugins.plugin_config_loader import PluginConfig, PluginConfigEntry


def test_plugin_config_entry_loads_callable_plugin() -> None:
    entry = PluginConfigEntry(
        enabled=True,
        module="we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
    )

    plugin = entry.load()

    assert plugin is DebugTracePlugin


def test_plugin_config_parses_enabled_plugins_only(tmp_path: Path) -> None:
    config_path = tmp_path / "plugin.json"
    config_path.write_text(
        json.dumps(
            {
                "debug-trace": {
                    "enabled": True,
                    "module": "we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
                },
                "disabled-plugin": {
                    "enabled": False,
                    "module": "we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
                },
            }
        ),
        encoding="utf-8",
    )

    config = PluginConfig(
        plugins={
            name: PluginConfigEntry.model_validate(payload)
            for name, payload in json.loads(config_path.read_text(encoding="utf-8")).items()
        }
    )

    assert set(config.get_enabled_plugins().keys()) == {"debug-trace"}


def test_plugin_config_entry_passes_runtime_to_opencode_bridge(
    tmp_path: Path,
    monkeypatch,
) -> None:
    plugin_path = tmp_path / "peon-ping.ts"
    plugin_path.write_text("export default async () => ({})", encoding="utf-8")
    captured: dict[str, object] = {}

    def _fake_load(entry: str | Path, *, export_name: str | None = None, runtime: str = "auto"):
        captured["entry"] = str(entry)
        captured["export_name"] = export_name
        captured["runtime"] = runtime
        return DebugTracePlugin

    monkeypatch.setattr(loader_module, "load_opencode_plugin", _fake_load)

    entry = PluginConfigEntry(
        enabled=True,
        entry=str(plugin_path),
        export_name="PeonPingPlugin",
        runtime="bun",
    )

    plugin = entry.load()

    assert plugin is DebugTracePlugin
    assert captured == {
        "entry": str(plugin_path),
        "export_name": "PeonPingPlugin",
        "runtime": "bun",
    }


def test_merge_plugin_configs_supports_partial_project_override(tmp_path: Path) -> None:
    base_path = tmp_path / "global" / "settings.json"
    override_path = tmp_path / "project" / "settings.json"
    base_path.parent.mkdir(parents=True, exist_ok=True)
    override_path.parent.mkdir(parents=True, exist_ok=True)
    base_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "debug-trace": {
                        "enabled": True,
                        "entry": "./plugins/debug.ts",
                        "export": "DebugTracePlugin",
                        "runtime": "bun",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    override_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "debug-trace": {
                        "enabled": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    base = loader_module._merge_plugin_configs(PluginConfig(), loader_module._load_plugin_config(base_path))
    merged = loader_module._merge_plugin_configs(base, loader_module._load_plugin_config(override_path))
    entry = merged.plugins["debug-trace"]

    assert entry.enabled is False
    assert entry.entry == "./plugins/debug.ts"
    assert entry.export_name == "DebugTracePlugin"
    assert entry.runtime == "bun"
    assert entry.module is None


def test_merge_plugin_configs_switches_module_to_entry_cleanly(tmp_path: Path) -> None:
    base_path = tmp_path / "global" / "settings.json"
    override_path = tmp_path / "project" / "settings.json"
    base_path.parent.mkdir(parents=True, exist_ok=True)
    override_path.parent.mkdir(parents=True, exist_ok=True)
    base_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "debug-trace": {
                        "enabled": True,
                        "module": "we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    override_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "debug-trace": {
                        "entry": "./plugins/debug.ts",
                        "export": "DebugTracePlugin",
                        "runtime": "bun",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    base = loader_module._merge_plugin_configs(PluginConfig(), loader_module._load_plugin_config(base_path))
    merged = loader_module._merge_plugin_configs(base, loader_module._load_plugin_config(override_path))
    entry = merged.plugins["debug-trace"]

    assert entry.module is None
    assert entry.entry == "./plugins/debug.ts"
    assert entry.export_name == "DebugTracePlugin"
    assert entry.runtime == "bun"
