from __future__ import annotations

from pathlib import Path
from typing import Iterable

from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem


class PermissionPatternResolver:
    @staticmethod
    def _resolved_posix(path: str | Path) -> str:
        return Path(path).resolve().as_posix()

    @classmethod
    def _project_roots(cls) -> tuple[str, ...]:
        roots: list[str] = []
        for candidate in cls._iter_project_root_candidates():
            try:
                normalized = cls._resolved_posix(candidate)
            except Exception:
                continue
            if normalized not in roots:
                roots.append(normalized)
        return tuple(roots)

    @staticmethod
    def _iter_project_root_candidates() -> Iterable[str]:
        yield Instance.directory()
        yield Instance.worktree()

    @classmethod
    def is_project_path(cls, path: str | Path) -> bool:
        try:
            normalized = cls._resolved_posix(path)
        except Exception:
            return False
        return any(Filesystem.contains(root, normalized) for root in cls._project_roots())

    @staticmethod
    def file_path(path: str | Path) -> str:
        return Instance.display_path(str(path))

    @classmethod
    def directory_tree(cls, path: str | Path) -> str:
        display = cls.file_path(path).replace("\\", "/")
        if display in {"", "."}:
            return "*"

        normalized = display.rstrip("/")
        if normalized:
            return f"{normalized}/*"
        return "/*"
