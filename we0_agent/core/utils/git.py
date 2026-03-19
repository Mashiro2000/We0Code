import asyncio
import os
from typing import List, Dict

from pydantic import BaseModel, ConfigDict


class GitResult(BaseModel):
    exit_code: int
    stdout: bytes
    stderr: bytes

    def text(self) -> str:
        return self.stdout.decode(errors="replace")

    model_config = ConfigDict(arbitrary_types_allowed=True)


async def git(
        args: List[str],
        cwd: str,
        env: Dict[str, str] | None = None,
) -> GitResult:
    merged_env = {**os.environ, **env} if env else None

    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        cwd=cwd,
        env=merged_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    return GitResult(
        exit_code=proc.returncode or 0,
        stdout=stdout,
        stderr=stderr,
    )
