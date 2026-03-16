from loguru import logger

from we0_agent.core.lsp.lsp import Lsp
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompts import register_all_prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.skills.watcher import skill_watcher


async def instance_bootstrap() -> None:
    logger.info(f"bootstrapping directory={Instance.directory()}")

    register_all_prompts()

    await PluginManager.init()
    await MCPServerManager.initialize()
    await Lsp.init()
    await skill_scanner.scan()
    await skill_watcher.start()
