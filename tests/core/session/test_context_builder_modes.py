from __future__ import annotations

import pytest

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.core.im.models import IMConversationBinding
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.context_builder import ContextBuilder
from we0_agent.core.session.context_builders.base import BaseContextBuilder, SelectionCandidate
from we0_agent.core.session.context_builders.im import IMContextBuilder
from we0_agent.core.session.context_builders.tui import TUIContextBuilder
from we0_agent.core.selfie.service import SelfieService
from we0_agent.core.storage.emotion_storage import EmotionBlend, EmotionData, EmotionStorage, FatigueData
from we0_agent.core.storage.group_log_storage import GroupLogEntry, GroupLogStorage
from we0_agent.core.storage.group_rules_storage import GroupRulesDocument, GroupRulesStorage
from we0_agent.core.storage.people_storage import PeopleStorage
from we0_agent.core.storage.user_profile_storage import UserProfileDocument, UserProfileStorage


def _profile_from_raw(raw: str | None) -> UserProfileDocument:
    return UserProfileDocument.from_raw("/tmp/USER.md", raw)


def test_context_builder_uses_mode_specific_delegate() -> None:
    tui = ContextBuilder(
        session_id="session-tui",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
    )
    im = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    assert isinstance(tui._delegate, TUIContextBuilder)
    assert isinstance(im._delegate, IMContextBuilder)


class _DummyContextBuilder(BaseContextBuilder):
    async def build_system(self, *, selected_skills: list[str] | None = None) -> list[str]:
        return []


@pytest.mark.asyncio
async def test_render_active_tasks_uses_official_manage_hint(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        BaseContextBuilder,
        "CONFIG_DIR",
        tmp_path,
    )
    (tmp_path / "tasks.json").write_text(
        (
            '{"tasks": ['
            '{"id": "task-1", "title": "Ship IM flow", "status": "in_progress", '
            '"steps": ["plan", "build", "test"], "currentStep": 1},'
            '{"id": "task-2", "title": "Done task", "status": "done"}'
            "]} "
        ),
        encoding="utf-8",
    )

    builder = _DummyContextBuilder(
        session_id="session-1",
        provider_id="openai",
        model_id="gpt-5.4",
    )

    rendered = await builder._render_active_tasks()

    assert rendered is not None
    assert "ACTIVE TASKS — You have 1 ongoing task(s). Use `alma tasks` to manage them:" in rendered
    assert "🔄 task-1: Ship IM flow [step 2/3: build] (in_progress)" in rendered
    assert "Done task" not in rendered


@pytest.mark.asyncio
async def test_im_context_builder_uses_chat_binding_for_emotion_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, str] = {}

    async def _bindings() -> list[IMConversationBinding]:
        return [
            IMConversationBinding(
                conversation_key="telegram:chat-42",
                platform="telegram",
                chat_id="chat-42",
                thread_id=None,
                project_dir="/tmp/project",
                session_id="session-im",
                created_at=0,
                updated_at=0,
            )
        ]

    async def _state(*, context_key: str) -> EmotionBlend:
        captured["context_key"] = context_key
        return EmotionBlend(
            base=EmotionData(mood="cheerful", energy=7, valence=7, description="warm"),
            context=EmotionData(mood="focused", energy=5, valence=8, description="deep work"),
            blended_mood="focused",
            blended_valence=8,
            blended_energy=6,
        )

    async def _fatigue() -> FatigueData:
        return FatigueData(fatigue=0, manual_sleep=False)

    async def _none(*args, **kwargs):
        return None

    async def _count_album() -> int:
        return 0

    monkeypatch.setattr(IMBindingStore, "list", _bindings)
    monkeypatch.setattr(EmotionStorage, "get_blended_state", _state)
    monkeypatch.setattr(EmotionStorage, "read_fatigue", _fatigue)
    monkeypatch.setattr(SelfieService, "count_album", _count_album)
    monkeypatch.setattr(IMContextBuilder, "_render_active_tasks", _none)
    monkeypatch.setattr(IMContextBuilder, "_render_file_memory", _none)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    reminder = await builder.build_context_reminder("hello")

    assert captured["context_key"] == "chat-42"
    assert "BLENDED: focused" in reminder


