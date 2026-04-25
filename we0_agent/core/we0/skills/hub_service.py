from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants

class SkillsCommandResult(BaseModel):
    model_config = ConfigDict()

    command: tuple[str, ...]
    exit_code: int
    stdout: str = ""
    stderr: str = ""

    @property
    def combined_output(self) -> str:
        stdout = self.stdout.strip()
        stderr = self.stderr.strip()
        if stdout and stderr:
            return f"{stdout}\n{stderr}"
        if stdout:
            return stdout
        if stderr:
            return stderr
        return ""


@dataclass(frozen=True, slots=True)
class SkillSyncEntry:
    skill_name: str
    source_path: Path
    target_path: Path
    status: str


class InstalledSkillEntry(BaseModel):
    model_config = ConfigDict()

    skill_name: str
    global_path: str | None = None
    profile_path: str | None = None
    status: str


class We0SkillsHubService:
    @staticmethod
    def package_runner() -> str | None:
        if shutil.which("npx"):
            return "npx"
        if shutil.which("bunx"):
            return "bunx"
        return None

    @staticmethod
    def global_skills_path() -> Path:
        return Path.home() / ".agents" / "skills"

    @staticmethod
    def profile_skills_path() -> Path:
        return Path(Constants.PathConstants.we0_skills_path)

    @classmethod
    def list_installed(cls) -> list[InstalledSkillEntry]:
        global_dirs = {
            path.name: path
            for path in cls._skill_dirs(cls.global_skills_path())
        }
        profile_dirs = {
            path.name: path
            for path in cls._skill_dirs(cls.profile_skills_path())
        }
        entries: list[InstalledSkillEntry] = []
        for skill_name in sorted(set(global_dirs) | set(profile_dirs), key=str.casefold):
            global_path = global_dirs.get(skill_name)
            profile_path = profile_dirs.get(skill_name)
            status = "profile_only"
            if global_path and profile_path:
                if profile_path.is_symlink():
                    try:
                        status = (
                            "linked"
                            if profile_path.resolve() == global_path.resolve()
                            else "profile_override"
                        )
                    except OSError:
                        status = "profile_override"
                else:
                    status = "profile_override"
            elif global_path:
                status = "global_only"
            entries.append(InstalledSkillEntry(
                skill_name=skill_name,
                global_path=global_path.as_posix() if global_path else None,
                profile_path=profile_path.as_posix() if profile_path else None,
                status=status,
            ))
        return entries

    @classmethod
    async def search(cls, query: str) -> SkillsCommandResult:
        return await cls._run_skills_command("find", query.strip())

    @classmethod
    async def install(cls, source: str) -> tuple[SkillsCommandResult, list[SkillSyncEntry]]:
        normalized_source = source.strip()
        cls.global_skills_path().mkdir(parents=True, exist_ok=True)
        result = await cls._run_skills_command(
            "add",
            normalized_source,
            "-g",
            "-y",
            cwd=cls.global_skills_path(),
        )
        if result.exit_code != 0 and cls._looks_like_git_source(normalized_source):
            result = await cls._git_clone_install(normalized_source)
        synced = await cls.sync_global_to_profile()
        return result, synced

    @classmethod
    async def update(cls) -> SkillsCommandResult:
        check = await cls._run_skills_command("check")
        update = await cls._run_skills_command("update")
        merged = "\n".join(
            chunk
            for chunk in [check.combined_output, update.combined_output]
            if chunk
        )
        return SkillsCommandResult(
            command=(*check.command, *update.command),
            exit_code=update.exit_code if update.exit_code != 0 else check.exit_code,
            stdout=merged,
        )

    @classmethod
    async def uninstall(cls, skill_name: str) -> tuple[SkillsCommandResult, list[SkillSyncEntry]]:
        normalized_name = skill_name.strip()
        target_path = cls.profile_skills_path() / normalized_name
        if not target_path.exists() and not target_path.is_symlink():
            return SkillsCommandResult(
                command=("unlink", str(target_path)),
                exit_code=1,
                stderr=f"skill not found in active profile: {normalized_name}",
            ), []

        if target_path.is_symlink() or target_path.is_file():
            target_path.unlink(missing_ok=True)
        else:
            shutil.rmtree(target_path)

        source_path = cls.global_skills_path() / normalized_name
        return SkillsCommandResult(
            command=("unlink", str(target_path)),
            exit_code=0,
            stdout=f"Removed {normalized_name} from active profile.",
        ), [SkillSyncEntry(
            skill_name=normalized_name,
            source_path=source_path,
            target_path=target_path,
            status="unlinked",
        )]

    @classmethod
    async def sync_global_to_profile(
            cls,
            *,
            prune_missing: bool = False,
    ) -> list[SkillSyncEntry]:
        source_root = cls.global_skills_path()
        target_root = cls.profile_skills_path()
        target_root.mkdir(parents=True, exist_ok=True)

        entries: list[SkillSyncEntry] = []
        source_dirs = {
            path.name: path
            for path in cls._skill_dirs(source_root)
        }

        for skill_name, source_path in source_dirs.items():
            target_path = target_root / skill_name
            status = cls._sync_one_skill(source_path=source_path, target_path=target_path)
            entries.append(SkillSyncEntry(
                skill_name=skill_name,
                source_path=source_path,
                target_path=target_path,
                status=status,
            ))

        if prune_missing:
            for target_path in cls._skill_dirs(target_root):
                if target_path.name in source_dirs:
                    continue
                if not target_path.is_symlink():
                    continue
                try:
                    resolved = target_path.resolve(strict=False)
                except OSError:
                    resolved = None
                if resolved is None or source_root not in resolved.parents:
                    continue
                target_path.unlink(missing_ok=True)
                entries.append(SkillSyncEntry(
                    skill_name=target_path.name,
                    source_path=resolved,
                    target_path=target_path,
                    status="pruned",
                ))
        return entries

    @classmethod
    def _skill_dirs(cls, root: Path) -> list[Path]:
        if not root.exists():
            return []
        return [
            path
            for path in sorted(root.iterdir(), key=lambda item: item.name.casefold())
            if path.is_dir()
        ]

    @classmethod
    def _sync_one_skill(cls, *, source_path: Path, target_path: Path) -> str:
        if target_path.is_symlink():
            try:
                if target_path.resolve() == source_path.resolve():
                    return "already_linked"
            except OSError:
                pass
            target_path.unlink(missing_ok=True)
        elif target_path.exists():
            return "skipped_existing"

        target_path.symlink_to(source_path, target_is_directory=True)
        return "linked"

    @classmethod
    async def _run_skills_command(
            cls,
            *args: str,
            cwd: Path | None = None,
    ) -> SkillsCommandResult:
        runner = cls.package_runner()
        if not runner:
            raise RuntimeError("No package runner found. Install Node.js (npx) or Bun (bunx).")

        process = await asyncio.create_subprocess_exec(
            runner,
            "skills",
            *args,
            cwd=str(cwd) if cwd is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await process.communicate()
        return SkillsCommandResult(
            command=(runner, "skills", *args),
            exit_code=int(process.returncode or 0),
            stdout=stdout_bytes.decode("utf-8", errors="replace"),
            stderr=stderr_bytes.decode("utf-8", errors="replace"),
        )

    @staticmethod
    def _looks_like_git_source(source: str) -> bool:
        normalized = source.strip().lower()
        return normalized.startswith("http://") or normalized.startswith("https://") or normalized.endswith(".git")

    @classmethod
    async def _git_clone_install(cls, source: str) -> SkillsCommandResult:
        clone_root = cls.global_skills_path()
        process = await asyncio.create_subprocess_exec(
            "git",
            "clone",
            source,
            cwd=str(clone_root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await process.communicate()
        return SkillsCommandResult(
            command=("git", "clone", source),
            exit_code=int(process.returncode or 0),
            stdout=stdout_bytes.decode("utf-8", errors="replace"),
            stderr=stderr_bytes.decode("utf-8", errors="replace"),
        )
