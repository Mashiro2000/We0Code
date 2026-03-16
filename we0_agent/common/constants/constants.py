import os
import shutil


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
        CRON_CREATE = "CronCreate"
        CRON_DELETE = "CronDelete"
        CRON_LIST = "CronList"
        TOOL_SEARCH = "ToolSearch"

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
        CRON = "cron"
        TOOL_SEARCH = "tool_search"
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
        ALMA_COMPACTION_SUMMARY = "alma.compaction_summary"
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
        ProjectSkillsPath: str = os.path.join(ProjectAgentPath, ".skills")
        ProjectWorktreesPath: str = os.path.join(ProjectAgentPath, ".worktrees")

        AppPath: str = os.path.join(RootPath, "we0_server")
        ResourcesPath: str = os.path.join(RootPath, "resources")
        McpBuiltinsPath: str = os.path.join(AppPath, "core", "mcp", "builtins")

        ModelPath: str = os.path.join(ResourcesPath, "models.toml")
        SettingsPath: str = os.path.join(ResourcesPath, "settings.json")
        McpConfig: str = os.path.join(ResourcesPath, "mcp-servers.json")
        PluginConfig: str = os.path.join(ResourcesPath, "plugin.json")
        LspConfig: str = os.path.join(ResourcesPath, "lsp-servers.json")

        Home: str = os.path.expanduser("~")
        StoragePath: str = os.path.join(Home, ".agents", "storage")
        SkillsPath: str = os.path.join(Home, ".agents", "skills")
        PlansPath: str = os.path.join(Home, ".agents", "plans")
        OptPutPath: str = os.path.join(Home, ".agents", "output")
        BinPath: str = os.path.join(Home, ".agents", "bin")

        LogsPath: str = os.path.join(Home, ".agents", "logs")

        SnapshotPath: str = os.path.join(StoragePath, "snapshot")
        TodoStoragePath: str = os.path.join(StoragePath, "todos")
        TaskStoragePath: str = os.path.join(StoragePath, "tasks")
        CronStoragePath: str = os.path.join(StoragePath, "crons")
        ToolOutputStoragePath: str = os.path.join(StoragePath, "tool_outputs")

        RipgrepPath: str = shutil.which('rg') or 'rg'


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
    # cron tools
    Constants.ToolNames.CRON_CREATE: Constants.PermissionNames.CRON,
    Constants.ToolNames.CRON_DELETE: Constants.PermissionNames.CRON,
    Constants.ToolNames.CRON_LIST: Constants.PermissionNames.CRON,
    # tool search
    Constants.ToolNames.TOOL_SEARCH: Constants.PermissionNames.TOOL_SEARCH,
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
    Constants.PermissionNames.CRON,
    Constants.PermissionNames.TOOL_SEARCH,
    Constants.PermissionNames.ALL,
}
Constants.ToolPermissionMap.PERMISSION_VALUES_LOWER = {
    p.lower(): p for p in Constants.ToolPermissionMap.PERMISSION_VALUES
}
