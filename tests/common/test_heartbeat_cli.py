from __future__ import annotations

import asyncio
from types import SimpleNamespace

import click
from click.testing import CliRunner

from we0_agent.__main__ import AlmaCliRuntime, cli
from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore


def _invoke(handler, *, ensure_config=True):  # noqa: ANN001, ARG001
    result = asyncio.run(handler())
    if result is not None:
        click.echo(result)


def test_heartbeat_config_cli_renders_status(monkeypatch, tmp_path) -> None:
    heartbeat_md = tmp_path / "HEARTBEAT.md"
    heartbeat_md.write_text("# Heartbeat\n", encoding="utf-8")

    config = SimpleNamespace(
        enabled=True,
        interval_minutes=45,
        active_hours_start=9,
        active_hours_end=22,
        timezone="Asia/Shanghai",
        task_review_enabled=False,
        group_patrol=SimpleNamespace(enabled=True),
    )

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr(Constants.PathConstants, "AlmaConfigPath", tmp_path.as_posix())
    monkeypatch.setattr(SettingsStore, "current", classmethod(lambda cls, project_root=None, refresh=False: SimpleNamespace(heartbeat=config)))

    runner = CliRunner()
    result = runner.invoke(cli, ["heartbeat", "config"])

    assert result.exit_code == 0
    assert "enabled=true" in result.output
    assert "interval_minutes=45" in result.output
    assert "active_hours=9-22" in result.output
    assert "timezone=Asia/Shanghai" in result.output
    assert "group_patrol_enabled=true" in result.output
    assert "heartbeat_md_exists=true" in result.output


def test_heartbeat_interval_cli_updates_settings(monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def _fake_save(project_dir: str, mutate):  # noqa: ANN001
        settings = SimpleNamespace(heartbeat=SimpleNamespace(interval_minutes=30))
        mutate(settings)
        captured["project_dir"] = project_dir
        captured["interval_minutes"] = settings.heartbeat.interval_minutes
        return "ok"

    monkeypatch.setattr(AlmaCliRuntime, "invoke", _invoke)
    monkeypatch.setattr("we0_agent.__main__._save_settings", _fake_save)

    runner = CliRunner()
    result = runner.invoke(cli, ["heartbeat", "interval", "15", "--project-dir", "/tmp/proj"])

    assert result.exit_code == 0
    assert result.output.strip() == "ok"
    assert captured == {
        "project_dir": "/tmp/proj",
        "interval_minutes": 15,
    }
