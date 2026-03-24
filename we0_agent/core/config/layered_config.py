from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance


@dataclass(frozen=True, slots=True)
class LayeredConfigPaths:
    user: Path
    project: Path | None = None

    def ordered(self) -> tuple[Path, ...]:
        if self.project is None:
            return (self.user,)
        return (self.user, self.project)


class LayeredConfigHelper:
    _MISSING = object()

    @staticmethod
    def current_project_cwd() -> str | None:
        try:
            return Instance.worktree()
        except LookupError:
            return None

    @staticmethod
    def resolve_settings_paths(
            *,
            cwd: str | Path | None = None,
            project_root: str | Path | None = None,
    ) -> LayeredConfigPaths:
        user_path = Constants.PathConstants.user_settings_path()
        project_path: Path | None = None
        if project_root is not None:
            project_path = LayeredConfigHelper.project_settings_path(project_root)
        else:
            resolved_cwd = cwd if cwd is not None else LayeredConfigHelper.current_project_cwd()
            if resolved_cwd is not None:
                project_path = Constants.PathConstants.project_settings_path(resolved_cwd)
        return LayeredConfigPaths(user=user_path, project=project_path)

    @staticmethod
    def settings_paths(
            cwd: str | Path | None = None,
            *,
            project_root: str | Path | None = None,
    ) -> tuple[Path, ...]:
        return LayeredConfigHelper.resolve_settings_paths(
            cwd=cwd,
            project_root=project_root,
        ).ordered()

    @staticmethod
    def project_settings_path(
            project_root: str | Path,
    ) -> Path:
        return Path(project_root).expanduser().resolve() / ".we0claw" / Constants.PathConstants.SettingsFileName

    @staticmethod
    def user_settings_path() -> Path:
        return Constants.PathConstants.user_settings_path()

    @staticmethod
    def cache_key(paths: tuple[Path, ...]) -> str:
        return "::".join(str(path.expanduser()) for path in paths)

    @staticmethod
    def load_json_value(path: Path) -> object | None:
        if not path.exists():
            return None

        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return None

        return json.loads(content)

    @staticmethod
    def save_json_value(path: Path, payload: object) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    @staticmethod
    def load_json_object(path: Path) -> dict[str, object]:
        payload = LayeredConfigHelper.load_json_value(path)
        if payload is None:
            return {}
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
    def save_named_section(
            path: Path,
            section_name: str,
            section_payload: object | None,
    ) -> Path:
        payload = LayeredConfigHelper.load_json_object(path)
        if section_payload is None:
            payload.pop(section_name, None)
        else:
            payload[section_name] = deepcopy(section_payload)
        return LayeredConfigHelper.save_json_value(path, payload)

    @staticmethod
    def deep_merge_mapping(
            base: Mapping[str, object],
            override: Mapping[str, object],
    ) -> dict[str, object]:
        merged = deepcopy(LayeredConfigHelper.mapping_to_object_dict(base))
        for key, value in override.items():
            existing = merged.get(key)
            if isinstance(existing, Mapping) and isinstance(value, Mapping):
                merged[key] = LayeredConfigHelper.deep_merge_mapping(
                    cast(Mapping[str, object], existing),
                    LayeredConfigHelper.mapping_to_object_dict(value),
                )
            else:
                merged[key] = deepcopy(value)
        return merged

    @staticmethod
    def diff_mapping(
            current: Mapping[str, object],
            baseline: Mapping[str, object],
    ) -> dict[str, object]:
        diff: dict[str, object] = {}
        current_dict = LayeredConfigHelper.mapping_to_object_dict(current)
        baseline_dict = LayeredConfigHelper.mapping_to_object_dict(baseline)

        for key, value in current_dict.items():
            changed = LayeredConfigHelper._diff_value(value, baseline_dict.get(key, LayeredConfigHelper._MISSING))
            if changed is not LayeredConfigHelper._MISSING:
                diff[key] = changed

        return diff

    @staticmethod
    def mapping_to_object_dict(value: Mapping[Any, Any]) -> dict[str, object]:
        return {str(key): item for key, item in value.items()}

    @staticmethod
    def _diff_value(current: object, baseline: object) -> object:
        if isinstance(current, Mapping):
            if not isinstance(baseline, Mapping):
                return deepcopy(LayeredConfigHelper.mapping_to_object_dict(current))
            nested = LayeredConfigHelper.diff_mapping(
                LayeredConfigHelper.mapping_to_object_dict(current),
                LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[Any, Any], baseline)),
            )
            if nested:
                return nested
            return LayeredConfigHelper._MISSING

        if baseline is LayeredConfigHelper._MISSING or current != baseline:
            return deepcopy(current)

        return LayeredConfigHelper._MISSING
