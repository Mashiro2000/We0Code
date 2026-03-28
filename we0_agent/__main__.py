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
import logging
import os

# --- Suppress litellm's remote model-cost fetch during import (saves ~1-3s on slow networks) ---
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import click


def _suppress_litellm() -> None:
    """Import litellm and suppress its debug output. Call before any litellm usage."""
    try:
        import litellm

        cast(Any, litellm).suppress_debug_info = True
        logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    except ImportError:
        pass


from we0_agent.cli import LazyGroup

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
    # memory
    "memory": "we0_agent.cli.memory:memory",
    # thread
    "thread": "we0_agent.cli.thread:thread",
    # telegram (im / dm / msg / group)
    "channel": "we0_agent.cli.telegram:channel",
    "dm": "we0_agent.cli.telegram:dm_send",
    "msg": "we0_agent.cli.telegram:msg",
    "group": "we0_agent.cli.telegram:group",
    # selfie
    "selfie": "we0_agent.cli.selfie:selfie",
    # heartbeat
    "heartbeat": "we0_agent.cli.heartbeat:heartbeat",
    # acp
    "acp": "we0_agent.cli.acp:acp",
}


@click.group(cls=LazyGroup, invoke_without_command=True, lazy_subcommands=_LAZY_SUBCOMMANDS)
@click.pass_context
@click.option("--resume", default=None, help="恢复已有会话的 session ID")
def cli(ctx: click.Context, resume: str | None) -> None:
    """we0-agent — AI 编程助手"""
    if ctx.invoked_subcommand is None:
        _suppress_litellm()
        from we0_agent.core.config.alma_init import ensure_alma_config
        from we0_agent.core.log import LOG_FILE  # noqa: F401 — 触发 loguru 初始化
        from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger
        from we0_agent.ui.shell_app import main

        ensure_alma_config()
        redirect_stderr_to_logger()
        asyncio.run(main(resume))


if __name__ == "__main__":
    cli()
