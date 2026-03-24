from __future__ import annotations

import json
from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.project.instance import Instance


def _set_user_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    user_dir = tmp_path / ".we0claw-user"
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(user_dir))
    return user_dir


@pytest.mark.asyncio
async def test_instance_provide_preloads_and_persists_project_workdir(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "project"
    workdir = project_root / "apps" / "api"
    (project_root / ".git").mkdir(parents=True)
    workdir.mkdir(parents=True)
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    SettingsStore.clear_cache()

    async def _run() -> str:
        return SettingsStore.current(Instance.directory()).workdir

    resolved_workdir = await Instance.provide(workdir.as_posix(), _run)
    payload = json.loads(settings_path.read_text(encoding="utf-8"))

    assert resolved_workdir == workdir.resolve().as_posix()
    assert payload["paths"]["workdir"] == "apps/api"
