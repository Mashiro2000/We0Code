from __future__ import annotations

import asyncio
from typing import cast

import click
from pydantic import BaseModel, ConfigDict, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.we0.im.telegram_profile_config import (
    TelegramChannelAccessConfig,
    TelegramChannelEnvConfig,
    TelegramChannelProfileConfigLoader,
)
from we0_agent.core.we0.storage.user_profile_storage import UserProfileDocument, UserProfileStorage


class TelegramSetupInspection(BaseModel):
    model_config = ConfigDict()

    profile_name: str
    profile_dir: str
    profile_settings_path: str
    channel_dir: str
    env_path: str
    access_path: str
    user_profile_path: str
    profile_is_new: bool
    has_bot_token: bool
    has_access_config: bool
    has_owner_telegram_id: bool
    owner_telegram_id: str = ""
    proxy_url: str = ""
    trust_env: bool = True
    dm_policy: str = "pairing"
    allow_from: list[str] = []
    has_heartbeat_setting: bool = False
    heartbeat_enabled: bool = False
    has_memory_setting: bool = False
    memory_enabled: bool = False

    @property
    def needs_setup(self) -> bool:
        return (
            self.profile_is_new
            or not self.has_bot_token
            or not self.has_access_config
            or not self.has_heartbeat_setting
            or not self.has_memory_setting
        )

    @property
    def reasons(self) -> tuple[str, ...]:
        reasons: list[str] = []
        if self.profile_is_new:
            reasons.append("new profile")
        if not self.has_bot_token:
            reasons.append("missing bot token")
        if not self.has_access_config:
            reasons.append("missing Telegram access policy")
        if not self.has_heartbeat_setting:
            reasons.append("missing heartbeat preference")
        if not self.has_memory_setting:
            reasons.append("missing memory preference")
        return tuple(reasons)


class TelegramSetupAnswers(BaseModel):
    model_config = ConfigDict()

    bot_token: str
    proxy_url: str = ""
    trust_env: bool = True
    enable_heartbeat: bool = True
    enable_memory: bool = True


class TelegramSetupUserProfileManager:
    @staticmethod
    def load() -> UserProfileDocument:
        return asyncio.run(UserProfileStorage.read())

    @staticmethod
    def save_owner_telegram_id(owner_telegram_id: str) -> UserProfileDocument:
        profile = TelegramSetupUserProfileManager.load()
        frontmatter = dict(profile.frontmatter)
        frontmatter["telegram_id"] = owner_telegram_id.strip()
        return asyncio.run(UserProfileStorage.write(
            frontmatter=frontmatter,
            body=profile.body,
        ))


