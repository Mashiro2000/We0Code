from types import SimpleNamespace

import pytest
from prompt_toolkit.enums import EditingMode

from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts
from we0_agent.ui.prompt import PromptMode, PromptStatus, UserInput
from we0_agent.ui.slash import (
    _KEYBOARD_SHORTCUTS,
    _INIT_PROJECT_PROMPT,
    _RewindSelector,
    _build_rewind_choices,
    compact,
    parse_slash_command_call,
    init,
    mcp,
    new,
    registry,
    resume,
    shell_mode_registry,
    tasks,
    vim,
)


def _user(message_id: str, text: str, *, created: int) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreated(created=created),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id=f"{message_id}-text",
                message_id=message_id,
                session_id="s1",
                text=text,
            )
        ],
    )


def _assistant(message_id: str, parent_id: str, *, created: int) -> MessageWithParts:
    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreatedCompleted(created=created, completed=created + 1),
            parent_id=parent_id,
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
        ),
        parts=[
            TextPart(
                id=f"{message_id}-text",
                message_id=message_id,
                session_id="s1",
                text=f"assistant-{message_id}",
            )
        ],
    )


def test_build_rewind_choices_places_current_last_after_users_in_chronological_order() -> None:
    choices = _build_rewind_choices([
        _user("u1", "first question", created=1),
        _assistant("a1", "u1", created=2),
        _user("u2", "second question", created=3),
    ])

    assert [item.message_id for item in choices] == ["u1", "u2", None]
    assert choices[-1].current is True
    assert choices[-2].preview == "second question"


def test_build_rewind_choices_skips_synthetic_only_user_messages() -> None:
    synthetic_only = MessageWithParts(
        info=UserMessage(
            id="u-synth",
            session_id="s1",
            time=TimeCreated(created=2),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id="u-synth-text",
                message_id="u-synth",
                session_id="s1",
                text="internal wake message",
                synthetic=True,
            )
        ],
    )

    choices = _build_rewind_choices([
        _user("u1", "first question", created=1),
        synthetic_only,
        _user("u2", "second question", created=3),
    ])

    assert [item.message_id for item in choices] == ["u1", "u2", None]


def test_rewind_selector_defaults_focus_to_latest_user_message() -> None:
    selector = _RewindSelector(
        _build_rewind_choices([
            _user("u1", "first question", created=1),
            _user("u2", "second question", created=2),
        ]),
        current_message_id=None,
    )

    assert selector.current().current is False
    assert selector.current().message_id == "u2"


def test_disabled_commands_are_not_registered() -> None:
    assert registry.find_command("undo") is None
    assert shell_mode_registry.find_command("undo") is None
    assert registry.find_command("rewind") is None
    assert shell_mode_registry.find_command("rewind") is None
    assert registry.find_command("redo") is None
    assert shell_mode_registry.find_command("redo") is None
    assert registry.find_command("mcp") is not None
    assert shell_mode_registry.find_command("mcp") is None
    assert registry.find_command("clear") is None
    assert shell_mode_registry.find_command("clear") is None


def test_exit_command_is_registered_with_quit_alias() -> None:
    exit_cmd = registry.find_command("exit")
    shell_exit_cmd = shell_mode_registry.find_command("exit")

    assert exit_cmd is not None
    assert shell_exit_cmd is not None
    assert registry.find_command("quit") is exit_cmd
    assert shell_mode_registry.find_command("quit") is shell_exit_cmd


def test_keyboard_shortcuts_show_current_prompt_bindings() -> None:
    assert ("Ctrl-G", "Switch between agent and shell mode") in _KEYBOARD_SHORTCUTS
    assert ("Shift-Tab", "Cycle default, accept-edits, and plan") in _KEYBOARD_SHORTCUTS
    assert ("Ctrl-X", "Activate @file line selector (#L...)") in _KEYBOARD_SHORTCUTS


def test_vim_command_is_registered_in_both_modes() -> None:
    assert registry.find_command("vim") is not None
    assert shell_mode_registry.find_command("vim") is not None


def test_init_command_is_registered_in_both_modes() -> None:
    assert registry.find_command("init") is not None
    assert shell_mode_registry.find_command("init") is not None


def test_parse_slash_command_call_keeps_valid_commands() -> None:
    assert parse_slash_command_call("/tasks") == ("tasks", "")
    assert parse_slash_command_call("/resume session_123") == ("resume", "session_123")


def test_parse_slash_command_call_ignores_absolute_paths() -> None:
    assert parse_slash_command_call("/Users/fenghuanglin/Codes/agent-loop/resources") is None
    assert parse_slash_command_call("/tmp/file.txt") is None


def test_parse_slash_command_call_keeps_known_nested_command_names() -> None:
    assert parse_slash_command_call(
        "/review/component Button",
        known_command_names={"review/component"},
    ) == ("review/component", "Button")


@pytest.mark.asyncio
async def test_init_command_runs_main_agent_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def _fake_run_command(user_input: object, *, interactive_keyboard: bool = True) -> None:
        captured["user_input"] = user_input
        captured["interactive_keyboard"] = interactive_keyboard

    monkeypatch.setattr(
        "we0_agent.ui.prompt.get_current_prompt_indicator",
        lambda: (PromptMode.AGENT, PromptStatus.DEFAULT),
    )
    app = SimpleNamespace(run_command=_fake_run_command)

    await init(app, "")

    user_input = captured.get("user_input")
    assert user_input is not None
    assert isinstance(user_input, UserInput)
    assert user_input.command == _INIT_PROJECT_PROMPT
    assert user_input.override_agent == "build"
    assert user_input.mode == PromptMode.AGENT
    assert user_input.status == PromptStatus.DEFAULT
    assert captured.get("interactive_keyboard") is True


