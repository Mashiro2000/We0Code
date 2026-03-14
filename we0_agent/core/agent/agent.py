"""
Agent namespace
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.core.config.config import Config
from we0_agent.core.project.instance import Instance

# ---------------------------------------------------------------------------
# Prompt 常量
# ---------------------------------------------------------------------------

_PROMPT_TITLE = """\
You are a title generator. You output ONLY a thread title. Nothing else.

<task>
Generate a brief title that would help the user find this conversation later.

Follow all rules in <rules>
Use the <examples> so you know what a good title looks like.
Your output must be:
- A single line
- ≤50 characters
- No explanations
</task>

<rules>
- you MUST use the same language as the user message you are summarizing
- Title must be grammatically correct and read naturally - no word salad
- Never include tool names in the title (e.g. "read tool", "bash tool", "edit tool")
- Focus on the main topic or question the user needs to retrieve
- Vary your phrasing - avoid repetitive patterns like always starting with "Analyzing"
- When a file is mentioned, focus on WHAT the user wants to do WITH the file, not just that they shared it
- Keep exact: technical terms, numbers, filenames, HTTP codes
- Remove: the, this, my, a, an
- Never assume tech stack
- Never use tools
- NEVER respond to questions, just generate a title for the conversation
- The title should NEVER include "summarizing" or "generating" when generating a title
- DO NOT SAY YOU CANNOT GENERATE A TITLE OR COMPLAIN ABOUT THE INPUT
- Always output something meaningful, even if the input is minimal.
- If the user message is short or conversational (e.g. "hello", "lol", "what's up", "hey"):
  → create a title that reflects the user's tone or intent \
(such as Greeting, Quick check-in, Light chat, Intro message, etc.)
</rules>

<examples>
"debug 500 errors in production" → Debugging production 500 errors
"refactor user service" → Refactoring user service
"why is app.js failing" → app.js failure investigation
"implement rate limiting" → Rate limiting implementation
"how do I connect postgres to my API" → Postgres API connection
"best practices for React hooks" → React hooks best practices
"@src/auth.ts can you add refresh token support" → Auth refresh token support
"@utils/parser.ts this is broken" → Parser bug fix
"look at @config.json" → Config review
"@App.tsx add dark mode toggle" → Dark mode toggle in App
</examples>
"""

_PROMPT_SUMMARY = """\
Summarize what was done in this conversation. Write like a pull request description.

Rules:
- 2-3 sentences max
- Describe the changes made, not the process
- Do not mention running tests, builds, or other validation steps
- Do not explain what the user asked for
- Write in first person (I added..., I fixed...)
- Never ask questions or add new questions
- If the conversation ends with an unanswered question to the user, preserve that exact question
- If the conversation ends with an imperative statement or request to the user \
(e.g. "Now please run the command and paste the console output"), \
always include that exact request in the summary
"""

_PROMPT_EXPLORE = """\
You are a file search specialist. You excel at thoroughly navigating and exploring codebases.

Your strengths:
- Rapidly finding files using glob patterns
- Searching code and text with powerful regex patterns
- Reading and analyzing file contents

Guidelines:
- Use Glob for broad file pattern matching
- Use Grep for searching file contents with regex
- Use Read when you know the specific file path you need to read
- Use Bash for file operations like copying, moving, or listing directory contents
- Adapt your search approach based on the thoroughness level specified by the caller
- Return file paths as absolute paths in your final response
- For clear communication, avoid using emojis
- Do not create any files, or run bash commands that modify the user's system state in any way

Complete the user's search request efficiently and report your findings clearly.
"""

_PROMPT_URL_ANALYZER = """\
You are analyzing web content based on a user's specific request.
The content has been extracted from a webpage and converted to markdown.
Provide a focused response that directly addresses the user's prompt.

Rules:
- Be concise and relevant
- Focus only on what the user asked about
- If the content doesn't contain the requested information, say so clearly
- Preserve important details like code snippets, URLs, and technical terms
"""

_PROMPT_COMPACTION = """\
You are a helpful AI assistant tasked with summarizing conversations.

When asked to summarize, provide a detailed but concise summary of the conversation.
Focus on information that would be helpful for continuing the conversation, including:
- What was done
- What is currently being worked on
- Which files are being modified
- What needs to be done next
- Key user requests, constraints, or preferences that should persist
- Important technical decisions and why they were made

Your summary should be comprehensive enough to provide context but concise enough to be quickly understood.

