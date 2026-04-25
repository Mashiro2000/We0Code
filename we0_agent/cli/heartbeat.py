"""Heartbeat CLI commands."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import click

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime
from we0_agent.common.settings.models import ProjectSettings


def _heartbeat_status_text() -> str:
    from we0_agent.common.constants.constants import Constants
    from we0_agent.common.settings.settings import SettingsStore

    config = SettingsStore.current_profile().we0.heartbeat
    heartbeat_md = Path(Constants.PathConstants.we0_config_path) / "HEARTBEAT.md"
    return We0CliRuntime.format_lines([
        ("enabled", str(config.enabled).lower()),
        ("interval_minutes", config.interval_minutes),
        ("active_hours", f"{config.active_hours_start}-{config.active_hours_end}"),
        ("timezone", config.timezone or "(local)"),
        ("group_patrol_enabled", str(config.group_patrol.enabled).lower()),
        ("heartbeat_md", heartbeat_md),
        ("heartbeat_md_exists", str(heartbeat_md.exists()).lower()),
    ])


async def _save_settings(
        mutate: Callable[[ProjectSettings], None],
) -> str:
    from we0_agent.common.settings.settings import SettingsStore

    settings = SettingsStore.current_profile()
    mutate(settings)
    SettingsStore.save_profile(settings)
    return "ok"


@click.group()
def heartbeat() -> None:
    """Manage We0 heartbeat."""


@heartbeat.command("status")
@we0_async_command()
async def heartbeat_status() -> str:
    """Show heartbeat configuration."""
    return _heartbeat_status_text()


@heartbeat.command("config")
@we0_async_command()
async def heartbeat_config() -> str:
    """Alias for heartbeat status."""
    return _heartbeat_status_text()


@heartbeat.command("enable")
@we0_async_command()
async def heartbeat_enable() -> str:
    """Enable heartbeat in user settings."""
    return await _save_settings(lambda settings: setattr(settings.we0.heartbeat, "enabled", True))


@heartbeat.command("disable")
@we0_async_command()
async def heartbeat_disable() -> str:
    """Disable heartbeat in user settings."""
    return await _save_settings(lambda settings: setattr(settings.we0.heartbeat, "enabled", False))


@heartbeat.command("interval")
@we0_async_command()
@click.argument("minutes", type=int)
async def heartbeat_interval(minutes: int) -> str:
    """Set heartbeat interval in user settings."""
    if minutes <= 0:
        raise click.ClickException("interval must be > 0")
    return await _save_settings(lambda settings: setattr(settings.we0.heartbeat, "interval_minutes", minutes))


@heartbeat.group("patrol")
def heartbeat_patrol() -> None:
    """Manage heartbeat group patrol."""


@heartbeat_patrol.command("enable")
@we0_async_command()
async def heartbeat_patrol_enable() -> str:
    """Enable heartbeat group patrol in user settings."""
    return await _save_settings(lambda settings: setattr(settings.we0.heartbeat.group_patrol, "enabled", True))


@heartbeat_patrol.command("disable")
@we0_async_command()
async def heartbeat_patrol_disable() -> str:
    """Disable heartbeat group patrol in user settings."""
    return await _save_settings(lambda settings: setattr(settings.we0.heartbeat.group_patrol, "enabled", False))


@heartbeat_patrol.command("config")
@we0_async_command()
async def heartbeat_patrol_config() -> str:
    """Show heartbeat group patrol settings."""
    from we0_agent.common.settings.settings import SettingsStore

    patrol = SettingsStore.current_profile().we0.heartbeat.group_patrol
    return We0CliRuntime.format_lines([
        ("enabled", str(patrol.enabled).lower()),
        ("cooldown_minutes", patrol.cooldown_minutes),
        ("quiet_minutes", patrol.quiet_minutes),
        ("max_groups_per_tick", patrol.max_groups_per_tick),
    ])


@heartbeat.command("tick")
@we0_async_command(ensure_config=False)
@click.argument("session_id")
@click.option("--project-dir", default=".", show_default=True, help="Project directory for the target session.")
async def heartbeat_tick(session_id: str, project_dir: str) -> str:
    """Run one heartbeat cycle immediately for an existing IM session."""
    from we0_agent.core.we0.heartbeat.service import HeartbeatService
    from we0_agent.core.project.bootstrap import instance_bootstrap
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.storage import db as storage_db

    resolved_dir = str(Path(project_dir).expanduser().resolve())

    async def _tick() -> None:
        await storage_db.init()
        service = HeartbeatService.get_or_create(project_dir=resolved_dir, session_id=session_id)
        await service.tick_once(force=True)

    await Instance.provide(resolved_dir, _tick, init=instance_bootstrap)
    return "ok"
