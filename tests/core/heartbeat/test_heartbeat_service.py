from __future__ import annotations

import time

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.models import HeartbeatSettings
from we0_agent.core.background.agent_manager import AgentProgress, BackgroundAgentInfo
from we0_agent.core.heartbeat import service as heartbeat_module
from we0_agent.core.heartbeat.service import HeartbeatService
from we0_agent.core.storage.reflection_storage import ReflectionStorage


def test_heartbeat_build_task_review_summarizes_recent_and_running_tasks(
    monkeypatch,
) -> None:
    now = time.time()

    class _FakeAgentManager:
        def list_agents(self) -> list[BackgroundAgentInfo]:
            return [
                BackgroundAgentInfo(
                    id="task-done",
                    session_id="child-1",
                    parent_session_id="parent",
                    agent_type="coder",
                    description="Ship the memory retrieval patch",
                    status="completed",
                    start_time=now - 600,
                    end_time=now - 120,
                    result="Patched usedMemories writeback and verified with focused tests.",
                    progress=AgentProgress(),
                ),
                BackgroundAgentInfo(
                    id="task-running",
                    session_id="child-2",
                    parent_session_id="parent",
                    agent_type="coder",
                    description="Investigate weird Telegram formatting edge cases",
                    status="running",
                    start_time=now - 11 * 60,
                    progress=AgentProgress(),
                ),
            ]

    monkeypatch.setattr(heartbeat_module, "get_agent_manager", lambda: _FakeAgentManager())

    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")

    review = service._build_task_review(HeartbeatSettings(task_review_enabled=True))

    assert "RECENTLY COMPLETED TASKS" in review
    assert "Ship the memory retrieval patch" in review
    assert "Patched usedMemories writeback" in review
    assert "STILL RUNNING TASKS" in review
    assert "Investigate weird Telegram formatting edge cases" in review
    assert "running for 11min" in review
    assert "may be stuck" in review
    assert "TaskOutput" in review


def test_heartbeat_ok_detection_is_whitespace_tolerant() -> None:
    assert HeartbeatService._is_heartbeat_ok(" HEARTBEAT_OK ")
    assert HeartbeatService._is_heartbeat_ok("done.\nheartbeat_ok")


def test_heartbeat_group_patrol_prompt_matches_official_command_block(
    monkeypatch,
) -> None:
    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")
    service.set_get_group_status(lambda: [{
        "chatId": "-100123",
        "platform": "telegram",
        "recentMessages": [{"from": "Neko", "text": "hey alma", "isBot": False}],
        "skippedCount": 2,
        "minutesSinceLastMessage": 8,
        "minutesSinceLastBotReply": 30,
    }])

    monkeypatch.setattr(HeartbeatService, "_get_current_hour", staticmethod(lambda config: 12))

    text = service._build_group_patrol(HeartbeatSettings())

    assert "GROUP CHAT PATROL" in text
    assert "hey alma" in text
    assert "alma group send" in text
    assert "alma discord send" in text
    assert "alma feishu send" in text
    assert "alma group history" in text
    assert "never ask \"你们聊的啥\"" in text
    assert "Double-check chatId matches the group you're responding to" in text


