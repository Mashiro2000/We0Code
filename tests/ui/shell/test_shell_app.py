import asyncio
from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, TypedDict, cast

import pytest
from prompt_toolkit.enums import EditingMode
from rich.text import Text

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.new_ui.host_types import PromptInputValue
from we0_agent.new_ui.surface_status import LiveSurfaceStatus, PromptSurfaceStatus
from we0_agent.ui.shell_app import PendingShellContext, Shell
from we0_agent.ui.prompt import CustomPromptSession, PromptMode, PromptStatus, UserInput, get_context_tokens
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    FilePart,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.status import StatusBusy
from we0_agent.ui.tasks.models import TaskItem, TaskSnapshot


class _EditingPromptSession(CustomPromptSession):
    def __init__(self, seen: list[EditingMode]) -> None:
        self._seen = seen

    def set_editing_mode(self, editing_mode: EditingMode) -> EditingMode:
        self._seen.append(editing_mode)
        return editing_mode

    def snapshot(self, *, viewport: Any = None) -> Any:
        _ = viewport
        raise NotImplementedError

    def status(self) -> PromptSurfaceStatus:
        return PromptSurfaceStatus()


class _BuildPromptInputCall(TypedDict):
    session_id: str
    override_agent: str | None
    use_session_agent: bool


class _RunPromptFlowCall(TypedDict):
    session_id: str
    prompt_input: PromptInput
    interactive_keyboard: bool
    processing_status: str


@dataclass(slots=True)
class _ProtocolPromptInput(PromptInputValue):
    mode: PromptMode
    command: str
    status: PromptStatus = PromptStatus.DEFAULT
    override_agent: str | None = None
    override_model: MessageModel | None = None
    switch_session_id: str | None = None
    resume_background_live_view: bool = False
    images: list[dict[str, Any]] = field(default_factory=list)
    system_reminders: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.command or self.images or self.switch_session_id or self.resume_background_live_view)


@pytest.fixture(autouse=True)
def _reset_foreground_session() -> Iterator[None]:
    foreground_session_store.clear()
    yield
    foreground_session_store.clear()


@pytest.mark.asyncio
async def test_ensure_session_creates_once(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell()
    created_ids: list[str] = []

    async def _fake_create() -> object:
        new_id = f"session_{len(created_ids) + 1}"
        created_ids.append(new_id)
        return SimpleNamespace(id=new_id)

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.create", _fake_create)

    first_id, first_created = await shell._ensure_session()
    second_id, second_created = await shell._ensure_session()

    assert first_id == "session_1"
    assert first_created is True
    assert second_id == "session_1"
    assert second_created is False
    assert created_ids == ["session_1"]


@pytest.mark.asyncio
async def test_ensure_session_reuses_existing_session() -> None:
    shell = Shell(session_id="session_existing")

    session_id, created = await shell._ensure_session()

    assert session_id == "session_existing"
    assert created is False


@pytest.mark.asyncio
async def test_ensure_session_recovers_team_runtime_once(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    seen: list[str] = []

    async def _fake_recover(session_id: str) -> bool:
        seen.append(session_id)
        return True

    monkeypatch.setattr("we0_agent.ui.shell_app.TeamRuntimeRecovery.recover_for_session", _fake_recover)

    first_id, first_created = await shell._ensure_session()
    second_id, second_created = await shell._ensure_session()

    assert first_id == "session_existing"
    assert second_id == "session_existing"
    assert first_created is False
    assert second_created is False
    assert seen == ["session_existing"]


@pytest.mark.asyncio
async def test_sync_session_context_tokens_loads_visible_total(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_load(session_id: str) -> int:
        assert session_id == "session_existing"
        return 42

    monkeypatch.setattr("we0_agent.ui.shell_app.load_session_visible_token_total", _fake_load)

    total = await shell.sync_session_context_tokens()

    assert total == 42
    assert get_context_tokens() == 42


@pytest.mark.asyncio
async def test_switch_foreground_session_repaints_and_updates_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="lead-session")
    seen: list[str] = []

    async def _fake_recover(session_id: str) -> None:
        seen.append(f"recover:{session_id}")

    async def _fake_repaint(session_id: str, *, show_welcome: bool = False, app_name: str = "we0") -> None:
        seen.append(f"repaint:{session_id}:{show_welcome}:{app_name}")

    async def _fake_sync(session_id: str | None = None) -> int:
        seen.append(f"sync:{session_id}")
        return 0

    async def _fake_last_model(session_id: str) -> MessageModel:
        assert session_id == "worker-session"
        return MessageModel(provider_id="openai", model_id="gpt-5.4")

    monkeypatch.setattr(shell, "_recover_team_runtime", _fake_recover)
    monkeypatch.setattr("we0_agent.ui.shell_app.repaint_session_transcript", _fake_repaint)
    monkeypatch.setattr(shell, "sync_session_context_tokens", _fake_sync)
    monkeypatch.setattr("we0_agent.ui.shell_app.Session.get_last_model", _fake_last_model)

    await shell._switch_foreground_session("worker-session")

    assert shell._session_id == "worker-session"
    assert foreground_session_store.current() == "worker-session"
    assert seen == [
        "recover:worker-session",
        "repaint:worker-session:True:we0",
        "sync:worker-session",
    ]


@pytest.mark.asyncio
async def test_switch_foreground_session_suppresses_recent_team_notices_after_repaint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="tester-session")
    suppressed_ids: list[str] = []
    shell._prompt_session = cast(Any, SimpleNamespace(
        suppress_rendered_team_notice_ids=lambda notice_ids: suppressed_ids.extend(notice_ids),
    ))

    async def _fake_recover(_session_id: str) -> None:
        return None

    async def _fake_repaint(_session_id: str, *, show_welcome: bool = False, app_name: str = "we0") -> None:
        _ = (show_welcome, app_name)
        return None

    async def _fake_stream_recent_team_notice_parts(_session_id: str, *, limit: int = 8) -> list[TextPart]:
        assert _session_id == "lead-session"
        assert limit == 8
        return [
            TextPart(
                id="team-notice-1",
                message_id="team-message-1",
                session_id="lead-session",
                text="notice 1",
                synthetic=True,
                metadata={"source": "team_message"},
            ),
            TextPart(
                id="team-notice-2",
                message_id="team-message-2",
                session_id="lead-session",
                text="notice 2",
                synthetic=True,
                metadata={"source": "team_message"},
            ),
        ]

    async def _fake_sync(_session_id: str | None = None) -> int:
        return 0

    async def _fake_last_model(_session_id: str) -> MessageModel:
        return MessageModel(provider_id="openai", model_id="gpt-5.4")

    monkeypatch.setattr(shell, "_recover_team_runtime", _fake_recover)
    monkeypatch.setattr("we0_agent.ui.shell_app.repaint_session_transcript", _fake_repaint)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Session.stream_recent_team_notice_parts",
        _fake_stream_recent_team_notice_parts,
    )
    monkeypatch.setattr(shell, "sync_session_context_tokens", _fake_sync)
    monkeypatch.setattr("we0_agent.ui.shell_app.Session.get_last_model", _fake_last_model)

    await shell._switch_foreground_session("lead-session")

    assert suppressed_ids == ["team-notice-1", "team-notice-2"]


