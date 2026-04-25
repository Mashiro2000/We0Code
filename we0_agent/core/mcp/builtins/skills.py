from textwrap import dedent
from typing import Optional
from xml.sax.saxutils import escape

import aiofiles
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser

mcp = FastMCP()


def _require_ctx(ctx: ToolContext | None) -> ToolContext:
    if ctx is None:
        raise ToolError("Tool context is required")
    return ctx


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


def _xml_attr(value: str) -> str:
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _render_we0_skill_paths(body: str) -> str:
    """Expand we0 path placeholders inside skill markdown bodies."""

    replacements = {
        "{{WE0_CONFIG_DIR}}": Constants.PathConstants.we0_config_path,
        "{{WE0_SOUL_PATH}}": Constants.PathConstants.we0_soul_path,
        "{{WE0_USER_PATH}}": Constants.PathConstants.we0_user_path,
        "{{WE0_MEMORY_PATH}}": Constants.PathConstants.we0_memory_path,
        "{{WE0_MEMORY_DIR}}": Constants.PathConstants.we0_daily_memory_path,
        "{{WE0_EMOTIONS_DIR}}": Constants.PathConstants.we0_emotions_path,
        "{{WE0_GROUPS_DIR}}": Constants.PathConstants.we0_groups_path,
        "{{WE0_CHATS_DIR}}": Constants.PathConstants.we0_chats_path,
        "{{WE0_SELFIES_DIR}}": Constants.PathConstants.we0_selfies_path,
        "{{WE0_REPORTS_DIR}}": Constants.PathConstants.we0_reports_path,
        "{{WE0_TASKS_PATH}}": Constants.PathConstants.we0_tasks_path,
    }
    rendered = body
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)
    return rendered


@mcp.tool(
    name=Constants.ToolNames.SKILL,
    description=description
)
async def skill_tool(
        skill: str = Field(description="The skill name. E.g., 'commit', 'review-pr', or 'pdf'"),
        args: Optional[str] = Field(default=None, description="Optional arguments for the skill"),
        ctx: ToolContext | None = None
):
    ctx = _require_ctx(ctx)
    requested_skill = str(skill or "").strip()
    if not requested_skill:
        raise ToolError("Skill name cannot be empty.")

    skill_card = await skill_scanner.get_skills(requested_skill)
    if skill_card is None:
        available_skills = [s.name for s in await skill_scanner.list_skills()]
        raise ToolError(
            f"Skill '{requested_skill}' not found. Available skills: {', '.join(available_skills)}"
        )

    resolved_name = skill_card.name
    resolved_args = args if isinstance(args, str) and args.strip() else None
    # 权限检查
    await ctx.tool_ask(
        permission=Constants.PermissionNames.SKILL,
        patterns=[resolved_name],
        always=[resolved_name],
    )

    # 更新 title
    await ctx.tool_metadata(
        title=f"Loaded skill: {resolved_name}",
        metadata={
            "requested_skill": requested_skill,
            "resolved_skill": resolved_name,
        },
    )
    skill_md = await skill_scanner.find_skill_md(requested_skill)

    if skill_md is None:
        raise ToolError(f"Skill '{resolved_name}' has no readable SKILL.md file.")

    async with aiofiles.open(skill_md, mode="r") as f:
        content = await f.read()
    body = _render_we0_skill_paths(
        MarkdownFrontmatterParser.parse(content, require_frontmatter=True).body
    )
    text = (
        f'<skill name="{_xml_attr(skill_card.name)}" '
        f'location="{_xml_attr(skill_card.location)}"'
    )
    if skill_card.allowed_tools:
        text += f' allowed_tools="{_xml_attr(",".join(skill_card.allowed_tools))}"'
    if resolved_args:
        text += f' args="{_xml_attr(resolved_args)}"'
    text += f">\n{body}\n</skill>"
    return ToolResult(
        content=[
            TextContent(
                type="text",
                text=text
            )
        ]
    )