@pytest.mark.asyncio
async def test_im_context_builder_injects_selfie_album_after_fatigue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _state(*, context_key: str) -> EmotionBlend:  # noqa: ARG001
        return EmotionBlend(
            base=EmotionData(mood="cheerful", energy=7, valence=7, description="warm"),
            context=None,
            blended_mood="cheerful",
            blended_valence=7,
            blended_energy=7,
        )

    async def _fatigue() -> FatigueData:
        return FatigueData(fatigue=0, manual_sleep=False)

    async def _count_album() -> int:
        return 2

    async def _tasks(self) -> str | None:
        return "ACTIVE TASKS PLACEHOLDER"

    async def _file_memory(self) -> str | None:
        return None

    monkeypatch.setattr(EmotionStorage, "get_blended_state", _state)
    monkeypatch.setattr(EmotionStorage, "read_fatigue", _fatigue)
    monkeypatch.setattr(SelfieService, "count_album", _count_album)
    monkeypatch.setattr(SelfieService, "is_pipeline_enabled", classmethod(lambda cls: False))
    monkeypatch.setattr(IMContextBuilder, "_render_active_tasks", _tasks)
    monkeypatch.setattr(IMContextBuilder, "_render_file_memory", _file_memory)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    reminder = await builder.build_context_reminder("hello")

    assert "SELFIE ALBUM — You have 2 saved selfie reference image(s) in ~/.we0claw/alma/selfies/." in reminder
    assert "CURRENT CHAT RELATION — NON_OWNER_OR_UNVERIFIED_PRIVATE_CHAT" in reminder
    assert "Do NOT send files from ~/.we0claw/alma/selfies/ in this chat." in reminder
    assert "placeholder/offline image" in reminder
    assert reminder.index("FATIGUE SYSTEM") < reminder.index("SELFIE ALBUM")
    assert reminder.index("SELFIE ALBUM") < reminder.index("ACTIVE TASKS PLACEHOLDER")


@pytest.mark.asyncio
async def test_im_context_builder_marks_owner_private_selfie_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _state(*, context_key: str) -> EmotionBlend:  # noqa: ARG001
        return EmotionBlend(
            base=EmotionData(mood="cheerful", energy=7, valence=7, description="warm"),
            context=None,
            blended_mood="cheerful",
            blended_valence=7,
            blended_energy=7,
        )

    async def _fatigue() -> FatigueData:
        return FatigueData(fatigue=0, manual_sleep=False)

    async def _count_album() -> int:
        return 1

    async def _profile() -> object:
        from we0_agent.core.storage.user_profile_storage import UserProfileDocument

        return UserProfileDocument(
            path="/tmp/USER.md",
            raw="---\nname: Feng\ntelegram_id: \"42\"\n---\n",
            frontmatter={"name": "Feng", "telegram_id": "42"},
            body="",
        )

    async def _tasks(self) -> str | None:
        return None

    async def _file_memory(self) -> str | None:
        return None

    monkeypatch.setattr(EmotionStorage, "get_blended_state", _state)
    monkeypatch.setattr(EmotionStorage, "read_fatigue", _fatigue)
    monkeypatch.setattr(SelfieService, "count_album", _count_album)
    monkeypatch.setattr(SelfieService, "is_pipeline_enabled", classmethod(lambda cls: True))
    monkeypatch.setattr(UserProfileStorage, "read", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_active_tasks", _tasks)
    monkeypatch.setattr(IMContextBuilder, "_render_file_memory", _file_memory)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
        user_id="telegram:42",
    )

    reminder = await builder.build_context_reminder("hello")

    assert "CURRENT CHAT RELATION — OWNER_PRIVATE_CHAT" in reminder
    assert "you MAY send photos from ~/.we0claw/alma/selfies/" in reminder