@pytest.mark.asyncio
async def test_build_prompt_input_uses_last_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_get_last_user_agent(_session_id: str) -> str | None:
        return "plan"

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.get_last_user_agent", _fake_get_last_user_agent)

    prompt_input = await shell._build_prompt_input(
        session_id="session_existing",
        model=MessageModel(provider_id="p", model_id="m"),
        parts=[TextPart(id="", message_id="", session_id="", text="hello")],
    )

    assert prompt_input.agent == "plan"
    assert prompt_input.mode == AgentMode.TUI
    assert prompt_input.source == ChannelSource.TUI


@pytest.mark.asyncio
async def test_build_prompt_input_allows_default_agent_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_get_last_user_agent(_session_id: str) -> str | None:
        return None

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.get_last_user_agent", _fake_get_last_user_agent)

    prompt_input = await shell._build_prompt_input(
        session_id="session_existing",
        model=MessageModel(provider_id="p", model_id="m"),
        parts=[TextPart(id="", message_id="", session_id="", text="hello")],
    )

    assert prompt_input.agent is None
    assert prompt_input.mode == AgentMode.TUI
    assert prompt_input.source == ChannelSource.TUI


def test_set_editor_mode_updates_active_prompt_session() -> None:
    shell = Shell(session_id="session_existing")
    seen: list[EditingMode] = []
    shell._prompt_session = cast(Any, _EditingPromptSession(seen))

    result = shell.set_editor_mode(EditingMode.VI)

    assert result == EditingMode.VI
    assert shell.editor_mode == EditingMode.VI
    assert seen == [EditingMode.VI]


@pytest.mark.asyncio
async def test_resolve_user_parts_prepends_image_file_parts() -> None:
    shell = Shell(session_id="session_existing")
    user_input = UserInput(
        mode=PromptMode.AGENT,
        command="describe this",
        images=[{"type": "base64", "media_type": "image/png", "data": "Zm9v", "filename": "clip.png"}],
    )

    parts = await shell._resolve_user_parts(user_input)

    assert isinstance(parts[0], FilePart)
    assert parts[0].mime == "image/png"
    assert parts[0].filename == "clip.png"
    assert parts[0].url == "data:image/png;base64,Zm9v"
    assert isinstance(parts[1], TextPart)
    assert parts[1].text == "describe this"


@pytest.mark.asyncio
async def test_resolve_user_parts_injects_pending_shell_context_once() -> None:
    shell = Shell(session_id="session_existing")
    shell._pending_shell_context = PendingShellContext(
        command="ls",
        stdout="file_a\nfile_b\n",
        stderr="",
        exit_code=0,
        inject=True,
    )

    first_parts = await shell._resolve_user_parts(UserInput(mode=PromptMode.AGENT, command="看下目录"))
    second_parts = await shell._resolve_user_parts(UserInput(mode=PromptMode.AGENT, command="再说一次"))

    assert isinstance(first_parts[0], TextPart)
    assert "The user previously executed the following bash command in shell mode:" in first_parts[0].text
    assert "```bash\nls\n```" in first_parts[0].text
    assert "stdout:" in first_parts[0].text
    assert "file_a\nfile_b" in first_parts[0].text
    assert "exit_code: 0" in first_parts[0].text
    assert isinstance(first_parts[1], TextPart)
    assert first_parts[1].text == "看下目录"
    assert len(second_parts) == 1
    assert isinstance(second_parts[0], TextPart)
    assert second_parts[0].text == "再说一次"


@pytest.mark.asyncio
async def test_resolve_user_parts_injects_system_reminders_from_plan_exit() -> None:
    shell = Shell(session_id="session_existing")
    reminder = "<system-reminder>Plan mode has been exited. Continue in normal execution mode instead of planning mode.</system-reminder>"
    user_input = UserInput(
        mode=PromptMode.AGENT,
        command="帮我实现一下",
        system_reminders=[reminder],
    )

    parts = await shell._resolve_user_parts(user_input)

    reminder_parts = [p for p in parts if isinstance(p, TextPart) and "Plan mode has been exited" in p.text]
    assert len(reminder_parts) == 1
    assert reminder_parts[0].text == reminder
    text_parts = [p for p in parts if isinstance(p, TextPart) and p.text == "帮我实现一下"]
    assert len(text_parts) == 1


@pytest.mark.asyncio
async def test_resolve_user_parts_injects_system_reminders_before_user_command() -> None:
    shell = Shell(session_id="session_existing")
    reminder = "<system-reminder>Plan mode has been exited.</system-reminder>"
    user_input = UserInput(
        mode=PromptMode.AGENT,
        command="继续做",
        system_reminders=[reminder],
    )

    parts = await shell._resolve_user_parts(user_input)

    texts = [p.text for p in parts if isinstance(p, TextPart)]
    reminder_idx = next(i for i, t in enumerate(texts) if "Plan mode has been exited" in t)
    command_idx = next(i for i, t in enumerate(texts) if t == "继续做")
    assert reminder_idx < command_idx


