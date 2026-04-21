"""People CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command


@click.group()
def people() -> None:
    """Manage We0 people profiles."""


@people.command("list")
@we0_async_command()
async def people_list() -> str:
    """List known people profiles."""
    from we0_agent.core.we0.storage.people_storage import PeopleStorage

    profiles = await PeopleStorage.list_profiles()
    return "(empty)" if not profiles else "\n".join(profile.name for profile in profiles)


@people.command("show")
@we0_async_command()
@click.argument("name")
async def people_show(name: str) -> str:
    """Show one people profile."""
    from we0_agent.core.we0.storage.people_storage import PeopleStorage

    profile = await PeopleStorage.read(name)
    if profile is None:
        raise click.ClickException(f"profile not found: {name}")
    return profile.content.rstrip()


@people.command("append")
@we0_async_command()
@click.argument("name")
@click.argument("fact")
async def people_append(name: str, fact: str) -> str:
    """Append one observed fact to a people profile."""
    from we0_agent.core.we0.storage.people_storage import PeopleStorage

    changed = await PeopleStorage.append_fact(name, fact)
    return "ok" if changed else "duplicate"


@people.command("set")
@we0_async_command()
@click.argument("name")
@click.argument("content")
async def people_set(name: str, content: str) -> str:
    """Overwrite one people profile."""
    from we0_agent.core.we0.storage.people_storage import PeopleStorage

    await PeopleStorage.write(name, content)
    return "ok"


@people.command("delete")
@we0_async_command()
@click.argument("name")
async def people_delete(name: str) -> str:
    """Delete one people profile."""
    from we0_agent.core.we0.storage.people_storage import PeopleStorage

    deleted = await PeopleStorage.delete(name)
    return "ok" if deleted else "missing"
