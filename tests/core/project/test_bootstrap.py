import pytest

from we0_agent.core.project import bootstrap as bootstrap_module


@pytest.mark.asyncio
async def test_instance_bootstrap_initializes_plugins_before_other_systems(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    monkeypatch.setattr(
        bootstrap_module.Instance,
        "directory",
        staticmethod(lambda: "/tmp/project"),
    )

    async def _plugins_init() -> None:
        calls.append("plugins")

    async def _mcp_init() -> None:
        calls.append("mcp")

    async def _watch() -> None:
        calls.append("watch")

    monkeypatch.setattr(bootstrap_module.PluginManager, "init", _plugins_init)
    monkeypatch.setattr(bootstrap_module.MCPServerManager, "initialize", _mcp_init)
    monkeypatch.setattr(bootstrap_module.skill_watcher, "start", _watch)
    monkeypatch.setattr(bootstrap_module, "register_all_prompts", lambda: calls.append("prompts"))

    await bootstrap_module.instance_bootstrap()

    assert calls == ["prompts", "plugins", "mcp", "watch"]