@pytest.mark.asyncio
async def test_resolve_user_parts_accepts_protocol_prompt_input() -> None:
    shell = Shell(session_id="session_existing")

    parts = await shell._resolve_user_parts(
        _ProtocolPromptInput(
            mode=PromptMode.AGENT,
            command="继续做",
            system_reminders=["<system-reminder>Plan mode has been exited.</system-reminder>"],
        )
    )

    texts = [p.text for p in parts if isinstance(p, TextPart)]
    assert texts == [
        "<system-reminder>Plan mode has been exited.</system-reminder>",
        "继续做",
    ]


@pytest.mark.asyncio
async def test_resolve_user_parts_skips_non_injectable_shell_context() -> None:
    shell = Shell(session_id="session_existing")
    shell._pending_shell_context = PendingShellContext(
        command="你看下这个目录情况呢",
        stdout="",
        stderr="sh: command not found: 你看下这个目录情况呢\n",
        exit_code=127,
        inject=False,
    )

    parts = await shell._resolve_user_parts(UserInput(mode=PromptMode.AGENT, command="继续"))

    assert len(parts) == 1
    assert isinstance(parts[0], TextPart)
    assert parts[0].text == "继续"


@pytest.mark.asyncio
async def test_run_exits_on_reserved_exit_command(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    printed: list[object] = []

    async def _noop_async() -> None:
        return None

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._returned = False

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> object:
            if self._returned:
                raise AssertionError("prompt() should only be called once")
            self._returned = True
            return UserInput(mode=PromptMode.AGENT, command="/exit")

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_switch_foreground_session", lambda *_args, **_kwargs: _noop_async())
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: printed.append(args))

    result = await shell.run()

    assert result is True
    assert ("Bye!",) in printed
    assert ("Resume this session with:",) in printed
    assert ("we0 --resume session_existing",) in printed


@pytest.mark.asyncio
async def test_run_with_existing_session_repaints_transcript_before_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    seen: list[str] = []

    async def _noop_async() -> None:
        return None

    async def _fake_switch_foreground_session(session_id: str, *, repaint: bool = True) -> None:
        seen.append(f"switch:{session_id}:{repaint}")

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._returned = False

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> object:
            if self._returned:
                raise AssertionError("prompt() should only be called once")
            self._returned = True
            seen.append("prompt")
            return UserInput(mode=PromptMode.AGENT, command="/exit")

    monkeypatch.setattr(shell, "_switch_foreground_session", _fake_switch_foreground_session)
    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: seen.append("welcome"))
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.console.print",
        lambda *args, **kwargs: seen.append("blank" if not args else f"print:{args[0]}"),
    )

    result = await shell.run()

    assert result is True
    assert seen[:4] == ["switch:session_existing:True", "blank", "blank", "prompt"]


@pytest.mark.asyncio
async def test_run_slash_command_rejects_unknown_commands_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    printed: list[str] = []

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.console.print",
        lambda message, *args, **kwargs: printed.append(str(message)),
    )

    await shell._run_slash_command("tasjs", "")

    assert any('Unknown slash command "/tasjs"' in line for line in printed)


@pytest.mark.asyncio
async def test_run_slash_command_executes_markdown_command(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        Constants.PathConstants,
        "We0clawDir",
        str(tmp_path / ".we0claw-global"),
    )
    command_dir = tmp_path / ".we0claw" / "commands" / "review"
    command_dir.mkdir(parents=True)
    (command_dir / "component.md").write_text(
        "\n".join([
            "---",
            "description: Review component",
            "agent: build",
            "model: openai/gpt-5",
            "---",
            "",
            "Review $1 in $2",
        ]),
        encoding="utf-8",
    )

    monkeypatch.setattr("we0_agent.ui.shell_app.Instance.directory", lambda: str(tmp_path))
    monkeypatch.setattr(
        "we0_agent.ui.prompt.get_current_prompt_indicator",
        lambda: (PromptMode.AGENT, PromptStatus.DEFAULT),
    )

    shell = Shell(session_id="session_existing")
    captured: dict[str, object] = {}

    async def _fake_run_command(user_input: object, *, interactive_keyboard: bool = True) -> bool:
        captured["user_input"] = user_input
        captured["interactive_keyboard"] = interactive_keyboard
        return True

    monkeypatch.setattr(shell, "run_command", _fake_run_command)

    await shell._run_slash_command("review/component", "Button src/components extra")

    user_input = captured.get("user_input")
    assert isinstance(user_input, UserInput)
    assert user_input.command == "Review Button in src/components extra"
    assert user_input.override_agent == "build"
    assert user_input.override_model == MessageModel(provider_id="openai", model_id="gpt-5")
    assert captured["interactive_keyboard"] is True


@pytest.mark.asyncio
async def test_handle_live_command_summarizes_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.build_task_snapshot",
        lambda: TaskSnapshot(
            shells=(
                TaskItem(
                    key="shell:s1",
                    kind="shell",
                    id="s1",
                    title="sleep 10",
                    status="running",
                    duration=3.0,
                    output_file="",
                    command="sleep 10",
                ),
            ),
            agents=(),
        ),
    )

    message = await shell._handle_live_command("/tasks")

    assert message is not None
    assert "Background tasks: 1 active shell" in message
    assert "- sleep 10 (running)" in message
    assert "foreground" in message


@pytest.mark.asyncio
async def test_handle_live_command_rejects_non_tasks_slash_commands() -> None:
    shell = Shell(session_id="session_existing")

    message = await shell._handle_live_command("/model")

    assert message == (
        "/model is not available while a command is running. "
        "Wait for the current run to finish or press Esc to stop it."
    )


@pytest.mark.asyncio
async def test_handle_live_command_rejects_unknown_slash_commands() -> None:
    shell = Shell(session_id="session_existing")

    message = await shell._handle_live_command("/does-not-exist")

    assert message == 'Unknown slash command "/does-not-exist".'


@pytest.mark.asyncio
async def test_run_compaction_rejects_missing_session(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id=None)
    printed: list[str] = []

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.console.print",
        lambda message, *args, **kwargs: printed.append(str(message)),
    )

    result = await shell.run_compaction()

    assert result is False
    assert any("No active session to summarize." in line for line in printed)


