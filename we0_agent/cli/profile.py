"""We0 companion profile management commands."""

from __future__ import annotations

import shutil
from pathlib import Path

import click
from pydantic import BaseModel, ConfigDict

from we0_agent.cli._runtime import We0CliRuntime
from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.we0.config.profile_context import We0ProfileContext
from we0_agent.core.we0.im.telegram_polling_lock import TelegramPollingLock


class ProfileStatusSnapshot(BaseModel):
    model_config = ConfigDict()

    name: str
    path: str
    settings_path: str
    runtime_project_path: str
    exists: bool
    runtime_exists: bool
    top_level_entries: int


class ProfileCliService:
    @staticmethod
    def _assert_profile_not_running(profile_name: str) -> None:
        owners = TelegramPollingLock.active_owners(profile=profile_name)
        if not owners:
            return
        details = ", ".join(
            f"pid={owner.pid}"
            for owner in owners
        )
        raise click.ClickException(
            f"profile '{profile_name}' is still in use by Telegram IM ({details}); stop it before deleting"
        )

    @staticmethod
    def current_profile_name() -> str:
        return We0ProfileContext.get()

    @staticmethod
    def profiles_root() -> Path:
        return Path(Constants.PathConstants.ProfilesPath).expanduser().resolve()

    @staticmethod
    def profile_path(profile_name: str) -> Path:
        normalized = We0ProfileContext.normalize(profile_name)
        root = ProfileCliService.profiles_root()
        path = (root / normalized).resolve()
        if path.parent != root:
            raise click.ClickException(f"unsafe profile path resolved for {normalized!r}")
        return path

    @staticmethod
    def status_snapshot(profile_name: str | None = None) -> ProfileStatusSnapshot:
        resolved_name = We0ProfileContext.normalize(profile_name)
        path = ProfileCliService.profile_path(resolved_name)
        runtime_project_path = ProfileCliService.runtime_project_path(resolved_name)
        top_level_entries = 0
        if path.is_dir():
            top_level_entries = sum(1 for _ in path.iterdir())
        return ProfileStatusSnapshot(
            name=resolved_name,
            path=path.as_posix(),
            settings_path=(path / Constants.PathConstants.SettingsFileName).as_posix(),
            runtime_project_path=runtime_project_path.as_posix(),
            exists=path.exists(),
            runtime_exists=runtime_project_path.exists(),
            top_level_entries=top_level_entries,
        )

    @staticmethod
    def status_text(profile_name: str | None = None) -> str:
        snapshot = ProfileCliService.status_snapshot(profile_name)
        return We0CliRuntime.format_lines([
            ("profile", snapshot.name),
            ("path", snapshot.path),
            ("profile_settings_path", snapshot.settings_path),
            ("runtime_project_path", snapshot.runtime_project_path),
            ("exists", str(snapshot.exists).lower()),
            ("runtime_exists", str(snapshot.runtime_exists).lower()),
            ("top_level_entries", snapshot.top_level_entries),
            ("user_settings_path", SettingsStore.resolve_user_settings_path().as_posix()),
            ("run_with", f"we0 --profile {snapshot.name} ..."),
        ])

    @staticmethod
    def runtime_project_path(profile_name: str) -> Path:
        return Constants.PathConstants.companion_profile_paths(profile_name).runtime_project_dir

    @staticmethod
    def list_text() -> str:
        root = ProfileCliService.profiles_root()
        current = ProfileCliService.current_profile_name()
        if not root.is_dir():
            return "(empty)"
        names = sorted(path.name for path in root.iterdir() if path.is_dir())
        if not names:
            return "(empty)"
        lines = [
            f"{'*' if name == current else ' '} {name}"
            for name in names
        ]
        lines.extend([
            "",
            "Run with another profile via: `we0 --profile <name> ...`",
        ])
        return "\n".join(
            lines
        )

    @staticmethod
    def delete(profile_name: str) -> ProfileStatusSnapshot:
        snapshot = ProfileCliService.status_snapshot(profile_name)
        if not snapshot.exists:
            raise click.ClickException(f"profile not found: {snapshot.name}")
        ProfileCliService._assert_profile_not_running(snapshot.name)
        for path in Constants.PathConstants.companion_profile_paths(snapshot.name).cleanup_targets():
            if path.exists():
                shutil.rmtree(path)
        TelegramPollingLock.cleanup_stale(profile=snapshot.name)
        ProjectPathResolver.clear_cache()
        SettingsStore.clear_cache()
        return snapshot


@click.group(invoke_without_command=True)
@click.pass_context
def profile(ctx: click.Context) -> None:
    """Manage We0 companion profiles. Use `we0 --profile <name> ...` to run with one."""
    if ctx.invoked_subcommand is None:
        click.echo(ProfileCliService.status_text(ProfileCliService.current_profile_name()))


@profile.command("status")
@click.argument("target_profile", required=False)
def profile_status(target_profile: str | None) -> None:
    """Show one profile path/status."""
    resolved_profile = target_profile or ProfileCliService.current_profile_name()
    click.echo(ProfileCliService.status_text(resolved_profile))


@profile.command("list")
def profile_list() -> None:
    """List existing companion profiles."""
    click.echo(ProfileCliService.list_text())


@profile.command("delete")
@click.argument("target_profile", required=False)
@click.option("--yes", is_flag=True, help="Delete immediately without confirmation.")
def profile_delete(target_profile: str | None, yes: bool) -> None:
    """Delete one companion profile directory."""
    resolved_profile = target_profile or ProfileCliService.current_profile_name()
    snapshot = ProfileCliService.status_snapshot(resolved_profile)
    if not snapshot.exists:
        raise click.ClickException(f"profile not found: {snapshot.name}")
    if not yes:
        click.confirm(
            (
                f"Delete profile '{snapshot.name}' at '{snapshot.path}'? "
                "This permanently removes all profile-local data under ~/.we0claw/profiles/<profile>."
            ),
            abort=True,
        )
    deleted = ProfileCliService.delete(snapshot.name)
    click.echo(We0CliRuntime.format_lines([
        ("deleted_profile", deleted.name),
        ("deleted_path", deleted.path),
        ("deleted_runtime_project_path", deleted.runtime_project_path),
        ("deleted", "true"),
        ("runtime_deleted", str(deleted.runtime_exists).lower()),
        ("user_settings_untouched", "true"),
    ]))
