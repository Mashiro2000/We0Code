"""ACP CLI commands."""

from __future__ import annotations

import asyncio

import click


@click.group()
def acp() -> None:
    """Run ACP integrations."""


@acp.command("serve")
def acp_serve() -> None:
    """Run the ACP stdio server."""
    from loguru import logger

    from we0_agent.acp.server import run_server
    from we0_agent.core.config.alma_init import ensure_alma_config
    from we0_agent.core.log import LOG_FILE
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

    ensure_alma_config()
    redirect_stderr_to_logger()
    logger.info("ACP stdio server starting; log_file={}", LOG_FILE)
    asyncio.run(run_server())
