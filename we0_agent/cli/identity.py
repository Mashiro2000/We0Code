"""User profile and Soul CLI commands."""

from __future__ import annotations

from typing import ClassVar

import click

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime


class UserProfileSetCompatParser:
    FIELD_ALIASES: ClassVar[dict[str, str]] = {
        "preferred_name": "name",
        "preferred-name": "name",
        "name": "name",
        "language": "language",
        "telegram_id": "telegram_id",
        "telegram-id": "telegram_id",
        "telegram_username": "telegram_username",
        "telegram-username": "telegram_username",
        "discord_id": "discord_id",
        "discord-id": "discord_id",
        "discord_username": "discord_username",
        "discord-username": "discord_username",
        "feishu_id": "feishu_id",
        "feishu-id": "feishu_id",
        "feishu_username": "feishu_username",
        "feishu-username": "feishu_username",
        "username": "username",
    }

    @classmethod
    def parse_pairs(
            cls,
            *,
            first_token: str | None,
            extra_args: list[str],
    ) -> dict[str, str]:
        tokens: list[str] = []
        if first_token is not None:
            normalized = first_token.strip()
            if normalized:
                tokens.append(normalized)
        tokens.extend(arg.strip() for arg in extra_args if arg.strip())
        if not tokens:
            return {}
        if len(tokens) % 2 != 0:
            raise click.ClickException(
                "legacy positional `we0 user set` form requires KEY VALUE pairs"
            )

        updates: dict[str, str] = {}
        for index in range(0, len(tokens), 2):
            raw_key = tokens[index].strip().lower()
            value = tokens[index + 1]
            field_name = cls.FIELD_ALIASES.get(raw_key)
            if field_name is None:
                raise click.ClickException(
                    f"unsupported legacy user field: {tokens[index]}"
                )
            updates[field_name] = value
        return updates


def _default_user_profile_body(*, name: str, language: str) -> str:
    lines = ["# About My Human", ""]
    lines.append(f"- Preferred name: {name}" if name else "- Preferred name:")
    lines.append(f"- Language: {language}" if language else "- Language:")
    lines.append("- Notes:")
    return "\n".join(lines)


def _merge_user_profile_body(
        existing_body: str,
        *,
        name: str,
        language: str,
) -> str:
    lines = existing_body.splitlines() if existing_body.strip() else _default_user_profile_body(
        name=name,
        language=language,
    ).splitlines()
    normalized: list[str] = []
    saw_preferred = False
    saw_language = False
    saw_notes = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- Preferred name:"):
            normalized.append(f"- Preferred name: {name}" if name else "- Preferred name:")
            saw_preferred = True
            continue
        if stripped.startswith("- Name:"):
            normalized.append(f"- Preferred name: {name}" if name else "- Preferred name:")
            saw_preferred = True
            continue
        if stripped.startswith("- Language:"):
            normalized.append(f"- Language: {language}" if language else "- Language:")
            saw_language = True
            continue
        if stripped.startswith("- Notes:"):
            normalized.append("- Notes:")
            saw_notes = True
            continue
        normalized.append(line)

    if not normalized:
        return _default_user_profile_body(name=name, language=language)

    if not saw_preferred:
        normalized.extend([
            "",
            f"- Preferred name: {name}" if name else "- Preferred name:",
        ])
    if not saw_language:
        normalized.append(f"- Language: {language}" if language else "- Language:")
    if not saw_notes:
        normalized.append("- Notes:")

    return "\n".join(normalized).strip()


async def _user_show_text() -> str:
    from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage

    profile = await UserProfileStorage.read()
    return profile.raw or "(empty)"


async def _soul_show_text() -> str:
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    content = await SoulStorage.read()
    return content.rstrip() or "(empty)"


# ── user group ──────────────────────────────────────────────

@click.group(invoke_without_command=True)
@click.pass_context
def user(ctx: click.Context) -> None:
    """Manage We0 owner profile."""
    if ctx.invoked_subcommand is None:
        We0CliRuntime.invoke(_user_show_text)


@user.command("status")
@we0_async_command()
async def user_status() -> str:
    """Show canonical USER.md status."""
    from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage

    profile = await UserProfileStorage.read()
    frontmatter = profile.frontmatter
    return We0CliRuntime.format_lines([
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
        ("companion_onboarding_completed", str(profile.companion_onboarding_completed).lower()),
    ])


@user.command("show")
@we0_async_command()
async def user_show() -> str:
    """Show raw USER.md."""
    return await _user_show_text()


@user.command(
    "set",
    context_settings={
        "ignore_unknown_options": True,
        "allow_extra_args": True,
    },
)
@we0_async_command()
@click.pass_context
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
@click.option(
    "--onboarding-complete/--onboarding-pending",
    default=None,
    help="Mark whether the one-time companion onboarding has been completed.",
)
@click.option("--body", default="", help="Full markdown body. Defaults to # About My Human.")
async def user_set(
        ctx: click.Context,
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
        onboarding_complete: bool | None,
        body: str,
) -> str:
    """Write USER.md from raw content or merge structured fields."""
    from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage

    legacy_updates = UserProfileSetCompatParser.parse_pairs(
        first_token=content if ctx.args else None,
        extra_args=list(ctx.args),
    )
    if legacy_updates:
        content = None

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
    if onboarding_complete is not None:
        has_structured_updates = True
    if legacy_updates:
        has_structured_updates = True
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
    updates.update({key: value for key, value in legacy_updates.items() if value.strip()})
    frontmatter.update({key: value for key, value in updates.items() if value.strip()})
    if onboarding_complete is not None:
        frontmatter["companion_onboarding_completed"] = "true" if onboarding_complete else "false"

    final_name = frontmatter.get("name", "")
    final_language = frontmatter.get("language", "")
    base_body = body.strip() or profile.body
    final_body = _merge_user_profile_body(
        base_body,
        name=final_name,
        language=final_language,
    )

    await UserProfileStorage.write(frontmatter=frontmatter, body=final_body)
    return "ok"


# ── soul group ──────────────────────────────────────────────

@click.group(invoke_without_command=True)
@click.pass_context
def soul(ctx: click.Context) -> None:
    """Manage We0 self-identity."""
    if ctx.invoked_subcommand is None:
        We0CliRuntime.invoke(_soul_show_text)


@soul.command("show")
@we0_async_command()
async def soul_show() -> str:
    """Show raw SOUL.md."""
    return await _soul_show_text()


@soul.command("status")
@we0_async_command()
async def soul_status() -> str:
    """Show SOUL evolution status."""
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    return (await SoulStorage.status()).render()


@soul.command("set")
@we0_async_command()
@click.argument("content")
async def soul_set(content: str) -> str:
    """Overwrite SOUL.md."""
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    await SoulStorage.write(content)
    return "ok"


@soul.command("append-trait")
@we0_async_command()
@click.argument("description")
async def soul_append_trait(description: str) -> str:
    """Append one evolved personality trait to SOUL.md."""
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    result = await SoulStorage.append_trait(description)
    return result.status


@soul.command("remove-trait")
@we0_async_command()
@click.argument("description")
async def soul_remove_trait(description: str) -> str:
    """Remove one evolved personality trait from SOUL.md."""
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    result = await SoulStorage.remove_trait(description)
    return result.status


@soul.command("replace-trait")
@we0_async_command()
@click.argument("current_description")
@click.argument("new_description")
async def soul_replace_trait(current_description: str, new_description: str) -> str:
    """Replace one evolved personality trait in SOUL.md."""
    from we0_agent.core.we0.storage.soul_storage import SoulStorage

    result = await SoulStorage.replace_trait(current_description, new_description)
    return result.status
