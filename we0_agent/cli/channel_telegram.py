"""Telegram IM channel launcher and config management."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import click
from pydantic import BaseModel, ConfigDict, SecretStr

from we0_agent.cli.channel_telegram_setup import TelegramChannelSetupWizard
from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.config.we0_init import ensure_we0_config
from we0_agent.core.we0.im.telegram_profile_config import (
    TELEGRAM_ALLOWED_REACTIONS,
    TelegramChannelAccessConfig,
    TelegramChannelAccessGroupConfig,
    TelegramChannelProfileConfigLoader,
)
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


class TelegramChannelStatusSnapshot(BaseModel):
    model_config = ConfigDict()

    env_path: str
    access_path: str
    token_masked: str
    dm_policy: str
    allow_from: list[str]
    pending_codes: list[str]
    groups: list[str]
    next_step: str


class TelegramAccessPairOutcome(BaseModel):
    model_config = ConfigDict()

    sender_id: str
    chat_id: str
    owner_bound: bool = False
    owner_path: str | None = None
    dm_policy: str


class TelegramChannelCliService:
    @staticmethod
    def _render_owner_profile_body(
            existing_body: str,
            *,
            sender_name: str,
            sender_username: str,
    ) -> str:
        normalized_existing = existing_body.strip()
        if normalized_existing and "We0 will help you fill this in during your first conversation." not in normalized_existing:
            return existing_body

        lines = [
            "# About My Human",
            "",
            "- Preferred name:",
            "- Language:",
        ]
        normalized_sender_name = sender_name.strip()
        normalized_sender_username = sender_username.strip().lstrip("@")
        if normalized_sender_name:
            lines.append(f"- Telegram display name: {normalized_sender_name}")
        if normalized_sender_username:
            lines.append(f"- Telegram username: @{normalized_sender_username}")
        lines.extend([
            "- Notes:",
            "",
            "<!-- We0 will help you fill this in during your first conversation. -->",
        ])
        return "\n".join(lines)

    @staticmethod
    def _upsert_owner_identity_from_pending(
            *,
            sender_id: str,
            sender_name: str,
            sender_username: str,
    ) -> tuple[bool, str | None]:
        normalized_sender_id = sender_id.strip()
        normalized_sender_name = sender_name.strip()
        normalized_sender_username = sender_username.strip().lstrip("@")
        if not normalized_sender_id:
            return False, None
        profile = asyncio.run(UserProfileStorage.read())
        frontmatter = dict(profile.frontmatter)
        owner_bound = False
        changed = False
        current_owner_id = frontmatter.get("telegram_id", "").strip()
        if not current_owner_id:
            frontmatter["telegram_id"] = normalized_sender_id
            owner_bound = True
            changed = True
        if normalized_sender_username and not frontmatter.get("telegram_username", "").strip():
            frontmatter["telegram_username"] = normalized_sender_username
            changed = True
        if normalized_sender_username and not frontmatter.get("username", "").strip():
            frontmatter["username"] = normalized_sender_username
            changed = True
        rendered_body = TelegramChannelCliService._render_owner_profile_body(
            profile.body,
            sender_name=normalized_sender_name,
            sender_username=normalized_sender_username,
        )
        if rendered_body.strip() != profile.body.strip():
            changed = True
        if not changed:
            return owner_bound, profile.path
        written = asyncio.run(UserProfileStorage.write(
            frontmatter=frontmatter,
            body=rendered_body,
        ))
        return owner_bound, written.path

    @staticmethod
    def _prune_expired_pending(
            access: TelegramChannelAccessConfig,
            *,
            persist: bool,
    ) -> TelegramChannelAccessConfig:
        now_ms = int(time.time() * 1000)
        expired = [
            code
            for code, entry in access.pending.items()
            if entry.expires_at and entry.expires_at < now_ms
        ]
        if not expired:
            return access
        for code in expired:
            access.pending.pop(code, None)
        if persist:
            TelegramChannelProfileConfigLoader.save_access(access)
        return access

    @staticmethod
    def status_snapshot() -> TelegramChannelStatusSnapshot:
        env = TelegramChannelProfileConfigLoader.load_env()
        access = TelegramChannelCliService._prune_expired_pending(
            TelegramChannelProfileConfigLoader.load_access(),
            persist=True,
        )
        token = env.bot_token.get_secret_value().strip()
        return TelegramChannelStatusSnapshot(
            env_path=TelegramChannelProfileConfigLoader.env_path().as_posix(),
            access_path=TelegramChannelProfileConfigLoader.access_path().as_posix(),
            token_masked=TelegramChannelCliService._mask_token(token),
            dm_policy=access.dm_policy,
            allow_from=list(access.allow_from),
            pending_codes=sorted(access.pending.keys()),
            groups=sorted(access.groups.keys()),
            next_step=TelegramChannelCliService._next_step(token=token, access=access),
        )

    @staticmethod
    def status_text() -> str:
        snapshot = TelegramChannelCliService.status_snapshot()
        lines = [
            f"env_path={snapshot.env_path}",
            f"access_path={snapshot.access_path}",
            f"bot_token={snapshot.token_masked or '(unset)'}",
            f"dm_policy={snapshot.dm_policy}",
            f"allow_from={','.join(snapshot.allow_from) if snapshot.allow_from else '(empty)'}",
            f"pending_codes={','.join(snapshot.pending_codes) if snapshot.pending_codes else '(empty)'}",
            f"groups={','.join(snapshot.groups) if snapshot.groups else '(empty)'}",
            f"next_step={snapshot.next_step}",
        ]
        return "\n".join(lines)

    @staticmethod
    def save_token(token: str) -> str:
        env = TelegramChannelProfileConfigLoader.load_env()
        env.bot_token = SecretStr(token.strip())
        path = TelegramChannelProfileConfigLoader.save_env(env)
        return path.as_posix()

    @staticmethod
    def clear_token() -> str:
        env = TelegramChannelProfileConfigLoader.load_env()
        env.bot_token = SecretStr("")
        path = TelegramChannelProfileConfigLoader.save_env(env)
        return path.as_posix()

    @staticmethod
    def access_status_text() -> str:
        access = TelegramChannelCliService._prune_expired_pending(
            TelegramChannelProfileConfigLoader.load_access(),
            persist=True,
        )
        lines = [
            f"dm_policy={access.dm_policy}",
            f"allow_from={','.join(access.allow_from) if access.allow_from else '(empty)'}",
            f"pending={','.join(sorted(access.pending.keys())) if access.pending else '(empty)'}",
            f"groups={','.join(sorted(access.groups.keys())) if access.groups else '(empty)'}",
            (
                "next_step=run `we0 channel telegram access pair <code>` for one of the pending codes"
                if access.pending
                else "next_step=run `we0 channel telegram access allow <sender_id>` or change dm_policy"
            ),
        ]
        return "\n".join(lines)

    @staticmethod
    def access_pair(code: str) -> TelegramAccessPairOutcome:
        access = TelegramChannelCliService._prune_expired_pending(
            TelegramChannelProfileConfigLoader.load_access(),
            persist=False,
        )
        entry = access.pending.get(code)
        now_ms = int(time.time() * 1000)
        if entry is None or entry.expires_at < now_ms:
            TelegramChannelProfileConfigLoader.save_access(access)
            raise click.ClickException(f"pairing code not found or expired: {code}")
        sender_id = entry.sender_id.strip()
        sender_name = entry.sender_name.strip()
        sender_username = entry.sender_username.strip()
        chat_id = entry.chat_id.strip()
        if sender_id and sender_id not in access.allow_from:
            access.allow_from.append(sender_id)
        owner_bound, owner_path = TelegramChannelCliService._upsert_owner_identity_from_pending(
            sender_id=sender_id,
            sender_name=sender_name,
            sender_username=sender_username,
        )
        if owner_bound and access.dm_policy == "pairing":
            access.dm_policy = "allowlist"
        access.pending.pop(code, None)
        TelegramChannelProfileConfigLoader.save_access(access)
        return TelegramAccessPairOutcome(
            sender_id=sender_id or "(unknown)",
            chat_id=chat_id,
            owner_bound=owner_bound,
            owner_path=owner_path,
            dm_policy=access.dm_policy,
        )

    @staticmethod
    def access_deny(code: str) -> None:
        access = TelegramChannelCliService._prune_expired_pending(
            TelegramChannelProfileConfigLoader.load_access(),
            persist=False,
        )
        access.pending.pop(code, None)
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_allow(sender_id: str) -> None:
        access = TelegramChannelProfileConfigLoader.load_access()
        normalized = sender_id.strip()
        if normalized and normalized not in access.allow_from:
            access.allow_from.append(normalized)
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_remove(sender_id: str) -> None:
        access = TelegramChannelProfileConfigLoader.load_access()
        normalized = sender_id.strip()
        access.allow_from = [item for item in access.allow_from if item != normalized]
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_set_policy(mode: str) -> None:
        if mode not in {"pairing", "allowlist", "disabled"}:
            raise click.ClickException(f"unsupported dm policy: {mode}")
        access = TelegramChannelProfileConfigLoader.load_access()
        access.dm_policy = mode
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_group_add(group_id: str, *, require_mention: bool, allow_from: list[str]) -> None:
        access = TelegramChannelProfileConfigLoader.load_access()
        access.groups[group_id.strip()] = TelegramChannelAccessGroupConfig.model_validate({
            "requireMention": require_mention,
            "allowFrom": allow_from,
        })
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_group_remove(group_id: str) -> None:
        access = TelegramChannelProfileConfigLoader.load_access()
        access.groups.pop(group_id.strip(), None)
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def access_set_value(key: str, value: str) -> None:
        access = TelegramChannelProfileConfigLoader.load_access()
        normalized_key = key.strip()
        if normalized_key == "ackReaction":
            normalized_value = value.strip()
            if normalized_value and normalized_value not in TELEGRAM_ALLOWED_REACTIONS:
                raise click.ClickException("ackReaction must be a Telegram-supported reaction emoji")
            access.ack_reaction = normalized_value
        elif normalized_key == "replyToMode":
            if value not in {"off", "first", "all"}:
                raise click.ClickException("replyToMode must be one of: off, first, all")
            access.reply_to_mode = value
        elif normalized_key == "textChunkLimit":
            access.text_chunk_limit = max(1, min(int(value), 4000))
        elif normalized_key == "chunkMode":
            if value not in {"length", "newline"}:
                raise click.ClickException("chunkMode must be one of: length, newline")
            access.chunk_mode = value
        elif normalized_key == "mentionPatterns":
            parsed = [item.strip() for item in value.split(",") if item.strip()]
            access.mention_patterns = parsed
        else:
            raise click.ClickException(f"unsupported access key: {normalized_key}")
        TelegramChannelProfileConfigLoader.save_access(access)

    @staticmethod
    def _mask_token(token: str) -> str:
        if not token:
            return ""
        if len(token) <= 10:
            return token[:3] + "..."
        return token[:10] + "..."

    @staticmethod
    def _next_step(*, token: str, access: TelegramChannelAccessConfig) -> str:
        if not token:
            return "run `we0 channel telegram configure <token>`"
        if access.pending:
            return "run `we0 channel telegram access pair <code>` for one of the pending codes"
        if access.allow_from:
            if access.dm_policy != "allowlist":
                return "run `we0 channel telegram access policy allowlist` to lock the bot down"
            return "Telegram is configured; DM the bot from an allowed account"
        return "DM the bot once to generate a pairing code"


@click.group("telegram", invoke_without_command=True)
@click.pass_context
def channel_telegram(ctx: click.Context) -> None:
    """Run Telegram IM adapter or manage Telegram channel config."""
    if ctx.invoked_subcommand is not None:
        return

    from we0_agent.core.log.log import LOG_FILE
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger
    from we0_agent.core.we0.im.runner import run_telegram_service

    profile_is_new = not Path(Constants.PathConstants.we0_config_path).exists()
    ensure_we0_config()
    TelegramChannelSetupWizard.ensure_ready(profile_is_new=profile_is_new)
    click.echo(f"Main log: {LOG_FILE}")
    redirect_stderr_to_logger()
    asyncio.run(run_telegram_service())


@channel_telegram.command("configure")
@click.argument("token", required=False)
@click.option("--clear", "clear_token", is_flag=True, help="clear the saved Telegram bot token")
def channel_telegram_configure(token: str | None, clear_token: bool) -> None:
    """Show or update Telegram bot token config."""
    if clear_token:
        path = TelegramChannelCliService.clear_token()
        click.echo(f"cleared_token_path={path}")
        return
    if token:
        path = TelegramChannelCliService.save_token(token)
        click.echo(f"saved_token_path={path}")
        return
    click.echo(TelegramChannelCliService.status_text())


@channel_telegram.group("access", invoke_without_command=True)
@click.pass_context
def channel_telegram_access(ctx: click.Context) -> None:
    """Manage Telegram access.json."""
    if ctx.invoked_subcommand is None:
        click.echo(TelegramChannelCliService.access_status_text())


@channel_telegram_access.command("pair")
@click.argument("code")
def channel_telegram_access_pair(code: str) -> None:
    outcome = TelegramChannelCliService.access_pair(code)
    if outcome.chat_id:
        try:
            from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

            asyncio.run(TelegramNativeControl.send_message_from_settings(
                chat_id=outcome.chat_id,
                text="Approved. You can message the bot now.",
            ))
        except Exception:
            pass
    click.echo(f"paired_sender_id={outcome.sender_id}")
    if outcome.owner_bound:
        click.echo(f"bound_owner_telegram_id={outcome.sender_id}")
        if outcome.owner_path:
            click.echo(f"owner_profile_path={outcome.owner_path}")
    click.echo(f"dm_policy={outcome.dm_policy}")


@channel_telegram_access.command("deny")
@click.argument("code")
def channel_telegram_access_deny(code: str) -> None:
    TelegramChannelCliService.access_deny(code)
    click.echo(f"denied_code={code}")


@channel_telegram_access.command("allow")
@click.argument("sender_id")
def channel_telegram_access_allow(sender_id: str) -> None:
    TelegramChannelCliService.access_allow(sender_id)
    click.echo(f"allowed_sender_id={sender_id}")


@channel_telegram_access.command("remove")
@click.argument("sender_id")
def channel_telegram_access_remove(sender_id: str) -> None:
    TelegramChannelCliService.access_remove(sender_id)
    click.echo(f"removed_sender_id={sender_id}")


@channel_telegram_access.command("policy")
@click.argument("mode")
def channel_telegram_access_policy(mode: str) -> None:
    TelegramChannelCliService.access_set_policy(mode)
    click.echo(f"dm_policy={mode}")


@channel_telegram_access.group("group")
def channel_telegram_access_group() -> None:
    """Manage Telegram group access policy."""


@channel_telegram_access_group.command(
    "add",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
)
@click.pass_context
@click.argument("group_id", required=False)
@click.option("--no-mention", is_flag=True, help="allow all messages in the group without mention")
@click.option("--allow", "allow_csv", default="", help="comma-separated allowed sender ids")
def channel_telegram_access_group_add(
        ctx: click.Context,
        group_id: str | None,
        no_mention: bool,
        allow_csv: str,
) -> None:
    resolved_group_id = group_id or (ctx.args[0] if ctx.args else "")
    if not resolved_group_id:
        raise click.ClickException("group_id is required")
    allow_from = [item.strip() for item in allow_csv.split(",") if item.strip()]
    TelegramChannelCliService.access_group_add(
        resolved_group_id,
        require_mention=not no_mention,
        allow_from=allow_from,
    )
    click.echo(f"group_added={resolved_group_id}")


@channel_telegram_access_group.command(
    "rm",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
)
@click.pass_context
@click.argument("group_id", required=False)
def channel_telegram_access_group_rm(ctx: click.Context, group_id: str | None) -> None:
    resolved_group_id = group_id or (ctx.args[0] if ctx.args else "")
    if not resolved_group_id:
        raise click.ClickException("group_id is required")
    TelegramChannelCliService.access_group_remove(resolved_group_id)
    click.echo(f"group_removed={resolved_group_id}")


@channel_telegram_access.command("set")
@click.argument("key")
@click.argument("value")
def channel_telegram_access_set(key: str, value: str) -> None:
    TelegramChannelCliService.access_set_value(key, value)
    click.echo(f"updated={key}")