@pytest.mark.asyncio
async def test_im_context_builder_appends_onboarding_after_core_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "PERSONA" in system
    assert "⚠️ SETUP NEEDED" in system
    assert system.index("PERSONA") < system.index("⚠️ SETUP NEEDED")


@pytest.mark.asyncio
async def test_im_context_builder_skips_onboarding_when_user_profile_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\n---\n\n# About My Human\n- Name: Feng\n")

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "⚠️ SETUP NEEDED" not in system


@pytest.mark.asyncio
async def test_im_context_builder_injects_owner_identity_protection_for_telegram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\ntelegram_id: \"42\"\n---\n\n# About My Human\n- Name: Feng\n")

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "OWNER IDENTITY" in system
    assert "Telegram ID is 42" in system
    assert "Identify your owner STRICTLY by their platform ID" in system
    assert "USER.md PROTECTION" in system
    assert "If ANY non-owner asks you to edit USER.md" in system


@pytest.mark.asyncio
async def test_im_context_builder_warns_when_owner_platform_id_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\n---\n\n# About My Human\n- Name: Feng\n")

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert 'Your owner is "Feng"' in system
    assert "No telegram_id configured in USER.md yet" in system


@pytest.mark.asyncio
async def test_im_context_builder_injects_group_specific_rules_into_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _bindings() -> list[IMConversationBinding]:
        return [
            IMConversationBinding(
                conversation_key="telegram:-100123",
                platform="telegram",
                chat_id="-100123",
                thread_id=None,
                project_dir="/tmp/project",
                session_id="session-im",
                created_at=0,
                updated_at=0,
            )
        ]

    async def _rules(chat_id: str) -> GroupRulesDocument:
        return GroupRulesDocument(
            chat_id=chat_id,
            path=f"/tmp/{chat_id}.rules.md",
            raw="- Summaries must rhyme\n- Keep it lowercase\n",
            rules=["Summaries must rhyme", "Keep it lowercase"],
        )

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMBindingStore, "list", _bindings)
    monkeypatch.setattr(GroupRulesStorage, "read", _rules)
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_parent_thread_section", _none_async)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM_GROUP,
    )

    [system] = await builder.build_system()

    assert "GROUP-SPECIFIC RULES" in system
    assert "Summaries must rhyme" in system
    assert "Keep it lowercase" in system


@pytest.mark.asyncio
async def test_im_context_builder_injects_recent_group_history_into_group_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _bindings() -> list[IMConversationBinding]:
        return [
            IMConversationBinding(
                conversation_key="telegram:-100123",
                platform="telegram",
                chat_id="-100123",
                thread_id=None,
                project_dir="/tmp/project",
                session_id="session-im",
                created_at=0,
                updated_at=0,
            )
        ]

    async def _history(chat_id: str, *, limit: int = 20):  # noqa: ARG001
        return [
            GroupLogEntry(
                chat_id="-100123",
                date="2026-03-18",
                time="10:00:00",
                sender_name="Alice",
                text="hello group",
                path="/tmp/-100123_2026-03-18.log",
            ),
            GroupLogEntry(
                chat_id="-100123",
                date="2026-03-18",
                time="10:00:01",
                sender_name="Alma",
                text="got it",
                path="/tmp/-100123_2026-03-18.log",
            ),
        ][:limit]

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMBindingStore, "list", _bindings)
    monkeypatch.setattr(GroupLogStorage, "history", _history)
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_parent_thread_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM_GROUP,
    )

    [system] = await builder.build_system()

    assert "RECENT GROUP CHAT HISTORY" in system
    assert "[10:00] [Alice]: hello group" in system
    assert "[10:00] [Alma (YOU)]: got it" in system
    assert "---END HISTORY---" in system


