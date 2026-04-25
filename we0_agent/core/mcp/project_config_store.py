from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import cast

from we0_agent.common.constants.constants import Constants
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.project.instance import Instance


class MCPProjectConfigStore:
    """Project-scoped MCP override store used by the TUI MCP panel.

    This intentionally stays project-level. Unlike the generic config panel,
    MCP enable/disable changes here are workspace overrides rather than
    user-global preferences.
    """

    @staticmethod
    def project_config_path() -> Path:
        return LayeredConfigHelper.project_settings_path(Instance.worktree())

    @staticmethod
    def load_project_payload() -> dict[str, object]:
        return LayeredConfigHelper.load_named_mapping(
            MCPProjectConfigStore.project_config_path(),
            Constants.PathConstants.mcp_servers_section_name,
        )

    @staticmethod
    def save_project_payload(payload: Mapping[str, object]) -> Path:
        return LayeredConfigHelper.save_named_section(
            MCPProjectConfigStore.project_config_path(),
            Constants.PathConstants.mcp_servers_section_name,
            dict(payload),
        )

    @staticmethod
    def set_server_enabled(server_name: str, enabled: bool) -> Path:
        normalized_name = (server_name or "").strip()
        if not normalized_name:
            raise ValueError("server_name is required")

        payload = deepcopy(MCPProjectConfigStore.load_project_payload())
        if isinstance(payload, Mapping):
            servers = {str(key): deepcopy(value) for key, value in payload.items()}
        else:
            servers = {}

        current = servers.get(normalized_name)
        if isinstance(current, Mapping):
            server_payload = {
                str(key): deepcopy(value)
                for key, value in cast(Mapping[object, object], current).items()
            }
        else:
            server_payload = {}

        server_payload["enabled"] = bool(enabled)
        servers[normalized_name] = server_payload
        return MCPProjectConfigStore.save_project_payload(servers)