@pytest.mark.asyncio
async def test_heartbeat_travel_progression_prompt_matches_official_steps(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(heartbeat_module, "_CONFIG_DIR", tmp_path)
    travels_dir = tmp_path / "travels"
    travels_dir.mkdir(parents=True, exist_ok=True)
    (travels_dir / "status.json").write_text(
        '{"traveling": true, "destination": "Kyoto", "day": 3, "budget": 520, "mood": "curious"}',
        encoding="utf-8",
    )

    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")

    text = await service._build_travel_check()

    assert "TRAVEL PROGRESSION" in text
    assert "Web search for real info about Kyoto" in text
    assert 'alma travel event "description"' in text
    assert "alma travel advance" in text
    assert "should you stay another day or head home?" in text


@pytest.mark.asyncio
async def test_heartbeat_travel_suggestion_prompt_matches_official_wording(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(heartbeat_module, "_CONFIG_DIR", tmp_path)
    travels_dir = tmp_path / "travels"
    travels_dir.mkdir(parents=True, exist_ok=True)
    (travels_dir / "status.json").write_text(
        '{"traveling": false}',
        encoding="utf-8",
    )
    (travels_dir / "history.json").write_text(
        '{"trips": [{"returnedAt": "2026-03-01T00:00:00+00:00"}]}',
        encoding="utf-8",
    )

    real_datetime = heartbeat_module.datetime

    class _FakeNow:
        @classmethod
        def now(cls, tz=None):
            base = real_datetime(2026, 3, 20, 12, 0, 0, tzinfo=tz)
            return base if tz is not None else base.replace(tzinfo=None)

    monkeypatch.setattr(heartbeat_module, "datetime", _FakeNow)

    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")

    text = await service._build_travel_check()

    assert "TRAVEL SUGGESTION" in text
    assert "based on recent conversations, your mood, or pure curiosity" in text
    assert "Or skip if you're not in the mood." in text


def test_heartbeat_diary_prompt_matches_official_daily_reflection_text(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(heartbeat_module, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(HeartbeatService, "_get_current_hour", staticmethod(lambda config: 23))
    monkeypatch.setattr(
        HeartbeatService,
        "_did_reflect_today",
        staticmethod(lambda diary_dir, **kwargs: False),
    )
    monkeypatch.setattr(
        HeartbeatService,
        "_get_missed_diary_dates",
        staticmethod(lambda lookback, diary_dir, **kwargs: []),
    )

    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")

    text = service._build_diary_check(HeartbeatSettings())

    assert "DAILY DIARY TIME" in text
    assert "self-reflection skill" in text
    assert "gather ALL chat logs including private chats" in text
    assert "alma soul append-trait" not in text


def test_heartbeat_missed_diary_dates_respects_reflection_marker(monkeypatch, tmp_path) -> None:
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    marker_path = tmp_path / ".last-reflection-date"
    marker_path.write_text("2026-03-16", encoding="utf-8")
    real_datetime = heartbeat_module.datetime

    class _FakeNow:
        @classmethod
        def now(cls):
            return real_datetime(2026, 3, 17, 12, 0, 0)

    monkeypatch.setattr(ReflectionStorage, "marker_path", classmethod(lambda cls: marker_path))
    monkeypatch.setattr(heartbeat_module, "datetime", _FakeNow)

    missed = HeartbeatService._get_missed_diary_dates(3, memory_dir)

    assert missed == ["2026-03-15", "2026-03-14"]


def test_heartbeat_reflection_detection_uses_memory_notes_dir(tmp_path) -> None:
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "2026-03-17.md").write_text("today reflection\n", encoding="utf-8")

    assert HeartbeatService._did_reflect_today(memory_dir, today="2026-03-17")


def test_heartbeat_reflection_detection_falls_back_to_legacy_diary_dir(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory_dir = tmp_path / "memory"
    legacy_dir = tmp_path / "diary"
    memory_dir.mkdir(parents=True, exist_ok=True)
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "2026-03-17.md").write_text("legacy reflection\n", encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaConfigPath", tmp_path.as_posix())
    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", memory_dir.as_posix())

    assert HeartbeatService._did_reflect_today(memory_dir, today="2026-03-17")


@pytest.mark.asyncio
async def test_heartbeat_diary_ticks_use_main_model(monkeypatch) -> None:
    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")
    called: dict[str, object] = {}

    async def fake_read_heartbeat_md() -> str:
        return ""

    async def fake_build_travel_check() -> str:
        return ""

    async def fake_fire_prompt(message: str, *, force_main_model: bool = False) -> str:
        called["message"] = message
        called["force_main_model"] = force_main_model
        return "HEARTBEAT_OK"

    monkeypatch.setattr(service, "_read_heartbeat_md", fake_read_heartbeat_md)
    monkeypatch.setattr(service, "_build_group_patrol", lambda config: "")
    monkeypatch.setattr(service, "_build_emotion_refresh", lambda config: "")
    monkeypatch.setattr(service, "_build_diary_check", lambda config: "\n\n---\nDAILY DIARY TIME: test")
    monkeypatch.setattr(service, "_build_travel_check", fake_build_travel_check)
    monkeypatch.setattr(service, "_build_task_review", lambda config: "")
    monkeypatch.setattr(service, "_fire_prompt", fake_fire_prompt)

    await service._tick(HeartbeatSettings())

    assert called["force_main_model"] is True
    assert "DAILY DIARY TIME" in str(called["message"])


@pytest.mark.asyncio
async def test_heartbeat_retry_ok_does_not_send_alert(monkeypatch) -> None:
    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")
    sent: list[tuple[str, str]] = []
    calls: list[bool] = []

    async def fake_read_heartbeat_md() -> str:
        return ""

    async def fake_build_travel_check() -> str:
        return ""

    async def fake_fire_prompt(message: str, *, force_main_model: bool = False) -> str:
        calls.append(force_main_model)
        return "I cannot do that" if not force_main_model else "HEARTBEAT_OK"

    async def fake_send(chat_id: str, text: str) -> None:
        sent.append((chat_id, text))

    monkeypatch.setattr(service, "_read_heartbeat_md", fake_read_heartbeat_md)
    monkeypatch.setattr(service, "_build_group_patrol", lambda config: "")
    monkeypatch.setattr(service, "_build_emotion_refresh", lambda config: "\n\n---\nBASE EMOTION REFRESH: test")
    monkeypatch.setattr(service, "_build_diary_check", lambda config: "")
    monkeypatch.setattr(service, "_build_travel_check", fake_build_travel_check)
    monkeypatch.setattr(service, "_build_task_review", lambda config: "")
    monkeypatch.setattr(service, "_fire_prompt", fake_fire_prompt)
    service._used_tool_model = True
    service.set_send_to_telegram(fake_send)

    await service._tick(HeartbeatSettings(target_chat_id="123"))

    assert calls == [False, True]
    assert sent == []


def test_heartbeat_diary_hint_resets_on_new_day(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(heartbeat_module, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(HeartbeatService, "_get_current_hour", staticmethod(lambda config: 23))
    monkeypatch.setattr(
        HeartbeatService,
        "_get_missed_diary_dates",
        staticmethod(lambda lookback, diary_dir, **kwargs: []),
    )
    monkeypatch.setattr(
        HeartbeatService,
        "_did_reflect_today",
        staticmethod(lambda diary_dir, **kwargs: False),
    )

    service = HeartbeatService(project_dir="/tmp/project", session_id="session-im")
    real_datetime = heartbeat_module.datetime

    class _DayOne:
        @classmethod
        def now(cls, tz=None):
            base = real_datetime(2026, 3, 17, 23, 0, 0)
            return base if tz is None else base.replace(tzinfo=tz)

    class _DayTwo:
        @classmethod
        def now(cls, tz=None):
            base = real_datetime(2026, 3, 18, 23, 0, 0)
            return base if tz is None else base.replace(tzinfo=tz)

    monkeypatch.setattr(heartbeat_module, "datetime", _DayOne)
    text_day_one = service._build_diary_check(HeartbeatSettings())
    assert "DAILY DIARY TIME" in text_day_one

    text_same_day = service._build_diary_check(HeartbeatSettings())
    assert text_same_day == ""

    monkeypatch.setattr(heartbeat_module, "datetime", _DayTwo)
    text_day_two = service._build_diary_check(HeartbeatSettings())
    assert "DAILY DIARY TIME" in text_day_two
