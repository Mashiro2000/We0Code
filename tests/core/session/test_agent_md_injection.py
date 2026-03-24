import pytest
from types import SimpleNamespace

from we0_agent.core.session.helper.loop_helper import inject_system_reminders, messages_to_model
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts


def _user_message(message_id: str, text: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=MessageModel(provider_id="provider", model_id="model"),
        ),
        parts=[TextPart(id=f"{message_id}-part", session_id="session-1", message_id=message_id, text=text)],
    )


@pytest.mark.asyncio
async def test_inject_system_reminders_persists_agent_md_on_first_user_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    agent_path = tmp_path / "AGENTS.md"
    agent_path.write_text("### Test\n+ hello", encoding="utf-8")

    msgs = [_user_message("u1", "first"), _user_message("u2", "second")]
    persisted_parts = []

    async def _fake_update_part(part) -> None:
        persisted_parts.append(part)

    monkeypatch.setattr("we0_agent.core.project.instance.Instance.worktree", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.project.instance.Instance.directory", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_part", _fake_update_part)
    monkeypatch.setattr("we0_agent.core.session.tool_resolver.ToolResolver.supports_feature", lambda *_args, **_kwargs: False)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.skill_watcher.consume", lambda: None)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.cron_dispatcher.drain", lambda _session_id: [])

    injected, _tool_references = await inject_system_reminders(
        msgs=msgs,
        session_id="session-1",
        step=1,
        last_finished=None,
        provider_id="provider",
        model_id="model",
    )

    assert len(persisted_parts) == 1
    assert persisted_parts[0].message_id == "u1"
    assert persisted_parts[0].synthetic is True
    assert persisted_parts[0].metadata == {
        "source": "agent_md",
        "path": agent_path.as_posix(),
    }
    assert "Additional instructions were loaded from" in persisted_parts[0].text
    assert "### Test\n+ hello" in persisted_parts[0].text
    assert isinstance(injected[0].parts[0], TextPart)
    assert injected[0].parts[0].text == persisted_parts[0].text
    assert isinstance(injected[1].parts[0], TextPart)
    assert injected[1].parts[0].text == "second"

    reinjected, _tool_references = await inject_system_reminders(
        msgs=injected,
        session_id="session-1",
        step=1,
        last_finished=None,
        provider_id="provider",
        model_id="model",
    )

    assert isinstance(reinjected[0].parts[0], TextPart)
    assert reinjected[0].parts[0].text == persisted_parts[0].text
    assert len(reinjected[0].parts) == 2
    assert len(persisted_parts) == 1


@pytest.mark.asyncio
async def test_inject_system_reminders_skips_when_agent_md_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    msgs = [_user_message("u1", "first")]
    persisted_parts = []

    async def _fake_update_part(part) -> None:
        persisted_parts.append(part)

    monkeypatch.setattr("we0_agent.core.project.instance.Instance.worktree", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.project.instance.Instance.directory", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_part", _fake_update_part)
    monkeypatch.setattr("we0_agent.core.session.tool_resolver.ToolResolver.supports_feature", lambda *_args, **_kwargs: False)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.skill_watcher.consume", lambda: None)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.cron_dispatcher.drain", lambda _session_id: [])

    injected, _tool_references = await inject_system_reminders(
        msgs=msgs,
        session_id="session-1",
        step=1,
        last_finished=None,
        provider_id="provider",
        model_id="model",
    )

    assert isinstance(injected[0].parts[0], TextPart)
    assert injected[0].parts[0].text == "first"


@pytest.mark.asyncio
async def test_inject_system_reminders_does_not_inline_cron_payloads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    msgs = [_user_message("u1", "first")]

    async def _noop_update_part(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr("we0_agent.core.project.instance.Instance.worktree", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.project.instance.Instance.directory", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_part", _noop_update_part)
    monkeypatch.setattr("we0_agent.core.session.tool_resolver.ToolResolver.supports_feature", lambda *_args, **_kwargs: False)
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.skill_watcher.consume", lambda: None)
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.cron_dispatcher.drain",
        lambda _session_id: [SimpleNamespace(to_system_reminder=lambda: "<system-reminder>cron</system-reminder>")],
    )

    injected, _tool_references = await inject_system_reminders(
        msgs=msgs,
        session_id="session-1",
        step=1,
        last_finished=None,
        provider_id="provider",
        model_id="model",
    )

    text_parts = [part for part in injected[0].parts if isinstance(part, TextPart)]
    assert len(text_parts) == 1
    assert text_parts[0].text == "first"