@pytest.mark.asyncio
async def test_run_plan_command_creates_plan_user_message_and_enters_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    captured_command: str | None = None
    build_kwargs: _BuildPromptInputCall | None = None
    run_kwargs: _RunPromptFlowCall | None = None
    prompt_input = PromptInput(session_id="session_existing", agent="plan")

    monkeypatch.setattr(shell, "_ensure_session", lambda: __import__("asyncio").sleep(0, result=("session_existing", False)))
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )

    async def _fake_resolve_prompt_parts(command: str) -> list[TextPart]:
        nonlocal captured_command
        captured_command = command
        return [TextPart(id="", message_id="", session_id="", text=command)]

    async def _fake_build_prompt_input(
        *,
        session_id: str,
        model: MessageModel,
        parts: list[object],
        no_reply: bool = False,
        override_agent: str | None = None,
        use_session_agent: bool = True,
    ) -> PromptInput:
        del model, parts, no_reply
        nonlocal build_kwargs
        build_kwargs = {
            "session_id": session_id,
            "override_agent": override_agent,
            "use_session_agent": use_session_agent,
        }
        return prompt_input

    async def _fake_run_prompt_flow(
        *,
        session_id: str,
        prompt_input: PromptInput,
        interactive_keyboard: bool,
        processing_status: str = "responding",
        streaming_updates: bool = True,
        request_tokens: int | None = None,
        submitted_user_renderable: object | None = None,
    ) -> bool:
        del streaming_updates, request_tokens, submitted_user_renderable
        nonlocal run_kwargs
        run_kwargs = {
            "session_id": session_id,
            "prompt_input": prompt_input,
            "interactive_keyboard": interactive_keyboard,
            "processing_status": processing_status,
        }
        return True

    monkeypatch.setattr("we0_agent.ui.shell_app.resolve_prompt_parts", _fake_resolve_prompt_parts)
    monkeypatch.setattr(shell, "_build_prompt_input", _fake_build_prompt_input)
    monkeypatch.setattr(shell, "_run_prompt_flow", _fake_run_prompt_flow)

    await shell._run_plan_command("make a rollout plan")

    assert build_kwargs is not None
    assert build_kwargs["session_id"] == "session_existing"
    assert build_kwargs["override_agent"] == "plan"
    assert build_kwargs["use_session_agent"] is False
    assert captured_command == "make a rollout plan"
    assert run_kwargs is not None
    assert run_kwargs["session_id"] == "session_existing"
    assert run_kwargs["prompt_input"] is prompt_input
    assert run_kwargs["interactive_keyboard"] is True
    assert run_kwargs["processing_status"] == "responding"


@pytest.mark.asyncio
async def test_run_shell_command_captures_stdout_for_next_agent_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    printed_stdout: list[str] = []
    printed_stderr: list[str] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return (b"file_a\nfile_b\n", b"")

    async def _fake_create_subprocess_shell(*args: object, **kwargs: object) -> object:
        return _FakeProc()

    monkeypatch.setattr("we0_agent.ui.shell_app.asyncio.create_subprocess_shell", _fake_create_subprocess_shell)
    monkeypatch.setattr("builtins.print", lambda text="", end="\n", file=None: (printed_stderr if file is not None else printed_stdout).append(str(text)))

    await shell._run_shell_command("ls")

    assert printed_stdout == ["file_a\nfile_b\n"]
    assert printed_stderr == []
    assert shell._pending_shell_context is not None
    assert shell._pending_shell_context.command == "ls"
    assert shell._pending_shell_context.stdout == "file_a\nfile_b\n"
    assert shell._pending_shell_context.stderr == ""
    assert shell._pending_shell_context.exit_code == 0
    assert shell._pending_shell_context.inject is True


@pytest.mark.asyncio
async def test_run_shell_command_does_not_inject_shell_error_like_natural_language(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")

    class _FakeProc:
        returncode = 127

        async def communicate(self) -> tuple[bytes, bytes]:
            return (b"", "sh: command not found: \xe4\xbd\xa0\xe5\xa5\xbd\n".encode("utf-8"))

    async def _fake_create_subprocess_shell(*args: object, **kwargs: object) -> object:
        return _FakeProc()

    monkeypatch.setattr("we0_agent.ui.shell_app.asyncio.create_subprocess_shell", _fake_create_subprocess_shell)
    monkeypatch.setattr("builtins.print", lambda *args, **kwargs: None)

    await shell._run_shell_command("你好")

    assert shell._pending_shell_context is not None
    assert shell._pending_shell_context.inject is False
    assert shell._pending_shell_context.exit_code == 127


@pytest.mark.asyncio
async def test_run_handles_plan_status_with_dedicated_plan_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    planned: list[str] = []

    async def _noop_async() -> None:
        return None

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._returned = False

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> UserInput:
            if self._returned:
                raise EOFError
            self._returned = True
            return UserInput(mode=PromptMode.AGENT, command="plan this", status=PromptStatus.PLAN)

    async def _fake_run_plan_command(command: str) -> None:
        planned.append(command)
        return None

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_switch_foreground_session", lambda *_args, **_kwargs: _noop_async())
    monkeypatch.setattr(shell, "_run_plan_command", _fake_run_plan_command)
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell.run()

    assert result is True
    assert planned == ["plan this"]


@pytest.mark.asyncio
async def test_run_inserts_blank_line_before_next_prompt_after_agent_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    events: list[object] = []

    async def _noop_async() -> None:
        return None

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._calls = 0

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> UserInput:
            self._calls += 1
            events.append(f"prompt:{self._calls}")
            if self._calls == 1:
                return UserInput(mode=PromptMode.AGENT, command="test")
            raise EOFError

    async def _fake_run_command(user_input: object, *, interactive_keyboard: bool = True) -> bool:
        command = getattr(user_input, "command", user_input)
        events.append(("run_command", command, interactive_keyboard))
        return True

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_switch_foreground_session", lambda *_args, **_kwargs: _noop_async())
    monkeypatch.setattr(shell, "run_command", _fake_run_command)
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.console.print",
        lambda *args, **kwargs: events.append(("print", args)),
    )

    result = await shell.run()

    assert result is True
    prompt_2_index = events.index("prompt:2")
    assert events[prompt_2_index - 1] == ("print", ())
    assert events[prompt_2_index - 2] == ("print", ())
    assert events[prompt_2_index - 3] == ("run_command", "test", True)


