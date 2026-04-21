from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from we0_agent.core.path_resolver.path_resolver import PathResolver


@dataclass(frozen=True, slots=True)
class ResolvedProjectPaths:
    we0claw_dir: Path
    project_id: str
    projects_root: Path
    project_dir: Path
    runtime_db_path: Path
    sessions_dir: Path
    tasks_dir: Path
    teams_dir: Path
    snapshot_dir: Path
    worktrees_dir: Path

    def session_dir(self, session_id: str) -> Path:
        return PathResolver.scoped_path(self.sessions_dir, session_id)

    def session_file(
            self,
            session_id: str,
            name: str,
            *,
            suffix: str | None = None,
    ) -> Path:
        return PathResolver.scoped_path(
            self.sessions_dir,
            session_id,
            item_id=name,
            suffix=suffix,
        )

    def session_tasks_dir(self, session_id: str) -> Path:
        return PathResolver.scoped_path(
            self.sessions_dir,
            session_id,
            item_id="tasks",
        )

    def session_todo_path(self, session_id: str) -> Path:
        return self.session_file(session_id, "todos", suffix="json")

    def session_cron_path(self, session_id: str) -> Path:
        return self.session_file(session_id, "crons", suffix="json")

    def session_tool_outputs_dir(self, session_id: str) -> Path:
        return PathResolver.scoped_path(
            self.sessions_dir,
            session_id,
            item_id="tool_outputs",
        )

    def team_dir(self, team_name: str) -> Path:
        return PathResolver.scoped_path(self.teams_dir, team_name)

    def team_config_path(self, team_name: str) -> Path:
        return self.team_dir(team_name) / "config.json"

    def team_runtime_path(self, team_name: str) -> Path:
        return self.team_dir(team_name) / ".runtime.json"

    def team_inboxes_dir(self, team_name: str) -> Path:
        return self.team_dir(team_name) / "inboxes"

    def team_inbox_path(self, team_name: str, agent_name: str) -> Path:
        return self.team_inboxes_dir(team_name) / f"{agent_name}.json"

    def team_tasks_dir(self, team_name: str) -> Path:
        return PathResolver.scoped_path(self.tasks_dir, team_name)


@dataclass(frozen=True, slots=True)
class ResolvedWe0Paths:
    we0claw_dir: Path
    profile: str
    config_dir: Path
    cron_dir: Path
    cron_jobs_path: Path
    cron_runs_path: Path
    cron_runtime_path: Path
    soul_path: Path
    user_path: Path
    memory_path: Path
    daily_memory_dir: Path
    emotions_dir: Path
    travels_dir: Path
    people_dir: Path
    groups_dir: Path
    chats_dir: Path
    selfies_dir: Path
    selfie_canonical_refs_dir: Path
    music_dir: Path
    reports_dir: Path
    missions_dir: Path
    im_dir: Path
    im_bindings_path: Path
    telegram_dir: Path
    telegram_sessions_path: Path
    telegram_stickers_path: Path
    telegram_media_dir: Path
    tasks_path: Path

    def namespace_dir(self, child_namespace: str) -> Path:
        return self.config_dir / child_namespace

    def file(self, name: str) -> Path:
        return self.config_dir / name


@dataclass(frozen=True, slots=True)
class ResolvedCompanionProfilePaths:
    we0claw_dir: Path
    profile: str
    config_dir: Path
    runtime_project_id: str
    runtime_project_dir: Path

    def cleanup_targets(self) -> tuple[Path, ...]:
        return (
            self.config_dir,
            self.runtime_project_dir,
        )


