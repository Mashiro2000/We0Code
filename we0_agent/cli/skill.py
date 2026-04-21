from __future__ import annotations

import click

from we0_agent.cli._runtime import We0CliRuntime, we0_async_command
from we0_agent.core.we0.skills.hub_service import (
    InstalledSkillEntry,
    SkillSyncEntry,
    SkillsCommandResult,
    We0SkillsHubService,
)


class We0SkillCliFormatter:
    @staticmethod
    def list_text(entries: list[InstalledSkillEntry]) -> str:
        if not entries:
            return "(empty)"
        return "\n".join(
            (
                f"{entry.skill_name} status={entry.status} "
                f"global={entry.global_path or '(none)'} "
                f"profile={entry.profile_path or '(none)'}"
            )
            for entry in entries
        )

    @staticmethod
    def sync_text(entries: list[SkillSyncEntry]) -> str:
        if not entries:
            return "(no changes)"
        return "\n".join(
            (
                f"{entry.skill_name} status={entry.status} "
                f"source={entry.source_path.as_posix()} "
                f"target={entry.target_path.as_posix()}"
            )
            for entry in entries
        )

    @staticmethod
    def command_text(result: SkillsCommandResult) -> str:
        return result.combined_output or f"exit_code={result.exit_code}"


@click.group()
def skill() -> None:
    """Manage We0 skills via the community `skills` CLI."""


@skill.command("list")
@we0_async_command()
async def skill_list() -> str:
    return We0SkillCliFormatter.list_text(We0SkillsHubService.list_installed())


@skill.command("search")
@we0_async_command()
@click.argument("query")
async def skill_search(query: str) -> str:
    result = await We0SkillsHubService.search(query)
    if result.exit_code != 0:
        raise click.ClickException(result.combined_output or "skill search failed")
    return We0SkillCliFormatter.command_text(result)


@skill.command("install")
@we0_async_command()
@click.argument("source")
async def skill_install(source: str) -> str:
    result, synced = await We0SkillsHubService.install(source)
    if result.exit_code != 0:
        raise click.ClickException(result.combined_output or "skill install failed")
    sections = [We0SkillCliFormatter.command_text(result)]
    sync_text = We0SkillCliFormatter.sync_text(synced)
    if sync_text and sync_text != "(no changes)":
        sections.extend(["", "Profile Sync:", sync_text])
    return "\n".join(section for section in sections if section).strip()


@skill.command("update")
@we0_async_command()
async def skill_update() -> str:
    result = await We0SkillsHubService.update()
    if result.exit_code != 0:
        raise click.ClickException(result.combined_output or "skill update failed")
    return We0SkillCliFormatter.command_text(result)


@skill.command("uninstall")
@we0_async_command()
@click.argument("skill_name")
async def skill_uninstall(skill_name: str) -> str:
    result, synced = await We0SkillsHubService.uninstall(skill_name)
    if result.exit_code != 0:
        raise click.ClickException(result.combined_output or "skill uninstall failed")
    sections = [We0SkillCliFormatter.command_text(result)]
    sync_text = We0SkillCliFormatter.sync_text(synced)
    if sync_text and sync_text != "(no changes)":
        sections.extend(["", "Profile Sync:", sync_text])
    return "\n".join(section for section in sections if section).strip()


@skill.command("sync")
@we0_async_command()
@click.option("--prune-missing", is_flag=True, default=False)
async def skill_sync(prune_missing: bool) -> str:
    return We0SkillCliFormatter.sync_text(
        await We0SkillsHubService.sync_global_to_profile(prune_missing=prune_missing)
    )
