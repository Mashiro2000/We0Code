from __future__ import annotations

from pathlib import Path

import pytest

from we0_agent.acp.runtime import create_runtime_fork_session_info
from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db


@pytest.mark.asyncio
async def test_session_permission_round_trip_persists_project_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()
    project_root = tmp_path / "repo"
    project_root.mkdir()

    async def _run() -> None:
        row = await Session.create(permission=[
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="deny",
            )
        ])
        info = Session.from_row(row)
        assert info.permission == [{
            "permission": Constants.PermissionNames.BASH,
            "pattern": "*",
            "action": "deny",
        }]

        await Session.set_permission(row.id, [
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="allow",
            )
        ])

        updated_row = await Session.get(row.id)
        assert updated_row is not None
        updated_info = Session.from_row(updated_row)
        assert updated_info.permission == [{
            "permission": Constants.PermissionNames.BASH,
            "pattern": "*",
            "action": "allow",
        }]

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_runtime_fork_session_reads_shared_project_permission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()
    project_root = tmp_path / "repo"
    project_root.mkdir()

    async def _run() -> None:
        parent_row = await Session.create(
            title="Parent",
            permission=[
                PermissionRule(
                    permission=Constants.PermissionNames.EDIT,
                    pattern="*",
                    action="deny",
                )
            ],
        )

        fork_info = await create_runtime_fork_session_info(Session.from_row(parent_row))

        assert fork_info.parent_id == parent_row.id
        assert fork_info.permission == [{
            "permission": Constants.PermissionNames.EDIT,
            "pattern": "*",
            "action": "deny",
        }]

        settings = SettingsStore.current(project_root)
        assert settings.permission_rules[-1].permission == Constants.PermissionNames.EDIT

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_project_permission_updates_are_broadcast_to_sibling_sessions(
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
        updated_session_ids: list[str] = []
        unsub = Bus.subscribe(
            BusEvents.SessionUpdated,
            lambda msg: updated_session_ids.append(msg.payload.info.id),
        )
        try:
            await Session.set_permission(first.id, [
                PermissionRule(
                    permission=Constants.PermissionNames.BASH,
                    pattern="*",
                    action="deny",
                )
            ])
        finally:
            unsub()

        assert first.id in updated_session_ids
        assert second.id in updated_session_ids

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_runtime_permission_override_is_session_scoped_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()
    project_root = tmp_path / "repo"
    project_root.mkdir()

    async def _run() -> None:
        SettingsStore.set_permission_rules([
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="deny",
            )
        ], project_root=project_root)

        row = await Session.create(title="Runtime override")
        await Session.set_runtime_permission(row.id, [
            PermissionRule(
                permission=Constants.PermissionNames.EDIT,
                pattern="*",
                action="allow",
            )
        ])

        updated_row = await Session.get(row.id)
        assert updated_row is not None
        updated_info = Session.from_row(updated_row)
        assert updated_info.permission == [{
            "permission": Constants.PermissionNames.EDIT,
            "pattern": "*",
            "action": "allow",
        }]
        assert SettingsStore.current(project_root).permission_rules == [
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="deny",
            )
        ]

        await Session.set_runtime_permission(row.id, None)
        restored_row = await Session.get(row.id)
        assert restored_row is not None
        restored_info = Session.from_row(restored_row)
        assert restored_info.permission == [{
            "permission": Constants.PermissionNames.BASH,
            "pattern": "*",
            "action": "deny",
        }]

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_runtime_permission_override_survives_session_directory_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()
    project_root = tmp_path / "repo"
    project_root.mkdir()
    nested_dir = project_root / "nested"
    nested_dir.mkdir()

    async def _run() -> None:
        row = await Session.create(title="Move cwd")
        await Session.set_runtime_permission(row.id, [
            PermissionRule(
                permission=Constants.PermissionNames.BASH,
                pattern="*",
                action="deny",
            )
        ])

        await Session.set_directory(row.id, nested_dir.as_posix())
        updated_row = await Session.get(row.id)
        assert updated_row is not None
        updated_info = Session.from_row(updated_row)
        assert updated_info.directory == nested_dir.as_posix()
        assert updated_info.permission == [{
            "permission": Constants.PermissionNames.BASH,
            "pattern": "*",
            "action": "deny",
        }]

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)