class TelegramChannelSetupWizard:
    @staticmethod
    def ensure_ready(*, profile_is_new: bool) -> None:
        inspection = TelegramChannelSetupWizard.inspect(profile_is_new=profile_is_new)
        if not inspection.needs_setup:
            return

        TelegramChannelSetupWizard._render_header(inspection)
        answers = TelegramChannelSetupWizard._prompt_answers(
            existing_bot_token=TelegramChannelProfileConfigLoader.load_env().bot_token.get_secret_value().strip(),
            existing_proxy_url=inspection.proxy_url,
            existing_trust_env=inspection.trust_env,
            has_heartbeat_setting=inspection.has_heartbeat_setting,
            existing_heartbeat_enabled=inspection.heartbeat_enabled,
            has_memory_setting=inspection.has_memory_setting,
            existing_memory_enabled=inspection.memory_enabled,
        )
        env_path, access_path, settings_path = TelegramChannelSetupWizard._apply_answers(
            inspection=inspection,
            answers=answers,
        )
        click.echo(f"Saved Telegram channel env to {env_path}")
        click.echo(f"Saved Telegram access policy to {access_path}")
        click.echo(f"Saved profile settings to {settings_path}")
        click.echo(
            f"Companion runtime: heartbeat={'on' if answers.enable_heartbeat else 'off'}, "
            f"memory={'on' if answers.enable_memory else 'off'}"
        )
        if inspection.has_owner_telegram_id:
            click.echo(f"Existing owner Telegram ID retained in {inspection.user_profile_path}")
        else:
            click.echo(
                "Owner Telegram ID will be learned from the first approved pair code and then written to USER.md."
            )
            click.echo(
                "Next step after startup: DM the bot, get the pair code, then run "
                "`we0 channel telegram access pair <code>`."
            )
        click.echo("Starting Telegram IM service.")

    @staticmethod
    def inspect(*, profile_is_new: bool) -> TelegramSetupInspection:
        env = TelegramChannelProfileConfigLoader.load_env()
        access = TelegramChannelProfileConfigLoader.load_access()
        owner_profile = TelegramSetupUserProfileManager.load()
        settings = SettingsStore.current_profile()
        profile_payload = settings.project_payload
        owner_telegram_id = owner_profile.frontmatter.get("telegram_id", "").strip()
        return TelegramSetupInspection(
            profile_name=Constants.PathConstants.we0_profile_name,
            profile_dir=Constants.PathConstants.we0_config_path,
            profile_settings_path=SettingsStore.resolve_profile_settings_path().as_posix(),
            channel_dir=TelegramChannelProfileConfigLoader.channel_dir().as_posix(),
            env_path=TelegramChannelProfileConfigLoader.env_path().as_posix(),
            access_path=TelegramChannelProfileConfigLoader.access_path().as_posix(),
            user_profile_path=owner_profile.path,
            profile_is_new=profile_is_new,
            has_bot_token=bool(env.bot_token.get_secret_value().strip()),
            has_access_config=TelegramChannelProfileConfigLoader.access_path().exists(),
            has_owner_telegram_id=bool(owner_telegram_id),
            owner_telegram_id=owner_telegram_id,
            proxy_url=env.proxy_url,
            trust_env=env.trust_env,
            dm_policy=access.dm_policy,
            allow_from=list(access.allow_from),
            has_heartbeat_setting=TelegramChannelSetupWizard._has_explicit_profile_flag(
                profile_payload,
                ("we0", "heartbeat", "enabled"),
            ),
            heartbeat_enabled=settings.we0.heartbeat.enabled,
            has_memory_setting=TelegramChannelSetupWizard._has_explicit_profile_flag(
                profile_payload,
                ("we0", "memory", "enabled"),
            ),
            memory_enabled=settings.we0.memory.enabled,
        )

    @staticmethod
    def _render_header(inspection: TelegramSetupInspection) -> None:
        reason_text = ", ".join(inspection.reasons) or "setup required"
        click.echo("")
        click.echo(f"Telegram setup for profile '{inspection.profile_name}'")
        click.echo(f"Reason: {reason_text}")
        click.echo(f"Profile data root: {inspection.profile_dir}")
        click.echo(f"Profile settings file: {inspection.profile_settings_path}")
        click.echo(f"Telegram channel dir: {inspection.channel_dir}")
        click.echo(f"Telegram env file: {inspection.env_path}")
        click.echo(f"Telegram access file: {inspection.access_path}")
        click.echo(f"Owner profile file: {inspection.user_profile_path}")
        click.echo("Proxy setup is optional; press Enter to skip explicit proxy configuration.")
        click.echo(
            "Companion runtime: setup will also persist whether this profile enables semantic memory "
            "and heartbeat."
        )
        if inspection.has_owner_telegram_id:
            click.echo(
                "Access model: `USER.md.telegram_id` is the owner/admin identity; "
                "setup will preserve that owner and keep Telegram access profile-scoped."
            )
        else:
            click.echo(
                "Access model: owner identity can be learned automatically through the first approved pair code; "
                "setup will initialize `access.json` in pairing mode, then `access pair <code>` will bind "
                "`USER.md.telegram_id` and lock DMs back down."
            )
        click.echo("Press Enter to keep an existing/default value.")
        click.echo("")

    @staticmethod
    def _prompt_answers(
            *,
            existing_bot_token: str,
            existing_proxy_url: str,
            existing_trust_env: bool,
            has_heartbeat_setting: bool,
            existing_heartbeat_enabled: bool,
            has_memory_setting: bool,
            existing_memory_enabled: bool,
    ) -> TelegramSetupAnswers:
        bot_token = TelegramChannelSetupWizard._prompt_bot_token(existing_bot_token=existing_bot_token)
        proxy_url = TelegramChannelSetupWizard._prompt_proxy_url(existing_proxy_url=existing_proxy_url)
        trust_env = False if proxy_url else TelegramChannelSetupWizard._prompt_trust_env(
            existing_trust_env=existing_trust_env,
        )
        enable_heartbeat = click.confirm(
            "Enable heartbeat background loop for this profile?",
            default=existing_heartbeat_enabled if has_heartbeat_setting else True,
        )
        enable_memory = click.confirm(
            "Enable semantic memory for this profile?",
            default=existing_memory_enabled if has_memory_setting else True,
        )
        return TelegramSetupAnswers(
            bot_token=bot_token,
            proxy_url=proxy_url,
            trust_env=trust_env,
            enable_heartbeat=enable_heartbeat,
            enable_memory=enable_memory,
        )

    @staticmethod
    def _prompt_bot_token(*, existing_bot_token: str) -> str:
        if existing_bot_token:
            reuse_existing = click.confirm(
                "Reuse the current Telegram bot token from the profile channel env?",
                default=True,
            )
            if reuse_existing:
                return existing_bot_token
        return click.prompt(
            "Telegram bot token",
            type=str,
        ).strip()

    @staticmethod
    def _prompt_proxy_url(*, existing_proxy_url: str) -> str:
        return click.prompt(
            "Telegram proxy URL (optional, e.g. socks5://127.0.0.1:6153; press Enter to skip)",
            default=existing_proxy_url,
            show_default=bool(existing_proxy_url),
            type=str,
        ).strip()

    @staticmethod
    def _prompt_trust_env(*, existing_trust_env: bool) -> bool:
        return click.confirm(
            "Use system proxy environment variables for Telegram when no explicit proxy URL is set?",
            default=existing_trust_env,
        )

    @staticmethod
    def _apply_answers(
            *,
            inspection: TelegramSetupInspection,
            answers: TelegramSetupAnswers,
    ) -> tuple[str, str, str]:
        env = TelegramChannelProfileConfigLoader.load_env()
        env.bot_token = SecretStr(answers.bot_token)
        env.proxy_url = answers.proxy_url
        env.trust_env = answers.trust_env
        env_path = TelegramChannelProfileConfigLoader.save_env(env)
        settings_path = SettingsStore.save_profile_runtime_preferences(
            heartbeat_enabled=answers.enable_heartbeat,
            memory_enabled=answers.enable_memory,
        )
        if inspection.has_access_config:
            access_path = TelegramChannelProfileConfigLoader.access_path()
        elif inspection.has_owner_telegram_id:
            access_path = TelegramChannelProfileConfigLoader.save_access(
                TelegramChannelAccessConfig.model_validate({
                    "dmPolicy": "allowlist",
                    "allowFrom": [inspection.owner_telegram_id],
                })
            )
        else:
            access_path = TelegramChannelProfileConfigLoader.save_access(
                TelegramChannelAccessConfig.model_validate({
                    "dmPolicy": "pairing",
                    "allowFrom": [],
                })
            )
        return env_path.as_posix(), access_path.as_posix(), settings_path.as_posix()

    @staticmethod
    def _has_explicit_profile_flag(
            payload: dict[str, object],
            path: tuple[str, ...],
    ) -> bool:
        current: object = payload
        for segment in path:
            if not isinstance(current, dict) or segment not in current:
                return False
            current = cast(dict[str, object], current).get(segment)
        return isinstance(current, bool)
