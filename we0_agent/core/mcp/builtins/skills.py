from textwrap import dedent
from typing import Optional

import aiofiles
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.skills.skills_scanner import skill_scanner

mcp = FastMCP()

description = dedent("""\
Execute a skill within the main conversation

When users ask you to perform tasks, check if any of the available skills match. Skills provide specialized capabilities and domain knowledge.

When users reference a "slash command" or "/<something>" (e.g., "/commit", "/review-pr"), they are referring to a skill. Use this tool to invoke it.

How to invoke:
- Use this tool with the skill name and optional arguments
- Examples:
  - `skill: "pdf"` - invoke the pdf skill
  - `skill: "commit", args: "-m 'Fix bug'"` - invoke with arguments
  - `skill: "review-pr", args: "123"` - invoke with arguments

Important:
- Available skills are listed in system-reminder messages in the conversation
- When a skill matches the user's request, this is a BLOCKING REQUIREMENT: invoke the relevant Skill tool BEFORE generating any other response about the task
- NEVER mention a skill without actually calling this tool
- Do not invoke a skill that is already running
- Do not use this tool for built-in CLI commands (like /help, /clear, etc.)
- If you see a <command-name> tag in the current conversation turn, the skill has ALREADY been loaded - follow the instructions directly instead of calling this tool again
""").strip()


@mcp.tool(
    name=Constants.ToolNames.SKILL,
    description=description
)
async def skill_tool(
        skill: str = Field(description="The skill name. E.g., 'commit', 'review-pr', or 'pdf'"),
        args: Optional[str] = Field(default=None, description="Optional arguments for the skill"),
        ctx: ToolContext = None
):
    # 权限检查
    await ctx.tool_ask(
        permission=Constants.PermissionNames.SKILL,
        patterns=[skill],
        always=[skill],
    )

    # 更新 title
    await ctx.tool_metadata(title=f"Loaded skill: {skill}")
    skill_md = await skill_scanner.find_skill_md(skill)

    if skill_md is None:
        available_skills = [s.name for s in skill_scanner.skills]
        raise ToolError(f"Skill '{skill}' not found. Available skills: {', '.join(available_skills)}")

    async with aiofiles.open(skill_md, mode="r") as f:
        content = await f.read()
    _, body = skill_scanner.parse_frontmatter(content)
    skill_card = await skill_scanner.get_skills(skill)
    if skill_card is None:
        raise ToolError(f"Skill '{skill}' not found.")

    text = f"""<skill name="{skill_card.name}" location="{skill_card.location}\""""
    if skill_card.allowed_tools:
        text += f""" allowed_tools="{','.join(skill_card.allowed_tools)}\""""
    if args:
        text += f""" args="{args}\""""
    text += f""">\n{body}\n</skill>"""
    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=text
            )
        ]
    )
