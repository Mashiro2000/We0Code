import os
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class AgentMode(StrEnum):
    """High-level agent mode.

    ``TUI`` is the coding agent path.
    ``IM`` is the assistant/persona path.
    """

    TUI = "tui"
    IM = "im"

    @property
    def is_im(self) -> bool:
        return self == AgentMode.IM


class ChannelSource(StrEnum):
    """IM channel source.

    ``TUI`` remains as a legacy/default sentinel for older call sites.
    New code should treat ``AgentMode`` as the primary mode switch.
    """

    TUI = "tui"
    ACP = "acp"
    TELEGRAM = "telegram"
    TELEGRAM_GROUP = "telegram-group"
    DISCORD = "discord"
    FEISHU = "feishu"

    @property
    def is_im(self) -> bool:
        return self not in [ChannelSource.TUI, ChannelSource.ACP]


class ToolAccessSource(StrEnum):
    TUI = "tui"
    ACP = "acp"
    IM = "im"


@dataclass(frozen=True, slots=True)
class ToolAccess:
    """Tool availability constraints across agent modes and channel sources.

    ``None`` means "available everywhere".
    Empty tuples mean "available nowhere".
    """

    modes: tuple[AgentMode, ...] | None = None
    sources: tuple[ToolAccessSource, ...] | None = None

    def allows(
            self,
            *,
            mode: AgentMode,
            source: ChannelSource | None = None,
    ) -> bool:
        mode_allowed = True if self.modes is None else mode in self.modes
        normalized_source: ToolAccessSource | None
        if source is None:
            normalized_source = None
        elif source.is_im:
            normalized_source = ToolAccessSource.IM
        else:
            normalized_source = ToolAccessSource(source)
        source_allowed = True if self.sources is None else normalized_source in self.sources
        return mode_allowed and source_allowed