@pytest.mark.asyncio
async def test_new_command_creates_and_switches_session(monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[str] = []
    app = SimpleNamespace(
        _session_id="session_old",
        name="we0",
        sync_session_context_tokens=lambda session_id=None: __import__("asyncio").sleep(
            0,
            result=synced.append(session_id or ""),
        ),
    )
    printed: list[object] = []
    reset_calls: list[str] = []
    welcome_calls: list[tuple[str, str]] = []

    async def _fake_create() -> object:
        return SimpleNamespace(id="session_new")

    monkeypatch.setattr("we0_agent.ui.slash.Session.create", _fake_create)
    monkeypatch.setattr("we0_agent.ui.slash.reset_terminal_view", lambda: reset_calls.append("reset"))
    monkeypatch.setattr("we0_agent.ui.slash.console.print", lambda *args, **kwargs: printed.append(args))
    monkeypatch.setattr(
        "we0_agent.ui.slash.print_welcome_card",
        lambda **kwargs: welcome_calls.append((kwargs["name"], kwargs["session_id"])),
    )

    await new(app, "")

    assert app._session_id == "session_new"
    assert synced == ["session_new"]
    assert reset_calls == ["reset"]
    assert welcome_calls == [("we0", "session_new")]
    assert printed == []


@pytest.mark.asyncio
async def test_resume_command_switches_session_and_repaints(monkeypatch: pytest.MonkeyPatch) -> None:
    app = SimpleNamespace(_session_id="session_old", name="we0")
    printed: list[object] = []
    repainted: list[tuple[str, bool, str]] = []
    synced: list[str] = []

    async def _fake_get(session_id: str) -> object:
        assert session_id == "session_new"
        return SimpleNamespace(id="session_new", title="Title", project_id="project-1")

    async def _fake_repaint_session_transcript(
        session_id: str,
        *,
        show_welcome: bool = False,
        app_name: str = "we0",
    ) -> None:
        repainted.append((session_id, show_welcome, app_name))

    monkeypatch.setattr("we0_agent.ui.slash.Session.get", _fake_get)
    monkeypatch.setattr("we0_agent.ui.slash.Instance.project", lambda: SimpleNamespace(id="project-1"))
    monkeypatch.setattr("we0_agent.ui.slash.repaint_session_transcript", _fake_repaint_session_transcript)
    monkeypatch.setattr("we0_agent.ui.slash.console.print", lambda *args, **kwargs: printed.append(args))
    app.sync_session_context_tokens = lambda session_id=None: __import__("asyncio").sleep(0, result=synced.append(session_id or ""))

    await resume(app, "session_new")

    assert app._session_id == "session_new"
    assert repainted == [("session_new", True, "we0")]
    assert synced == ["session_new"]
    assert printed == []


def test_tasks_command_opens_tasks_panel(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    printed: list[object] = []
    app = SimpleNamespace(open_tasks_panel=lambda: opened.append("open"))

    monkeypatch.setattr("we0_agent.ui.slash.console.print", lambda *args, **kwargs: printed.append(args))

    tasks(app, "")

    assert opened == ["open"]
    assert printed == []


@pytest.mark.asyncio
async def test_mcp_command_opens_mcp_panel(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    printed: list[object] = []
    app = SimpleNamespace(open_mcp_panel=lambda: opened.append("open"))

    monkeypatch.setattr("we0_agent.ui.slash.console.print", lambda *args, **kwargs: printed.append(args))

    await mcp(app, "")

    assert opened == ["open"]
    assert printed == []


@pytest.mark.asyncio
async def test_mcp_command_enables_named_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bool]] = []
    printed: list[str] = []

    async def _set_enabled(server_name: str, enabled: bool) -> str:
        calls.append((server_name, enabled))
        return f"{server_name} enabled"

    monkeypatch.setattr(
        "we0_agent.ui.mcp_panel.McpPanelActions.set_enabled",
        _set_enabled,
    )
    monkeypatch.setattr(
        "we0_agent.ui.slash.console.print",
        lambda message, *args, **kwargs: printed.append(str(message)),
    )

    app = SimpleNamespace(open_mcp_panel=lambda: None)

    await mcp(app, "enable context7")

    assert calls == [("context7", True)]
    assert len(printed) == 1


def test_vim_command_toggles_editor_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    printed: list[str] = []
    app = SimpleNamespace(toggle_editor_mode=lambda: EditingMode.VI)

    monkeypatch.setattr(
        "we0_agent.ui.slash.console.print",
        lambda message, *args, **kwargs: printed.append(str(message)),
    )

    vim(app, "")

    assert any("Editor mode set to vim." in line for line in printed)


def test_vim_command_supports_explicit_off(monkeypatch: pytest.MonkeyPatch) -> None:
    printed: list[str] = []
    seen: list[EditingMode] = []
    app = SimpleNamespace(set_editor_mode=lambda mode: seen.append(mode) or mode)

    monkeypatch.setattr(
        "we0_agent.ui.slash.console.print",
        lambda message, *args, **kwargs: printed.append(str(message)),
    )

    vim(app, "off")

    assert seen == [EditingMode.EMACS]
    assert any("Editor mode set to standard." in line for line in printed)


@pytest.mark.asyncio
async def test_compact_command_runs_session_compaction() -> None:
    prompts: list[str] = []

    async def _run_compaction(prompt: str = "") -> None:
        prompts.append(prompt)

    app = SimpleNamespace(run_compaction=_run_compaction)

    await compact(app, "keep next steps explicit")

    assert prompts == ["keep next steps explicit"]
