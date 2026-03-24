from pathlib import Path

import pytest

from we0_agent.core.storage.group_rules_storage import GroupRulesStorage


@pytest.mark.asyncio
async def test_group_rules_add_deduplicates_and_renders_bullets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GroupRulesStorage, "ROOT", tmp_path)

    assert await GroupRulesStorage.add("-100123", "Summaries must rhyme")
    assert not await GroupRulesStorage.add("-100123", "- Summaries must rhyme")

    document = await GroupRulesStorage.read("-100123")

    assert document.rules == ["Summaries must rhyme"]
    assert document.raw == "- Summaries must rhyme\n"
    assert (tmp_path / "-100123.rules.md").read_text(encoding="utf-8") == "- Summaries must rhyme\n"


@pytest.mark.asyncio
async def test_group_rules_set_normalizes_multiline_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GroupRulesStorage, "ROOT", tmp_path)

    document = await GroupRulesStorage.set(
        "-100123",
        "Summaries must rhyme\n- Don't bring up GPT-4o unprompted\n\n",
    )

    assert document.rules == [
        "Summaries must rhyme",
        "Don't bring up GPT-4o unprompted",
    ]
    assert document.raw == "- Summaries must rhyme\n- Don't bring up GPT-4o unprompted\n"


@pytest.mark.asyncio
async def test_group_rules_clear_removes_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(GroupRulesStorage, "ROOT", tmp_path)
    await GroupRulesStorage.add("-100123", "Use lowercase")

    assert await GroupRulesStorage.clear("-100123")
    assert not (tmp_path / "-100123.rules.md").exists()
