from __future__ import annotations

import json
from hashlib import md5
from pathlib import Path

from pydantic import BaseModel, ValidationError


class _PromptHistoryEntry(BaseModel):
    content: str


class PromptHistoryStore:
    def __init__(
        self,
        *,
        cwd: Path | None = None,
        share_dir: Path | None = None,
        enabled: bool = True,
    ) -> None:
        self._cwd = (cwd or Path.cwd()).resolve()
        self._share_dir = share_dir or (Path.home() / ".local" / "share" / "we0")
        self._enabled = enabled
        history_dir = self._share_dir / "user-history"
        work_dir_id = md5(str(self._cwd).encode()).hexdigest()
        self._history_file = (history_dir / work_dir_id).with_suffix(".jsonl")
        self._last_content: str | None = None

    @property
    def history_file(self) -> Path:
        return self._history_file

    def load_entries(self) -> list[str]:
        if not self._enabled:
            return []
        entries: list[_PromptHistoryEntry] = []
        if not self._history_file.exists():
            return []

        try:
            with self._history_file.open(encoding="utf-8") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    try:
                        entries.append(_PromptHistoryEntry.model_validate(record))
                    except ValidationError:
                        continue
        except OSError:
            return []

        if entries:
            self._last_content = entries[-1].content
        return [entry.content for entry in entries]

    def append_entry(self, text: str) -> str | None:
        if not self._enabled:
            return None
        content = text.strip()
        if not content:
            return None
        if content == self._last_content:
            return None

        entry = _PromptHistoryEntry(content=content)
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            with self._history_file.open("a", encoding="utf-8") as handle:
                handle.write(entry.model_dump_json(ensure_ascii=False) + "\n")
            self._last_content = content
            return content
        except OSError:
            return None