class ProjectPathResolver:
    MISSING_PROJECT_ID = "_current"

    @staticmethod
    def active_project_id(
            project_id: str | None = None,
            *,
            allow_missing: bool = False,
    ) -> str:
        if project_id is not None:
            return project_id

        from we0_agent.core.project.instance import Instance

        try:
            return Instance.project().id
        except LookupError:
            if allow_missing:
                return ProjectPathResolver.MISSING_PROJECT_ID
            raise

    @staticmethod
    @lru_cache(maxsize=None)
    def _cached(we0claw_dir: str, project_id: str) -> ResolvedProjectPaths:
        resolved_we0claw_dir = Path(we0claw_dir)
        return ResolvedProjectPaths(
            we0claw_dir=resolved_we0claw_dir,
            project_id=project_id,
            projects_root=PathResolver.projects_root(resolved_we0claw_dir),
            project_dir=PathResolver.project_dir(resolved_we0claw_dir, project_id),
            runtime_db_path=PathResolver.project_file(
                resolved_we0claw_dir,
                project_id,
                "runtime",
                suffix="db",
            ),
            sessions_dir=PathResolver.project_namespace_dir(
                resolved_we0claw_dir,
                project_id,
                "sessions",
            ),
            tasks_dir=PathResolver.project_namespace_dir(
                resolved_we0claw_dir,
                project_id,
                "tasks",
            ),
            teams_dir=PathResolver.project_namespace_dir(
                resolved_we0claw_dir,
                project_id,
                "teams",
            ),
            snapshot_dir=PathResolver.project_namespace_dir(
                resolved_we0claw_dir,
                project_id,
                "snapshot",
            ),
            worktrees_dir=PathResolver.project_namespace_dir(
                resolved_we0claw_dir,
                project_id,
                "worktrees",
            ),
        )

    @staticmethod
    @lru_cache(maxsize=None)
    def _cached_we0(
            we0claw_dir: str,
            profile: str,
    ) -> ResolvedWe0Paths:
        resolved_we0claw_dir = Path(we0claw_dir)
        config_dir = ProjectPathResolver.profile_dir(resolved_we0claw_dir, profile)
        cron_dir = config_dir / "cron"
        im_dir = ProjectPathResolver.profile_im_dir(resolved_we0claw_dir, profile)
        telegram_dir = ProjectPathResolver.profile_telegram_dir(resolved_we0claw_dir, profile)
        return ResolvedWe0Paths(
            we0claw_dir=resolved_we0claw_dir,
            profile=profile,
            config_dir=config_dir,
            cron_dir=cron_dir,
            cron_jobs_path=cron_dir / "jobs.json",
            cron_runs_path=cron_dir / "runs.json",
            cron_runtime_path=cron_dir / "runtime.json",
            soul_path=config_dir / "SOUL.md",
            user_path=config_dir / "USER.md",
            memory_path=config_dir / "MEMORY.md",
            daily_memory_dir=config_dir / "memory",
            emotions_dir=config_dir / "emotions",
            travels_dir=config_dir / "travels",
            people_dir=config_dir / "people",
            groups_dir=config_dir / "groups",
            chats_dir=config_dir / "chats",
            selfies_dir=config_dir / "selfies",
            selfie_canonical_refs_dir=config_dir / "selfies" / "canonical",
            music_dir=config_dir / "music",
            reports_dir=config_dir / "reports",
            missions_dir=config_dir / "missions",
            im_dir=im_dir,
            im_bindings_path=im_dir / "bindings.json",
            telegram_dir=telegram_dir,
            telegram_sessions_path=telegram_dir / "sessions.json",
            telegram_stickers_path=telegram_dir / "stickers.json",
            telegram_media_dir=telegram_dir / "media",
            tasks_path=config_dir / "tasks.json",
        )

    @staticmethod
    def clear_cache() -> None:
        ProjectPathResolver._cached.cache_clear()
        ProjectPathResolver._cached_we0.cache_clear()

    @staticmethod
    def for_project(
            we0claw_dir: str | os.PathLike[str],
            project_id: str,
    ) -> ResolvedProjectPaths:
        return ProjectPathResolver._cached(os.fspath(we0claw_dir), project_id)

    @staticmethod
    def we0_paths(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> ResolvedWe0Paths:
        return ProjectPathResolver._cached_we0(os.fspath(we0claw_dir), profile)

    @staticmethod
    def companion_profile_paths(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> ResolvedCompanionProfilePaths:
        resolved_we0claw_dir = Path(we0claw_dir)
        config_dir = ProjectPathResolver.profile_dir(resolved_we0claw_dir, profile)
        from we0_agent.core.project.project import Project

        runtime_project_id = Project.directory_id(config_dir.as_posix())
        runtime_project_dir = ProjectPathResolver.for_project(
            resolved_we0claw_dir,
            runtime_project_id,
        ).project_dir
        return ResolvedCompanionProfilePaths(
            we0claw_dir=resolved_we0claw_dir,
            profile=profile,
            config_dir=config_dir,
            runtime_project_id=runtime_project_id,
            runtime_project_dir=runtime_project_dir,
        )

    @staticmethod
    def current(
            we0claw_dir: str | os.PathLike[str],
            *,
            project_id: str | None = None,
            allow_missing: bool = False,
    ) -> ResolvedProjectPaths:
        resolved_project_id = ProjectPathResolver.active_project_id(
            project_id,
            allow_missing=allow_missing,
        )
        return ProjectPathResolver.for_project(we0claw_dir, resolved_project_id)

    @staticmethod
    def projects_root(we0claw_dir: str | os.PathLike[str]) -> Path:
        return PathResolver.projects_root(Path(we0claw_dir))

    @staticmethod
    def runtime_db_paths(we0claw_dir: str | os.PathLike[str]) -> tuple[Path, ...]:
        projects_root = ProjectPathResolver.projects_root(we0claw_dir)
        if not projects_root.is_dir():
            return ()
        return tuple(sorted(path for path in projects_root.glob("*/runtime.db") if path.is_file()))

    @staticmethod
    def user_config_dir(we0claw_dir: str | os.PathLike[str]) -> Path:
        return Path(we0claw_dir)

    @staticmethod
    def profiles_root(we0claw_dir: str | os.PathLike[str]) -> Path:
        return PathResolver.user_profiles_dir(Path(we0claw_dir))

    @staticmethod
    def profile_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return PathResolver.user_profile_dir(Path(we0claw_dir), profile)

    @staticmethod
    def user_namespace_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return PathResolver.user_namespace_dir(Path(we0claw_dir), namespace)

    @staticmethod
    def user_settings_path(
            we0claw_dir: str | os.PathLike[str],
            settings_file_name: str,
    ) -> Path:
        return ProjectPathResolver.user_config_dir(we0claw_dir) / settings_file_name

    @staticmethod
    def namespace_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.user_namespace_dir(we0claw_dir, namespace)

    @staticmethod
    def profile_file(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
            name: str,
    ) -> Path:
        return ProjectPathResolver.profile_dir(we0claw_dir, profile) / name

    @staticmethod
    def profile_child_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
            child_namespace: str,
    ) -> Path:
        return ProjectPathResolver.profile_dir(we0claw_dir, profile) / child_namespace

    @staticmethod
    def profile_im_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_child_dir(we0claw_dir, profile, "im")

    @staticmethod
    def profile_im_bindings_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_im_dir(we0claw_dir, profile) / "bindings.json"

    @staticmethod
    def profile_platform_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
            platform: str,
    ) -> Path:
        return ProjectPathResolver.profile_im_dir(we0claw_dir, profile) / platform

    @staticmethod
    def profile_platform_file(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
            platform: str,
            name: str,
    ) -> Path:
        return ProjectPathResolver.profile_platform_dir(we0claw_dir, profile, platform) / name

    @staticmethod
    def profile_telegram_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_platform_dir(we0claw_dir, profile, "telegram")

    @staticmethod
    def profile_telegram_stickers_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_platform_file(
            we0claw_dir,
            profile,
            "telegram",
            "stickers.json",
        )

    @staticmethod
    def profile_telegram_sessions_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_platform_file(
            we0claw_dir,
            profile,
            "telegram",
            "sessions.json",
        )

    @staticmethod
    def profile_telegram_media_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str,
    ) -> Path:
        return ProjectPathResolver.profile_telegram_dir(we0claw_dir, profile) / "media"

    @staticmethod
    def namespace_file(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
            name: str,
    ) -> Path:
        return ProjectPathResolver.namespace_dir(we0claw_dir, namespace) / name

    @staticmethod
    def namespace_child_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
            child_namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_dir(we0claw_dir, namespace) / child_namespace

    @staticmethod
    def namespace_im_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_child_dir(we0claw_dir, namespace, "im")

    @staticmethod
    def namespace_im_bindings_path(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_im_dir(we0claw_dir, namespace) / "bindings.json"

    @staticmethod
    def namespace_platform_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
            platform: str,
    ) -> Path:
        return ProjectPathResolver.namespace_im_dir(we0claw_dir, namespace) / platform

    @staticmethod
    def namespace_platform_file(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
            platform: str,
            name: str,
    ) -> Path:
        return ProjectPathResolver.namespace_platform_dir(we0claw_dir, namespace, platform) / name

    @staticmethod
    def namespace_telegram_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_platform_dir(we0claw_dir, namespace, "telegram")

    @staticmethod
    def namespace_telegram_stickers_path(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_platform_file(
            we0claw_dir,
            namespace,
            "telegram",
            "stickers.json",
        )

    @staticmethod
    def namespace_telegram_sessions_path(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_platform_file(
            we0claw_dir,
            namespace,
            "telegram",
            "sessions.json",
        )

    @staticmethod
    def namespace_telegram_media_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.namespace_telegram_dir(we0claw_dir, namespace) / "media"

    @staticmethod
    def im_dir(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.user_namespace_dir(we0claw_dir, "im")

    @staticmethod
    def im_bindings_path(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.im_dir(we0claw_dir) / "bindings.json"

    @staticmethod
    def we0_dir(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.profile_dir(we0claw_dir, "main")

    @staticmethod
    def we0_file(
            we0claw_dir: str | os.PathLike[str],
            name: str,
    ) -> Path:
        return ProjectPathResolver.profile_file(we0claw_dir, "main", name)

    @staticmethod
    def we0_namespace_dir(
            we0claw_dir: str | os.PathLike[str],
            namespace: str,
    ) -> Path:
        return ProjectPathResolver.profile_child_dir(we0claw_dir, "main", namespace)

    @staticmethod
    def we0_im_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_im_dir(we0claw_dir, profile)

    @staticmethod
    def we0_im_bindings_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_im_bindings_path(we0claw_dir, profile)

    @staticmethod
    def we0_telegram_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_telegram_dir(we0claw_dir, profile)

    @staticmethod
    def we0_telegram_stickers_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_telegram_stickers_path(we0claw_dir, profile)

    @staticmethod
    def we0_telegram_sessions_path(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_telegram_sessions_path(we0claw_dir, profile)

    @staticmethod
    def we0_telegram_media_dir(
            we0claw_dir: str | os.PathLike[str],
            profile: str = "main",
    ) -> Path:
        return ProjectPathResolver.profile_telegram_media_dir(we0claw_dir, profile)

    @staticmethod
    def telegram_dir(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.im_dir(we0claw_dir) / "telegram"

    @staticmethod
    def telegram_stickers_path(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.telegram_dir(we0claw_dir) / "stickers.json"

    @staticmethod
    def telegram_sessions_path(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.telegram_dir(we0claw_dir) / "sessions.json"

    @staticmethod
    def telegram_media_dir(we0claw_dir: str | os.PathLike[str]) -> Path:
        return ProjectPathResolver.telegram_dir(we0claw_dir) / "media"

    @staticmethod
    def resolve_project_root(
            cwd: str | os.PathLike[str],
            project_config_dir_name: str,
    ) -> Path:
        start = Path(cwd).expanduser().resolve()
        for candidate in (start, *start.parents):
            if (candidate / project_config_dir_name).exists():
                return candidate
        return start

    @staticmethod
    def project_config_dir(
            cwd: str | os.PathLike[str],
            project_config_dir_name: str,
    ) -> Path:
        return (
                ProjectPathResolver.resolve_project_root(cwd, project_config_dir_name)
                / project_config_dir_name
        )

    @staticmethod
    def project_settings_path(
            cwd: str | os.PathLike[str],
            project_config_dir_name: str,
            settings_file_name: str,
    ) -> Path:
        return ProjectPathResolver.project_config_dir(cwd, project_config_dir_name) / settings_file_name

    @staticmethod
    def layered_extension_paths(
            we0claw_dir: str | os.PathLike[str],
            project_config_dir_name: str,
            *suffix: str | os.PathLike[str],
            cwd: str | os.PathLike[str] | None = None,
    ) -> tuple[Path, ...]:
        relative = Path(*[os.fspath(part) for part in suffix]) if suffix else Path()
        candidates = [ProjectPathResolver.user_config_dir(we0claw_dir) / relative]
        if cwd is not None:
            candidates.append(
                ProjectPathResolver.project_config_dir(cwd, project_config_dir_name) / relative
            )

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
    def project_commands_dir(
            cwd: str | os.PathLike[str],
            project_config_dir_name: str,
    ) -> Path:
        return ProjectPathResolver.project_config_dir(cwd, project_config_dir_name) / "commands"
