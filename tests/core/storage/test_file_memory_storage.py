from datetime import date
from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.storage.file_memory_storage import FileMemoryStorage
from we0_agent.core.storage.reflection_storage import ReflectionStorage


@pytest.mark.asyncio
async def test_context_sections_skip_empty_memory_template(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory_path = tmp_path / "MEMORY.md"
    memory_path.write_text(
        "# MEMORY.md\n"
        "<!-- Stable facts I want to remember across all conversations. -->\n"
        "<!-- Example: -->\n"
        "<!-- - My owner's name is ... -->\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Constants.PathConstants, "AlmaMemoryPath", memory_path.as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", (tmp_path / "memory").as_posix())

    sections = await FileMemoryStorage.context_sections(today=date(2026, 3, 17))

    assert sections == []


@pytest.mark.asyncio
async def test_context_sections_include_meaningful_long_term_and_recent_notes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory_path = tmp_path / "MEMORY.md"
    notes_dir = tmp_path / "memory"
    memory_path.write_text(
        "# MEMORY.md\n\n"
        "- Owner prefers concise replies.\n"
        "- Owner likes architectural rigor.\n"
        "- Owner cares about context engineering.\n",
        encoding="utf-8",
    )
    notes_dir.mkdir(parents=True, exist_ok=True)
    (notes_dir / "2026-03-17.md").write_text("today note\n", encoding="utf-8")
    (notes_dir / "2026-03-16.md").write_text("yesterday note\n", encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaMemoryPath", memory_path.as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())

    sections = await FileMemoryStorage.context_sections(today=date(2026, 3, 17))

    assert sections == [
        f"## Long-term Memory ({memory_path})\n# MEMORY.md\n\n- Owner prefers concise replies.\n- Owner likes architectural rigor.\n- Owner cares about context engineering.",
        "## Today's Notes (2026-03-17)\ntoday note",
        "## Yesterday's Notes (2026-03-16)\nyesterday note",
    ]


@pytest.mark.asyncio
async def test_read_note_prefers_memory_dir_and_falls_back_to_legacy_diary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    legacy_dir = tmp_path / "diary"
    notes_dir.mkdir(parents=True, exist_ok=True)
    legacy_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Constants.PathConstants, "AlmaConfigPath", tmp_path.as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())

    (legacy_dir / "2026-03-16.md").write_text("legacy note\n", encoding="utf-8")
    (notes_dir / "2026-03-17.md").write_text("new note\n", encoding="utf-8")

    legacy = await FileMemoryStorage.read_note(date(2026, 3, 16))
    current = await FileMemoryStorage.read_note(date(2026, 3, 17))

    assert legacy == "legacy note"
    assert current == "new note"


@pytest.mark.asyncio
async def test_append_note_creates_and_appends_daily_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())

    await FileMemoryStorage.append_note(date(2026, 3, 17), "first")
    await FileMemoryStorage.append_note(date(2026, 3, 17), "second")

    assert (notes_dir / "2026-03-17.md").read_text(encoding="utf-8") == "first\nsecond\n"


@pytest.mark.asyncio
async def test_write_note_marks_reflection_done_for_today(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    marker_path = tmp_path / ".last-reflection-date"
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())
    monkeypatch.setattr(ReflectionStorage, "marker_path", classmethod(lambda cls: marker_path))
    monkeypatch.setattr(ReflectionStorage, "today", classmethod(lambda cls: date(2026, 3, 17)))

    await FileMemoryStorage.write_note(date(2026, 3, 17), "today reflection")

    assert marker_path.read_text(encoding="utf-8") == "2026-03-17"


@pytest.mark.asyncio
async def test_write_note_does_not_mark_reflection_for_older_dates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    marker_path = tmp_path / ".last-reflection-date"
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())
    monkeypatch.setattr(ReflectionStorage, "marker_path", classmethod(lambda cls: marker_path))
    monkeypatch.setattr(ReflectionStorage, "today", classmethod(lambda cls: date(2026, 3, 17)))

    await FileMemoryStorage.write_note(date(2026, 3, 16), "catch-up reflection")

    assert marker_path.exists() is False
