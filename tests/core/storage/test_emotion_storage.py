from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from we0_agent.core.storage import emotion_storage as emotion_module
from we0_agent.core.storage.emotion_storage import EmotionData, EmotionStorage


@pytest.mark.asyncio
async def test_get_blended_state_applies_decay_and_context_weight(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(emotion_module, "_EMOTIONS_DIR", tmp_path / "emotions")
    monkeypatch.setattr(emotion_module, "_CONFIG_DIR", tmp_path)

    now = datetime.now(timezone.utc)
    await EmotionStorage.write_base(EmotionData(
        mood="sad",
        energy=4,
        valence=2,
        description="rough day",
        updated=(now - timedelta(hours=1)).isoformat(),
    ))
    await EmotionStorage.write_context("chat-42", EmotionData(
        mood="excited",
        energy=5,
        valence=9,
        description="good news",
        updated=(now - timedelta(minutes=30)).isoformat(),
    ))

    state = await EmotionStorage.get_blended_state(context_key="chat-42")

    assert state.base.valence == 3
    assert state.context is not None
    assert state.context.valence == 8
    assert state.blended_mood == "excited"
    assert state.blended_valence == 6
    assert state.blended_energy == 4


@pytest.mark.asyncio
async def test_emotion_decay_resets_expired_state_to_default_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(emotion_module, "_EMOTIONS_DIR", tmp_path / "emotions")
    monkeypatch.setattr(emotion_module, "_CONFIG_DIR", tmp_path)

    now = datetime.now(timezone.utc)
    await EmotionStorage.write_base(EmotionData(
        mood="angry",
        energy=3,
        valence=1,
        description="very bad mood",
        updated=(now - timedelta(hours=8)).isoformat(),
    ))

    state = await EmotionStorage.get_blended_state(context_key=None)

    assert state.base.mood == "cheerful"
    assert state.base.valence == 6
    assert state.blended_mood == "cheerful"
    assert state.blended_valence == 6