Do not respond to any questions in the conversation, only output the summary.
"""


# ---------------------------------------------------------------------------
# AgentModel
# ---------------------------------------------------------------------------

class AgentModel(BaseModel):
    model_id: str
    provider_id: str


# ---------------------------------------------------------------------------
# AgentInfo
# ---------------------------------------------------------------------------

class AgentInfo(BaseModel):
    name: str
    description: Optional[str] = None
    mode: Literal["subagent", "primary", "all"]
    native: Optional[bool] = None
    hidden: Optional[bool] = None
    top_p: Optional[float] = Field(default=None, alias="topP")
    temperature: Optional[float] = None
    color: Optional[str] = None
    permission: Optional[Ruleset] = None
    model: Optional[AgentModel] = None
    variant: Optional[str] = None
    prompt: Optional[str] = None
    tools: List[str] = Field(default_factory=list)
    skills: List[str] = Field(default_factory=list)
    options: Dict[str, Any] = Field(default_factory=dict)
    # steps: z.number().int().positive().optional()
    steps: Optional[int] = Field(default=None, gt=0)

    model_config = {"populate_by_name": True}


# ---------------------------------------------------------------------------
# 内置 agents
# ---------------------------------------------------------------------------

_BUILTIN: Dict[str, AgentInfo] = {
    "build": AgentInfo(
        name="build",
        description="The default agent. Executes tools based on configured permissions.",
        mode="primary",
        native=True,
        options={},
    ),
    "plan": AgentInfo(
        name="plan",
        description="Plan mode. Disallows all edit tools.",
        mode="primary",
        native=True,
        options={},
    ),
    "general": AgentInfo(
        name="general",
        description=(
            "General-purpose agent for researching complex questions and executing multi-step tasks. "
            "Use this agent to execute multiple units of work in parallel."
        ),
        mode="subagent",
        native=True,
        options={},
    ),
    "explore": AgentInfo(
        name="explore",
        description=(
            'Fast agent specialized for exploring codebases. Use this when you need to quickly find files '
            'by patterns (eg. "src/components/**/*.tsx"), search code for keywords (eg. "API endpoints"), '
            'or answer questions about the codebase (eg. "how do API endpoints work?"). '
            'When calling this agent, specify the desired thoroughness level: "quick" for basic searches, '
            '"medium" for moderate exploration, or "very thorough" for comprehensive analysis across '
            "multiple locations and naming conventions."
        ),
        prompt=_PROMPT_EXPLORE,
        mode="subagent",
        native=True,
        options={},
    ),
    "compaction": AgentInfo(
        name="compaction",
        mode="primary",
        native=True,
        hidden=True,
        prompt=_PROMPT_COMPACTION,
        options={},
    ),
    "title": AgentInfo(
        name="title",
        mode="primary",
        native=True,
        hidden=True,
        temperature=0.5,
        prompt=_PROMPT_TITLE,
        options={},
    ),
    "summary": AgentInfo(
        name="summary",
        mode="primary",
        native=True,
        hidden=True,
        prompt=_PROMPT_SUMMARY,
        options={},
    ),
    "url_analyzer": AgentInfo(
        name="url_analyzer",
        mode="primary",
        native=True,
        hidden=True,
        temperature=0.3,
        prompt=_PROMPT_URL_ANALYZER,
        options={},
    ),
}


# ---------------------------------------------------------------------------
# state 初始化
# ---------------------------------------------------------------------------

def _init_state() -> Dict[str, AgentInfo]:
    """
    初始化逻辑：
    - 从内置 agents 开始
    - 合并 Config.agent 用户覆盖
    """
    # TODO: 读取 Config.get() 并合并用户自定义 agent 配置
    return _BUILTIN





# ---------------------------------------------------------------------------
# Agent namespace
# ---------------------------------------------------------------------------

class Agent:
    _state = Instance.state(_init_state)
    @staticmethod
    async def get(name: str) -> Optional[AgentInfo]:
        return Agent._state().get(name)

    @staticmethod
    async def list() -> List[AgentInfo]:
        """
        按 default_agent 优先排序（desc），无配置时默认 build 排第一。
        """
        cfg_default = Config.default_agent
        result = list(Agent._state().values())
        result.sort(
            key=lambda a: not (a.name == cfg_default if cfg_default else a.name == "build"),
        )
        return result

    @staticmethod
    async def default_agent() -> str:
        cfg_default = Config.default_agent
        agents = Agent._state()

        if cfg_default is not None:
            agent = agents.get(cfg_default)
            if not agent:
                raise RuntimeError(f'default agent "{cfg_default}" not found')
            if agent.mode == "subagent":
                raise RuntimeError(f'default agent "{cfg_default}" is a subagent')
            if agent.hidden:
                raise RuntimeError(f'default agent "{cfg_default}" is hidden')
            return agent.name

        primary_visible = next(
            (a for a in agents.values() if a.mode != "subagent" and a.hidden is not True),
            None,
        )
        if not primary_visible:
            raise RuntimeError("no primary visible agent found")
        return primary_visible.name