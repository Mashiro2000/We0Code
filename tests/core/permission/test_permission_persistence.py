from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db


@pytest.mark.asyncio
async def test_permission_reply_always_persists_project_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()

    project_root = tmp_path / "repo"
    project_root.mkdir()
    settings_path = project_root / ".we0claw" / Constants.PathConstants.SettingsFileName

    async def _run() -> None:
        row = await Session.create()
        ask_task = asyncio.create_task(
            PermissionNext.ask(
                row.id,
                Constants.PermissionNames.BASH,
                ["pytest"],
                always=["pytest"],
                message="Need permission to run pytest",
            )
        )

        pending = []
        for _ in range(50):
            pending = PermissionNext.list_pending()
            if pending:
                break
            await asyncio.sleep(0)

        assert len(pending) == 1
        await PermissionNext.reply(pending[0].id, "always")
        assert await ask_task is None

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)

    payload = json.loads(settings_path.read_text(encoding="utf-8"))
    assert payload["permission"] == {
        "bash": {
            "pytest": "allow",
        }
    }


@pytest.mark.asyncio
async def test_permission_reply_always_resolves_same_project_pending_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()

    project_root = tmp_path / "repo"
    project_root.mkdir()

    async def _run() -> None:
        first = await Session.create(title="one")
        second = await Session.create(title="two")

        ask_task_one = asyncio.create_task(
            PermissionNext.ask(
                first.id,
                Constants.PermissionNames.BASH,
                ["pytest"],
                always=["pytest"],
                message="Need permission to run pytest",
            )
        )
        ask_task_two = asyncio.create_task(
            PermissionNext.ask(
                second.id,
                Constants.PermissionNames.BASH,
                ["pytest"],
                always=["pytest"],
                message="Need permission to run pytest",
            )
        )

        pending = []
        for _ in range(50):
            pending = PermissionNext.list_pending()
            if len(pending) == 2:
                break
            await asyncio.sleep(0)

        assert len(pending) == 2
        await PermissionNext.reply(pending[0].id, "always")

        assert await asyncio.wait_for(ask_task_one, timeout=1) is None
        assert await asyncio.wait_for(ask_task_two, timeout=1) is None
        assert PermissionNext.list_pending() == []

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_permission_request_from_subagent_of_teammate_routes_to_lead_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()

    captured: dict[str, object] = {}
    project_root = tmp_path / "repo"
    project_root.mkdir()

    async def _run() -> None:
        lead = await Session.create(title="lead")
        worker = await Session.create(parent_id=lead.id, title="worker")
        subagent = await Session.create(parent_id=worker.id, title="subagent")

        async def _fake_publish(event: str, payload: object) -> None:
            if event == BusEvents.PermissionAsked:
                captured["payload"] = payload
                pending = PermissionNext.list_pending()
                assert len(pending) == 1
                captured["pending"] = pending[0]
                await PermissionNext.reply(getattr(payload, "id"), "once")

        monkeypatch.setattr(Bus, "publish", _fake_publish)
        monkeypatch.setattr(
            "we0_agent.core.team.teammate_manager.teammate_manager.get_teammate",
            lambda session_id: (
                SimpleNamespace(lead_session_id=lead.id)
                if session_id == worker.id
                else None
            ),
        )

        await PermissionNext.ask(
            subagent.id,
            Constants.PermissionNames.BASH,
            ["pytest"],
            always=["pytest"],
            message="Need permission to run pytest",
        )

        payload = captured["payload"]
        pending = captured["pending"]
        assert getattr(payload, "session_id") == lead.id
        assert pending.metadata["permission_origin_session_id"] == subagent.id  # type: ignore[attr-defined]
        assert pending.metadata["permission_owner_session_id"] == lead.id  # type: ignore[attr-defined]
        assert pending.metadata["permission_scope_session_id"] == lead.id  # type: ignore[attr-defined]

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)