class Constants:
    class ToolNames:
        READ = "Read"
        WRITE = "Write"
        EDIT = "Edit"
        BASH = "Bash"
        GLOB = "Glob"
        GREP = "Grep"
        LSP = "LSP"
        LSP_DIAGNOSTICS = "LSP_DIAGNOSTICS"
        LSP_HOVER = "LSP_HOVER"
        SKILL = "SKILL"
        AGENT = "Agent"
        ASK_USER_QUESTION = "AskUserQuestion"
        TODO_WRITE = "TodoWrite"
        TODO_READ = "TodoRead"
        WEB_FETCH = "WebFetch"
        WEB_SEARCH = "WebSearch"
        TASK_CREATE = "TaskCreate"
        TASK_GET = "TaskGet"
        TASK_UPDATE = "TaskUpdate"
        TASK_LIST = "TaskList"
        TASK_STOP = "TaskStop"
        TASK_OUTPUT = "TaskOutput"
        ENTER_PLAN_MODE = "EnterPlanMode"
        EXIT_PLAN_MODE = "ExitPlanMode"
        ENTER_WORKTREE = "EnterWorktree"
        EXIT_WORKTREE = "ExitWorktree"
        TEAM_CREATE = "TeamCreate"
        TEAM_DELETE = "TeamDelete"
        SEND_MESSAGE = "SendMessage"
        CRON_CREATE = "CronCreate"
        CRON_DELETE = "CronDelete"
        CRON_LIST = "CronList"
        TOOL_SEARCH = "ToolSearch"
        RECALL = "Recall"
        OPERATE_MEMORY = "OperateMemory"

    class PermissionNames:
        READ = "read"
        WRITE = "write"
        EDIT = "edit"
        BASH = "bash"
        GLOB = "glob"
        GREP = "grep"
        LSP = "lsp"
        SKILL = "skill"
        AGENT = "agent"
        TASK = "task"
        TASK_OUTPUT = "task_output"
        TASK_STOP = "task_stop"
        TODO_WRITE = "todowrite"
        TODO_READ = "todoread"
        QUESTION = "question"
        WEB_FETCH = "web_fetch"
        WEB_SEARCH = "web_search"
        EXTERNAL_DIRECTORY = "external_directory"
        DOOM_LOOP = "doom_loop"
        PLAN_ENTER = "plan_enter"
        PLAN_EXIT = "plan_exit"
        WORKTREE = "worktree"
        TEAM = "team"
        SEND_MESSAGE = "send_message"
        CRON = "cron"
        TOOL_SEARCH = "tool_search"
        RECALL = "recall"
        OPERATE_MEMORY = "operate_memory"
        ALL = "*"

    class ToolPermissionMap:
        BY_TOOL_NAME: dict[str, str] = {}
        BY_TOOL_NAME_LOWER: dict[str, str] = {}
        PERMISSION_VALUES: set[str] = set()
        PERMISSION_VALUES_LOWER: dict[str, str] = {}

        @classmethod
        def permission_for_tool_name(cls, tool_name: str) -> str:
            if not tool_name:
                return ""
            exact = cls.BY_TOOL_NAME.get(tool_name)
            if exact:
                return exact
            lower = cls.BY_TOOL_NAME_LOWER.get(tool_name.lower())
            if lower:
                return lower
            return tool_name

        @classmethod
        def canonical_permission_name(cls, name: str) -> str:
            if not name:
                return ""
            key = name.strip()
            if key in cls.PERMISSION_VALUES:
                return key
            if key in cls.BY_TOOL_NAME:
                return cls.BY_TOOL_NAME[key]

            lowered = key.lower()
            if lowered in cls.PERMISSION_VALUES_LOWER:
                return cls.PERMISSION_VALUES_LOWER[lowered]
            if lowered in cls.BY_TOOL_NAME_LOWER:
                return cls.BY_TOOL_NAME_LOWER[lowered]
            return key

    class ToolAccessRegistry:
        _BY_TOOL_NAME: dict[str, ToolAccess] = {}

        @classmethod
        def resolve(cls, tool_name: str) -> ToolAccess:
            return cls._BY_TOOL_NAME.get(tool_name, ToolAccess())

        @classmethod
        def is_visible(
                cls,
                tool_name: str,
                *,
                mode: AgentMode,
                source: ChannelSource | None = None,
        ) -> bool:
            return cls.resolve(tool_name).allows(mode=mode, source=source)

    class PromptKeys:
        # core.* — provider-specific system prompts
        CORE_ANTHROPIC = "core.anthropic"
        CORE_TRINITY = "core.trinity"
        CORE_BEAST = "core.beast"
        CORE_GEMINI = "core.gemini"
        CORE_CODEX = "core.codex"
        CORE_DEFAULT = "core.default"
        # env/loop/compaction/suggestion
        ENV_INFO = "env.info"
        LOOP_MAX_STEPS = "loop.max_steps"
        LOOP_BUILD_SWITCH = "loop.build_switch"
        COMPACTION_SUMMARY = "compaction.summary"
        SUGGESTION_SYSTEM = "suggestion.system"
        # alma.* — Alma personality & systems
        ALMA_CORE_PERSONALITY = "alma.core_personality"
        ALMA_CORE_BEHAVIOR = "alma.core_behavior"
        ALMA_SKILLS_AGENT = "alma.skills_agent"
        ALMA_EMOTION = "alma.emotion"
        ALMA_SELFIE_ALBUM = "alma.selfie_album"
        ALMA_FATIGUE_SLEEPING = "alma.fatigue_sleeping"
        ALMA_FATIGUE_SLEEPY = "alma.fatigue_sleepy"
        ALMA_FATIGUE_TIRED = "alma.fatigue_tired"
        ALMA_FATIGUE_AWAKE = "alma.fatigue_awake"
        ALMA_SOUL_EVOLUTION = "alma.soul_evolution"
        ALMA_MEMORY_FILE = "alma.memory_file"
        ALMA_MEMORY_EXTRACTION = "alma.memory_extraction"
        ALMA_MEMORY_QUERY_REWRITE = "alma.memory_query_rewrite"
        ALMA_MEMORY_CLEANUP = "alma.memory_cleanup"
        ALMA_TELEGRAM_CHANNEL = "alma.telegram_channel"
        ALMA_GROUP_CHAT = "alma.group_chat"
        ALMA_TRAVEL = "alma.travel"
        ALMA_GLOBAL_CONFIG = "alma.global_config"
        ALMA_PARENT_THREAD = "alma.parent_thread"
        ALMA_COMPACTION_SUMMARY = "alma.compaction_summary"
        ALMA_PRIVATE_CHAT = "alma.private_chat"
        ALMA_GROUP_RULES = "alma.group_rules"
        ALMA_SOUL_WRAPPER = "alma.soul_wrapper"
        ALMA_USER_PROFILE = "alma.user_profile"
        ALMA_OWNER_IDENTITY = "alma.owner_identity"
        ALMA_USER_ONBOARDING = "alma.user_onboarding"
        ALMA_TOOL_SELECTION = "alma.tool_selection"
        ALMA_SKILL_SELECTION = "alma.skill_selection"
        # agent.* — Built-in agent prompts
        AGENT_TITLE = "agent.title"
        AGENT_SUMMARY = "agent.summary"
        AGENT_EXPLORE = "agent.explore"
        AGENT_URL_ANALYZER = "agent.url_analyzer"
        AGENT_COMPACTION = "agent.compaction"
        # slash.* — Slash command prompts
        SLASH_INIT_PROJECT = "slash.init_project"

    class PathConstants:
        RootPath: str = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        )
        ProjectAgentPath: str = os.path.join(RootPath, ".agent")
        ProjectWorktreesPath: str = os.path.join(ProjectAgentPath, ".worktrees")
        ProjectConfigDirName: str = ".we0claw"
        ProjectSkillsRelativePath: str = os.path.join(ProjectConfigDirName, "skills")
        ProjectCommandsRelativePath: str = os.path.join(ProjectConfigDirName, "commands")
        ProjectPluginsRelativePath: str = os.path.join(ProjectConfigDirName, "plugins")
        ProjectAgentsRelativePath: str = os.path.join(ProjectConfigDirName, "agents")
        ProjectConfigRelativePath: str = os.path.join(ProjectConfigDirName, "config.json")
        ProjectSkillsPath: str = os.path.join(RootPath, ProjectSkillsRelativePath)

        AppPath: str = os.path.join(RootPath, "we0_server")
        ResourcesPath: str = os.path.join(RootPath, "resources")
        McpBuiltinsPath: str = os.path.join(AppPath, "core", "mcp", "builtins")

        We0clawDir: str = os.path.join(os.path.expanduser("~"), ".we0claw")
        We0clawAgentsDir: str = os.path.join(We0clawDir, "agents")
        ConfigPath: str = os.path.join(We0clawDir, "config.json")

        Home: str = os.path.expanduser("~")
        AgentsPath: str = We0clawDir
        We0Path: str = AgentsPath
        TeamsPath: str = os.path.join(AgentsPath, "teams")
        We0TasksPath: str = os.path.join(AgentsPath, "tasks")
        StoragePath: str = os.path.join(We0clawAgentsDir, "storage")
        SkillsPath: str = os.path.join(We0clawDir, "skills")
        CommandsPath: str = os.path.join(We0clawDir, "commands")
        PluginsPath: str = os.path.join(We0clawDir, "plugins")
        PlansPath: str = os.path.join(AgentsPath, "plans")
        OptPutPath: str = os.path.join(AgentsPath, "output")
        BinPath: str = os.path.join(AgentsPath, "bin")

        LogsPath: str = os.path.join(We0clawAgentsDir, "logs")

        AlmaConfigPath: str = AgentsPath
        AlmaSoulPath: str = os.path.join(AlmaConfigPath, "SOUL.md")
        AlmaUserPath: str = os.path.join(AlmaConfigPath, "USER.md")
        AlmaMemoryPath: str = os.path.join(AlmaConfigPath, "MEMORY.md")
        AlmaDailyMemoryPath: str = os.path.join(AlmaConfigPath, "memory")
        AlmaEmotionsPath: str = os.path.join(AlmaConfigPath, "emotions")
        AlmaTravelsPath: str = os.path.join(AlmaConfigPath, "travels")
        AlmaPeoplePath: str = os.path.join(AlmaConfigPath, "people")
        AlmaGroupsPath: str = os.path.join(AlmaConfigPath, "groups")
        AlmaChatsPath: str = os.path.join(AlmaConfigPath, "chats")
        AlmaSelfiesPath: str = os.path.join(AlmaConfigPath, "selfies")
        AlmaReportsPath: str = os.path.join(AlmaConfigPath, "reports")
        AlmaMissionsPath: str = os.path.join(AlmaConfigPath, "missions")

        SnapshotPath: str = os.path.join(StoragePath, "snapshot")
        TodoStoragePath: str = os.path.join(StoragePath, "todos")
        TaskStoragePath: str = os.path.join(StoragePath, "tasks")
        CronStoragePath: str = os.path.join(StoragePath, "crons")
        ToolOutputStoragePath: str = os.path.join(StoragePath, "tool_outputs")

        RipgrepPath: str = shutil.which('rg') or 'rg'

        @staticmethod
        def team_dir(team_name: str) -> Path:
            return Path(Constants.PathConstants.TeamsPath) / team_name

        @staticmethod
        def team_config_path(team_name: str) -> Path:
            return Constants.PathConstants.team_dir(team_name) / "config.json"

        @staticmethod
        def team_runtime_path(team_name: str) -> Path:
            return Constants.PathConstants.team_dir(team_name) / ".runtime.json"

        @staticmethod
        def team_inboxes_dir(team_name: str) -> Path:
            return Constants.PathConstants.team_dir(team_name) / "inboxes"

        @staticmethod
        def team_inbox_path(team_name: str, agent_name: str) -> Path:
            return Constants.PathConstants.team_inboxes_dir(team_name) / f"{agent_name}.json"

        @staticmethod
        def team_tasks_dir(team_name: str) -> Path:
            return Path(Constants.PathConstants.We0TasksPath) / team_name

        @staticmethod
        def user_config_dir() -> Path:
            return Path(Constants.PathConstants.We0clawDir)

        @staticmethod
        def resolve_project_root(cwd: str | os.PathLike[str]) -> Path:
            from we0_agent.core.project.project import Project

            return Path(
                Project.resolve_root_sync(
                    cwd,
                    fallback_markers=(Constants.PathConstants.ProjectConfigDirName,),
                )
            )

        @staticmethod
        def project_config_dir(cwd: str | os.PathLike[str]) -> Path:
            return (
                Constants.PathConstants.resolve_project_root(cwd)
                / Constants.PathConstants.ProjectConfigDirName
            )

        @staticmethod
        def project_config_path(cwd: str | os.PathLike[str]) -> Path:
            return Constants.PathConstants.project_config_dir(cwd) / "config.json"

        @staticmethod
        def layered_extension_paths(
                *suffix: str | os.PathLike[str],
                cwd: str | os.PathLike[str] | None = None,
        ) -> tuple[Path, ...]:
            relative = Path(*[os.fspath(part) for part in suffix]) if suffix else Path()
            candidates = [Constants.PathConstants.user_config_dir() / relative]
            if cwd is not None:
                candidates.append(Constants.PathConstants.project_config_dir(cwd) / relative)

            seen: set[Path] = set()
            result: list[Path] = []
            for candidate in candidates:
                resolved = candidate.expanduser()
                if resolved in seen:
                    continue
                seen.add(resolved)
                result.append(resolved)
            return tuple(result)

        @staticmethod
        def project_commands_dir(cwd: str | os.PathLike[str]) -> Path:
            return Constants.PathConstants.project_config_dir(cwd) / "commands"


