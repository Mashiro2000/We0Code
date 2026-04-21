from loguru import logger

from we0_agent.common.constants.constants import AgentMode
from we0_agent.core.we0.config.we0_init import ensure_we0_config
from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.mcp.mcp_manager import MCPServerManager

from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompts.register import register_all_prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.skills.watcher import skill_watcher
from we0_agent.core.we0.memory.service import MemoryService


async def instance_bootstrap_foreground() -> None:
    logger.info(f"bootstrapping directory={Instance.directory()}")

    # Ensure ~/.we0claw/ shared assistant state exists with template files
    ensure_we0_config()
    register_all_prompts()
    await PluginManager.init()


async def instance_bootstrap_background() -> None:
    await MCPServerManager.initialize()
    await Lsp.init()
    skill_scanner.configure(mode=AgentMode.TUI, cwd=Instance.worktree())
    await skill_watcher.start()

    try:
        await MemoryService.init()
    except Exception as e:
        logger.warning(f"[Memory] init skipped: {e}")


async def instance_bootstrap() -> None:
    await instance_bootstrap_foreground()
    await instance_bootstrap_background()
