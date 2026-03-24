from __future__ import annotations

from collections.abc import Iterator

import pytest

from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.plugin_config_loader import PluginConfig, PluginConfigEntry


@pytest.fixture(autouse=True)
def _reset_plugin_manager() -> Iterator[None]:
    PluginManager.reset()
    yield
    PluginManager.reset()


@pytest.mark.asyncio
async def test_plugin_manager_loads_plugins_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    config = PluginConfig(
        plugins={
            "debug-trace": PluginConfigEntry(
                enabled=True,
                module="we0_agent.core.plugins.builtins.debug_trace:DebugTracePlugin",
            )
        }
    )
    monkeypatch.setattr(
        "we0_agent.core.plugins.manager.get_plugin_config_loader",
        lambda: config,
    )

    await PluginManager.init()

    assert PluginManager.registered() == ["debug-trace"]