@pytest.mark.asyncio
async def test_run_switches_to_background_live_view_when_prompt_requests_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="tester-session")
    events: list[object] = []

    async def _noop_async() -> None:
        return None

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._calls = 0

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> UserInput:
            self._calls += 1
            if self._calls == 1:
                return UserInput(
                    mode=PromptMode.AGENT,
                    command="",
                    resume_background_live_view=True,
                )
            raise EOFError

    async def _fake_watch_resumed_session() -> None:
        events.append("watch")

    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_switch_foreground_session", lambda *_args, **_kwargs: _noop_async())
    monkeypatch.setattr(shell, "_watch_resumed_session", _fake_watch_resumed_session)
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell.run()

    assert result is True
    assert events == ["watch"]


@pytest.mark.asyncio
async def test_watch_resumed_session_hides_footer_for_background_live_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    captured: dict[str, object] = {}

    class _FakeLiveView:
        def __init__(self, **kwargs: object) -> None:
            config = cast(Any, kwargs["config"])
            captured["interactive_keyboard"] = config.interactive_keyboard
            captured["streaming_updates"] = config.streaming_updates
            captured["idle_status"] = config.idle_status
            captured["show_thinking_footer"] = config.show_thinking_footer
            captured["has_welcome_renderable_provider"] = config.welcome_renderable_provider is not None

        async def run(self) -> None:
            return None

    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.SessionStatus.get",
        lambda _session_id: StatusBusy(),
    )

    await shell._watch_resumed_session()

    assert captured["interactive_keyboard"] is False
    assert captured["streaming_updates"] is True
    assert captured["idle_status"] == "responding"
    assert captured["show_thinking_footer"] is False
    assert captured["has_welcome_renderable_provider"] is True
    assert shell._pending_prompt_spacing == 2


@pytest.mark.asyncio
async def test_watch_resumed_session_clears_prompt_team_overlays_after_live_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    suppressed_ids: list[str] = []
    cleared: list[str] = []

    class _FakeLiveView:
        def __init__(self, **_kwargs: object) -> None:
            return None

        async def run(self) -> None:
            return None

        def status(self) -> LiveSurfaceStatus:
            return LiveSurfaceStatus(rendered_team_notice_part_ids=("team-part-1",))

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(
            waiting_hint_style="fg:#6b7280",
            waiting_hint_text="hint",
        ),
        waiting_hint=lambda: ("fg:#6b7280", "hint"),
        suppress_rendered_team_notice_ids=lambda notice_ids: suppressed_ids.extend(notice_ids),
        clear_live_team_overlays=lambda: cleared.append("cleared"),
    ))

    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.SessionStatus.get",
        lambda _session_id: StatusBusy(),
    )

    await shell._watch_resumed_session()

    assert suppressed_ids == ["team-part-1"]
    assert cleared == ["cleared"]


def test_notification_watcher_starts_background_view_once_per_busy_wakeup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    callbacks: list[Callable[[object], object]] = []
    started = 0

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    def _fake_start_background_task(coro):
        nonlocal started
        started += 1
        coro.close()
        return SimpleNamespace()

    monkeypatch.setattr(shell, "_start_background_task", _fake_start_background_task)

    shell._attach_notification_watcher()
    callback = callbacks[-1]
    payload = SimpleNamespace(session_id="session_existing", status={"type": "busy"})

    callback(SimpleNamespace(payload=payload))
    callback(SimpleNamespace(payload=payload))

    assert started == 1
    assert shell._active_command is True


def test_notification_watcher_subscribes_only_to_foreground_session_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    shell._attach_notification_watcher()

    assert len(callbacks) == 1


def test_notification_watcher_defers_background_view_until_active_command_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    callbacks: list[Callable[[object], object]] = []
    started = 0

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.SessionStatus.get",
        lambda _session_id: StatusBusy(),
    )

    def _fake_start_background_task(coro):
        nonlocal started
        started += 1
        coro.close()
        return SimpleNamespace()

    monkeypatch.setattr(shell, "_start_background_task", _fake_start_background_task)

    shell._attach_notification_watcher()
    session_status_callback = callbacks[-1]
    shell._active_command = True

    session_status_callback(SimpleNamespace(payload=SimpleNamespace(
        session_id="session_existing",
        status={"type": "busy"},
    )))

    assert started == 0
    assert "session_existing" in shell._pending_background_watch_sessions

    shell._active_command = False
    assert shell._maybe_start_background_watch("session_existing") is True
    assert started == 1


def test_notification_watcher_keeps_foreground_busy_state_in_prompt_without_background_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    callbacks: list[Callable[[object], object]] = []
    started = 0
    processing_calls: list[tuple[bool, str | None]] = []
    hint_calls: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    def _fake_start_background_task(coro):
        nonlocal started
        started += 1
        coro.close()
        return SimpleNamespace()

    monkeypatch.setattr(shell, "_start_background_task", _fake_start_background_task)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_processing_state",
        lambda active, status="responding", **_kwargs: processing_calls.append((active, status if active else None)),
    )
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_current_prompt_hint",
        lambda text, *, style="": hint_calls.append((style, text)),
    )

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(
            waiting_hint_style="fg:#6b7280",
            waiting_hint_text="Did you know? /vim toggles vim input mode.",
        ),
        waiting_hint=lambda: ("fg:#6b7280", "Did you know? /vim toggles vim input mode."),
    ))
    shell._attach_notification_watcher()
    session_status_callback = callbacks[0]

    session_status_callback(SimpleNamespace(payload=SimpleNamespace(
        session_id="session_existing",
        status={"type": "busy"},
    )))

    assert started == 0
    assert processing_calls == [(True, "responding")]
    assert hint_calls == [("fg:#6b7280", "Did you know? /vim toggles vim input mode.")]


def test_notification_watcher_keeps_teammate_prompt_and_sets_processing_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="tester-session")
    callbacks: list[Callable[[object], object]] = []
    processing_calls: list[tuple[bool, str | None]] = []
    hint_calls: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_processing_state",
        lambda active, status="responding", **_kwargs: processing_calls.append((active, status if active else None)),
    )
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_current_prompt_hint",
        lambda text, *, style="": hint_calls.append((style, text)),
    )

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(
            waiting_hint_style="fg:#6b7280",
            waiting_hint_text="hint",
        ),
        waiting_hint=lambda: ("fg:#6b7280", "hint"),
    ))
    shell._attach_notification_watcher()
    session_status_callback = callbacks[0]

    session_status_callback(SimpleNamespace(payload=SimpleNamespace(
        session_id="tester-session",
        status={"type": "busy"},
    )))

    assert processing_calls == [(True, "responding")]
    assert hint_calls == [("fg:#6b7280", "hint")]


