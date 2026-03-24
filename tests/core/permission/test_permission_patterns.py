from __future__ import annotations

from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.permission.patterns import PermissionPatternResolver
from we0_agent.core.project.instance import Instance


def _set_user_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()


@pytest.mark.asyncio
async def test_permission_pattern_resolver_uses_project_relative_and_external_absolute_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    src_dir = project_root / "src"
    src_dir.mkdir(parents=True)
    (project_root / ".git").mkdir()

    internal_file = src_dir / "app.py"
    external_dir = tmp_path / "outside"
    external_dir.mkdir()
    external_file = external_dir / "tool.log"

    async def _run() -> None:
        assert PermissionPatternResolver.file_path(internal_file) == "src/app.py"
        assert PermissionPatternResolver.directory_tree(src_dir) == "src/*"
        assert PermissionPatternResolver.directory_tree(Instance.worktree()) == "*"
        assert PermissionPatternResolver.file_path(external_file) == external_file.resolve().as_posix()
        assert PermissionPatternResolver.directory_tree(external_dir) == f"{external_dir.resolve().as_posix()}/*"

    await Instance.provide(project_root.as_posix(), _run)
