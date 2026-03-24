from pathlib import Path

import pytest

from we0_agent.core.project.project import Project


@pytest.mark.asyncio
async def test_non_git_directories_get_stable_unique_project_ids(tmp_path: Path) -> None:
    project_a = tmp_path / "im-a"
    project_b = tmp_path / "im-b"
    project_a.mkdir()
    project_b.mkdir()

    result_a1 = await Project.from_directory(project_a.as_posix())
    result_a2 = await Project.from_directory(project_a.as_posix())
    result_b = await Project.from_directory(project_b.as_posix())

    assert result_a1.project.id == result_a2.project.id
    assert result_a1.project.id != result_b.project.id
    assert result_a1.project.id.startswith("dir-")
    assert result_a1.project.worktree == project_a.as_posix()
    assert result_b.project.worktree == project_b.as_posix()


@pytest.mark.asyncio
async def test_from_directory_uses_we0claw_marker_as_project_root(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    nested = project_root / "src" / "feature"
    (project_root / ".we0claw").mkdir(parents=True)
    nested.mkdir(parents=True)

    result = await Project.from_directory(nested.as_posix())

    assert result.project.worktree == project_root.as_posix()
    assert result.sandbox == project_root.as_posix()


@pytest.mark.asyncio
async def test_from_directory_normalizes_nested_directory_path(tmp_path: Path) -> None:
    project_dir = tmp_path / "demo"
    nested = project_dir / "src"
    nested.mkdir(parents=True)

    first = await Project.from_directory(project_dir.as_posix())
    second = await Project.from_directory((nested / "..").as_posix())

    assert first.project.id == second.project.id
    assert first.project.worktree == second.project.worktree
    assert first.sandbox == second.sandbox
