from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance


class LayeredConfigHelper:
    @staticmethod
    def current_project_cwd() -> str | None:
        try:
            return Instance.worktree()
        except LookupError:
            return None

    @staticmethod
    def config_paths(
            cwd: str | None = None,
    ) -> tuple[Path, ...]:
        resolved_cwd = cwd if cwd is not None else LayeredConfigHelper.current_project_cwd()
        return Constants.PathConstants.layered_extension_paths(
            "config.json",
            cwd=resolved_cwd,
        )

    @staticmethod
    def project_config_path(
            project_root: str | Path,
    ) -> Path:
        return Path(project_root).expanduser().resolve() / ".we0claw" / "config.json"

    @staticmethod
    def user_config_path() -> Path:
        return Constants.PathConstants.user_config_dir() / "config.json"

    @staticmethod
    def cache_key(paths: tuple[Path, ...]) -> str:
        return "::".join(str(path.expanduser()) for path in paths)

    @staticmethod
    def load_json_object(path: Path) -> dict[str, object]:
        if not path.exists():
            return {}

        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return {}

        payload = json.loads(content)
        if not isinstance(payload, Mapping):
            raise ValueError(f"config must be a JSON object: {path}")
        return LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[object, object], payload))

    @staticmethod
    def load_named_section(path: Path, section_name: str) -> object | None:
        payload = LayeredConfigHelper.load_json_object(path)
        if not payload:
            return None
        return deepcopy(payload.get(section_name))

    @staticmethod
    def load_named_mapping(path: Path, section_name: str) -> dict[str, object]:
        payload = LayeredConfigHelper.load_json_object(path)
        raw = payload.get(section_name)
        if raw is None:
            return {}
        if not isinstance(raw, Mapping):
            raise ValueError(f"`{section_name}` must be a JSON object: {path}")
        return LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[object, object], raw))

    @staticmethod
    def deep_merge_mapping(
            base: Mapping[str, object],
            override: Mapping[str, object],
    ) -> dict[str, object]:
        merged = deepcopy(LayeredConfigHelper.mapping_to_object_dict(base))
        for key, value in override.items():
            if isinstance(merged.get(key), Mapping) and isinstance(value, Mapping):
                merged[key] = LayeredConfigHelper.deep_merge_mapping(
                    cast(Mapping[str, object], merged[key]),
                    LayeredConfigHelper.mapping_to_object_dict(value),
                )
            else:
                merged[key] = deepcopy(value)
        return merged

    @staticmethod
    def mapping_to_object_dict(value: Mapping[Any, Any]) -> dict[str, object]:
        return {str(key): item for key, item in value.items()}
