import warnings

from typing import Any, TextIO, cast


def _ignore_warning(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: TextIO | None = None,
        line: str | None = None,
) -> None:
    del message, category, filename, lineno, file, line


warnings.filterwarnings("ignore")
cast(Any, warnings).showwarning = _ignore_warning

import asyncio
import logging as std_logging
import os

# --- Suppress litellm's remote model-cost fetch during import (saves ~1-3s on slow networks) ---
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import click
from loguru import logger


def _suppress_litellm() -> None:
    """Import litellm and suppress its debug output. Call before any litellm usage."""
    try:
        import litellm

        cast(Any, litellm).suppress_debug_info = True
        std_logging.getLogger("LiteLLM").setLevel(std_logging.ERROR)
    except ImportError:
        logger.debug("litellm not installed; skipping litellm logger suppression")


from we0_agent.cli import LazyGroup

WE0_PROFILE_ENV_VAR = "WE0_PROFILE"

# ---------------------------------------------------------------------------
# All subcommand groups are lazy-loaded: their modules are only imported when
# the user actually invokes that subcommand.  This keeps TUI / ACP / IM
# startup fast by avoiding unnecessary heavy imports (litellm, telegram, etc).
# ---------------------------------------------------------------------------
_LAZY_SUBCOMMANDS: dict[str, str] = {
    # emotion / fatigue / sleep
    "emotion": "we0_agent.cli.emotion:emotion",
    "fatigue": "we0_agent.cli.emotion:fatigue_status",
    "sleep": "we0_agent.cli.emotion:sleep_cmd",
    "wake": "we0_agent.cli.emotion:wake_cmd",
    "rest": "we0_agent.cli.emotion:rest_cmd",
    # travel
    "travel": "we0_agent.cli.travel:travel",
    # people
    "people": "we0_agent.cli.people:people",
    # user / soul
    "user": "we0_agent.cli.identity:user",
    "soul": "we0_agent.cli.identity:soul",
    "profile": "we0_agent.cli.profile:profile",
    # memory
    "memory": "we0_agent.cli.memory:memory",
    # skills
    "skill": "we0_agent.cli.skill:skill",
    # reflection
    "reflection": "we0_agent.cli.reflection:reflection",
    # private chat logs
    "chat": "we0_agent.cli.chat:chat",
    # thread
    "thread": "we0_agent.cli.thread:thread",
    # we0-style tasks
    "tasks": "we0_agent.cli.tasks:tasks",
    # channel / IM
    "channel": "we0_agent.cli.channel:channel",
    # telegram native actions / history / rules
    "send": "we0_agent.cli.send:send",
    "dm": "we0_agent.cli.telegram_dm:dm_send",
    "dm-photo": "we0_agent.cli.telegram_dm:dm_send_photo",
    "dm-file": "we0_agent.cli.telegram_dm:dm_send_file",
    "dm-video": "we0_agent.cli.telegram_dm:dm_send_video",
    "dm-audio": "we0_agent.cli.telegram_dm:dm_send_audio",
    "dm-voice": "we0_agent.cli.telegram_dm:dm_send_voice",
    "msg": "we0_agent.cli.telegram_msg:msg",
    "group": "we0_agent.cli.telegram_group:group",
    # image
    "image": "we0_agent.cli.image:image",
    # video understanding
    "video": "we0_agent.cli.video:video",
    # selfie
    "selfie": "we0_agent.cli.selfie:selfie",
    "sing": "we0_agent.cli.sing:sing",
    # heartbeat
    "heartbeat": "we0_agent.cli.heartbeat:heartbeat",
    # profile cron
    "cron": "we0_agent.cli.cron:cron",
    # acp
    "acp": "we0_agent.cli.acp:acp",
}


def _configure_profile(
        ctx: click.Context,
        param: click.Parameter,
        value: str | None,
) -> None:
    del ctx
    from we0_agent.core.we0.config.profile_context import We0ProfileContext

    try:
        We0ProfileContext.set(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param=param) from exc


@click.group(cls=LazyGroup, invoke_without_command=True, lazy_subcommands=_LAZY_SUBCOMMANDS)
@click.pass_context
@click.option("--resume", default=None, help="恢复已有会话的 session ID")
@click.option("--old-ui", "use_old_ui", is_flag=True, help="使用旧 UI")
@click.option(
    "--profile",
    default=None,
    envvar=WE0_PROFILE_ENV_VAR,
    expose_value=False,
    is_eager=True,
    callback=_configure_profile,
    help="select companion profile for this run; manage profiles with `we0 profile ...` (default: main)",
)
def cli(ctx: click.Context, resume: str | None, use_old_ui: bool) -> None:
    """we0-agent — AI 编程助手."""
    _suppress_litellm()
    if ctx.invoked_subcommand is None:
        from we0_agent.core.we0.config.we0_init import ensure_we0_config
        from we0_agent.core.log.log import LOG_FILE  # noqa: F401 — 触发 loguru 初始化
        from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger
        if use_old_ui:
            from we0_agent.ui.shell_app import main
        else:
            from we0_agent.tui.app import main

        ensure_we0_config()
        redirect_stderr_to_logger()
        asyncio.run(main(resume))


if __name__ == "__main__":
    cli()
