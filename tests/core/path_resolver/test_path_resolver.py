from __future__ import annotations

from pathlib import Path

from we0_agent.common.constants.constants import Constants
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.path_resolver.path_resolver import PathResolver


def test_resolve_base_dir_uses_configured_path_by_default(tmp_path: Path) -> None:
    configured = tmp_path / "storage" / "todos"

    resolved = PathResolver.resolve_base_dir(
        configured_base_dir=configured,
        current_base_dir=None,
        default_base_dir=None,
    )

    assert resolved.base_dir == configured
    assert resolved.default_base_dir == configured


def test_resolve_base_dir_keeps_manual_override(tmp_path: Path) -> None:
    configured = tmp_path / "storage" / "todos"
    manual_override = tmp_path / "override"

    resolved = PathResolver.resolve_base_dir(
        configured_base_dir=configured,
        current_base_dir=manual_override,
        default_base_dir=None,
    )

    assert resolved.base_dir == manual_override
    assert resolved.default_base_dir is None


def test_resolve_base_dir_refreshes_tracked_default(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"

    initial = PathResolver.resolve_base_dir(
        configured_base_dir=first,
        current_base_dir=None,
        default_base_dir=None,
    )
    refreshed = PathResolver.resolve_base_dir(
        configured_base_dir=second,
        current_base_dir=initial.base_dir,
        default_base_dir=initial.default_base_dir,
    )

    assert refreshed.base_dir == second
    assert refreshed.default_base_dir == second


def test_resolve_contextual_base_dir_preserves_manual_override_without_context(tmp_path: Path) -> None:
    manual_override = tmp_path / "override"

    resolved = PathResolver.resolve_contextual_base_dir(
        configured_base_dir_factory=lambda: (_ for _ in ()).throw(LookupError()),
        current_base_dir=manual_override,
        default_base_dir=None,
    )

    assert resolved.base_dir == manual_override
    assert resolved.default_base_dir is None


def test_resolve_contextual_base_dir_uses_cached_default_without_context(tmp_path: Path) -> None:
    cached_base_dir = tmp_path / "cached"

    resolved = PathResolver.resolve_contextual_base_dir(
        configured_base_dir_factory=lambda: (_ for _ in ()).throw(LookupError()),
        current_base_dir=cached_base_dir,
        default_base_dir=cached_base_dir,
    )

    assert resolved.base_dir == cached_base_dir
    assert resolved.default_base_dir == cached_base_dir


def test_scoped_path_builds_scope_file_and_nested_item_file() -> None:
    base_dir = Path("/tmp/storage")

    assert PathResolver.scoped_path(base_dir, "session-1", suffix="json") == Path("/tmp/storage/session-1.json")
    assert PathResolver.scoped_path(
        base_dir,
        "session-1",
        item_id="call-1",
        suffix="txt",
    ) == Path("/tmp/storage/session-1/call-1.txt")


def test_scoped_path_appends_suffix_without_stripping_existing_dots() -> None:
    base_dir = Path("/tmp/storage")

    assert PathResolver.scoped_path(base_dir, "session.v1", suffix="json") == Path("/tmp/storage/session.v1.json")
    assert PathResolver.scoped_path(
        base_dir,
        "session-1",
        item_id="tool.v2",
        suffix="txt",
    ) == Path("/tmp/storage/session-1/tool.v2.txt")


def test_project_helpers_build_project_and_session_scoped_paths() -> None:
    base_dir = Path("/tmp/.we0claw")

    assert PathResolver.projects_root(base_dir) == Path("/tmp/.we0claw/projects")
    assert PathResolver.project_dir(base_dir, "project-1") == Path("/tmp/.we0claw/projects/project-1")
    assert PathResolver.project_namespace_dir(
        base_dir,
        "project-1",
        "sessions",
    ) == Path("/tmp/.we0claw/projects/project-1/sessions")
    assert PathResolver.project_file(
        base_dir,
        "project-1",
        "runtime",
        suffix="db",
    ) == Path("/tmp/.we0claw/projects/project-1/runtime.db")
    assert PathResolver.project_scoped_path(
        base_dir,
        "project-1",
        "sessions",
        "session-1",
        item_id="todos",
        suffix="json",
    ) == Path("/tmp/.we0claw/projects/project-1/sessions/session-1/todos.json")


def test_project_path_resolver_caches_by_root_and_project_id(tmp_path: Path) -> None:
    root = tmp_path / ".we0claw"

    first = ProjectPathResolver.for_project(root, "project-1")
    second = ProjectPathResolver.for_project(root, "project-1")
    third = ProjectPathResolver.for_project(root, "project-2")

    assert first is second
    assert third is not first
    assert first.sessions_dir == root / "projects" / "project-1" / "sessions"


def test_project_path_resolver_builds_global_im_paths(tmp_path: Path) -> None:
    root = tmp_path / ".we0claw"

    assert ProjectPathResolver.im_dir(root) == root / "im"
    assert ProjectPathResolver.im_bindings_path(root) == root / "im" / "bindings.json"
    assert ProjectPathResolver.telegram_dir(root) == root / "im" / "telegram"
    assert ProjectPathResolver.telegram_stickers_path(root) == root / "im" / "telegram" / "stickers.json"
    assert ProjectPathResolver.telegram_media_dir(root) == root / "im" / "telegram" / "media"


def test_project_path_resolver_builds_global_alma_paths(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / ".we0claw"

    assert ProjectPathResolver.alma_dir(root) == root / "alma"
    assert ProjectPathResolver.alma_file(root, "USER.md") == root / "alma" / "USER.md"
    assert ProjectPathResolver.alma_namespace_dir(root, "selfies") == root / "alma" / "selfies"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", root.as_posix())
    assert Path(Constants.PathConstants.AlmaConfigPath) == root / "alma"
    assert Path(Constants.PathConstants.AlmaUserPath) == root / "alma" / "USER.md"
    assert Path(Constants.PathConstants.AlmaSelfiesPath) == root / "alma" / "selfies"