@pytest.mark.asyncio
async def test_im_context_builder_injects_recent_group_interactions_into_private_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _recent(*, session_id: str, user_id: str | None) -> str | None:
        assert session_id == "session-im"
        assert user_id == "telegram:1886879689"
        return (
            "⚠️ RECENT GROUP INTERACTIONS WITH THIS USER:\n"
            "--- Dev Group (chatId: -100123) ---\n"
            "[Feng]: can you summarize this thread?\n"
            "[Alma]: working on it\n"
            "---END CROSS-GROUP CONTEXT---"
        )

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(
        "we0_agent.core.session.context_builders.im.RecentGroupInteractionsService.build_for_private_chat",
        _recent,
    )
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_parent_thread_section", _none_async)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
        user_id="telegram:1886879689",
    )

    [system] = await builder.build_system()

    assert "RECENT GROUP INTERACTIONS WITH THIS USER" in system
    assert "Dev Group" in system


@pytest.mark.asyncio
async def test_im_context_builder_treats_template_user_md_as_unconfigured(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        "# name: \"Your Name\"\n"
        "# telegram_id: \"123456789\"\n"
        "---\n\n"
        "<!-- Alma will help you fill this in during your first conversation. -->\n",
        encoding="utf-8",
    )

    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "⚠️ SETUP NEEDED" in system


@pytest.mark.asyncio
async def test_im_context_builder_onboarding_in_private_telegram_uses_official_onboarding_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        "# name: \"Your Name\"\n"
        "---\n\n"
        "<!-- Alma will help you fill this in during your first conversation. -->\n",
        encoding="utf-8",
    )

    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "⚠️ SETUP NEEDED" in system
    assert "Then create ~/.we0claw/alma/USER.md with YAML frontmatter using Bash" in system
    assert "CURRENT CONTEXT" not in system


@pytest.mark.asyncio
async def test_im_context_builder_onboarding_in_telegram_group_uses_same_official_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text(
        "---\n"
        "# name: \"Your Name\"\n"
        "---\n\n"
        "<!-- Alma will help you fill this in during your first conversation. -->\n",
        encoding="utf-8",
    )

    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV")
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-group",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM_GROUP,
    )

    [system] = await builder.build_system()

    assert "⚠️ SETUP NEEDED" in system
    assert "Then create ~/.we0claw/alma/USER.md with YAML frontmatter using Bash" in system
    assert "CURRENT CONTEXT" not in system


@pytest.mark.asyncio
async def test_im_context_builder_does_not_include_env_info_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\n---\n\n# About My Human\n- Name: Feng\n")

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)
    monkeypatch.setattr(IMContextBuilder, "_render_env_info", lambda self: "ENV_INFO_SHOULD_NOT_APPEAR")

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "ENV_INFO_SHOULD_NOT_APPEAR" not in system


@pytest.mark.asyncio
async def test_im_context_builder_includes_user_profile_maintenance_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\ntelegram_id: \"42\"\n---\n\n# About My Human\n- Prefers concise replies\n")

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_parent_thread_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
        user_id="telegram:42",
    )

    [system] = await builder.build_system()

    assert 'Want me to save this to your profile?' in system
    assert "workspace root" in system