@pytest.mark.asyncio
async def test_inject_system_reminders_after_compaction_groups_persistent_context_on_anchor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    agent_path = tmp_path / "AGENTS.md"
    agent_path.write_text("### Test\n+ hello", encoding="utf-8")

    model = MessageModel(provider_id="provider", model_id="model")
    compaction_user = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="build",
            model=model,
        ),
        parts=[CompactionPart(id="cp1", session_id="session-1", message_id="u1", auto=False)],
    )
    summary = MessageWithParts(
        info=AssistantMessage(
            id="a1",
            session_id="session-1",
            parent_id="u1",
            provider_id="provider",
            model_id="model",
            agent="compaction",
            path=MessagePath(cwd=tmp_path.as_posix(), root=tmp_path.as_posix()),
            time=TimeCreatedCompleted(created=2, completed=3),
            finish="stop",
            summary=True,
        ),
        parts=[TextPart(id="a1-p1", session_id="session-1", message_id="a1", text="summary text")],
    )
    new_user = _user_message("u2", "你有什么工具")
    persisted_parts = []

    async def _fake_update_part(part) -> None:
        persisted_parts.append(part)

    async def _fake_get_tools(*, session_id: str | None = None):
        assert session_id == "session-1"
        return [
            SimpleNamespace(name="Read"),
            SimpleNamespace(name="Write"),
        ]

    monkeypatch.setattr("we0_agent.core.project.instance.Instance.worktree", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.project.instance.Instance.directory", lambda: tmp_path.as_posix())
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.Session.update_part", _fake_update_part)
    monkeypatch.setattr("we0_agent.core.session.tool_resolver.ToolResolver.supports_feature", lambda *_args, **_kwargs: True)
    monkeypatch.setattr("we0_agent.core.mcp.mcp_manager.MCPServerManager.get_tools", _fake_get_tools)
    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.MCPServerManager.get_lazy_tool_names",
        lambda _tools, session_id=None: {"Read", "Write"},
    )
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.notification_manager.drain", lambda _session_id: [])
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.skill_watcher.consume", lambda: None)
    monkeypatch.setattr(
        "we0_agent.core.session.helper.loop_helper.skill_scanner.to_system_reminder",
        lambda: "The following skills are available for use with the Skill tool:\n\n- skill-creator: create skills",
    )
    monkeypatch.setattr("we0_agent.core.session.helper.loop_helper.cron_dispatcher.drain", lambda _session_id: [])

    injected, _tool_references = await inject_system_reminders(
        msgs=[compaction_user, summary, new_user],
        session_id="session-1",
        step=1,
        last_finished=summary.info if isinstance(summary.info, AssistantMessage) else None,
        provider_id="provider",
        model_id="model",
    )

    model_messages = messages_to_model(injected)

    assert [m["role"] for m in model_messages] == ["user", "assistant", "user"]
    assert model_messages[0]["content"] == [
        {
            "type": "text",
            "text": (
                "<system-reminder>\n"
                f"Additional instructions were loaded from {agent_path.as_posix()}.\n\n"
                "### Test\n+ hello\n"
                "</system-reminder>"
            ),
        },
        {
            "type": "text",
            "text": "<available-deferred-tools>\nRead\nWrite\n</available-deferred-tools>",
        },
        {
            "type": "text",
            "text": (
                "<system-reminder>\n"
                "The following skills are available for use with the Skill tool:\n\n"
                "- skill-creator: create skills\n"
                "</system-reminder>"
            ),
        },
    ]
    assert model_messages[1] == {"role": "assistant", "content": "summary text"}
    assert model_messages[2] == {"role": "user", "content": "你有什么工具"}
    assert all(part.message_id == "u1" for part in persisted_parts)