@pytest.mark.asyncio
async def test_watch_resumed_session_repaints_transcript_when_session_already_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    repainted: list[tuple[str, bool, str]] = []
    suppressed: list[str] = []

    shell._prompt_session = cast(Any, SimpleNamespace(
        suppress_rendered_team_notice_ids=lambda notice_ids: suppressed.extend(notice_ids),
    ))

    async def _fake_repaint(session_id: str, *, show_welcome: bool = False, app_name: str = "we0") -> None:
        repainted.append((session_id, show_welcome, app_name))

    async def _fake_stream_recent_team_notice_parts(_session_id: str, *, limit: int = 8) -> list[TextPart]:
        assert _session_id == "session_existing"
        assert limit == 8
        return [
            TextPart(
                id="team-notice-1",
                message_id="team-message-1",
                session_id="session_existing",
                text="notice 1",
                synthetic=True,
                metadata={"source": "team_message"},
            )
        ]

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.SessionStatus.get",
        lambda _session_id: SimpleNamespace(type="idle"),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.repaint_session_transcript", _fake_repaint)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Session.stream_recent_team_notice_parts",
        _fake_stream_recent_team_notice_parts,
    )

    await shell._watch_resumed_session()

    assert repainted == [("session_existing", True, "we0")]
    assert suppressed == ["team-notice-1"]
    assert shell._pending_prompt_spacing == 2


@pytest.mark.asyncio
async def test_run_prompt_flow_sets_waiting_hint_for_interactive_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    prompt_input = PromptInput(session_id="session_existing")
    processing_calls: list[tuple[bool, str | None, int | None]] = []
    hint_calls: list[tuple[str, str]] = []
    live_view_kwargs: dict[str, object] = {}

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(
            waiting_hint_style="fg:#6b7280",
            waiting_hint_text="Did you know? Tab accepts the inline gray suggestion when one is visible.",
        ),
        waiting_hint=lambda: ("fg:#6b7280", "Did you know? Tab accepts the inline gray suggestion when one is visible."),
        suppress_rendered_team_notice_ids=lambda _notice_ids: None,
        clear_live_team_overlays=lambda: None,
    ))

    async def _fake_prompt(_prompt_input: PromptInput) -> None:
        return None

    async def _fake_session_has_pending_followup(_session_id: str) -> bool:
        return False

    class _FakeLiveView:
        def __init__(self, **kwargs: object) -> None:
            live_view_kwargs.update(kwargs)
            config = cast(Any, kwargs["config"])
            self._cancel_event = cast(asyncio.Event, config.cancel_event)

        async def run(self) -> None:
            await self._cancel_event.wait()

        def status(self) -> LiveSurfaceStatus:
            return LiveSurfaceStatus()

        def request_idle_exit_after_overlay(self) -> None:
            return None

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_processing_state",
        lambda active, status="responding", request_tokens=None, **_kwargs: processing_calls.append(
            (active, status if active else None, request_tokens)
        ),
    )
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.set_current_prompt_hint",
        lambda text, *, style="": hint_calls.append((style, text)),
    )
    monkeypatch.setattr(
        shell,
        "_build_interactive_live_intro_renderable",
        lambda *_args, **_kwargs: __import__("asyncio").sleep(0, result=None),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.prompt", _fake_prompt)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.cancel", lambda _session_id: None)
    monkeypatch.setattr(shell, "_session_has_pending_followup", _fake_session_has_pending_followup)
    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell._run_prompt_flow(
        session_id="session_existing",
        prompt_input=prompt_input,
        interactive_keyboard=True,
        request_tokens=59,
    )

    assert result is True
    assert processing_calls == [
        (True, "responding", 59),
        (False, None, None),
    ]
    assert hint_calls == [
        ("fg:#6b7280", "Did you know? Tab accepts the inline gray suggestion when one is visible."),
    ]
    config = cast(Any, live_view_kwargs["config"])
    assert config.assume_busy_until_session_status is True


@pytest.mark.asyncio
async def test_run_command_uses_explicit_override_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    build_kwargs: _BuildPromptInputCall | None = None
    run_kwargs: _RunPromptFlowCall | None = None
    prompt_input = PromptInput(session_id="session_existing")

    monkeypatch.setattr(shell, "_ensure_session", lambda: __import__("asyncio").sleep(0, result=("session_existing", False)))
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )

    async def _fake_resolve_user_parts(_user_input: object) -> list[TextPart]:
        return [TextPart(id="", message_id="", session_id="", text="continue")]

    async def _fake_build_prompt_input(
        *,
        session_id: str,
        model: MessageModel,
        parts: list[object],
        no_reply: bool = False,
        override_agent: str | None = None,
        use_session_agent: bool = True,
    ) -> PromptInput:
        del model, parts, no_reply
        nonlocal build_kwargs
        build_kwargs = {
            "session_id": session_id,
            "override_agent": override_agent,
            "use_session_agent": use_session_agent,
        }
        return prompt_input

    async def _fake_run_prompt_flow(
        *,
        session_id: str,
        prompt_input: PromptInput,
        interactive_keyboard: bool,
        processing_status: str = "responding",
        streaming_updates: bool = True,
        request_tokens: int | None = None,
        submitted_user_renderable: object | None = None,
    ) -> bool:
        del streaming_updates, request_tokens, submitted_user_renderable
        nonlocal run_kwargs
        run_kwargs = {
            "session_id": session_id,
            "prompt_input": prompt_input,
            "interactive_keyboard": interactive_keyboard,
            "processing_status": processing_status,
        }
        return True

    monkeypatch.setattr(shell, "_resolve_user_parts", _fake_resolve_user_parts)
    monkeypatch.setattr(shell, "_build_prompt_input", _fake_build_prompt_input)
    monkeypatch.setattr(shell, "_run_prompt_flow", _fake_run_prompt_flow)

    typed_user_input: PromptInputValue = _ProtocolPromptInput(
        mode=PromptMode.AGENT,
        command="continue",
        override_agent="build",
    )

    result = await shell.run_command(typed_user_input)

    assert result is True
    assert build_kwargs is not None
    assert build_kwargs["override_agent"] == "build"
    assert build_kwargs["use_session_agent"] is False
    assert run_kwargs is not None
    assert run_kwargs["prompt_input"] is prompt_input
    assert run_kwargs["processing_status"] == "responding"