Constants.ToolPermissionMap.BY_TOOL_NAME = {
    # file tools
    Constants.ToolNames.READ: Constants.PermissionNames.READ,
    Constants.ToolNames.WRITE: Constants.PermissionNames.WRITE,
    Constants.ToolNames.EDIT: Constants.PermissionNames.EDIT,
    # shell / search
    Constants.ToolNames.BASH: Constants.PermissionNames.BASH,
    Constants.ToolNames.GLOB: Constants.PermissionNames.GLOB,
    Constants.ToolNames.GREP: Constants.PermissionNames.GREP,
    # web
    Constants.ToolNames.WEB_FETCH: Constants.PermissionNames.WEB_FETCH,
    Constants.ToolNames.WEB_SEARCH: Constants.PermissionNames.WEB_SEARCH,
    # lsp
    Constants.ToolNames.LSP: Constants.PermissionNames.LSP,
    Constants.ToolNames.LSP_DIAGNOSTICS: Constants.PermissionNames.LSP,
    Constants.ToolNames.LSP_HOVER: Constants.PermissionNames.LSP,
    # skills / agent / question
    Constants.ToolNames.SKILL: Constants.PermissionNames.SKILL,
    Constants.ToolNames.AGENT: Constants.PermissionNames.AGENT,
    Constants.ToolNames.ASK_USER_QUESTION: Constants.PermissionNames.QUESTION,
    # todos
    Constants.ToolNames.TODO_WRITE: Constants.PermissionNames.TODO_WRITE,
    Constants.ToolNames.TODO_READ: Constants.PermissionNames.TODO_READ,
    # task tools
    Constants.ToolNames.TASK_CREATE: Constants.PermissionNames.TASK,
    Constants.ToolNames.TASK_GET: Constants.PermissionNames.TASK,
    Constants.ToolNames.TASK_UPDATE: Constants.PermissionNames.TASK,
    Constants.ToolNames.TASK_LIST: Constants.PermissionNames.TASK,
    Constants.ToolNames.TASK_STOP: Constants.PermissionNames.TASK_STOP,
    Constants.ToolNames.TASK_OUTPUT: Constants.PermissionNames.TASK_OUTPUT,
    # mode / workspace
    Constants.ToolNames.ENTER_PLAN_MODE: Constants.PermissionNames.PLAN_ENTER,
    Constants.ToolNames.EXIT_PLAN_MODE: Constants.PermissionNames.PLAN_EXIT,
    Constants.ToolNames.ENTER_WORKTREE: Constants.PermissionNames.WORKTREE,
    Constants.ToolNames.EXIT_WORKTREE: Constants.PermissionNames.WORKTREE,
    Constants.ToolNames.TEAM_CREATE: Constants.PermissionNames.TEAM,
    Constants.ToolNames.TEAM_DELETE: Constants.PermissionNames.TEAM,
    Constants.ToolNames.SEND_MESSAGE: Constants.PermissionNames.SEND_MESSAGE,
    # cron tools
    Constants.ToolNames.CRON_CREATE: Constants.PermissionNames.CRON,
    Constants.ToolNames.CRON_DELETE: Constants.PermissionNames.CRON,
    Constants.ToolNames.CRON_LIST: Constants.PermissionNames.CRON,
    # tool search
    Constants.ToolNames.TOOL_SEARCH: Constants.PermissionNames.TOOL_SEARCH,
    # memory
    Constants.ToolNames.RECALL: Constants.PermissionNames.RECALL,
    Constants.ToolNames.OPERATE_MEMORY: Constants.PermissionNames.OPERATE_MEMORY,
}
Constants.ToolPermissionMap.BY_TOOL_NAME_LOWER = {
    k.lower(): v for k, v in Constants.ToolPermissionMap.BY_TOOL_NAME.items()
}
Constants.ToolPermissionMap.PERMISSION_VALUES = {
    Constants.PermissionNames.READ,
    Constants.PermissionNames.WRITE,
    Constants.PermissionNames.EDIT,
    Constants.PermissionNames.BASH,
    Constants.PermissionNames.GLOB,
    Constants.PermissionNames.GREP,
    Constants.PermissionNames.LSP,
    Constants.PermissionNames.SKILL,
    Constants.PermissionNames.AGENT,
    Constants.PermissionNames.TASK,
    Constants.PermissionNames.TASK_OUTPUT,
    Constants.PermissionNames.TASK_STOP,
    Constants.PermissionNames.TODO_WRITE,
    Constants.PermissionNames.TODO_READ,
    Constants.PermissionNames.QUESTION,
    Constants.PermissionNames.WEB_FETCH,
    Constants.PermissionNames.WEB_SEARCH,
    Constants.PermissionNames.EXTERNAL_DIRECTORY,
    Constants.PermissionNames.DOOM_LOOP,
    Constants.PermissionNames.PLAN_ENTER,
    Constants.PermissionNames.PLAN_EXIT,
    Constants.PermissionNames.WORKTREE,
    Constants.PermissionNames.TEAM,
    Constants.PermissionNames.SEND_MESSAGE,
    Constants.PermissionNames.CRON,
    Constants.PermissionNames.TOOL_SEARCH,
    Constants.PermissionNames.RECALL,
    Constants.PermissionNames.OPERATE_MEMORY,
    Constants.PermissionNames.ALL,
}
Constants.ToolPermissionMap.PERMISSION_VALUES_LOWER = {
    p.lower(): p for p in Constants.ToolPermissionMap.PERMISSION_VALUES
}
