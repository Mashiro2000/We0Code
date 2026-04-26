from __future__ import annotations

import importlib.metadata
from functools import lru_cache
from pathlib import Path
import tomllib


_DEFAULT_VERSION = "0.1.0"


@lru_cache(maxsize=1)
def project_version() -> str:
    try:
        return importlib.metadata.version("agent-loop")
    except importlib.metadata.PackageNotFoundError:
        pass

    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        with pyproject_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return _DEFAULT_VERSION

    project = payload.get("project")
    if not isinstance(project, dict):
        return _DEFAULT_VERSION

    version = project.get("version")
    if not isinstance(version, str):
        return _DEFAULT_VERSION

    normalized = version.strip()
    return normalized or _DEFAULT_VERSION
