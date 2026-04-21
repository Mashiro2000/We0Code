from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import shlex
import subprocess
import tempfile

from prompt_toolkit.application import Application
from prompt_toolkit.application.run_in_terminal import run_in_terminal


_EDITOR_OVERRIDES = {
    "code": "code -w",
    "cursor": "cursor -w",
    "windsurf": "windsurf -w",
    "codium": "codium -w",
    "subl": "subl --wait",
}


@dataclass(slots=True, frozen=True)
class ExternalEditorResult:
    content: str | None
    error: str = ""


class ExternalEditorController:
    @staticmethod
    async def edit_text(
            *,
            current_text: str,
            application: Application[None] | None,
    ) -> ExternalEditorResult:
        editor = ExternalEditorController._editor_command()
        if editor is None:
            return ExternalEditorResult(content=None, error="No $VISUAL/$EDITOR configured")

        temp_file = ExternalEditorController._create_temp_file(current_text)
        try:
            command = f"{editor} {shlex.quote(temp_file.as_posix())}"

            def _run_editor() -> int:
                completed = subprocess.run(command, shell=True, check=False)
                return int(completed.returncode)

            if application is not None:
                exit_code = await run_in_terminal(_run_editor, render_cli_done=True, in_executor=True)
            else:
                exit_code = _run_editor()

            if exit_code != 0:
                return ExternalEditorResult(
                    content=None,
                    error=f"External editor exited with code {exit_code}",
                )

            edited = temp_file.read_text(encoding="utf-8", errors="replace")
            if edited.endswith("\n") and not edited.endswith("\n\n"):
                edited = edited[:-1]
            return ExternalEditorResult(content=edited)
        except Exception as exc:
            return ExternalEditorResult(content=None, error=f"{type(exc).__name__}: {exc}")
        finally:
            try:
                temp_file.unlink()
            except OSError:
                pass

    @staticmethod
    def _editor_command() -> str | None:
        raw = (os.environ.get("VISUAL") or os.environ.get("EDITOR") or "").strip()
        if not raw:
            return None
        base = shlex.split(raw)[0] if raw.strip() else raw
        return _EDITOR_OVERRIDES.get(base, raw)

    @staticmethod
    def _create_temp_file(current_text: str) -> Path:
        fd, raw_path = tempfile.mkstemp(prefix="we0-tui-", suffix=".md")
        path = Path(raw_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(current_text)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return path
