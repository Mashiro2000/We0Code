"""User profile and Soul CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import alma_async_command, AlmaCliRuntime


def _default_user_profile_body(*, name: str, language: str) -> str:
    lines = ["# About My Human"]
    if name:
        lines.append(f"- Name: {name}")
    if language:
        lines.append(f"- Language: {language}")
    return "\n".join(lines)


async def _user_show_text() -> str:
    from we0_agent.core.storage.user_profile_storage import UserProfileStorage

    profile = await UserProfileStorage.read()
    return profile.raw or "(empty)"


async def _soul_show_text() -> str:
    from we0_agent.core.storage.soul_storage import SoulStorage

    content = await SoulStorage.read()
    return content.rstrip() or "(empty)"


# ── user group ──────────────────────────────────────────────

@click.group(invoke_without_command=True)
@click.pass_context
def user(ctx: click.Context) -> None:
    """Manage Alma owner profile."""
    if ctx.invoked_subcommand is None:
        AlmaCliRuntime.invoke(_user_show_text)


@user.command("status")
@alma_async_command()
async def user_status() -> str:
    """Show canonical USER.md status."""
    from we0_agent.core.storage.user_profile_storage import UserProfileStorage

    profile = await UserProfileStorage.read()
    frontmatter = profile.frontmatter
    return AlmaCliRuntime.format_lines([
        ("path", profile.path),
        ("configured", str(profile.is_configured).lower()),
        ("name", frontmatter.get("name", "(unset)")),
        ("language", frontmatter.get("language", "(unset)")),
        ("telegram_id", frontmatter.get("telegram_id", "(unset)")),
        ("telegram_username", frontmatter.get("telegram_username", "(unset)")),
        ("discord_id", frontmatter.get("discord_id", "(unset)")),
        ("discord_username", frontmatter.get("discord_username", "(unset)")),
        ("feishu_id", frontmatter.get("feishu_id", "(unset)")),
        ("feishu_username", frontmatter.get("feishu_username", "(unset)")),
        ("username", frontmatter.get("username", "(unset)")),
    ])


@user.command("show")
@alma_async_command()
async def user_show() -> str:
    """Show raw USER.md."""
    return await _user_show_text()


@user.command("set")
@alma_async_command()
@click.argument("content", required=False)
@click.option("--name", default="", help="Owner name.")
@click.option("--language", default="", help="Preferred language.")
@click.option("--telegram-id", default="", help="Telegram numeric user id.")
@click.option("--telegram-username", default="", help="Telegram username.")
@click.option("--discord-id", default="", help="Discord user id.")
@click.option("--discord-username", default="", help="Discord username.")
@click.option("--feishu-id", default="", help="Feishu user id.")
@click.option("--feishu-username", default="", help="Feishu username.")
@click.option("--username", default="", help="Platform username.")
@click.option("--body", default="", help="Full markdown body. Defaults to # About My Human.")
async def user_set(
        content: str | None,
        name: str,
        language: str,
        telegram_id: str,
        telegram_username: str,
        discord_id: str,
        discord_username: str,
        feishu_id: str,
        feishu_username: str,
        username: str,
        body: str,
) -> str:
    """Write USER.md from raw content or merge structured fields."""
    from we0_agent.core.storage.user_profile_storage import UserProfileStorage

    has_structured_updates = any(
        value.strip()
        for value in [
            name, language,
            telegram_id, telegram_username,
            discord_id, discord_username,
            feishu_id, feishu_username,
            username, body,
        ]
    )
    if content is not None and has_structured_updates:
        raise click.ClickException("pass either raw content or structured flags, not both")
    if content is not None:
        await UserProfileStorage.write_raw(content)
        return "ok"

    profile = await UserProfileStorage.read()
    frontmatter = dict(profile.frontmatter)

    updates = {
        "name": name,
        "language": language,
        "telegram_id": telegram_id,
        "telegram_username": telegram_username,
        "discord_id": discord_id,
        "discord_username": discord_username,
        "feishu_id": feishu_id,
        "feishu_username": feishu_username,
        "username": username,
    }
    frontmatter.update({key: value for key, value in updates.items() if value.strip()})

    final_name = frontmatter.get("name", "")
    final_language = frontmatter.get("language", "")
    final_body = body.strip() or profile.body or _default_user_profile_body(
        name=final_name,
        language=final_language,
    )

    await UserProfileStorage.write(frontmatter=frontmatter, body=final_body)
    return "ok"


# ── soul group ──────────────────────────────────────────────

@click.group(invoke_without_command=True)
@click.pass_context
def soul(ctx: click.Context) -> None:
    """Manage Alma self-identity."""
    if ctx.invoked_subcommand is None:
        AlmaCliRuntime.invoke(_soul_show_text)


@soul.command("show")
@alma_async_command()
async def soul_show() -> str:
    """Show raw SOUL.md."""
    return await _soul_show_text()


@soul.command("set")
@alma_async_command()
@click.argument("content")
async def soul_set(content: str) -> str:
    """Overwrite SOUL.md."""
    from we0_agent.core.storage.soul_storage import SoulStorage

    await SoulStorage.write(content)
    return "ok"


@soul.command("append-trait")
@alma_async_command()
@click.argument("description")
async def soul_append_trait(description: str) -> str:
    """Append one evolved personality trait to SOUL.md."""
    from we0_agent.core.storage.soul_storage import SoulStorage

    changed = await SoulStorage.append_trait(description)
    return "ok" if changed else "duplicate"
