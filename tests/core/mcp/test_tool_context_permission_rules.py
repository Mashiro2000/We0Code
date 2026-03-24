from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_tool_context_merges_project_and_agent_permission_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    project_root = tmp_path / "repo"
    project_root.mkdir()
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    _write_json(settings_path, {
        "permission": {
            "bash": "deny",
            "edit": "allow",
            "write": "ask",
        }
    })
    SettingsStore.clear_cache()

    async def _run() -> None:
        row = await Session.create()

        async def _fake_agent_get(_name: str):
            return SimpleNamespace(permission=[
                PermissionRule(
                    permission=Constants.PermissionNames.EDIT,
                    pattern="*",
                    action="ask",
                ),
                PermissionRule(
                    permission=Constants.PermissionNames.WRITE,
                    pattern="*",
                    action="allow",
                ),
            ])

        monkeypatch.setattr("we0_agent.core.mcp.context.Agent.get", _fake_agent_get)

        ctx = ToolContext(
            session_id=row.id,
            message_id="message-1",
            call_id="call-1",
            abort=asyncio.Event(),
            agent="worker",
            mode=AgentMode.TUI,
        )

        rules = await ctx._permission_rules()

        assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "deny"
        assert PermissionNext.evaluate(Constants.PermissionNames.EDIT, "*", rules).action == "ask"
        assert PermissionNext.evaluate(Constants.PermissionNames.WRITE, "*", rules).action == "allow"

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_tool_context_runtime_rules_override_project_and_agent_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    project_root = tmp_path / "repo"
    project_root.mkdir()
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName
    _write_json(settings_path, {
        "permission": {
            "bash": "deny",
            "agent": "allow",
        }
    })
    SettingsStore.clear_cache()

    async def _run() -> None:
        row = await Session.create()
        await Session.set_runtime_permission(row.id, [
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="allow",
            ),
            PermissionRule(
                permission=Constants.PermissionNames.AGENT,
                pattern="*",
                action="deny",
            ),
        ])

        async def _fake_agent_get(_name: str):
            return SimpleNamespace(permission=[
                PermissionRule(
                    permission=Constants.PermissionNames.AGENT,
                    pattern="*",
                    action="allow",
                ),
            ])

        monkeypatch.setattr("we0_agent.core.mcp.context.Agent.get", _fake_agent_get)

        ctx = ToolContext(
            session_id=row.id,
            message_id="message-1",
            call_id="call-1",
            abort=asyncio.Event(),
            agent="worker",
            mode=AgentMode.TUI,
        )

        rules = await ctx._permission_rules()

        assert PermissionNext.evaluate(Constants.PermissionNames.BASH, "*", rules).action == "allow"
        assert PermissionNext.evaluate(Constants.PermissionNames.AGENT, "*", rules).action == "deny"

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)
