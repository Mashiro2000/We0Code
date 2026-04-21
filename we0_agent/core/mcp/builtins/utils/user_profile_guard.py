from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

from fastmcp.exceptions import ToolError

from we0_agent.common.constants.constants import AgentMode
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


def is_user_profile_path(path: Path | str) -> bool:
    try:
        candidate = Path(path).expanduser().resolve()
    except OSError:
        return False
    return any(
        candidate == target.expanduser().resolve()
        for target in UserProfileStorage.all_candidate_paths()
    )


async def ensure_user_profile_write_allowed(
        ctx: ToolContext,
        path: Path | str,
) -> None:
    if ctx.tool_mode != AgentMode.IM:
        return
    if not is_user_profile_path(path):
        return

    profile = await UserProfileStorage.read()
    if not profile.is_configured:
        return
    if not profile.linked_ids():
        return
    if profile.matches_user_id(ctx.tool_user_id):
        return

    raise ToolError(
        "USER.md is protected in IM mode. Only the configured owner may modify the active USER.md."
    )


def bash_attempts_user_profile_write(
        command: str,
        parsed_command: Iterable[str],
        *,
        cwd: str | None = None,
) -> bool:
    normalized = " ".join((command or "").split())
    if not _mentions_user_profile(normalized, cwd=cwd):
        return _is_we0_user_set(parsed_command)

    if _is_we0_user_set(parsed_command):
        return True

    write_markers = (">", ">>", "tee ", " tee", "sed -i", "sed -I", "--in-place")
    return any(marker in normalized for marker in write_markers)


def resolve_user_profile_write_target_path(parsed_command: Iterable[str]) -> Path:
    if _is_we0_user_set(parsed_command):
        return UserProfileStorage.global_path()
    return UserProfileStorage.path()


def _mentions_user_profile(command: str, *, cwd: str | None = None) -> bool:
    haystack = command.replace("\\", "/")
    if any(_path_mentions(haystack, path) for path in UserProfileStorage.all_candidate_paths()):
        return True
    return _mentions_workspace_user_profile_relative(haystack, cwd=cwd)


def _path_mentions(command: str, path: Path) -> bool:
    resolved = path.expanduser().as_posix()
    return any(
        needle in command
        for needle in (
            resolved,
            path.as_posix(),
            str(path).replace(os.sep, "/"),
        )
    )


def _mentions_workspace_user_profile_relative(command: str, *, cwd: str | None) -> bool:
    workspace_user = UserProfileStorage.workspace_override_path()
    if workspace_user is None or cwd is None:
        return False
    try:
        cwd_path = Path(cwd).expanduser().resolve()
    except OSError:
        return False
    if cwd_path != workspace_user.parent.expanduser().resolve():
        return False
    return re.search(r"(^|[\s\"'=><])(./)?USER\.md(?=($|[\s\"'<]))", command) is not None


def _is_we0_user_set(parsed_command: Iterable[str]) -> bool:
    parts = [part.strip("\"'") for part in parsed_command if part]
    if len(parts) >= 3 and parts[:3] == ["we0", "user", "set"]:
        return True
    if len(parts) >= 6 and parts[:6] == ["python", "-m", "we0_agent", "user", "set"]:
        return True
    if len(parts) >= 6 and parts[:6] == ["python3", "-m", "we0_agent", "user", "set"]:
        return True
    return False
