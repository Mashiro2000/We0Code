import os
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from we0_agent.core.path_resolver.project_paths import ProjectPathResolver, ResolvedProjectPaths


class classproperty(property):
    def __get__(self, obj, owner=None):
        if owner is None:
            owner = type(obj)
        fget = self.fget
        if fget is None:
            raise AttributeError("unreadable classproperty")
        return fget(owner)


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
        ALIASES: dict[str, str] = {}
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
            if key in cls.ALIASES:
                return cls.ALIASES[key]

            lowered = key.lower()
            if lowered in cls.PERMISSION_VALUES_LOWER:
                return cls.PERMISSION_VALUES_LOWER[lowered]
            if lowered in cls.BY_TOOL_NAME_LOWER:
                return cls.BY_TOOL_NAME_LOWER[lowered]
            if lowered in cls.ALIASES:
                return cls.ALIASES[lowered]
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
        SettingsFileName: str = "settings.json"
        ProvidersSectionName: str = "providers"
        MCPServersSectionName: str = "mcpServers"
        PluginsSectionName: str = "plugins"
        LSPSectionName: str = "lsp"
        LSPServersSectionName: str = "lspServers"

        RootPath: str = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        )
        ProjectConfigDirName: str = ".we0claw"

        @classproperty
        def ProjectAgentPath(cls) -> str:
            return os.path.join(cls.RootPath, cls.ProjectConfigDirName)

        @classproperty
        def ProjectWorktreesPath(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).worktrees_dir.as_posix()

        @classproperty
        def ProjectSkillsRelativePath(cls) -> str:
            return os.path.join(cls.ProjectConfigDirName, "skills")

        @classproperty
        def ProjectCommandsRelativePath(cls) -> str:
            return os.path.join(cls.ProjectConfigDirName, "commands")

        @classproperty
        def ProjectPluginsRelativePath(cls) -> str:
            return os.path.join(cls.ProjectConfigDirName, "plugins")

        @classproperty
        def ProjectAgentsRelativePath(cls) -> str:
            return os.path.join(cls.ProjectConfigDirName, "agents")

        @classproperty
        def AppPath(cls) -> str:
            return os.path.join(cls.RootPath, "we0_server")

        @classproperty
        def ResourcesPath(cls) -> str:
            return os.path.join(cls.RootPath, "resources")

        We0clawDir: str = os.path.join(os.path.expanduser("~"), ".we0claw")
        Home: str = os.path.expanduser("~")

        @classproperty
        def ProjectsPath(cls) -> str:
            return ProjectPathResolver.projects_root(cls.We0clawDir).as_posix()

        @classproperty
        def ConfigPath(cls) -> str:
            return os.path.join(cls.We0clawDir, cls.SettingsFileName)

        @classproperty
        def AgentsPath(cls) -> str:
            return cls.We0clawDir

        @classproperty
        def We0Path(cls) -> str:
            return cls.AgentsPath

        @classproperty
        def TeamsPath(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).teams_dir.as_posix()

        @classproperty
        def We0TasksPath(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).tasks_dir.as_posix()

        @classproperty
        def SkillsPath(cls) -> str:
            return os.path.join(cls.We0clawDir, "skills")

        @classproperty
        def CommandsPath(cls) -> str:
            return os.path.join(cls.We0clawDir, "commands")

        @classproperty
        def PluginsPath(cls) -> str:
            return os.path.join(cls.We0clawDir, "plugins")

        @classproperty
        def OptPutPath(cls) -> str:
            return os.path.join(cls.AgentsPath, "output")

        @classproperty
        def BinPath(cls) -> str:
            return os.path.join(cls.AgentsPath, "bin")

        @classproperty
        def LogsPath(cls) -> str:
            return os.path.join(cls.We0clawDir, "logs")

        @classproperty
        def AlmaConfigPath(cls) -> str:
            return ProjectPathResolver.alma_dir(cls.We0clawDir).as_posix()

        @classproperty
        def AlmaSoulPath(cls) -> str:
            return ProjectPathResolver.alma_file(cls.We0clawDir, "SOUL.md").as_posix()

        @classproperty
        def AlmaUserPath(cls) -> str:
            return ProjectPathResolver.alma_file(cls.We0clawDir, "USER.md").as_posix()

        @classproperty
        def AlmaMemoryPath(cls) -> str:
            return ProjectPathResolver.alma_file(cls.We0clawDir, "MEMORY.md").as_posix()

        @classproperty
        def AlmaDailyMemoryPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "memory").as_posix()

        @classproperty
        def AlmaEmotionsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "emotions").as_posix()

        @classproperty
        def AlmaTravelsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "travels").as_posix()

        @classproperty
        def AlmaPeoplePath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "people").as_posix()

        @classproperty
        def AlmaGroupsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "groups").as_posix()

        @classproperty
        def AlmaChatsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "chats").as_posix()

        @classproperty
        def AlmaSelfiesPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "selfies").as_posix()

        @classproperty
        def AlmaReportsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "reports").as_posix()

        @classproperty
        def AlmaMissionsPath(cls) -> str:
            return ProjectPathResolver.alma_namespace_dir(cls.We0clawDir, "missions").as_posix()

        @classproperty
        def SnapshotPath(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).snapshot_dir.as_posix()

        RipgrepPath: str = shutil.which('rg') or 'rg'

        @staticmethod
        def project_paths(
                project_id: str | None = None,
                *,
                allow_missing: bool = False,
        ) -> ResolvedProjectPaths:
            return ProjectPathResolver.current(
                Constants.PathConstants.We0clawDir,
                project_id=project_id,
                allow_missing=allow_missing,
            )

        @staticmethod
        def project_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).project_dir

        @staticmethod
        def project_namespace_dir(
                namespace: str,
                *,
                project_id: str | None = None,
        ) -> Path:
            project_paths = Constants.PathConstants.project_paths(project_id=project_id)
            if namespace == "sessions":
                return project_paths.sessions_dir
            if namespace == "tasks":
                return project_paths.tasks_dir
            if namespace == "teams":
                return project_paths.teams_dir
            if namespace == "snapshot":
                return project_paths.snapshot_dir
            if namespace == "worktrees":
                return project_paths.worktrees_dir
            return project_paths.project_dir / namespace

        @staticmethod
        def project_runtime_db_path(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).runtime_db_path

        @staticmethod
        def project_sessions_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).sessions_dir

        @staticmethod
        def project_session_dir(session_id: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).session_dir(session_id)

        @staticmethod
        def project_session_file(
                session_id: str,
                name: str,
                *,
                suffix: str | None = None,
                project_id: str | None = None,
        ) -> Path:
            return Constants.PathConstants.project_paths(
                project_id=project_id,
            ).session_file(session_id, name, suffix=suffix)

        @staticmethod
        def project_session_tasks_dir(session_id: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).session_tasks_dir(session_id)

        @staticmethod
        def project_session_todo_path(session_id: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_session_file(
                session_id,
                "todos",
                suffix="json",
                project_id=project_id,
            )

        @staticmethod
        def project_session_cron_path(session_id: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_session_file(
                session_id,
                "crons",
                suffix="json",
                project_id=project_id,
            )

        @staticmethod
        def project_session_tool_outputs_dir(session_id: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(
                project_id=project_id,
            ).session_tool_outputs_dir(session_id)

        @staticmethod
        def project_tasks_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).tasks_dir

        @staticmethod
        def project_teams_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).teams_dir

        @staticmethod
        def project_snapshot_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).snapshot_dir

        @staticmethod
        def project_worktrees_dir(project_id: str | None = None) -> Path:
            return Constants.PathConstants.project_paths(project_id=project_id).worktrees_dir

        @staticmethod
        def team_dir(team_name: str, project_id: str | None = None) -> Path:
            if project_id is not None:
                return Constants.PathConstants.project_paths(project_id=project_id).team_dir(team_name)
            return Path(Constants.PathConstants.TeamsPath) / team_name

        @staticmethod
        def team_config_path(team_name: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.team_dir(team_name, project_id=project_id) / "config.json"

        @staticmethod
        def team_runtime_path(team_name: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.team_dir(team_name, project_id=project_id) / ".runtime.json"

        @staticmethod
        def team_inboxes_dir(team_name: str, project_id: str | None = None) -> Path:
            return Constants.PathConstants.team_dir(team_name, project_id=project_id) / "inboxes"

        @staticmethod
        def team_inbox_path(
                team_name: str,
                agent_name: str,
                project_id: str | None = None,
        ) -> Path:
            return (
                    Constants.PathConstants.team_inboxes_dir(team_name, project_id=project_id)
                    / f"{agent_name}.json"
            )

        @staticmethod
        def team_tasks_dir(team_name: str, project_id: str | None = None) -> Path:
            if project_id is not None:
                return Constants.PathConstants.project_paths(project_id=project_id).team_tasks_dir(team_name)
            return Path(Constants.PathConstants.We0TasksPath) / team_name

        @staticmethod
        def user_config_dir() -> Path:
            return ProjectPathResolver.user_config_dir(Constants.PathConstants.We0clawDir)

        @staticmethod
        def user_settings_path() -> Path:
            return ProjectPathResolver.user_settings_path(
                Constants.PathConstants.We0clawDir,
                Constants.PathConstants.SettingsFileName,
            )

        @staticmethod
        def resolve_project_root(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.resolve_project_root(
                cwd,
                Constants.PathConstants.ProjectConfigDirName,
            )

        @staticmethod
        def project_config_dir(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_config_dir(
                cwd,
                Constants.PathConstants.ProjectConfigDirName,
            )

        @staticmethod
        def project_settings_path(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_settings_path(
                cwd,
                Constants.PathConstants.ProjectConfigDirName,
                Constants.PathConstants.SettingsFileName,
            )

        @staticmethod
        def layered_extension_paths(
                *suffix: str | os.PathLike[str],
                cwd: str | os.PathLike[str] | None = None,
        ) -> tuple[Path, ...]:
            return ProjectPathResolver.layered_extension_paths(
                Constants.PathConstants.We0clawDir,
                Constants.PathConstants.ProjectConfigDirName,
                *suffix,
                cwd=cwd,
            )

        @staticmethod
        def project_commands_dir(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_commands_dir(
                cwd,
                Constants.PathConstants.ProjectConfigDirName,
            )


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
Constants.ToolPermissionMap.ALIASES = {
    "patch": Constants.PermissionNames.EDIT,
    "multiedit": Constants.PermissionNames.EDIT,
    "list": Constants.PermissionNames.GLOB,
    "codesearch": Constants.PermissionNames.TOOL_SEARCH,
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