@pytest.mark.asyncio
async def test_run_prompt_flow_continues_pending_followup_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    prompt_calls: list[str] = []
    loop_calls: list[str] = []
    stream_stage = {"value": "pending"}
    prompt_input = PromptInput(session_id="session_existing")

    async def _fake_prompt(_prompt_input: PromptInput) -> None:
        prompt_calls.append(_prompt_input.session_id)
        stream_stage["value"] = "pending"

    async def _fake_loop(loop_input) -> None:
        loop_calls.append(loop_input.session_id)
        stream_stage["value"] = "completed"

    async def _fake_stream_messages(_session_id: str):
        initial_user = UserMessage(
            id="user-1",
            session_id="session_existing",
            time=TimeCreated(created=1),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        )
        queued_user = UserMessage(
            id="user-2",
            session_id="session_existing",
            time=TimeCreated(created=2),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        )
        initial_assistant = AssistantMessage(
            id="assistant-1",
            session_id="session_existing",
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            time=TimeCreatedCompleted(created=1, completed=2),
            finish="stop",
        )
        messages = [
            SimpleNamespace(info=initial_user, parts=[]),
            SimpleNamespace(info=initial_assistant, parts=[]),
            SimpleNamespace(info=queued_user, parts=[]),
            SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-2",
                    session_id="session_existing",
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=3, completed=4),
                    finish="stop",
                ),
                parts=[],
            ),
        ]
        if stream_stage["value"] == "completed":
            messages.append(SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-3",
                    session_id="session_existing",
                    parent_id="user-2",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=5, completed=6),
                    finish="stop",
                ),
                parts=[],
            ))
        return messages

    class _FakeLiveView:
        def __init__(self, **kwargs: object) -> None:
            config = cast(Any, kwargs["config"])
            self._cancel_event = cast(asyncio.Event, config.cancel_event)

        async def run(self) -> None:
            await self._cancel_event.wait()

        def status(self) -> LiveSurfaceStatus:
            return LiveSurfaceStatus()

        def request_idle_exit_after_overlay(self) -> None:
            return None

    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.prompt", _fake_prompt)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.loop", _fake_loop)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.cancel", lambda _session_id: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell._run_prompt_flow(
        session_id="session_existing",
        prompt_input=prompt_input,
        interactive_keyboard=True,
    )

    assert result is True
    assert prompt_calls == ["session_existing"]
    assert loop_calls == ["session_existing"]


@pytest.mark.asyncio
async def test_run_prompt_flow_does_not_seed_live_view_with_prompt_team_notices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    prompt_input = PromptInput(session_id="session_existing")
    captured_kwargs: dict[str, object] = {}
    suppressed_ids: list[str] = []
    cleared: list[str] = []

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(
            waiting_hint_style="",
            waiting_hint_text="",
        ),
        waiting_hint=lambda: ("", ""),
        suppress_rendered_team_notice_ids=lambda notice_ids: suppressed_ids.extend(notice_ids),
        clear_live_team_overlays=lambda: cleared.append("cleared"),
    ))

    async def _fake_prompt(_prompt_input: PromptInput) -> None:
        return None

    async def _fake_session_has_pending_followup(_session_id: str) -> bool:
        return False

    class _FakeLiveView:
        def __init__(self, **kwargs: object) -> None:
            captured_kwargs.update(kwargs)
            config = cast(Any, kwargs["config"])
            self._cancel_event = cast(asyncio.Event, config.cancel_event)

        async def run(self) -> None:
            await self._cancel_event.wait()

        def status(self) -> LiveSurfaceStatus:
            return LiveSurfaceStatus(rendered_team_notice_part_ids=("team-part-1",))

        def request_idle_exit_after_overlay(self) -> None:
            return None

    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.prompt", _fake_prompt)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.cancel", lambda _session_id: None)
    monkeypatch.setattr(
        shell,
        "_build_interactive_live_intro_renderable",
        lambda *_args, **_kwargs: __import__("asyncio").sleep(0, result=None),
    )
    monkeypatch.setattr(shell, "_session_has_pending_followup", _fake_session_has_pending_followup)
    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell._run_prompt_flow(
        session_id="session_existing",
        prompt_input=prompt_input,
        interactive_keyboard=True,
    )

    assert result is True
    config = cast(Any, captured_kwargs["config"])
    assert tuple(config.initial_team_notices) == ()
    assert suppressed_ids == ["team-part-1"]
    assert cleared == ["cleared"]


@pytest.mark.asyncio
async def test_run_prompt_flow_skips_interactive_intro_when_prompt_session_is_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")
    prompt_input = PromptInput(session_id="session_existing")
    intro_calls: list[str] = []
    captured_kwargs: dict[str, object] = {}

    shell._prompt_session = cast(Any, SimpleNamespace(
        status=lambda: PromptSurfaceStatus(waiting_hint_style="", waiting_hint_text=""),
        waiting_hint=lambda: ("", ""),
        suppress_rendered_team_notice_ids=lambda _notice_ids: None,
        clear_live_team_overlays=lambda: None,
    ))

    async def _fake_prompt(_prompt_input: PromptInput) -> None:
        return None

    async def _fake_session_has_pending_followup(_session_id: str) -> bool:
        return False

    class _FakeLiveView:
        def __init__(self, **kwargs: object) -> None:
            captured_kwargs.update(kwargs)
            config = cast(Any, kwargs["config"])
            self._cancel_event = cast(asyncio.Event, config.cancel_event)

        async def run(self) -> None:
            await self._cancel_event.wait()

        def status(self) -> LiveSurfaceStatus:
            return LiveSurfaceStatus()

        def request_idle_exit_after_overlay(self) -> None:
            return None

    async def _fake_intro(
        _session_id: str,
        *,
        submitted_user_renderable: object | None,
    ) -> object:
        intro_calls.append(_session_id)
        assert submitted_user_renderable is None
        return object()

    monkeypatch.setattr(shell, "_build_interactive_live_intro_renderable", _fake_intro)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.prompt", _fake_prompt)
    monkeypatch.setattr("we0_agent.ui.shell_app.SessionPrompt.cancel", lambda _session_id: None)
    monkeypatch.setattr(shell, "_session_has_pending_followup", _fake_session_has_pending_followup)
    monkeypatch.setattr("we0_agent.ui.shell_app.LiveView", _FakeLiveView)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell._run_prompt_flow(
        session_id="session_existing",
        prompt_input=prompt_input,
        interactive_keyboard=True,
    )

    assert result is True
    assert intro_calls == []
    config = cast(Any, captured_kwargs["config"])
    assert config.intro_renderable is None


