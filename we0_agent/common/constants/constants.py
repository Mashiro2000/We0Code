import os
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from we0_agent.common.domain.entities.permission import PermissionName
from we0_agent.core.path_resolver.project_paths import (
    ProjectPathResolver,
    ResolvedCompanionProfilePaths,
    ResolvedProjectPaths,
    ResolvedWe0Paths,
)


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
        READ: PermissionName = "read"
        WRITE: PermissionName = "write"
        EDIT: PermissionName = "edit"
        BASH: PermissionName = "bash"
        GLOB: PermissionName = "glob"
        GREP: PermissionName = "grep"
        LSP: PermissionName = "lsp"
        SKILL: PermissionName = "skill"
        AGENT: PermissionName = "agent"
        TASK: PermissionName = "task"
        TASK_OUTPUT: PermissionName = "task_output"
        TASK_STOP: PermissionName = "task_stop"
        TODO_WRITE: PermissionName = "todowrite"
        TODO_READ: PermissionName = "todoread"
        QUESTION: PermissionName = "question"
        WEB_FETCH: PermissionName = "web_fetch"
        WEB_SEARCH: PermissionName = "web_search"
        EXTERNAL_DIRECTORY: PermissionName = "external_directory"
        DOOM_LOOP: PermissionName = "doom_loop"
        PLAN_ENTER: PermissionName = "plan_enter"
        PLAN_EXIT: PermissionName = "plan_exit"
        WORKTREE: PermissionName = "worktree"
        TEAM: PermissionName = "team"
        SEND_MESSAGE: PermissionName = "send_message"
        CRON: PermissionName = "cron"
        TOOL_SEARCH: PermissionName = "tool_search"
        RECALL: PermissionName = "recall"
        OPERATE_MEMORY: PermissionName = "operate_memory"
        ALL: PermissionName = "*"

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
        # we0.* — we0 personality & systems
        WE0_CORE_PERSONALITY = "we0.core_personality"
        WE0_CORE_BEHAVIOR = "we0.core_behavior"
        WE0_DATE_AWARENESS = "we0.date_awareness"
        WE0_SKILLS_AGENT = "we0.skills_agent"
        WE0_EMOTION = "we0.emotion"
        WE0_SELFIE_ALBUM = "we0.selfie_album"
        WE0_FATIGUE_SLEEPING = "we0.fatigue_sleeping"
        WE0_FATIGUE_SLEEPY = "we0.fatigue_sleepy"
        WE0_FATIGUE_TIRED = "we0.fatigue_tired"
        WE0_FATIGUE_AWAKE = "we0.fatigue_awake"
        WE0_SOUL_EVOLUTION = "we0.soul_evolution"
        WE0_MEMORY_FILE = "we0.memory_file"
        WE0_MEMORY_EXTRACTION = "we0.memory_extraction"
        WE0_MEMORY_QUERY_REWRITE = "we0.memory_query_rewrite"
        WE0_MEMORY_CLEANUP = "we0.memory_cleanup"
        WE0_TELEGRAM_CHANNEL = "we0.telegram_channel"
        WE0_GROUP_CHAT = "we0.group_chat"
        WE0_TRAVEL = "we0.travel"
        WE0_GLOBAL_CONFIG = "we0.global_config"
        WE0_PARENT_THREAD = "we0.parent_thread"
        WE0_COMPACTION_SUMMARY = "we0.compaction_summary"
        WE0_PRIVATE_CHAT = "we0.private_chat"
        WE0_GROUP_RULES = "we0.group_rules"
        WE0_SOUL_WRAPPER = "we0.soul_wrapper"
        WE0_USER_PROFILE = "we0.user_profile"
        WE0_OWNER_IDENTITY = "we0.owner_identity"
        WE0_USER_ONBOARDING = "we0.user_onboarding"
        WE0_TOOL_SELECTION = "we0.tool_selection"
        WE0_SKILL_SELECTION = "we0.skill_selection"
        # agent.* — Built-in agent prompts
        AGENT_TITLE = "agent.title"
        AGENT_SUMMARY = "agent.summary"
        AGENT_EXPLORE = "agent.explore"
        AGENT_URL_ANALYZER = "agent.url_analyzer"
        AGENT_COMPACTION = "agent.compaction"
        # slash.* — Slash command prompts
        SLASH_INIT_PROJECT = "slash.init_project"

    class PathConstants:
        settings_file_name: str = "settings.json"
        providers_section_name: str = "common.providers"
        mcp_servers_section_name: str = "common.mcp_servers"
        plugins_section_name: str = "common.plugins"
        lsp_section_name: str = "code.lsp"
        lsp_servers_section_name: str = "common.lsp_servers"
        we0_profiles_dir_name: str = "profiles"
        we0_default_profile_name: str = "main"
        we0_resources_dir_name: str = "we0"

        root_path: str = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        )
        project_config_dir_name: str = ".we0"

        @classproperty
        def project_agent_path(cls) -> str:
            return os.path.join(cls.root_path, cls.project_config_dir_name)

        @classproperty
        def project_worktrees_path(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).worktrees_dir.as_posix()

        @classproperty
        def project_skills_relative_path(cls) -> str:
            return os.path.join(cls.project_config_dir_name, "skills")

        @classproperty
        def project_commands_relative_path(cls) -> str:
            return os.path.join(cls.project_config_dir_name, "commands")

        @classproperty
        def project_plugins_relative_path(cls) -> str:
            return os.path.join(cls.project_config_dir_name, "plugins")

        @classproperty
        def project_agents_relative_path(cls) -> str:
            return os.path.join(cls.project_config_dir_name, "agents")

        @classproperty
        def app_path(cls) -> str:
            return os.path.join(cls.root_path, "we0_server")

        @classproperty
        def resources_path(cls) -> str:
            return os.path.join(cls.root_path, "resources")

        we0_dir: str = os.path.join(os.path.expanduser("~"), ".we0")
        home: str = os.path.expanduser("~")

        @classproperty
        def projects_path(cls) -> str:
            return ProjectPathResolver.projects_root(cls.we0_dir).as_posix()

        @classproperty
        def config_path(cls) -> str:
            return os.path.join(cls.we0_dir, cls.settings_file_name)

        @classproperty
        def agents_path(cls) -> str:
            return cls.we0_dir

        @classproperty
        def we0_path(cls) -> str:
            return cls.agents_path

        @classproperty
        def teams_path(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).teams_dir.as_posix()

        @classproperty
        def we0_tasks_path(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).tasks_dir.as_posix()

        @classproperty
        def skills_path(cls) -> str:
            return os.path.join(cls.we0_dir, "skills")

        @classproperty
        def commands_path(cls) -> str:
            return os.path.join(cls.we0_dir, "commands")

        @classproperty
        def plugins_path(cls) -> str:
            return os.path.join(cls.we0_dir, "plugins")

        @classproperty
        def opt_put_path(cls) -> str:
            return os.path.join(cls.agents_path, "output")

        @classproperty
        def bin_path(cls) -> str:
            return os.path.join(cls.agents_path, "bin")

        @classproperty
        def logs_path(cls) -> str:
            return os.path.join(cls.we0_dir, "logs")

        @staticmethod
        def active_we0_profile() -> str:
            from we0_agent.core.we0.config.profile_context import We0ProfileContext

            return We0ProfileContext.get()

        @classproperty
        def profiles_path(cls) -> str:
            return ProjectPathResolver.profiles_root(cls.we0_dir).as_posix()

        @classproperty
        def we0_profile_name(cls) -> str:
            return cls.active_we0_profile()

        @classproperty
        def we0_profile_relative_path(cls) -> str:
            return f"{cls.we0_profiles_dir_name}/{cls.we0_profile_name}"

        @staticmethod
        def we0_paths(profile: str | None = None) -> ResolvedWe0Paths:
            resolved_profile = profile or Constants.PathConstants.active_we0_profile()
            return ProjectPathResolver.we0_paths(
                Constants.PathConstants.we0_dir,
                resolved_profile,
            )

        @staticmethod
        def companion_profile_paths(profile: str | None = None) -> ResolvedCompanionProfilePaths:
            resolved_profile = profile or Constants.PathConstants.active_we0_profile()
            return ProjectPathResolver.companion_profile_paths(
                Constants.PathConstants.we0_dir,
                resolved_profile,
            )

        @classproperty
        def we0_config_path(cls) -> str:
            return cls.we0_paths().config_dir.as_posix()

        @classproperty
        def we0_settings_path(cls) -> str:
            return (cls.we0_paths().config_dir / cls.settings_file_name).as_posix()

        @classproperty
        def we0_cron_path(cls) -> str:
            return cls.we0_paths().cron_dir.as_posix()

        @classproperty
        def we0_cron_jobs_path(cls) -> str:
            return cls.we0_paths().cron_jobs_path.as_posix()

        @classproperty
        def we0_cron_runs_path(cls) -> str:
            return cls.we0_paths().cron_runs_path.as_posix()

        @classproperty
        def we0_cron_runtime_path(cls) -> str:
            return cls.we0_paths().cron_runtime_path.as_posix()

        @classproperty
        def we0_soul_path(cls) -> str:
            return cls.we0_paths().soul_path.as_posix()

        @classproperty
        def we0_user_path(cls) -> str:
            return cls.we0_paths().user_path.as_posix()

        @classproperty
        def we0_memory_path(cls) -> str:
            return cls.we0_paths().memory_path.as_posix()

        @classproperty
        def we0_daily_memory_path(cls) -> str:
            return cls.we0_paths().daily_memory_dir.as_posix()

        @classproperty
        def we0_emotions_path(cls) -> str:
            return cls.we0_paths().emotions_dir.as_posix()

        @classproperty
        def we0_travels_path(cls) -> str:
            return cls.we0_paths().travels_dir.as_posix()

        @classproperty
        def we0_people_path(cls) -> str:
            return cls.we0_paths().people_dir.as_posix()

        @classproperty
        def we0_groups_path(cls) -> str:
            return cls.we0_paths().groups_dir.as_posix()

        @classproperty
        def we0_chats_path(cls) -> str:
            return cls.we0_paths().chats_dir.as_posix()

        @classproperty
        def we0_selfies_path(cls) -> str:
            return cls.we0_paths().selfies_dir.as_posix()

        @classproperty
        def we0_selfie_canonical_refs_path(cls) -> str:
            return cls.we0_paths().selfie_canonical_refs_dir.as_posix()

        @classproperty
        def we0_music_path(cls) -> str:
            return cls.we0_paths().music_dir.as_posix()

        @classproperty
        def we0_skills_path(cls) -> str:
            return cls.we0_paths().namespace_dir("skills").as_posix()

        @classproperty
        def we0_reports_path(cls) -> str:
            return cls.we0_paths().reports_dir.as_posix()

        @classproperty
        def we0_missions_path(cls) -> str:
            return cls.we0_paths().missions_dir.as_posix()

        @classproperty
        def we0_im_path(cls) -> str:
            return cls.we0_paths().im_dir.as_posix()

        @classproperty
        def we0_im_bindings_path(cls) -> str:
            return cls.we0_paths().im_bindings_path.as_posix()

        @classproperty
        def we0_telegram_path(cls) -> str:
            return cls.we0_paths().telegram_dir.as_posix()

        @classproperty
        def we0_telegram_sessions_path(cls) -> str:
            return cls.we0_paths().telegram_sessions_path.as_posix()

        @classproperty
        def we0_telegram_stickers_path(cls) -> str:
            return cls.we0_paths().telegram_stickers_path.as_posix()

        @classproperty
        def we0_telegram_media_path(cls) -> str:
            return cls.we0_paths().telegram_media_dir.as_posix()

        @classproperty
        def we0_tasks_path(cls) -> str:
            return cls.we0_paths().tasks_path.as_posix()

        @classproperty
        def snapshot_path(cls) -> str:
            return Constants.PathConstants.project_paths(allow_missing=True).snapshot_dir.as_posix()

        ripgrep_path: str = shutil.which('rg') or 'rg'

        @staticmethod
        def project_paths(
                project_id: str | None = None,
                *,
                allow_missing: bool = False,
        ) -> ResolvedProjectPaths:
            return ProjectPathResolver.current(
                Constants.PathConstants.we0_dir,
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
            return Path(Constants.PathConstants.teams_path) / team_name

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
            return Path(Constants.PathConstants.we0_tasks_path) / team_name

        @staticmethod
        def user_config_dir() -> Path:
            return ProjectPathResolver.user_config_dir(Constants.PathConstants.we0_dir)

        @staticmethod
        def user_settings_path() -> Path:
            return ProjectPathResolver.user_settings_path(
                Constants.PathConstants.we0_dir,
                Constants.PathConstants.settings_file_name,
            )

        @staticmethod
        def resolve_project_root(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.resolve_project_root(
                cwd,
                Constants.PathConstants.project_config_dir_name,
            )

        @staticmethod
        def project_config_dir(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_config_dir(
                cwd,
                Constants.PathConstants.project_config_dir_name,
            )

        @staticmethod
        def project_settings_path(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_settings_path(
                cwd,
                Constants.PathConstants.project_config_dir_name,
                Constants.PathConstants.settings_file_name,
            )

        @staticmethod
        def layered_extension_paths(
                *suffix: str | os.PathLike[str],
                cwd: str | os.PathLike[str] | None = None,
        ) -> tuple[Path, ...]:
            return ProjectPathResolver.layered_extension_paths(
                Constants.PathConstants.we0_dir,
                Constants.PathConstants.project_config_dir_name,
                *suffix,
                cwd=cwd,
            )

        @staticmethod
        def project_commands_dir(cwd: str | os.PathLike[str]) -> Path:
            return ProjectPathResolver.project_commands_dir(
                cwd,
                Constants.PathConstants.project_config_dir_name,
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
