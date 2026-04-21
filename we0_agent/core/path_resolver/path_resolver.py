from __future__ import annotations

from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ConfigDict


class BaseDirResolution(BaseModel):
    model_config = ConfigDict(frozen=True)

    base_dir: Path
    default_base_dir: Path | None = None


class PathResolver:
    @staticmethod
    def resolve_contextual_base_dir(
            *,
            configured_base_dir_factory: Callable[[], str | Path],
            current_base_dir: Path | None,
            default_base_dir: Path | None,
    ) -> BaseDirResolution:
        if current_base_dir is not None and default_base_dir is None:
            return BaseDirResolution(base_dir=current_base_dir)

        try:
            configured_base_dir = configured_base_dir_factory()
        except LookupError:
            if current_base_dir is not None:
                return BaseDirResolution(
                    base_dir=current_base_dir,
                    default_base_dir=default_base_dir,
                )
            raise

        return PathResolver.resolve_base_dir(
            configured_base_dir=configured_base_dir,
            current_base_dir=current_base_dir,
            default_base_dir=default_base_dir,
        )

    @staticmethod
    def resolve_base_dir(
            *,
            configured_base_dir: str | Path,
            current_base_dir: Path | None,
            default_base_dir: Path | None,
    ) -> BaseDirResolution:
        desired_base_dir = Path(configured_base_dir)
        resolved_base_dir = current_base_dir
        tracked_default_base_dir = default_base_dir

        if resolved_base_dir is None:
            resolved_base_dir = desired_base_dir
            tracked_default_base_dir = desired_base_dir
        elif tracked_default_base_dir is not None and resolved_base_dir == tracked_default_base_dir:
            if resolved_base_dir != desired_base_dir:
                resolved_base_dir = desired_base_dir
                tracked_default_base_dir = desired_base_dir

        return BaseDirResolution(
            base_dir=resolved_base_dir,
            default_base_dir=tracked_default_base_dir,
        )

    @staticmethod
    def scoped_path(
            base_dir: Path,
            scope_id: str,
            *,
            item_id: str | None = None,
            suffix: str | None = None,
    ) -> Path:
        if item_id is None:
            return PathResolver._named_path(base_dir, scope_id, suffix=suffix)
        scope_dir = PathResolver._named_path(base_dir, scope_id)
        return PathResolver._named_path(scope_dir, item_id, suffix=suffix)

    @staticmethod
    def projects_root(base_dir: str | Path) -> Path:
        return Path(base_dir) / "projects"

    @staticmethod
    def user_namespace_dir(base_dir: str | Path, namespace: str) -> Path:
        return Path(base_dir) / str(namespace)

    @staticmethod
    def user_profiles_dir(base_dir: str | Path) -> Path:
        return Path(base_dir) / "profiles"

    @staticmethod
    def user_profile_dir(base_dir: str | Path, profile: str) -> Path:
        return PathResolver.user_profiles_dir(base_dir) / str(profile)

    @staticmethod
    def user_file(
            base_dir: str | Path,
            name: str,
            *,
            suffix: str | None = None,
    ) -> Path:
        return PathResolver._named_path(Path(base_dir), name, suffix=suffix)

    @staticmethod
    def project_dir(base_dir: str | Path, project_id: str) -> Path:
        return PathResolver._named_path(PathResolver.projects_root(base_dir), project_id)

    @staticmethod
    def project_namespace_dir(
            base_dir: str | Path,
            project_id: str,
            namespace: str,
    ) -> Path:
        return PathResolver.project_dir(base_dir, project_id) / str(namespace)

    @staticmethod
    def project_file(
            base_dir: str | Path,
            project_id: str,
            name: str,
            *,
            suffix: str | None = None,
    ) -> Path:
        return PathResolver._named_path(
            PathResolver.project_dir(base_dir, project_id),
            name,
            suffix=suffix,
        )

    @staticmethod
    def project_scoped_path(
            base_dir: str | Path,
            project_id: str,
            namespace: str,
            scope_id: str,
            *,
            item_id: str | None = None,
            suffix: str | None = None,
    ) -> Path:
        return PathResolver.scoped_path(
            PathResolver.project_namespace_dir(base_dir, project_id, namespace),
            scope_id,
            item_id=item_id,
            suffix=suffix,
        )

    @staticmethod
    def _named_path(
            parent: Path,
            identifier: str,
            *,
            suffix: str | None = None,
    ) -> Path:
        normalized_identifier = str(identifier)
        if suffix is None:
            return parent / normalized_identifier
        normalized_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        return parent / f"{normalized_identifier}{normalized_suffix}"