@pytest.mark.asyncio
async def test_session_has_no_pending_followup_when_completed_assistant_replies_to_last_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_stream_messages(_session_id: str):
        return [
            SimpleNamespace(
                info=UserMessage(
                    id="user-1",
                    session_id="session_existing",
                    time=TimeCreated(created=1),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-1",
                    session_id="session_existing",
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=2, completed=3),
                    finish="stop",
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=UserMessage(
                    id="user-2",
                    session_id="session_existing",
                    time=TimeCreated(created=4),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-2",
                    session_id="session_existing",
                    parent_id="user-2",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=5, completed=6),
                    finish="stop",
                ),
                parts=[],
            ),
        ]

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.stream_messages", _fake_stream_messages)

    assert await shell._session_has_pending_followup("session_existing") is False


@pytest.mark.asyncio
async def test_session_has_no_pending_followup_when_last_user_was_interrupted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_stream_messages(_session_id: str):
        return [
            SimpleNamespace(
                info=UserMessage(
                    id="user-1",
                    session_id="session_existing",
                    time=TimeCreated(created=1),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-1",
                    session_id="session_existing",
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=2, completed=3),
                    finish="interrupted",
                ),
                parts=[],
            ),
        ]

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.stream_messages", _fake_stream_messages)

    assert await shell._session_has_pending_followup("session_existing") is False


@pytest.mark.asyncio
async def test_session_has_no_pending_followup_for_team_message_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Shell(session_id="session_existing")

    async def _fake_stream_messages(_session_id: str):
        return [
            SimpleNamespace(
                info=UserMessage(
                    id="user-1",
                    session_id="session_existing",
                    time=TimeCreated(created=1),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=AssistantMessage(
                    id="assistant-1",
                    session_id="session_existing",
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                    time=TimeCreatedCompleted(created=2, completed=3),
                    finish="stop",
                ),
                parts=[],
            ),
            SimpleNamespace(
                info=UserMessage(
                    id="team-user-1",
                    session_id="session_existing",
                    time=TimeCreated(created=4),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                    variant="team_message",
                ),
                parts=[],
            ),
        ]

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.stream_messages", _fake_stream_messages)

    assert await shell._session_has_pending_followup("session_existing") is False


@pytest.mark.asyncio
async def test_run_restores_agent_mode_after_shell_command(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    restored: list[bool] = []

    async def _noop_async() -> None:
        return None

    class _FakePromptSession:
        def __init__(self, **kwargs: object) -> None:
            self._returned = False

        def __enter__(self) -> "_FakePromptSession":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        async def prompt(self) -> UserInput:
            if self._returned:
                raise EOFError
            self._returned = True
            return UserInput(mode=PromptMode.SHELL, command="ls")

        def restore_agent_mode(self) -> None:
            restored.append(True)

    async def _fake_run_shell_command(command: str) -> None:
        assert command == "ls"

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )
    monkeypatch.setattr("we0_agent.ui.shell_app.print_welcome_card", lambda *args, **kwargs: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.CustomPromptSession", _FakePromptSession)
    monkeypatch.setattr(shell, "_ensure_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_attach_notification_watcher", lambda: None)
    monkeypatch.setattr(shell, "_stop_command_worker", _noop_async)
    monkeypatch.setattr(shell, "_switch_foreground_session", lambda *_args, **_kwargs: _noop_async())
    monkeypatch.setattr(shell, "_run_shell_command", _fake_run_shell_command)
    monkeypatch.setattr("we0_agent.ui.shell_app.CronSchedulerManager.stop_all", lambda: None)
    monkeypatch.setattr("we0_agent.ui.shell_app.console.print", lambda *args, **kwargs: None)

    result = await shell.run()

    assert result is True
    assert restored == [True]


@pytest.mark.asyncio
async def test_run_compaction_creates_compaction_prompt_input(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = Shell(session_id="session_existing")
    captured: dict[str, object] = {}

    async def _fake_stream_messages(_session_id: str):
        return [
            SimpleNamespace(
                info=UserMessage(
                    id="u1",
                    session_id="session_existing",
                    time=TimeCreated(created=1),
                    agent="general",
                    model=MessageModel(provider_id="p", model_id="m"),
                ),
                parts=[],
            )
        ]

    monkeypatch.setattr("we0_agent.ui.shell_app.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr(
        "we0_agent.ui.shell_app.model_card_manager",
        SimpleNamespace(
            default_model="m",
            default_provider="p",
            find_model=lambda *_: SimpleNamespace(provider_id="p", id="m"),
        ),
    )
    async def _fake_get_last_user_agent(_session_id: str) -> None:
        return None

    monkeypatch.setattr(
        "we0_agent.ui.shell_app.Session.get_last_user_agent",
        _fake_get_last_user_agent,
    )

    async def _fake_run_prompt_flow(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(shell, "_run_prompt_flow", _fake_run_prompt_flow)

    result = await shell.run_compaction("preserve blockers")

    assert result is True
    assert captured["session_id"] == "session_existing"
    assert captured["interactive_keyboard"] is True
    assert captured["streaming_updates"] is True
    assert captured["processing_status"] == "compacting"
    prompt_input = captured["prompt_input"]
    assert isinstance(prompt_input, object)
    assert getattr(prompt_input, "session_id", None) == "session_existing"
    parts = getattr(prompt_input, "parts", [])
    assert len(parts) == 1
    part = parts[0]
    assert isinstance(part, CompactionPart)
    assert part.auto is False
    assert part.prompt == "preserve blockers"
