import warnings
warnings.filterwarnings("ignore")
warnings.showwarning = lambda *a, **kw: None

import asyncio
import logging

try:
    import litellm
    litellm.suppress_debug_info = True
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
except ImportError:
    pass

from we0_agent.core.log import LOG_FILE  # noqa: F401 — 触发 loguru 初始化，供外部导入

import click
from we0_agent.core.im.runner import run_telegram_service
from we0_agent.ui.shell_app import main


@click.group(invoke_without_command=True)
@click.pass_context
@click.option("--resume", default=None, help="恢复已有会话的 session ID")
def cli(ctx: click.Context, resume: str | None) -> None:
    """we0-agent — AI 编程助手"""
    if ctx.invoked_subcommand is None:
        from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger
        redirect_stderr_to_logger()
        asyncio.run(main(resume))


@cli.group()
def im() -> None:
    """Run IM integrations."""


@im.command("telegram")
def im_telegram() -> None:
    """Run Telegram IM adapter with static config."""
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

    click.echo(f"Main log: {LOG_FILE}")
    redirect_stderr_to_logger()
    asyncio.run(run_telegram_service())


if __name__ == "__main__":
    cli()