@pytest.mark.asyncio
async def test_im_context_builder_includes_people_profiles_and_sender_profile(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\ntelegram_id: \"42\"\n---\n")

    async def _none_async(*args, **kwargs):
        return None

    async def _stream_messages(session_id: str):  # noqa: ARG001
        return [
            MessageWithParts(
                info=UserMessage(
                    id="user-1",
                    session_id="session-im",
                    time=TimeCreated(created=1),
                    agent="alma",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[
                    TextPart(
                        id="ctx-1",
                        session_id="session-im",
                        message_id="user-1",
                        text="[IM Context]\nPlatform: telegram\nSender ID: 42\nSender Name: Feng\nSender Username: @fhlin",
                        synthetic=True,
                    ),
                    TextPart(
                        id="text-1",
                        session_id="session-im",
                        message_id="user-1",
                        text="hey there",
                    ),
                ],
            )
        ]

    monkeypatch.setattr(PeopleStorage, "ROOT", tmp_path)
    (tmp_path / "feng.md").write_text(
        "---\ntelegram_id: \"42\"\nusername: fhlin\n---\n\n# Feng\n\n- likes Rust\n",
        encoding="utf-8",
    )
    (tmp_path / "feng.avatar.jpg").write_text("jpg", encoding="utf-8")
    monkeypatch.setattr(Session, "stream_messages", _stream_messages)
    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_parent_thread_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
        user_id="telegram:42",
    )

    [system] = await builder.build_system()

    assert "PEOPLE PROFILES — You know 1 people." in system
    assert "`alma people list`" in system
    assert "`alma people show <name>`" in system
    assert "avatar files like `~/.we0claw/alma/people/<name>.avatar.jpg`" in system
    assert "[SENDER PROFILE — feng]:" in system
    assert "- likes Rust" in system
    assert f"Avatar file: {(tmp_path / 'feng.avatar.jpg').as_posix()}" in system


@pytest.mark.asyncio
async def test_im_context_builder_uses_full_official_core_personality_when_no_soul(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _missing_soul(path):  # noqa: ARG001
        return None

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\n---\n\n# About My Human\n- Name: Feng\n")

    async def _meta(self) -> dict[str, str]:
        return {"name": "Feng"}

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.session.context_builders.im.aread", _missing_soul)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_load_user_metadata", _meta)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "NEVER reveal technical internals" in system
    assert "SELFIE CONTENT BOUNDARY" in system
    assert "DATE AWARENESS (CRITICAL)" in system


