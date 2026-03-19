from loguru import logger

from we0_agent.core.config.alma_init import ensure_alma_config
from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.memory.service import MemoryService
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompts import register_all_prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.skills.watcher import skill_watcher


async def instance_bootstrap() -> None:
    logger.info(f"bootstrapping directory={Instance.directory()}")

    # Ensure ~/.agents/ shared assistant state exists with template files
    ensure_alma_config()

    register_all_prompts()

    await PluginManager.init()
    await MCPServerManager.initialize()
    await Lsp.init()
    await skill_scanner.scan()
    await skill_watcher.start()

    try:
        await MemoryService.init()
    except Exception as e:
        logger.warning(f"[Memory] init skipped: {e}")