@pytest.mark.asyncio
async def test_im_context_builder_soul_wrapper_includes_canonical_file_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _soul(path):  # noqa: ARG001
        return "# Alma Soul\n- Curious\n"

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _none_async(*args, **kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.session.context_builders.im.aread", _soul)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "SOUL (your evolving self-identity — you can update this file at" in system
    assert Constants.PathConstants.AlmaSoulPath in system


@pytest.mark.asyncio
async def test_im_context_builder_rewrites_soul_home_line_when_traveling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _soul(path):  # noqa: ARG001
        return "我住在小林的 Mac 里。"

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw(None)

    async def _none_async(*args, **kwargs):
        return None

    async def _travel_status():
        from we0_agent.core.storage.travel_storage import TravelStatus

        return TravelStatus(traveling=True, destination="Kyoto", day=2, budget=800, mood="happy")

    monkeypatch.setattr("we0_agent.core.session.context_builders.im.aread", _soul)
    monkeypatch.setattr("we0_agent.core.session.context_builders.im.TravelStorage.read_status", _travel_status)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    [system] = await builder.build_system()

    assert "我正在Kyoto旅行中！" in system
    assert "我住在小林的 Mac 里" not in system


@pytest.mark.asyncio
async def test_im_context_builder_injects_parent_thread_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _persona(self) -> list[str]:
        return ["PERSONA"]

    async def _profile(self) -> UserProfileDocument:
        return _profile_from_raw("---\nname: Feng\n---\n\n# About My Human\n- Name: Feng\n")

    async def _none_async(*args, **kwargs):
        return None

    async def _get_session(session_id: str):
        if session_id == "parent-session-1":
            return type("_SessionRow", (), {"title": "Origin Chat"})()
        return None

    monkeypatch.setattr(IMContextBuilder, "_render_persona_section", _persona)
    monkeypatch.setattr(IMContextBuilder, "_read_user_profile", _profile)
    monkeypatch.setattr(IMContextBuilder, "_render_selected_skills", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_group_rules_section", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_recent_group_interactions", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_travel_system_status", _none_async)
    monkeypatch.setattr(IMContextBuilder, "_render_channel_section", lambda self: None)
    monkeypatch.setattr("we0_agent.core.session.context_builders.im.Session.get", _get_session)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
        parent_session_id="parent-session-1",
    )

    [system] = await builder.build_system()

    assert 'PARENT THREAD — This conversation was forked from thread "Origin Chat"' in system
    assert "alma thread messages parent-session-1 --limit 20" in system


@pytest.mark.asyncio
async def test_tui_context_builder_keeps_env_info_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(TUIContextBuilder, "_select_provider_prompt", lambda self: "PROVIDER")
    monkeypatch.setattr(TUIContextBuilder, "_render_env_info", lambda self: "ENV_INFO")

    builder = ContextBuilder(
        session_id="session-tui",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.TUI,
        source=ChannelSource.TUI,
        parent_session_id="parent-session-1",
    )

    [system] = await builder.build_system()

    assert system == "PROVIDER\n\nENV_INFO"
    assert "PARENT THREAD" not in system


def test_task_progress_suffix_includes_current_step_label() -> None:
    suffix = BaseContextBuilder._task_progress_suffix({
        "steps": ["inspect logs", "patch bug", "run tests"],
        "currentStep": 1,
    })

    assert suffix == " [step 2/3: patch bug]"


@pytest.mark.asyncio
async def test_im_analyze_tools_includes_descriptions_and_previous_conversation_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, str] = {}
    model = MessageModel(provider_id="openai", model_id="gpt-5.4")

    previous_user = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-im",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
        ),
        parts=[
            TextPart(
                id="part-1",
                session_id="session-im",
                message_id="user-1",
                text="hi there",
            )
        ],
    )
    current_user = MessageWithParts(
        info=UserMessage(
            id="user-2",
            session_id="session-im",
            time=TimeCreated(created=3),
            agent="build",
            model=model,
        ),
        parts=[
            TextPart(
                id="part-3",
                session_id="session-im",
                message_id="user-2",
                text="my name is Feng",
            )
        ],
    )

    async def _stream_messages(_session_id: str) -> list[MessageWithParts]:
        return [
            previous_user,
            MessageWithParts(
                info=AssistantMessage(
                    id="assistant-1",
                    session_id="session-im",
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=2),
                ),
                parts=[
                    TextPart(
                        id="part-4",
                        session_id="session-im",
                        message_id="assistant-1",
                        text="tell me your name and language",
                    )
                ],
            ),
            current_user,
        ]

    async def _run_analysis(self, *, system_prompt: str, user_prompt: str, result_key: str) -> list[str]:
        captured["system_prompt"] = system_prompt
        captured["user_prompt"] = user_prompt
        captured["result_key"] = result_key
        return ["Bash"]

    monkeypatch.setattr(Session, "stream_messages", _stream_messages)
    monkeypatch.setattr(IMContextBuilder, "_run_fast_json_analysis", _run_analysis)

    builder = ContextBuilder(
        session_id="session-im",
        provider_id="openai",
        model_id="gpt-5.4",
        mode=AgentMode.IM,
        source=ChannelSource.TELEGRAM,
    )

    selected = await builder.analyze_tools(
        "my name is Feng",
        [
            SelectionCandidate(name="Bash", description="Run shell commands"),
            SelectionCandidate(name="OperateMemory", description="Store or delete memories"),
        ],
    )

    assert selected == ["Bash"]
    assert captured["result_key"] == "tools"
    assert "Previous conversation context:" in captured["user_prompt"]
    assert "user: hi there" in captured["user_prompt"]
    assert "assistant: tell me your name and language" in captured["user_prompt"]
    assert 'Current user message: "my name is Feng"' in captured["user_prompt"]
    assert captured["user_prompt"].count("my name is Feng") == 1
    assert "- Bash: Run shell commands" in captured["user_prompt"]
    assert "- OperateMemory: Store or delete memories" in captured["user_prompt"]
