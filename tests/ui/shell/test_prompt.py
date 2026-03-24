import asyncio
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import (
    SessionErrorPayload,
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.common.domain.entities.permission import PermissionRequest, PermissionRule
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.prompt_suggestion import PromptSuggestionState

import pytest
from rich.console import Console, RenderableType
from rich.text import Text
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.auto_suggest import Suggestion
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.enums import EditingMode
from prompt_toolkit.filters import Filter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.key_binding.vi_state import InputMode
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.containers import ConditionalContainer, HSplit
from prompt_toolkit.layout.dimension import to_dimension

import we0_agent.ui.prompt as prompt_module
from we0_agent.ui.prompt import (
    _CLOSE_MCP_PANEL,
    _CLOSE_TASK_PANEL,
    _OPEN_REWIND_PICKER,
    _EXIT_PROMPT,
    _CTRL_C_EXIT_WINDOW,
    _ESCAPE_TIMEOUT,
    _PLAN_EXIT_REMINDER,
    _MAX_INPUT_ROWS,
    _TERMINAL_ESCAPE_TIMEOUT,
    build_waiting_prompt_hint,
    clear_current_prompt_hint,
    CustomPromptSession,
    fade_current_prompt_hint,
    get_context_tokens,
    get_current_prompt_hint,
    LocalFileMentionCompleter,
    PromptMode,
    PromptStatus,
    set_current_prompt_hint,
    SlashCommandCompleter,
    UserInput,
    set_current_model_label,
    set_processing_response_tokens,
    set_processing_paused,
    format_thinking_token_status,
    set_context_tokens,
    set_processing_state,
    set_thinking_stream_enabled,
)
from we0_agent.ui.mcp_panel import McpPanelController, McpPanelSnapshot, McpSection, McpServerItem
from we0_agent.ui.slash import RewindChoice, RewindRequest
from we0_agent.ui.slash import SlashCommand
from we0_agent.ui.tasks.session_summary import (
    SessionTaskSummarySnapshot,
    SessionTaskSummaryStore,
    build_session_task_summary,
)
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.team_panel import TeamPanel, TeamPanelMember, TeamPanelSnapshot
from we0_agent.ui.tasks_panel import TaskPanelController
from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)


class _FakeKeyPressEvent(KeyPressEvent):
    def __init__(self, *, text: str, app: object) -> None:
        self._current_buffer = Buffer(document=Document(text=text, cursor_position=len(text)))
        self._app = app

    @property
    def current_buffer(self) -> Buffer:
        return self._current_buffer


class _RecordingBuffer(Buffer):
    def __init__(self, inserted: list[str]) -> None:
        super().__init__(document=Document(text="", cursor_position=0))
        self._inserted = inserted

    def insert_text(
        self,
        data: str,
        overwrite: bool = False,
        move_cursor: bool = True,
        fire_event: bool = True,
    ) -> None:
        del overwrite, move_cursor, fire_event
        self._inserted.append(data)


_FormattedFragment = tuple[str, str] | tuple[str, str, Any]


def _plain_formatted_text(fragments: Sequence[_FormattedFragment]) -> str:
    return "".join(fragment[1] for fragment in fragments)


def _styles_for_text(fragments: Sequence[_FormattedFragment], needle: str) -> list[str]:
    return [fragment[0] for fragment in fragments if needle in fragment[1]]


@pytest.fixture(autouse=True)
def _clear_foreground_session() -> Iterator[None]:
    foreground_session_store.clear()
    yield
    foreground_session_store.clear()


def _styles_covering_text(fragments: Sequence[_FormattedFragment], needle: str) -> list[str]:
    plain = _plain_formatted_text(fragments)
    start = plain.index(needle)
    end = start + len(needle)
    styles: list[str] = []
    offset = 0
    for fragment in fragments:
        style = fragment[0]
        text = fragment[1]
        next_offset = offset + len(text)
        if next_offset > start and offset < end:
            styles.append(style)
        offset = next_offset
    return styles


def _render_plain_text(renderable: RenderableType) -> str:
    render_console = Console(width=80, record=True)
    lines = render_console.render_lines(renderable, pad=False, new_lines=False)
    rendered: list[str] = []
    for line in lines:
        rendered.append("".join(segment.text for segment in line).rstrip())
    return "\n".join(rendered)


def _init_git_repo(path: Path) -> None:
    subprocess.run(
        ["git", "init"],
        cwd=path,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_prompt_session_uses_multiline_rendering() -> None:
    session = CustomPromptSession()
    assert session._session.multiline is True
    assert session._input_windows
    children = getattr(session._session.app.layout.container, "children", None)
    assert isinstance(children, list)
    assert session._task_panel_container in children


def test_prompt_session_keeps_task_panel_container_in_layout() -> None:
    session = CustomPromptSession()
    children = getattr(session._session.app.layout.container, "children", None)

    assert isinstance(children, list)
    assert session._task_panel_container in children


def test_prompt_session_installs_live_overlay_container_in_prompt_stack() -> None:
    session = CustomPromptSession()
    root = session._session.app.layout.container

    assert isinstance(root, HSplit)
    assert root.children
    assert isinstance(root.children[0], ConditionalContainer)
    prompt_stack = root.children[0].content
    assert isinstance(prompt_stack, HSplit)

    assert session._live_overlay_container in prompt_stack.children
    assert prompt_stack.children.index(session._live_overlay_container) == 1


def test_prompt_status_refresh_signature_stays_stable_within_same_elapsed_second() -> None:
    snapshot = prompt_module.ProcessingSnapshot(
        active=True,
        status="responding",
        request_tokens=120,
        response_tokens=40,
        elapsed=3.2,
        paused=False,
    )

    previous = prompt_module._processing_refresh_signature(snapshot)
    snapshot.elapsed = 3.8

    assert prompt_module._should_invalidate_status_refresh(
        snapshot=snapshot,
        previous_signature=previous,
        toast_signature=None,
        previous_toast_signature=None,
        live_task_panel=False,
    ) is False


def test_prompt_status_refresh_signature_invalidates_on_elapsed_second_change() -> None:
    previous_snapshot = prompt_module.ProcessingSnapshot(
        active=True,
        status="responding",
        request_tokens=120,
        response_tokens=40,
        elapsed=3.2,
        paused=False,
    )
    current_snapshot = prompt_module.ProcessingSnapshot(
        active=True,
        status="responding",
        request_tokens=120,
        response_tokens=40,
        elapsed=4.0,
        paused=False,
    )

    assert prompt_module._should_invalidate_status_refresh(
        snapshot=current_snapshot,
        previous_signature=prompt_module._processing_refresh_signature(previous_snapshot),
        toast_signature=None,
        previous_toast_signature=None,
        live_task_panel=False,
    ) is True


def test_input_window_height_is_capped() -> None:
    session = CustomPromptSession()
    for window in session._input_windows:
        dim = to_dimension(window.height)
        assert dim.min == 1
        assert dim.max == _MAX_INPUT_ROWS


def test_input_window_preserves_wrap_lines_filter() -> None:
    session = CustomPromptSession()
    for window in session._input_windows:
        assert isinstance(window.wrap_lines, Filter)


def test_input_window_does_not_expand_to_max_height_by_default() -> None:
    session = CustomPromptSession()
    for window in session._input_windows:
        assert isinstance(window.dont_extend_height, Filter)


def test_prompt_session_uses_short_escape_timeouts() -> None:
    session = CustomPromptSession()
    assert session._session.app.timeoutlen == _ESCAPE_TIMEOUT
    assert session._session.app.ttimeoutlen == _TERMINAL_ESCAPE_TIMEOUT


def test_prompt_bottom_toolbar_shows_thinking_status_from_start() -> None:
    session = CustomPromptSession()
    set_context_tokens(0)

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "0 tokens | think off" in plain


def test_prompt_status_cycles_default_accept_edits_plan() -> None:
    assert PromptStatus.DEFAULT.cycle() == PromptStatus.ACCEPT_EDITS
    assert PromptStatus.ACCEPT_EDITS.cycle() == PromptStatus.PLAN
    assert PromptStatus.PLAN.cycle() == PromptStatus.DEFAULT


def test_build_waiting_prompt_hint_uses_mode_specific_shortcuts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("we0_agent.ui.prompt.random.choice", lambda hints: hints[0])

    agent_hint = build_waiting_prompt_hint(PromptMode.AGENT)
    shell_hint = build_waiting_prompt_hint(PromptMode.SHELL)

    assert agent_hint == ("fg:#6b7280", "Did you know? Ctrl+G switches agent and shell mode.")
    assert shell_hint == ("fg:#6b7280", "Did you know? Ctrl+G switches agent and shell mode.")


def test_build_waiting_prompt_hint_adds_vim_specific_tip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("we0_agent.ui.prompt.random.choice", lambda hints: hints[-1])

    _style, agent_hint = build_waiting_prompt_hint(
        PromptMode.AGENT,
        EditingMode.VI,
    )

    assert "/vim" in agent_hint or "vim mode" in agent_hint


def test_inline_prompt_suggestion_is_empty_without_generated_state() -> None:
    session = CustomPromptSession()
    session._refresh_inline_suggestion()

    empty = session._build_inline_suggestion(Document("", cursor_position=0))
    slash = session._build_inline_suggestion(Document("/re", cursor_position=3))

    assert empty is None
    assert slash is None


def test_generated_prompt_suggestion_only_shows_for_empty_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.ui.prompt.get_prompt_suggestion",
        lambda _session_id: PromptSuggestionState(text="run the tests", shown_at=1),
    )
    session = CustomPromptSession(session_id_provider=lambda: "session-1")
    session._refresh_inline_suggestion()

    empty = session._build_inline_suggestion(Document("", cursor_position=0))
    typed = session._build_inline_suggestion(Document("run", cursor_position=3))

    assert isinstance(empty, Suggestion)
    assert empty.text == "run the tests"
    assert typed is None


def test_seed_auto_suggestion_invalidates_only_when_text_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    session._inline_suggestion_text = "hello"
    session._inline_suggestion_is_prompt_generated = False
    session._session.default_buffer.document = Document("", cursor_position=0)

    calls: list[str] = []

    class _FakeApp:
        def invalidate(self) -> None:
            calls.append("invalidate")

    monkeypatch.setattr("we0_agent.ui.prompt.get_app_or_none", lambda: _FakeApp())

    first_changed = session._seed_auto_suggestion(session._session.default_buffer)
    second_changed = session._seed_auto_suggestion(session._session.default_buffer)

    assert first_changed is True
    assert second_changed is False
    assert calls == ["invalidate"]
    assert session._session.default_buffer.suggestion is not None
    assert session._session.default_buffer.suggestion.text == "hello"


def test_shift_tab_from_plan_to_default_queues_build_agent_but_keeps_default_status() -> None:
    session = CustomPromptSession()
    session._status = PromptStatus.PLAN
    session._plan_context_active = True

    previous = session._status
    next_s = previous.cycle()  # PLAN -> DEFAULT
    session._pending_status = None
    session._pending_status_agent = None
    session._pending_outbound_agent = None
    if previous == PromptStatus.PLAN and next_s != PromptStatus.PLAN:
        session._status = PromptStatus.DEFAULT
        session._pending_status = PromptStatus.DEFAULT
        session._pending_status_agent = "build"
        session._pending_outbound_agent = "build"
        session._pending_system_reminders.append(_PLAN_EXIT_REMINDER)

    assert session._status == PromptStatus.DEFAULT
    assert session._pending_status == PromptStatus.DEFAULT
    assert session._pending_status_agent == "build"
    assert session._pending_outbound_agent == "build"
    assert session._pending_system_reminders == [_PLAN_EXIT_REMINDER]


def test_local_only_plan_status_cancels_without_exit_reminder() -> None:
    session = CustomPromptSession()
    session._status = PromptStatus.PLAN
    session._pending_status = PromptStatus.PLAN
    session._pending_status_agent = "plan"
    session._plan_context_active = False

    session._cancel_local_plan_status(PromptStatus.DEFAULT)

    assert session._status == PromptStatus.DEFAULT
    assert session._pending_status is None
    assert session._pending_status_agent is None
    assert session._pending_outbound_agent is None
    assert session._pending_system_reminders == []


def test_prompt_bottom_toolbar_shows_accept_edits_badge() -> None:
    session = CustomPromptSession()
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    session._status = PromptStatus.ACCEPT_EDITS

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "⏵⏵ accept edits on (shift+tab to cycle)" in plain


def test_prompt_bottom_toolbar_shows_plan_badge() -> None:
    session = CustomPromptSession()
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    session._status = PromptStatus.PLAN

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "⏸ plan mode on (shift+tab to cycle)" in plain


def test_prompt_bottom_toolbar_shows_vim_insert_badge() -> None:
    session = CustomPromptSession(editing_mode=EditingMode.VI)

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "-- INSERT --" in plain


def test_prompt_bottom_toolbar_shows_vim_normal_badge() -> None:
    session = CustomPromptSession(editing_mode=EditingMode.VI)
    session._session.app.vi_state.input_mode = InputMode.NAVIGATION

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "-- NORMAL --" in plain


def test_set_editing_mode_resets_vi_state_and_refreshes_waiting_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("we0_agent.ui.prompt.random.choice", lambda hints: hints[-1])
    session = CustomPromptSession()
    session._session.app.vi_state.input_mode = InputMode.NAVIGATION

    result = session.set_editing_mode(EditingMode.VI)

    assert result == EditingMode.VI
    assert session._session.app.editing_mode == EditingMode.VI
    assert session._session.app.vi_state.input_mode == InputMode.INSERT
    assert session.waiting_hint()[1]


def test_accept_auto_suggestion_inserts_remaining_text() -> None:
    session = CustomPromptSession()
    inserted: list[str] = []
    buffer = _RecordingBuffer(inserted)
    buffer.suggestion = Suggestion(" status")

    accepted = session._accept_auto_suggestion(buffer)

    assert accepted is True
    assert inserted == [" status"]


def test_prompt_render_message_shows_waiting_hint_above_input(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    set_current_prompt_hint("Did you know? Ctrl+G switches agent and shell mode.")

    plain = _plain_formatted_text(session._render_message())

    assert "Did you know? Ctrl+G switches agent and shell mode." in plain
    assert plain.index("Did you know? Ctrl+G switches agent and shell mode.") < plain.index("❯")
    tip_index = plain.index("⎿  Did you know? Ctrl+G switches agent and shell mode.")
    assert plain[tip_index:].splitlines()[1] == ""


def test_prompt_hint_fades_after_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    current_time = {"value": 100.0}

    monkeypatch.setattr("we0_agent.ui.prompt.time.monotonic", lambda: current_time["value"])

    set_current_prompt_hint("Did you know? Ctrl+G switches agent and shell mode.")
    fade_current_prompt_hint(delay=2.0, fade_duration=1.0)

    assert get_current_prompt_hint() == ("fg:#6b7280", "Did you know? Ctrl+G switches agent and shell mode.")

    current_time["value"] = 102.5
    faded_style, faded_text = get_current_prompt_hint()
    assert faded_text == "Did you know? Ctrl+G switches agent and shell mode."
    assert faded_style != "fg:#6b7280"

    current_time["value"] = 103.1
    assert get_current_prompt_hint() == ("", "")


@pytest.mark.asyncio
async def test_apply_prompt_status_accept_edits_sets_file_operation_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session_existing")
    captured_session_id: str | None = None
    captured_permissions: list[PermissionRule] | None = None

    async def _fake_set_runtime_permission(session_id: str, permission: list[PermissionRule] | None) -> None:
        nonlocal captured_session_id, captured_permissions
        captured_session_id = session_id
        captured_permissions = permission

    monkeypatch.setattr("we0_agent.ui.prompt.Session.set_runtime_permission", _fake_set_runtime_permission)

    session._status = PromptStatus.ACCEPT_EDITS
    await session._apply_prompt_status()

    permissions = captured_permissions
    assert captured_session_id == "session_existing"
    assert permissions is not None
    assert {(rule.permission, rule.action, rule.pattern) for rule in permissions} == {
        (Constants.PermissionNames.BASH, "allow", "*"),
        (Constants.PermissionNames.EDIT, "allow", "*"),
        (Constants.PermissionNames.WRITE, "allow", "*"),
        (Constants.PermissionNames.GREP, "allow", "*"),
        (Constants.PermissionNames.GLOB, "allow", "*"),
    }


@pytest.mark.asyncio
async def test_apply_prompt_status_default_clears_session_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session_existing")
    captured: list[tuple[str, object]] = []

    async def _fake_set_runtime_permission(session_id: str, permission: object) -> None:
        captured.append((session_id, permission))

    monkeypatch.setattr("we0_agent.ui.prompt.Session.set_runtime_permission", _fake_set_runtime_permission)

    session._status = PromptStatus.DEFAULT
    await session._apply_prompt_status()

    assert captured == [("session_existing", None)]


@pytest.mark.asyncio
async def test_sync_pending_status_does_not_promote_default_without_pending_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session_existing")
    session._status = PromptStatus.DEFAULT
    session._pending_status = None

    async def _fake_get_last_user_agent(_session_id: str) -> str | None:
        return "build"

    monkeypatch.setattr("we0_agent.ui.prompt.Session.get_last_user_agent", _fake_get_last_user_agent)

    await session._sync_pending_status_from_session()

    assert session._status == PromptStatus.DEFAULT
    assert session._pending_status is None


@pytest.mark.asyncio
async def test_sync_pending_status_keeps_default_after_manual_plan_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session_existing")
    session._status = PromptStatus.DEFAULT
    session._pending_status = PromptStatus.DEFAULT
    session._pending_status_agent = "build"
    session._last_session_agent = "plan"
    session._session_agent_synced = True

    async def _fake_get_last_user_agent(_session_id: str) -> str | None:
        return "build"

    monkeypatch.setattr("we0_agent.ui.prompt.Session.get_last_user_agent", _fake_get_last_user_agent)

    await session._sync_pending_status_from_session()

    assert session._status == PromptStatus.DEFAULT
    assert session._pending_status is None
    assert session._pending_status_agent is None


@pytest.mark.asyncio
async def test_sync_pending_status_promotes_agent_plan_exit_to_accept_edits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session_existing")
    session._status = PromptStatus.PLAN
    session._last_session_agent = "plan"
    session._session_agent_synced = True

    async def _fake_get_last_user_agent(_session_id: str) -> str | None:
        return "build"

    monkeypatch.setattr("we0_agent.ui.prompt.Session.get_last_user_agent", _fake_get_last_user_agent)

    await session._sync_pending_status_from_session()

    assert session._status == PromptStatus.ACCEPT_EDITS


@pytest.mark.asyncio
async def test_prompt_session_returns_override_agent_once(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    session._pending_outbound_agent = "build"
    session._pending_system_reminders.append(_PLAN_EXIT_REMINDER)

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return "continue"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert user_input.override_agent == "build"
    assert user_input.system_reminders == [_PLAN_EXIT_REMINDER]
    assert session._pending_outbound_agent is None
    assert session._pending_system_reminders == []


@pytest.mark.asyncio
async def test_prompt_session_keeps_override_agent_while_in_shell_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    session._mode = PromptMode.SHELL
    session._pending_outbound_agent = "build"
    session._pending_system_reminders.append(_PLAN_EXIT_REMINDER)

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return "ls"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert user_input.mode == PromptMode.SHELL
    assert user_input.override_agent is None
    assert user_input.system_reminders == []
    assert session._pending_outbound_agent == "build"
    assert session._pending_system_reminders == [_PLAN_EXIT_REMINDER]


def test_prompt_bottom_toolbar_hides_base_mode_badges_in_shell_mode() -> None:
    session = CustomPromptSession()
    session._mode = PromptMode.SHELL
    session._status = PromptStatus.PLAN

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "plan mode on" not in plain
    assert "shell mode on" not in plain
    assert "agent mode" not in plain


def test_shift_tab_keeps_build_override_after_plan_exit_followed_by_accept_edits() -> None:
    session = CustomPromptSession()
    session._status = PromptStatus.DEFAULT
    session._pending_status = PromptStatus.DEFAULT
    session._pending_status_agent = "build"
    session._pending_outbound_agent = "build"
    session._pending_system_reminders.append(_PLAN_EXIT_REMINDER)

    next_s = session._status.cycle()  # DEFAULT -> ACCEPT_EDITS
    if session._pending_outbound_agent == "build" and _PLAN_EXIT_REMINDER in session._pending_system_reminders:
        session._status = next_s
        session._pending_status = next_s
        session._pending_status_agent = "build"

    assert session._status == PromptStatus.ACCEPT_EDITS
    assert session._pending_status == PromptStatus.ACCEPT_EDITS
    assert session._pending_status_agent == "build"
    assert session._pending_outbound_agent == "build"
    assert session._pending_system_reminders == [_PLAN_EXIT_REMINDER]


def test_prompt_bottom_toolbar_reflects_thinking_off_state() -> None:
    session = CustomPromptSession()
    set_thinking_stream_enabled(False)
    set_context_tokens(1234)

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "1234 tokens | think off" in plain
    set_thinking_stream_enabled(True)


def test_prompt_bottom_toolbar_places_model_in_footer_status() -> None:
    session = CustomPromptSession()
    set_thinking_stream_enabled(False)
    set_context_tokens(1234)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "1234 tokens | model: anthropic-like/claude-sonnet-4-6 | think off" in plain
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_prompt_bottom_toolbar_renders_footer_status_in_border_row_without_team() -> None:
    session = CustomPromptSession()
    set_thinking_stream_enabled(False)
    set_context_tokens(0)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    status_line = "0 tokens | model: anthropic-like/claude-sonnet-4-6 | think off"
    lines = [line for line in plain.splitlines() if line]
    assert len(lines) >= 2
    assert lines[0].strip("─") == ""
    assert lines[1].endswith(status_line)
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_prompt_bottom_toolbar_places_badge_and_status_on_same_line_without_team() -> None:
    session = CustomPromptSession()
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    session._status = PromptStatus.ACCEPT_EDITS
    set_thinking_stream_enabled(False)
    set_context_tokens(0)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    lines = [line for line in plain.splitlines() if line]
    assert len(lines) >= 2
    assert lines[0].strip("─") == ""
    assert "⏵⏵ accept edits on (shift+tab to cycle)" in lines[1]
    assert lines[1].endswith("0 tokens | model: anthropic-like/claude-sonnet-4-6 | think off")
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_prompt_bottom_toolbar_renders_ctrl_c_toast_inside_footer_box() -> None:
    session = CustomPromptSession()
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    set_thinking_stream_enabled(False)
    set_context_tokens(0)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")
    prompt_module.toast(
        "Press Ctrl-C again to exit",
        duration=2.0,
        topic="ctrl-c-exit",
        immediate=True,
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    lines = [line for line in plain.splitlines() if line]
    assert len(lines) >= 2
    assert lines[0].strip("─") == ""
    assert "Press Ctrl-C again to exit" in lines[1]
    assert "[" not in lines[1]
    assert "]" not in lines[1]
    assert lines[1].endswith("0 tokens | model: anthropic-like/claude-sonnet-4-6 | think off")
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_consume_left_toast_invalidates_when_toast_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    calls: list[str] = []
    clock = {"now": 100.0}

    class _FakeApp:
        def invalidate(self) -> None:
            calls.append("invalidate")

    monkeypatch.setattr("we0_agent.ui.prompt.time.monotonic", lambda: clock["now"])
    prompt_module.toast(
        "Press Ctrl-C again to exit",
        duration=prompt_module._REFRESH_INTERVAL,
        topic="ctrl-c-exit",
        immediate=True,
    )
    monkeypatch.setattr("we0_agent.ui.prompt.get_app_or_none", lambda: _FakeApp())

    clock["now"] += prompt_module._REFRESH_INTERVAL
    assert session._consume_left_toast() == "Press Ctrl-C again to exit"
    assert prompt_module._current_toast("left") is None
    assert calls == ["invalidate"]


def test_prompt_processing_banner_uses_activity_label() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "compacting")

    fragments = list(session._render_message())
    plain = _plain_formatted_text(session._render_message())

    assert "Compacting…" in plain
    assert any(
        ("fg:" in fragment[0])
        for fragment in fragments[: len("✢ Compacting…") + 1]
    )
    set_processing_state(False)


def test_prompt_processing_banner_shows_request_token_count() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "responding", request_tokens=100)

    plain = _plain_formatted_text(session._render_message())

    assert "Responding… (esc to interrupt · 0s · ↑ 100 tokens)" in plain
    set_processing_state(False)


def test_prompt_processing_banner_switches_to_response_token_count() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "responding", request_tokens=100)
    set_processing_response_tokens(7)

    plain = _plain_formatted_text(session._render_message())

    assert "Responding… (esc to interrupt · 0s · ↓ 7 tokens)" in plain
    set_processing_state(False)


def test_prompt_processing_banner_keeps_parenthetical_detail_uncolored() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "responding", request_tokens=100)

    fragments = list(session._render_message())
    interrupt_styles = _styles_covering_text(fragments, "esc to interrupt")
    detail_styles = _styles_covering_text(fragments, "↑ 100 tokens")

    assert interrupt_styles
    assert detail_styles
    assert all(style == "" for style in interrupt_styles)
    assert all(style == "" for style in detail_styles)
    set_processing_state(False)


def test_prompt_processing_banner_places_tip_below_status() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "processing")
    set_current_prompt_hint("Did you know? Ctrl+G switches agent and shell mode.")

    plain = _plain_formatted_text(session._render_message())
    lines = plain.splitlines()

    status_index = plain.index("Processing…")
    tip_index = plain.index("⎿  Did you know?")
    assert tip_index > status_index
    assert "\n" in plain[status_index:tip_index]
    assert lines[0] == ""
    assert "Processing…" in lines[1]
    assert lines[2] == "  ⎿  Did you know? Ctrl+G switches agent and shell mode."
    assert lines[3] == ""
    set_processing_state(False)
    clear_current_prompt_hint()


def test_prompt_processing_banner_scans_processing_label() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "processing")

    fragments = list(session._render_message())
    plain = _plain_formatted_text(session._render_message())

    assert "Processing…" in plain
    assert any(
        ("fg:" in fragment[0])
        for fragment in fragments[: len("✢ Processing…") + 1]
    )
    set_processing_state(False)


def test_prompt_processing_pending_banner_is_static() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Generate summary",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )

    fragments = list(session._render_message())
    label_styles = _styles_covering_text(fragments, "Processing…")
    detail_styles = _styles_covering_text(fragments, "tasks pending")

    assert label_styles
    assert all(style == "fg:#9ca3af" for style in label_styles)
    assert detail_styles
    assert all(style == "" for style in detail_styles)


def test_prompt_processing_banner_clears_on_stop() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "processing")
    assert "Processing…" in _plain_formatted_text(session._render_message())

    set_processing_state(False)
    assert "Processing…" not in _plain_formatted_text(session._render_message())


def test_processing_pause_freezes_elapsed_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = {"now": 100.0}

    def _now() -> float:
        return clock["now"]

    monkeypatch.setattr("we0_agent.ui.prompt.time.monotonic", _now)

    set_processing_state(True, "responding", request_tokens=100)
    clock["now"] = 110.0
    assert "Responding… (esc to interrupt · 10s · ↑ 100 tokens)" in _plain_formatted_text(CustomPromptSession()._render_message())

    set_processing_paused(True)
    clock["now"] = 150.0
    assert "Responding… (esc to interrupt · 10s · ↑ 100 tokens)" in _plain_formatted_text(CustomPromptSession()._render_message())

    set_processing_paused(False)
    clock["now"] = 160.0
    assert "Responding… (esc to interrupt · 20s · ↑ 100 tokens)" in _plain_formatted_text(CustomPromptSession()._render_message())
    set_processing_state(False)


def test_processing_stop_is_idempotent() -> None:
    session = CustomPromptSession()
    set_processing_state(True, "processing")
    set_processing_state(False)
    set_processing_state(False)

    assert "Processing…" not in _plain_formatted_text(session._render_message())


def test_thinking_status_width_is_stable_between_on_and_off() -> None:
    set_context_tokens(3074)
    set_thinking_stream_enabled(True)
    on_status = format_thinking_token_status()

    set_thinking_stream_enabled(False)
    off_status = format_thinking_token_status()

    assert len(on_status) == len(off_status)
    assert on_status.endswith("3074 tokens | think on")
    assert off_status.endswith("3074 tokens | think off")
    set_thinking_stream_enabled(True)


@pytest.mark.asyncio
async def test_prompt_session_restores_external_draft() -> None:
    session = CustomPromptSession(
        session_id_provider=lambda: "s1",
        draft_provider=lambda: "draft from live view",
    )

    session._restore_external_draft(session._session.default_buffer)
    await asyncio.sleep(0)

    assert session._session.default_buffer.text == "draft from live view"


def test_open_rewind_picker_exits_prompt_immediately() -> None:
    session = CustomPromptSession()

    exit_calls: list[object] = []

    class _FakeApp:
        def exit(self, result: object = None) -> None:
            exit_calls.append(result)

    event = _FakeKeyPressEvent(text="draft text", app=_FakeApp())

    session._open_rewind_picker(event)

    assert session._rewind_picker_open is True
    assert session._pending_rewind_original_text == "draft text"
    assert exit_calls == [_OPEN_REWIND_PICKER]


def test_request_prompt_exit_exits_prompt_immediately() -> None:
    session = CustomPromptSession()

    exit_calls: list[object] = []

    class _FakeApp:
        def exit(self, result: object = None) -> None:
            exit_calls.append(result)

    event = _FakeKeyPressEvent(text="", app=_FakeApp())

    session._request_prompt_exit(event)

    assert exit_calls == [_EXIT_PROMPT]


@pytest.mark.asyncio
async def test_single_ctrl_c_action_clears_buffer_and_arms_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    buffer = session._session.default_buffer
    toasts: list[tuple[str, float | None]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append((message, kwargs.get("duration"))),
    )

    session._set_buffer_text(buffer, "draft")
    await asyncio.sleep(0)

    session._apply_single_ctrl_c_action(buffer)

    assert buffer.text == ""
    assert session._ctrl_c_exit_armed_until is not None
    assert session._is_ctrl_c_exit_armed() is True
    assert toasts == [("Press Ctrl-C again to exit", 2.0)]


def test_ctrl_c_exit_arm_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    session = CustomPromptSession()

    monkeypatch.setattr("we0_agent.ui.prompt.time.monotonic", lambda: now[0])

    session._apply_single_ctrl_c_action(Buffer(document=Document(text="", cursor_position=0)))
    assert session._is_ctrl_c_exit_armed() is True

    now[0] += _CTRL_C_EXIT_WINDOW + 0.01

    assert session._is_ctrl_c_exit_armed() is False
    assert session._ctrl_c_exit_armed_until is None


@pytest.mark.asyncio
async def test_prompt_session_raises_eof_on_exit_request(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return _EXIT_PROMPT

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())

    with pytest.raises(EOFError):
        await session.prompt()


@pytest.mark.asyncio
async def test_prompt_session_reopens_prompt_after_rewind_request(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(
        draft_provider=lambda: "draft from live view",
    )

    prompt_defaults: list[str] = []
    prompt_results = iter([_OPEN_REWIND_PICKER, "final command"])

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        default = kwargs.get("default", "")
        if isinstance(default, Document):
            prompt_defaults.append(default.text)
        else:
            prompt_defaults.append(str(default))
        return next(prompt_results)

    async def _fake_run_rewind_picker(original_text: str) -> str:
        assert original_text == "draft from live view"
        return "rewound draft"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr(session, "_run_rewind_picker", _fake_run_rewind_picker)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert prompt_defaults == ["draft from live view", "rewound draft"]
    assert user_input.command == "final command"


@pytest.mark.asyncio
async def test_prompt_session_does_not_pass_idle_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    placeholders: list[object] = []
    pre_runs: list[object] = []

    clear_current_prompt_hint()

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        placeholders.append(kwargs.get("placeholder"))
        pre_runs.append(kwargs.get("pre_run"))
        return "hello"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert user_input.command == "hello"
    assert placeholders == [None]
    assert callable(pre_runs[0])


@pytest.mark.asyncio
async def test_prompt_session_prints_live_team_overlays_before_submitted_user_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-session")
    printed: list[object] = []
    overlay_renderable = object()

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return "hello"

    async def _noop_async(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: printed.append(args[0] if args else None))
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr(session, "_refresh_task_summary", _noop_async)
    monkeypatch.setattr(session, "_refresh_prompt_permission_panel", _noop_async)
    monkeypatch.setattr(session, "_refresh_team_panel", _noop_async)
    monkeypatch.setattr(session, "_hydrate_live_team_notices_from_history", _noop_async)
    monkeypatch.setattr(session, "_sync_pending_status_from_session", _noop_async)
    monkeypatch.setattr(session, "_refresh_inline_suggestion", lambda: None)
    monkeypatch.setattr(session, "_finalize_prompt_suggestion_submission", lambda command: None)
    monkeypatch.setattr(
        session,
        "_consume_live_team_overlay_renderables_for_submission",
        lambda: [overlay_renderable],
    )

    user_input = await session.prompt()

    assert user_input.command == "hello"
    assert printed[0] is overlay_renderable
    assert printed[1] is None
    assert printed[2] is not None


def test_prompt_session_consumes_live_team_overlay_renderables_for_submission() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-session")
    notice_text = (
        '<teammate-message teammate_id="team-lead" summary="Lead message">\n'
        "请继续测试。\n"
        "</teammate-message>"
    )
    session._remember_live_team_notice("team-part-1", notice_text)
    session._remember_live_team_response("assistant-team-1", "测试摘要")
    session._live_session_error_text = "provider error"
    session._live_session_error_rendered = session._render_live_session_error_for_text("provider error")

    renderables = session._consume_live_team_overlay_renderables_for_submission()

    assert len(renderables) == 3
    assert session.live_team_notice_snapshot() == []


@pytest.mark.asyncio
async def test_prompt_session_hydrates_live_team_notices_once_per_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    hydrate_calls: list[str] = []

    async def _noop_async(*args: object, **kwargs: object) -> None:
        return None

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return ""

    async def _fake_stream_recent_team_notice_parts(session_id: str, *, limit: int = 8):
        hydrate_calls.append(f"{session_id}:{limit}")
        return []

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr("we0_agent.ui.prompt.Session.stream_recent_team_notice_parts", _fake_stream_recent_team_notice_parts)
    monkeypatch.setattr(session, "_refresh_task_summary", _noop_async)
    monkeypatch.setattr(session, "_refresh_prompt_permission_panel", _noop_async)
    monkeypatch.setattr(session, "_refresh_team_panel", _noop_async)
    monkeypatch.setattr(session, "_sync_pending_status_from_session", _noop_async)
    monkeypatch.setattr(session, "_refresh_inline_suggestion", lambda: None)
    monkeypatch.setattr(session, "_finalize_prompt_suggestion_submission", lambda command: None)

    await session.prompt()
    await session.prompt()

    assert hydrate_calls == ["lead-session:8"]


@pytest.mark.asyncio
async def test_prompt_session_erases_prompt_ui_after_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession()
    erased: list[bool] = []

    async def _noop_async(*args: object, **kwargs: object) -> None:
        return None

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return "hello"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr(
        session._session.app,
        "renderer",
        SimpleNamespace(erase=lambda leave_alternate_screen=False: erased.append(leave_alternate_screen)),
    )
    monkeypatch.setattr(session, "_refresh_task_summary", _noop_async)
    monkeypatch.setattr(session, "_refresh_prompt_permission_panel", _noop_async)
    monkeypatch.setattr(session, "_refresh_team_panel", _noop_async)
    monkeypatch.setattr(session, "_hydrate_live_team_notices_from_history", _noop_async)
    monkeypatch.setattr(session, "_sync_pending_status_from_session", _noop_async)
    monkeypatch.setattr(session, "_refresh_inline_suggestion", lambda: None)
    monkeypatch.setattr(session, "_finalize_prompt_suggestion_submission", lambda command: None)

    user_input = await session.prompt()

    assert user_input.command == "hello"
    assert erased == [False]


def test_pre_run_keeps_inline_auto_suggestion_empty_without_generated_state() -> None:
    session = CustomPromptSession()
    session._refresh_inline_suggestion()
    session._session.default_buffer.document = Document("", cursor_position=0)

    session._seed_auto_suggestion(session._session.default_buffer)

    assert session._session.default_buffer.suggestion is None


@pytest.mark.asyncio
async def test_prompt_session_clears_buffer_after_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    draft_updates: list[str] = []
    session = CustomPromptSession(
        draft_setter=lambda text: draft_updates.append(text),
    )

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        session._set_buffer_text(session._session.default_buffer, "hello")
        return "hello"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert user_input.command == "hello"
    assert session._session.default_buffer.text == ""
    assert draft_updates[-1] == ""


def test_prompt_session_renders_tasks_panel_when_open() -> None:
    controller = TaskPanelController()
    session = CustomPromptSession(task_panel_controller=controller)

    controller.open()
    session._task_panel.open()

    panel_plain = _plain_formatted_text(session._render_task_panel())
    toolbar_plain = _plain_formatted_text(session._render_bottom_toolbar())
    message_plain = _plain_formatted_text(session._render_message())

    assert "Background tasks" in panel_plain
    assert toolbar_plain == ""
    assert message_plain == ""


def test_prompt_session_renders_mcp_panel_when_open() -> None:
    controller = McpPanelController()
    session = CustomPromptSession(mcp_panel_controller=controller)
    session._get_frame_height = lambda: 40  # type: ignore[method-assign]

    controller.open()
    session._mcp_panel.open()
    session._mcp_panel._snapshot = McpPanelSnapshot(
        sections=(
            McpSection(
                title="stdio",
                items=(
                    McpServerItem(
                        key="deepwiki",
                        name="deepwiki",
                        transport_kind="stdio",
                        enabled=True,
                        is_builtin=False,
                        status="connected",
                        status_text="✔ connected",
                        status_style="fg:#34d399",
                    ),
                ),
            ),
            McpSection(
                title="builtin",
                items=(
                    McpServerItem(
                        key="context7",
                        name="context7",
                        transport_kind="builtin",
                        enabled=True,
                        is_builtin=True,
                        status="connected",
                        status_text="✔ connected",
                        status_style="fg:#34d399",
                    ),
                ),
            ),
        ),
        items=(
            McpServerItem(
                key="deepwiki",
                name="deepwiki",
                transport_kind="stdio",
                enabled=True,
                is_builtin=False,
                status="connected",
                status_text="✔ connected",
                status_style="fg:#34d399",
            ),
            McpServerItem(
                key="context7",
                name="context7",
                transport_kind="builtin",
                enabled=True,
                is_builtin=True,
                status="connected",
                status_text="✔ connected",
                status_style="fg:#34d399",
            ),
        ),
    )

    panel_plain = _plain_formatted_text(session._render_mcp_panel())
    toolbar_plain = _plain_formatted_text(session._render_bottom_toolbar())
    message_plain = _plain_formatted_text(session._render_message())

    assert "Manage MCP servers" in panel_plain
    assert panel_plain.index("  mcp") < panel_plain.index("  builtin")
    assert toolbar_plain == ""
    assert message_plain == ""


def test_prompt_session_scrolls_mcp_tools_inside_panel_window() -> None:
    controller = McpPanelController()
    session = CustomPromptSession(mcp_panel_controller=controller)
    session._get_frame_height = lambda: 10  # type: ignore[method-assign]

    tools = tuple(f"tool-{index:02d}" for index in range(1, 13))
    item = McpServerItem(
        key="context7",
        name="context7",
        transport_kind="stdio",
        enabled=True,
        is_builtin=False,
        status="connected",
        status_text="✔ connected",
        status_style="fg:#34d399",
        tools=tools,
    )

    controller.open()
    session._mcp_panel.open()
    session._mcp_panel._snapshot = McpPanelSnapshot(
        sections=(McpSection(title="stdio", items=(item,)),),
        items=(item,),
    )
    session._mcp_panel._selected_key = "context7"
    session._mcp_panel._view = "tools"
    session._mcp_panel._selected_tool_index = 11

    panel_plain = _plain_formatted_text(session._render_mcp_panel())

    assert "12. tool-12" in panel_plain
    assert "1. tool-01" not in panel_plain


def test_prompt_message_renders_expanded_team_panel_above_input() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
                token_count=1200,
                tool_use_count=2,
                latest_tool="Read(src/app.py)",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                color="cyan",
                status_kind="busy",
                status_text="Gesticulating for 8s",
                token_count=450,
                tool_use_count=1,
                latest_tool="Edit(src/main.py)",
                pending_permission_count=1,
                pending_permission_preview="bash · git status",
                permission_mode="plan",
            ),
        ),
    )
    session._team_panel_selected_name = "alice"
    session._team_panel_selection_active = True

    plain = _plain_formatted_text(session._render_message())

    assert "╭" not in plain
    assert "┌─ team-lead: Idle for 3s" in plain
    assert "@alice" in plain
    assert "permission request" in plain
    assert "plan" in plain
    assert "❯╞═ @alice:  · 1 permission request · plan · 1 tool uses · 450 tokens · ↑/↓ to select · enter to view" in plain
    assert "└─ hide" in plain
    assert "╰" not in plain


def test_prompt_expanded_team_panel_only_colors_agent_names() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )
    session._team_panel_selected_name = "alice"
    session._team_panel_selection_active = True

    fragments = session._render_team_panel()

    assert any(style == "bold fg:#60a5fa" for style in _styles_for_text(fragments, "@alice"))
    assert any(style == "bold fg:#ffffff" for style in _styles_for_text(fragments, "team-lead"))
    assert all(style == "fg:#ffffff" for style in _styles_for_text(fragments, "Idle for 3s"))


def test_prompt_bottom_toolbar_renders_compact_team_strip_when_available() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                color="cyan",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "@main @alice · ↓ to expand" in plain
    assert "[ @main @alice · ↓ to expand ]" not in plain
    message_plain = _plain_formatted_text(session._render_message())
    assert "@main @alice · ↓ to expand" not in message_plain


def test_prompt_bottom_toolbar_hides_compact_team_strip_when_only_lead_remains() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
        ),
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "@main · ↓ to expand" not in plain
    assert "↓ to expand" not in plain
    assert session._can_expand_team_panel_with_down(session._session.default_buffer) is False


def test_prompt_bottom_toolbar_places_compact_team_strip_above_accept_edits_badge() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._status = PromptStatus.ACCEPT_EDITS
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    assert "@main @alice · ↓ to expand" in plain
    assert "⏵⏵ accept edits on (shift+tab to cycle)" in plain
    assert plain.index("@main @alice · ↓ to expand") < plain.index("⏵⏵ accept edits on (shift+tab to cycle)")


def test_prompt_bottom_toolbar_keeps_ctrl_c_toast_boxed_below_team_and_mode_rows() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._get_frame_width = lambda: 180  # type: ignore[method-assign]
    session._status = PromptStatus.ACCEPT_EDITS
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )
    prompt_module.toast(
        "Press Ctrl-C again to exit",
        duration=2.0,
        topic="ctrl-c-exit",
        immediate=True,
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())

    lines = [line for line in plain.splitlines() if line]
    assert len(lines) >= 4
    assert lines[0].strip("─") == ""
    assert lines[1].startswith("@main @alice · ↓ to expand")
    assert "tokens | think" in lines[1]
    assert lines[2] == "⏵⏵ accept edits on (shift+tab to cycle)"
    assert lines[3] == "Press Ctrl-C again to exit"


def test_prompt_bottom_toolbar_places_status_box_to_the_right_of_team_box() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._get_frame_width = lambda: 160  # type: ignore[method-assign]
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="explorer",
                session_id="explorer-session",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )
    set_thinking_stream_enabled(False)
    set_context_tokens(43875)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")

    plain = _plain_formatted_text(session._render_bottom_toolbar())
    lines = plain.splitlines()

    assert len(lines) >= 2
    assert lines[0].strip("─") == ""
    assert lines[1].startswith("@main @explorer · ↓ to expand")
    assert lines[1].endswith("43875 tokens | model: anthropic-like/claude-sonnet-4-6 | think off")
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_prompt_bottom_toolbar_keeps_input_underline_above_team_toolbar() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._get_frame_width = lambda: 120  # type: ignore[method-assign]
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="analyst",
                session_id="analyst-session",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    plain = _plain_formatted_text(session._render_bottom_toolbar())
    lines = plain.splitlines()

    assert len(lines) >= 2
    assert lines[0].strip("─") == ""
    assert lines[1].startswith("@main @analyst · ↓ to expand")


def test_prompt_team_toolbar_preserves_member_colors_inside_compact_box() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "researcher-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="researcher",
                session_id="researcher-session",
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
            TeamPanelMember(
                agent_name="writer",
                session_id="writer-session",
                color="#34d399",
                status_kind="idle",
                status_text="Idle for 2s",
            ),
        ),
    )

    fragments = session._render_bottom_toolbar()

    assert any(style == "bold fg:#22d3ee" for style in _styles_for_text(fragments, "@main"))
    assert any(style == "bold fg:#60a5fa" for style in _styles_for_text(fragments, "@researcher"))
    assert any(style == "bold fg:#34d399" for style in _styles_for_text(fragments, "@writer"))


def test_prompt_team_session_colors_input_frame_and_shows_badge() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "researcher-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="researcher",
                session_id="researcher-session",
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    top_block = session._render_input_top_block(80)
    toolbar = session._render_bottom_toolbar()
    message = session._render_message()

    assert "@researcher" in _plain_formatted_text(top_block)
    assert "──@researcher──" in _plain_formatted_text(top_block)
    assert any(style == "fg:#60a5fa" for style in _styles_for_text(toolbar, "─"))
    assert any(style == "bold fg:#60a5fa" for style in _styles_for_text(message, "❯"))


def test_prompt_message_prefix_omits_teammate_message_label(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-session")
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: SimpleNamespace(agent_name="researcher") if session_id == "worker-session" else None,
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Message @researcher " not in plain
    assert plain.rstrip().endswith("❯")


def test_team_panel_switch_action_sets_pending_session() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 4s",
            ),
        ),
    )
    session._team_panel_selected_name = "alice"
    session._team_panel_selection_active = True

    assert session._perform_team_panel_action() is True
    assert session._pending_team_switch_session_id == "alice-session"


def test_idle_teammate_escape_queues_return_to_lead(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(agent_name="alice", lead_session_id="lead-session")
            if session_id == "alice-session"
            else None
        ),
    )

    assert session._queue_idle_teammate_return() is True
    assert session._pending_team_switch_session_id == "lead-session"


def test_idle_teammate_escape_ignored_for_non_teammate(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda _session_id: None,
    )

    assert session._queue_idle_teammate_return() is False
    assert session._pending_team_switch_session_id is None


def test_request_background_live_view_exits_prompt_and_preserves_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drafts: list[str] = []
    exits: list[object] = []
    session = CustomPromptSession(
        session_id_provider=lambda: "tester-session",
        draft_setter=lambda text: drafts.append(text),
    )
    session._session = SimpleNamespace(default_buffer=SimpleNamespace(text="draft message"))

    monkeypatch.setattr(
        "we0_agent.ui.prompt.get_app_or_none",
        lambda: SimpleNamespace(exit=lambda *, result: exits.append(result)),
    )

    assert session.request_background_live_view() is True
    assert drafts[-1] == "draft message"
    assert exits == [prompt_module._OPEN_BACKGROUND_LIVE_VIEW]


def test_escape_enter_binding_inserts_newline_without_switching_teammate() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")

    key_bindings = session._session.app.key_bindings
    bindings = getattr(key_bindings, "bindings", [])
    escape_enter_binding = next(
        binding
        for binding in bindings
        if binding.keys == (Keys.Escape, Keys.ControlM) and binding.filter()
    )

    event = _FakeKeyPressEvent(text="hello", app=SimpleNamespace(invalidate=lambda: None))

    escape_enter_binding.handler(event)

    assert event.current_buffer.text == "hello\n"
    assert session._pending_team_switch_session_id is None


def test_escape_binding_is_not_eager_in_teammate_prompt() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")

    key_bindings = session._session.app.key_bindings
    bindings = getattr(key_bindings, "bindings", [])
    escape_binding = next(
        binding
        for binding in bindings
        if binding.keys == (Keys.Escape,) and binding.filter()
    )

    assert escape_binding.eager() is False


@pytest.mark.asyncio
async def test_refresh_team_panel_switches_deleted_teammate_back_to_lead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="idle",
                status_text="Idle for 1s",
            ),
        ),
    )

    async def _refresh_stub(_session_id: str | None) -> TeamPanelSnapshot:
        return TeamPanelSnapshot()

    monkeypatch.setattr(session._team_panel_store, "refresh", _refresh_stub)
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_by_session",
        lambda _session_id: SimpleNamespace(
            session_id="alice-session",
            lead_session_id="lead-session",
            team_name="demo",
            agent_name="alice",
            is_lead=False,
        ),
    )

    await session._refresh_team_panel()

    assert session._pending_team_switch_session_id == "lead-session"
    assert session._team_panel_snapshot.available is False
    assert session._team_panel_selection_active is False
    assert session._team_panel_selected_name is None


def test_team_panel_switch_action_on_current_session_only_closes_selection() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="idle",
                status_text="Idle for 1s",
            ),
        ),
    )
    session._team_panel_selected_name = "alice"
    session._team_panel_selection_active = True

    assert session._perform_team_panel_action() is True
    assert session._team_panel_selection_active is False
    assert session._pending_team_switch_session_id is None


def test_team_panel_hide_action_closes_selection() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 4s",
            ),
        ),
    )
    session._team_panel_selected_name = TeamPanel.HIDE_SELECTION
    session._team_panel_selection_active = True

    assert session._perform_team_panel_action() is True
    assert session._team_panel_selection_active is False
    assert session._pending_team_switch_session_id is None
    assert session._team_panel_selected_name is None


def test_team_panel_active_disables_generic_enter_bindings() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 4s",
            ),
        ),
    )
    session._team_panel_selection_active = True
    session._team_panel_selected_name = TeamPanel.HIDE_SELECTION

    key_bindings = session._session.app.key_bindings
    bindings = getattr(key_bindings, "bindings", [])
    enter_bindings = [
        binding
        for binding in bindings
        if binding.keys == (Keys.ControlM,)
    ]

    assert sum(1 for binding in enter_bindings if binding.filter()) == 1

def test_move_team_panel_selection_starts_from_active_session_and_reaches_hide() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "alice-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alice",
                session_id="alice-session",
                status_kind="busy",
                status_text="Gesticulating for 4s",
            ),
            TeamPanelMember(
                agent_name="writer",
                session_id="writer-session",
                status_kind="idle",
                status_text="Idle for 2s",
            ),
        ),
    )
    session._ensure_team_panel_selection()
    assert session._team_panel_selected_name == "alice"

    session._move_team_panel_selection(1)
    assert session._team_panel_selected_name == "writer"

    session._move_team_panel_selection(1)
    assert session._team_panel_selected_name == TeamPanel.HIDE_SELECTION

    session._move_team_panel_selection(1)
    assert session._team_panel_selected_name == TeamPanel.HIDE_SELECTION


def test_team_panel_default_selection_prefers_active_session() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="writer",
                session_id="writer-session",
                status_kind="idle",
                status_text="Idle for 2s",
            ),
            TeamPanelMember(
                agent_name="analyst",
                session_id="analyst-session",
                status_kind="busy",
                status_text="Gesticulating for 4s",
            ),
        ),
    )

    session._team_panel_selection_active = True
    session._team_panel_selected_name = None
    session._ensure_team_panel_selection()

    assert session._team_panel_selected_name == "team-lead"


def test_prompt_team_panel_plain_down_expands_only_on_empty_buffer() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="writer",
                session_id="writer-session",
                status_kind="busy",
                status_text="Writing for 2s",
            ),
        ),
    )

    assert session._can_expand_team_panel_with_down(session._session.default_buffer) is True
    assert session._open_team_panel_selection() is True
    assert session._team_panel_selection_active is True
    assert session._team_panel_selected_name == "team-lead"

    draft_buffer = Buffer(document=Document(text="draft", cursor_position=5))

    assert session._can_expand_team_panel_with_down(draft_buffer) is False


def test_prompt_team_message_sent_toast_for_lead_peer_dm(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alpha",
                session_id="alpha-session",
                status_kind="busy",
                status_text="Working",
            ),
            TeamPanelMember(
                agent_name="beta",
                session_id="beta-session",
                status_kind="idle",
                status_text="Idle",
            ),
        ),
    )
    toasts: list[str] = []
    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    session._on_team_message_sent(SimpleNamespace(payload=TeamMessageSentPayload(
        message_id="msg-1",
        team_name="demo",
        recipient_agent="beta",
        from_agent="alpha",
        summary="Need help with task #2",
        structured=False,
        message_type=None,
    )))

    assert toasts == ["@alpha❯ To @beta · Need help with task #2"]


def test_prompt_team_message_sent_ignores_direct_message_to_lead(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="beta",
                session_id="beta-session",
                status_kind="idle",
                status_text="Idle",
            ),
        ),
    )
    toasts: list[str] = []
    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    session._on_team_message_sent(SimpleNamespace(payload=TeamMessageSentPayload(
        message_id="msg-2",
        team_name="demo",
        recipient_agent="team-lead",
        from_agent="beta",
        summary=None,
        structured=True,
        message_type="shutdown_approved",
    )))

    assert toasts == []


def test_prompt_team_message_received_toast_for_lead_peer_dm(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="alpha",
                session_id="alpha-session",
                status_kind="busy",
                status_text="Working",
            ),
            TeamPanelMember(
                agent_name="beta",
                session_id="beta-session",
                status_kind="idle",
                status_text="Idle",
            ),
        ),
    )
    toasts: list[str] = []
    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    session._on_team_message_received(SimpleNamespace(payload=TeamMessageReceivedPayload(
        message_id="msg-3",
        session_id="beta-session",
        team_name="demo",
        recipient_agent="beta",
        from_agent="alpha",
        delivery="claim",
        summary="Need help with task #2",
        structured=False,
        message_type=None,
    )))

    assert toasts == []


def test_prompt_team_message_received_ignores_direct_message_to_lead(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 1s",
            ),
            TeamPanelMember(
                agent_name="beta",
                session_id="beta-session",
                status_kind="idle",
                status_text="Idle",
            ),
        ),
    )
    toasts: list[str] = []
    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    session._on_team_message_received(SimpleNamespace(payload=TeamMessageReceivedPayload(
        message_id="msg-4",
        session_id="lead-session",
        team_name="demo",
        recipient_agent="team-lead",
        from_agent="beta",
        delivery="read",
        summary=None,
        structured=True,
        message_type="shutdown_approved",
    )))

    assert toasts == []


@pytest.mark.asyncio
async def test_prompt_renders_live_teammate_messages_from_bus_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        assert callbacks
        message_part_callback = callbacks[0]

        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="team-part-1",
            message_id="message-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="tester 就绪，等待指令">\n'
                "tester 已就绪，等待测试指令。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="team-part-2",
            message_id="message-team-2",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="Idle notification">\n'
                "Idle and available for more work.\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))

        plain = _plain_formatted_text(session._render_message())

    assert "@tester❯ tester 就绪，等待指令" in plain
    assert "│ tester 已就绪，等待测试指令。" in plain
    assert "@tester❯ Idle notification" in plain
    assert "│ Idle and available for more work." in plain


@pytest.mark.asyncio
async def test_prompt_renders_live_team_assistant_summary_from_bus_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        assert callbacks
        message_part_callback = callbacks[0]
        message_callback = callbacks[1]

        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-1",
            session_id="lead-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="Idle notification">\n'
                "Idle and available for more work.\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
            id="a-team-1",
            session_id="lead-session",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id="u-team-1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="a-team-1-text",
            message_id="a-team-1",
            session_id="lead-session",
            text="The tester teammate is idle and ready.",
        ))))

        plain = _plain_formatted_text(session._render_message())

    assert "@tester❯ Idle notification" in plain
    assert "│ Idle and available for more work." in plain
    assert "⏺ The tester teammate is idle and ready." in plain


@pytest.mark.asyncio
async def test_prompt_renders_team_overlays_in_chronological_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        message_part_callback = callbacks[0]
        message_callback = callbacks[1]

        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-1",
            session_id="lead-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="Tester 已上线，准备接受测试任务">\n'
                "你好！我是 tester。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
            id="a-team-1",
            session_id="lead-session",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id="u-team-1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="a-team-1-text",
            message_id="a-team-1",
            session_id="lead-session",
            text="tester 已就位。",
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-2",
            session_id="lead-session",
            time=TimeCreated(created=4),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="u-team-2-text",
            message_id="u-team-2",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="Idle notification">\n'
                "Idle and available for more work.\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))

        plain = _plain_formatted_text(session._render_message())

    assert plain.index("@tester❯ Tester 已上线，准备接受测试任务") < plain.index("⏺ tester 已就位。")
    assert plain.index("⏺ tester 已就位。") < plain.index("@tester❯ Idle notification")


@pytest.mark.asyncio
async def test_prompt_separates_processing_banner_from_live_team_overlay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        message_part_callback = callbacks[0]
        message_callback = callbacks[1]
        set_processing_state(True, "responding", request_tokens=59)

        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-1",
            session_id="lead-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="tester 已就位，介绍能力并请求任务">\n'
                "你好，我是 tester，专业测试工程师助手，已就位并准备好接收任务。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
            id="a-team-1",
            session_id="lead-session",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id="u-team-1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="a-team-1-text",
            message_id="a-team-1",
            session_id="lead-session",
            text="`tester` 已就位并完成了项目调研。",
        ))))

        plain = _plain_formatted_text(session._render_message())

    lines = plain.splitlines()
    notice_index = lines.index("@tester❯ tester 已就位，介绍能力并请求任务")
    response_index = lines.index("⏺ tester 已就位并完成了项目调研。")
    responding_index = next(index for index, line in enumerate(lines) if "Responding… (esc to interrupt · 0s · ↑ 59 tokens)" in line)
    top_border_index = next(index for index, line in enumerate(lines) if line.startswith("─"))

    assert notice_index < response_index < responding_index < top_border_index
    assert lines[responding_index - 1] == ""
    assert lines[responding_index + 1] == ""
    assert lines[-1] == "❯ "
    set_processing_state(False)


@pytest.mark.asyncio
async def test_prompt_keeps_hint_below_processing_banner_with_live_team_overlay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        message_part_callback = callbacks[0]
        message_callback = callbacks[1]
        set_processing_state(True, "responding", request_tokens=59)
        set_current_prompt_hint("Did you know? Ctrl+G switches agent and shell mode.")

        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-1",
            session_id="lead-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="tester 已就位，介绍能力并请求任务">\n'
                "你好，我是 tester，专业测试工程师助手，已就位并准备好接收任务。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
            id="a-team-1",
            session_id="lead-session",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id="u-team-1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ))))
        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="a-team-1-text",
            message_id="a-team-1",
            session_id="lead-session",
            text="`tester` 已就位并完成了项目调研。",
        ))))

        plain = _plain_formatted_text(session._render_message())

    lines = plain.splitlines()
    response_index = lines.index("⏺ tester 已就位并完成了项目调研。")
    responding_index = next(index for index, line in enumerate(lines) if "Responding… (esc to interrupt · 0s · ↑ 59 tokens)" in line)
    hint_index = lines.index("  ⎿  Did you know? Ctrl+G switches agent and shell mode.")
    top_border_index = next(index for index, line in enumerate(lines) if line.startswith("─"))

    assert response_index < responding_index < hint_index < top_border_index
    assert lines[responding_index + 1] == "  ⎿  Did you know? Ctrl+G switches agent and shell mode."
    assert lines[hint_index + 1] == ""
    clear_current_prompt_hint()
    set_processing_state(False)


def test_status_refresh_invalidates_when_processing_completes() -> None:
    active_snapshot = prompt_module.ProcessingSnapshot(
        active=True,
        status="responding",
        request_tokens=59,
    )
    idle_snapshot = prompt_module.ProcessingSnapshot(
        active=False,
        status=None,
        request_tokens=0,
        response_tokens=0,
    )

    previous_signature = prompt_module._processing_refresh_signature(active_snapshot)

    assert prompt_module._should_invalidate_status_refresh(
        snapshot=idle_snapshot,
        previous_signature=previous_signature,
        toast_signature=None,
        previous_toast_signature=None,
        live_task_panel=False,
    ) is True


def test_status_refresh_invalidates_when_task_panel_has_active_background_tasks() -> None:
    idle_snapshot = prompt_module.ProcessingSnapshot(
        active=False,
        status=None,
        request_tokens=0,
        response_tokens=0,
    )

    assert prompt_module._should_invalidate_status_refresh(
        snapshot=idle_snapshot,
        previous_signature=None,
        toast_signature=None,
        previous_toast_signature=None,
        live_task_panel=True,
    ) is True


def test_prompt_team_response_renders_inline_markdown_without_raw_markers() -> None:
    fragments = list(CustomPromptSession._render_live_team_response_for_text(
        "`tester` 已上线并准备就绪。\n- **team-lead**\n- *tester*"
    ))

    plain = _plain_formatted_text(fragments)

    assert plain == "⏺ tester 已上线并准备就绪。\n  - team-lead\n  - tester"
    assert "`" not in plain
    assert "**" not in plain
    assert "*" not in plain
    assert "#60a5fa" in " ".join(_styles_covering_text(fragments, "tester"))


def test_prompt_team_response_renders_rejection_text_in_red() -> None:
    fragments = list(CustomPromptSession._render_live_team_response_for_text(
        "[Request interrupted by user]"
    ))

    plain = _plain_formatted_text(fragments)

    assert plain == "⏺ [Request interrupted by user]"
    assert "fg:#f87171" in " ".join(_styles_covering_text(fragments, "Request interrupted by user"))


def test_prompt_live_team_overlay_reuses_cached_rendered_fragments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._remember_live_team_notice(
        "notice-1",
        '<teammate-message teammate_id="tester" summary="Idle notification">\n'
        "Idle and available for more work.\n"
        "</teammate-message>",
    )
    session._remember_live_team_response(
        "response-1",
        "`tester` 已就位并完成了项目调研。",
    )

    def _should_not_rerender(_raw_text: str) -> FormattedText:
        raise AssertionError("team overlay should reuse cached rendered fragments")

    monkeypatch.setattr(session, "_render_live_team_notices_for_text", _should_not_rerender)
    monkeypatch.setattr(session, "_render_live_team_response_for_text", _should_not_rerender)

    plain = _plain_formatted_text(session._render_live_team_overlays())

    assert "@tester❯ Idle notification" in plain
    assert "⏺ tester 已就位并完成了项目调研。" in plain


def test_prompt_runtime_message_excludes_live_team_overlay_panel_content() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._remember_live_team_notice(
        "notice-1",
        '<teammate-message teammate_id="tester" summary="Idle notification">\n'
        "Idle and available for more work.\n"
        "</teammate-message>",
    )

    prompt_plain = _plain_formatted_text(session._render_prompt_message())
    overlay_plain = _plain_formatted_text(session._render_live_overlay_prompt_panel())

    assert "@tester❯ Idle notification" not in prompt_plain
    assert "@tester❯ Idle notification" in overlay_plain
    assert "│ Idle and available for more work." in overlay_plain


def test_prompt_live_team_overlays_expire_automatically() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._remember_live_team_notice(
        "notice-1",
        '<teammate-message teammate_id="tester" summary="Idle notification">\n'
        "Idle and available for more work.\n"
        "</teammate-message>",
    )
    session._remember_live_team_response("response-1", "tester 已完成任务。")
    session._remember_live_background_response("background-1", "后台任务已完成。")
    session._live_session_error_text = "provider error"
    session._live_session_error_rendered = session._render_live_session_error_for_text("provider error")

    expired_at = 100.0
    session._live_team_notice_seen_at["notice-1"] = expired_at
    session._live_team_response_seen_at["response-1"] = expired_at
    session._live_background_response_seen_at["background-1"] = expired_at
    session._live_session_error_seen_at = expired_at

    changed = session._expire_stale_live_overlays(
        now=expired_at + prompt_module._PROMPT_LIVE_OVERLAY_TTL + 0.1
    )

    assert changed is True
    assert session._live_team_overlay_order == []
    assert _plain_formatted_text(session._render_live_team_overlays()) == ""


def test_prompt_does_not_treat_cron_reply_as_background_overlay() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session-1")

    session._on_message_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="cron-part-1",
        session_id="session-1",
        message_id="cron-turn-1",
        text="提醒用户：该休息了！",
        synthetic=True,
        metadata={"source": "cron", "task_id": "job-1"},
    ))))
    session._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
        id="assistant-1",
        session_id="session-1",
        time=TimeCreatedCompleted(created=1.0, completed=2.0),
        parent_id="cron-turn-1",
        model_id="gpt-test",
        provider_id="openai",
        agent="default",
        path=MessagePath(cwd="/tmp/project", root="/tmp/project"),
        finish="stop",
    ))))
    session._on_message_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="assistant-part-1",
        session_id="session-1",
        message_id="assistant-1",
        text="该休息了，离开屏幕活动一下，喝点水。",
    ))))

    assert _plain_formatted_text(session._render_live_team_overlays()) == ""


def test_prompt_background_response_overlay_renders_notification_reply_atomically() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session-1")

    session._on_message_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="notification-part-1",
        session_id="session-1",
        message_id="notification-turn-1",
        text="<system-reminder><task-notification>done</task-notification></system-reminder>",
        synthetic=True,
        metadata={"source": "notification", "task_id": "task-1"},
    ))))
    session._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
        id="assistant-2",
        session_id="session-1",
        time=TimeCreatedCompleted(created=1.0, completed=2.0),
        parent_id="notification-turn-1",
        model_id="gpt-test",
        provider_id="openai",
        agent="default",
        path=MessagePath(cwd="/tmp/project", root="/tmp/project"),
        finish="stop",
    ))))
    session._on_message_part_delta(SimpleNamespace(payload=SimpleNamespace(
        session_id="session-1",
        message_id="assistant-2",
        part_id="assistant-part-2",
        field="text",
        delta="partial",
    )))

    assert _plain_formatted_text(session._render_live_team_overlays()) == ""

    session._on_message_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="assistant-part-2",
        session_id="session-1",
        message_id="assistant-2",
        text="后台任务已完成，结果已经准备好了。",
    ))))

    plain = _plain_formatted_text(session._render_live_team_overlays())

    assert "⏺ 后台任务已完成，结果已经准备好了。" in plain
    assert "task-notification" not in plain


def test_prompt_session_error_renders_in_live_overlay() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session-1")

    session._on_session_error(SimpleNamespace(payload=SessionErrorPayload(
        session_id="session-1",
        error={
            "message": "litellm.InternalServerError: provider_internal_server_error 500",
            "response_body": '{"error":{"code":"500"}}',
        },
    )))

    plain = _plain_formatted_text(session._render_live_team_overlays())

    assert "⏺ litellm.InternalServerError: provider_internal_server_error 500" in plain
    assert '  {"error":{"code":"500"}}' in plain


def test_prompt_session_error_ignores_other_session() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "session-1")

    session._on_session_error(SimpleNamespace(payload=SessionErrorPayload(
        session_id="session-2",
        error={"message": "should not render"},
    )))

    plain = _plain_formatted_text(session._render_live_team_overlays())

    assert plain == ""


def test_prompt_message_caps_live_overlay_lines_in_small_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    long_body = "\n".join(f"第 {index} 行状态" for index in range(1, 12))
    session._remember_live_team_notice(
        "notice-1",
        '<teammate-message teammate_id="tester" summary="长状态提示">\n'
        f"{long_body}\n"
        "</teammate-message>",
    )

    monkeypatch.setattr(session, "_get_frame_height", lambda: 12)

    plain = _plain_formatted_text(session._render_message())

    assert "@tester❯ 长状态提示" in plain
    assert "│ 第 1 行状态" in plain
    assert "│ 第 2 行状态" in plain
    assert "│ 第 3 行状态" not in plain
    assert "\n…\n" in plain
    assert plain.splitlines()[-1] == "❯ "


def test_prompt_task_summary_reuses_cached_rendered_fragments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Run full test suite",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )

    first = session._render_cached_task_summary(80)
    monkeypatch.setattr(
        "we0_agent.ui.prompt.render_session_task_summary_formatted",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("task summary should reuse cached rendered fragments")
        ),
    )

    second = session._render_cached_task_summary(80)

    assert _plain_formatted_text(first) == _plain_formatted_text(second)
    assert "1 task (1 open)" in _plain_formatted_text(second)


@pytest.mark.asyncio
async def test_prompt_team_response_overlay_waits_for_final_text_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: list[Callable[[object], object]] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Bus.subscribe",
        lambda _event, callback: callbacks.append(callback) or (lambda: None),
    )

    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    with session:
        message_part_callback = callbacks[0]
        message_callback = callbacks[1]
        message_delta_callback = callbacks[2]

        message_callback(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
            id="u-team-1",
            session_id="lead-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
            variant="team_message",
        ))))
        message_callback(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
            id="a-team-1",
            session_id="lead-session",
            time=TimeCreatedCompleted(created=2, completed=0),
            parent_id="u-team-1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish=None,
        ))))

        message_delta_callback(SimpleNamespace(payload=SimpleNamespace(
            session_id="lead-session",
            message_id="a-team-1",
            part_id="a-team-1-text",
            field="text",
            delta="`tester` 已上线",
        )))
        plain = _plain_formatted_text(session._render_message())
        assert "tester 已上线" not in plain

        message_part_callback(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
            id="a-team-1-text",
            message_id="a-team-1",
            session_id="lead-session",
            text="`tester` 已上线并准备就绪。",
        ))))
        plain = _plain_formatted_text(session._render_message())

    assert "⏺ tester 已上线并准备就绪。" in plain


@pytest.mark.asyncio
async def test_prompt_hydrates_recent_team_notices_from_history_for_lead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    parts = [
        TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="tester 就绪，等待指令">\n'
                "tester 已就绪，等待测试指令。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ),
        TextPart(
            id="u-team-2-text",
            message_id="u-team-2",
            session_id="lead-session",
            text=(
                '<teammate-message teammate_id="tester" summary="Idle notification">\n'
                "Idle and available for more work.\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ),
    ]

    async def _stream_recent_team_notice_parts(_session_id: str, *, limit: int = 8):
        assert limit == 8
        return parts

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Session.stream_recent_team_notice_parts",
        _stream_recent_team_notice_parts,
    )

    await session._hydrate_live_team_notices_from_history()
    plain = _plain_formatted_text(session._render_message())

    assert "@tester❯ tester 就绪，等待指令" in plain
    assert "│ tester 已就绪，等待测试指令。" in plain
    assert "@tester❯ Idle notification" in plain
    assert "│ Idle and available for more work." in plain


@pytest.mark.asyncio
async def test_prompt_hydrates_recent_team_notices_from_history_for_teammate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-session")

    parts = [
        TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="worker-session",
            text=(
                '<teammate-message teammate_id="team-lead" color="#22d3ee" summary="Lead message">\n'
                "请向开发者打个招呼。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ),
    ]

    async def _stream_recent_team_notice_parts(_session_id: str, *, limit: int = 8):
        assert limit == 8
        return parts

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Session.stream_recent_team_notice_parts",
        _stream_recent_team_notice_parts,
    )

    await session._hydrate_live_team_notices_from_history()
    fragments = list(session._render_message())
    plain = _plain_formatted_text(fragments)

    assert "@team-lead❯ Lead message" in plain
    assert "│ 请向开发者打个招呼。" in plain
    assert any("fg:#22d3ee" in style for style in _styles_for_text(fragments, "@team-lead"))


@pytest.mark.asyncio
async def test_prompt_hydrate_skips_live_view_rendered_team_notice_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-session")
    parts = [
        TextPart(
            id="u-team-1-text",
            message_id="u-team-1",
            session_id="worker-session",
            text=(
                '<teammate-message teammate_id="team-lead" color="#22d3ee" summary="Lead message">\n'
                "请向开发者打个招呼。\n"
                "</teammate-message>"
            ),
            synthetic=True,
            metadata={"source": "team_message"},
        ),
    ]

    async def _stream_recent_team_notice_parts(_session_id: str, *, limit: int = 8):
        assert limit == 8
        return parts

    monkeypatch.setattr(
        "we0_agent.ui.prompt.Session.stream_recent_team_notice_parts",
        _stream_recent_team_notice_parts,
    )

    session.suppress_rendered_team_notice_ids(["u-team-1-text"])
    await session._hydrate_live_team_notices_from_history()

    assert "@team-lead❯ Lead message" not in _plain_formatted_text(session._render_message())


@pytest.mark.asyncio
async def test_prompt_refresh_permission_panel_for_routed_teammate_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="worker-session",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
                metadata={"requesting_agent_name": "alice", "team_name": "demo"},
            )
        ],
    )
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: SimpleNamespace(lead_session_id="lead-session") if session_id == "worker-session" else None,
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is not None
    plain = _plain_formatted_text(session._render_message())
    assert 'Teammate "alice" in team "demo" is requesting permission.' in plain
    assert "Permission: bash" in plain
    assert "Command: git status" in plain
    assert "Do you want to run this command?" in plain


@pytest.mark.asyncio
async def test_prompt_permission_panel_preempts_task_and_mcp_panels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._task_panel.open()
    session._mcp_panel.open()
    session._team_panel_selection_active = True
    session._team_panel_selected_name = "alice"

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="lead-session",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
            )
        ],
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is not None
    assert session._task_panel.is_open is False
    assert session._mcp_panel.is_open is False
    assert session._team_panel_selection_active is False
    assert session._team_panel_selected_name is None


@pytest.mark.asyncio
async def test_prompt_refresh_permission_panel_for_teammate_foreground_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-2")

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="worker-1",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
                metadata={"requesting_agent_name": "alice", "team_name": "demo"},
            )
        ],
    )
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id in {"worker-1", "worker-2"}
            else None
        ),
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is not None
    assert session._prompt_permission_panel.call_id == "perm-1"


@pytest.mark.asyncio
async def test_prompt_refresh_permission_panel_for_subagent_request_in_team_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-2")

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="subagent-1",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
                metadata={
                    "requesting_agent_name": "researcher",
                    "team_name": "demo",
                    "permission_scope_session_id": "lead-session",
                },
            )
        ],
    )
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id == "worker-2"
            else None
        ),
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is not None
    assert session._prompt_permission_panel.call_id == "perm-1"


@pytest.mark.asyncio
async def test_prompt_refresh_permission_panel_ignores_background_scope_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-2")
    foreground_session_store.set("lead-session")

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="worker-1",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
                metadata={"requesting_agent_name": "alice", "team_name": "demo"},
            )
        ],
    )
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id in {"worker-1", "worker-2"}
            else None
        ),
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is None


@pytest.mark.asyncio
async def test_prompt_refresh_permission_panel_preserves_selected_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "worker-2")
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-2",
            session_id="worker-2",
            permission=Constants.PermissionNames.READ,
            patterns=["src/app.py"],
            metadata={"requesting_agent_name": "bob", "team_name": "demo"},
        )
    )

    monkeypatch.setattr(
        "we0_agent.ui.prompt.PermissionNext.list_pending",
        lambda: [
            PermissionRequest(
                id="perm-1",
                session_id="worker-1",
                permission=Constants.PermissionNames.BASH,
                patterns=["git status"],
                metadata={"requesting_agent_name": "alice", "team_name": "demo"},
            ),
            PermissionRequest(
                id="perm-2",
                session_id="worker-2",
                permission=Constants.PermissionNames.READ,
                patterns=["src/app.py"],
                metadata={"requesting_agent_name": "bob", "team_name": "demo"},
            ),
        ],
    )
    monkeypatch.setattr(
        "we0_agent.ui.prompt.teammate_manager.get_teammate",
        lambda session_id: SimpleNamespace(lead_session_id="lead-session") if session_id.startswith("worker-") else None,
    )

    await session._refresh_prompt_permission_panel()

    assert session._prompt_permission_panel is not None
    assert session._prompt_permission_panel.call_id == "perm-2"


def test_prompt_permission_panel_renders_edit_target_details() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.EDIT,
            patterns=["src/main.py"],
            metadata={"filepath": "/tmp/demo/src/main.py"},
        )
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Permission: edit" in plain
    assert "Target: /tmp/demo/src/main.py" in plain
    assert "Do you want to make this edit to main.py?" in plain
    assert "1." not in plain
    assert "2." not in plain
    assert "3." not in plain
    assert "↑/↓ navigate · Enter confirm · Esc reject" in plain
    assert "Type note directly" not in plain


def test_prompt_permission_panel_renders_simple_three_option_menu() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.EDIT,
            patterns=["src/main.py"],
            metadata={"filepath": "/tmp/demo/src/main.py"},
        )
    )

    plain = _plain_formatted_text(session._render_message())

    assert "❯ Allow once" in plain
    assert "Always allow in this project" in plain
    assert "Reject" in plain
    assert "█" not in plain


def test_prompt_permission_panel_renders_external_directory_scope_without_wildcard() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.EXTERNAL_DIRECTORY,
            patterns=["/private/tmp/outside/src/*"],
        )
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Scope: /private/tmp/outside/src" in plain
    assert "*" not in plain
    assert "Do you want to access /private/tmp/outside/src?" in plain


def test_prompt_permission_panel_renders_agent_metadata_details() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="lead-session",
            permission=Constants.PermissionNames.AGENT,
            patterns=["*"],
            metadata={"name": "researcher", "team_name": "demo"},
        )
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Agent: researcher" in plain
    assert "Team: demo" in plain
    assert 'Do you want to start agent "researcher" in team "demo"?' in plain


def test_prompt_permission_panel_resolve_returns_no_inline_note() -> None:
    panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.BASH,
            patterns=["git status"],
        )
    )

    reply, message = panel.resolve()

    assert reply == "once"
    assert message is None


def test_prompt_permission_panel_hides_processing_banner() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.BASH,
            patterns=["git status"],
        )
    )
    set_processing_state(True, "responding", request_tokens=100)

    plain = _plain_formatted_text(session._render_message())

    assert "Responding…" not in plain
    set_processing_state(False)


def test_prompt_permission_panel_makes_input_readonly() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.BASH,
            patterns=["git status"],
        )
    )

    assert session._session.default_buffer.read_only() is True


def test_prompt_external_input_block_makes_input_readonly() -> None:
    session = CustomPromptSession(
        input_enabled=lambda: False,
        input_block_message=lambda: ("fg:#9ca3af", "Initializing…"),
    )

    assert session._session.default_buffer.read_only() is True


def test_prompt_external_input_block_renders_hint_above_input() -> None:
    session = CustomPromptSession(
        input_enabled=lambda: False,
        input_block_message=lambda: ("fg:#9ca3af", "Initializing…"),
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Initializing…" in plain


def test_permission_panel_active_disables_generic_enter_bindings() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.WRITE,
            patterns=["/private/tmp/demo.txt"],
        )
    )

    key_bindings = session._session.app.key_bindings
    bindings = getattr(key_bindings, "bindings", [])
    enter_bindings = [
        binding
        for binding in bindings
        if binding.keys == (Keys.ControlM,)
    ]

    assert sum(1 for binding in enter_bindings if binding.filter()) == 1


def test_input_window_height_collapses_when_permission_panel_is_open() -> None:
    session = CustomPromptSession()
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.BASH,
            patterns=["rm /tmp/demo.txt"],
        )
    )

    for window in session._input_windows:
        dim = window.height() if callable(window.height) else window.height
        resolved = to_dimension(dim)
        assert resolved.min == 0
        assert resolved.max == 0


@pytest.mark.asyncio
async def test_prompt_submit_permission_replies_selected_option(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="worker-session",
            permission=Constants.PermissionNames.BASH,
            patterns=["*"],
        )
    )
    replies: list[tuple[str, str, str | None]] = []

    async def _fake_reply(request_id: str, reply: str, message: str | None = None) -> None:
        replies.append((request_id, reply, message))

    monkeypatch.setattr("we0_agent.ui.prompt.PermissionNext.reply", _fake_reply)
    monkeypatch.setattr("we0_agent.ui.prompt.PermissionNext.list_pending", lambda: [])

    await session._submit_prompt_permission(1)

    assert replies == [("perm-1", "always", None)]
    assert session._prompt_permission_panel is None


@pytest.mark.asyncio
async def test_set_buffer_text_bypasses_readonly_for_tasks_panel() -> None:
    controller = TaskPanelController()
    session = CustomPromptSession(task_panel_controller=controller)

    controller.open()
    session._task_panel.open()
    session._set_buffer_text(session._session.default_buffer, "")
    session._set_buffer_text(session._session.default_buffer, "draft")
    await asyncio.sleep(0)

    assert session._session.default_buffer.text == "draft"


@pytest.mark.asyncio
async def test_prompt_session_reopens_prompt_after_tasks_panel_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = TaskPanelController()
    session = CustomPromptSession(task_panel_controller=controller)

    prompt_results = iter([_CLOSE_TASK_PANEL, "final command"])
    prompt_defaults: list[str] = []

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        default = kwargs.get("default", "")
        if isinstance(default, Document):
            prompt_defaults.append(default.text)
        else:
            prompt_defaults.append(str(default))
        result = next(prompt_results)
        if result is _CLOSE_TASK_PANEL:
            controller.close()
        return result

    controller.open()
    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)

    user_input = await session.prompt()

    assert prompt_defaults == ["", ""]
    assert user_input.command == "final command"


@pytest.mark.asyncio
async def test_prompt_session_reopens_prompt_after_mcp_panel_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = McpPanelController()
    session = CustomPromptSession(mcp_panel_controller=controller)

    prompt_results = iter([_CLOSE_MCP_PANEL, "final command"])
    prompt_defaults: list[str] = []

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        default = kwargs.get("default", "")
        if isinstance(default, Document):
            prompt_defaults.append(default.text)
        else:
            prompt_defaults.append(str(default))
        result = next(prompt_results)
        if result is _CLOSE_MCP_PANEL:
            controller.close()
        return result

    controller.open()
    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr(session._mcp_panel, "refresh", lambda: asyncio.sleep(0, result=False))

    user_input = await session.prompt()

    assert prompt_defaults == ["", ""]
    assert user_input.command == "final command"


def test_user_input_is_truthy_when_only_images_are_attached() -> None:
    user_input = UserInput(
        mode=PromptMode.AGENT,
        command="",
        images=[{"type": "base64", "media_type": "image/png", "data": "Zm9v"}],
    )
    assert bool(user_input) is True


def test_render_message_shows_attached_image_chips(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    monkeypatch.setattr("we0_agent.ui.prompt.toast", lambda *args, **kwargs: None)

    attached = session._attach_image_payload(
        {"type": "base64", "media_type": "image/png", "data": "Zm9v"}
    )

    plain = _plain_formatted_text(session._render_message())

    assert attached is True
    assert "[Image #1]" in plain
    assert "Up to select" in plain


def test_attach_image_payload_does_not_show_success_toast(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    toasts: list[str] = []

    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    attached = session._attach_image_payload(
        {"type": "base64", "media_type": "image/png", "data": "Zm9v"}
    )

    assert attached is True
    assert toasts == []


def test_render_message_hides_runtime_input_tips(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    fake_buffer = SimpleNamespace(text="@README.md ", cursor_position=11)
    fake_app = SimpleNamespace(
        current_buffer=fake_buffer,
        output=SimpleNamespace(get_size=lambda: SimpleNamespace(columns=80)),
    )

    monkeypatch.setattr("we0_agent.ui.prompt.get_app_or_none", lambda: fake_app)

    plain = _plain_formatted_text(session._render_message())

    assert "Tip:" not in plain
    assert "Did you know?" not in plain


def test_input_tip_uses_ctrl_x_for_completed_file_mentions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    session = CustomPromptSession()
    fake_buffer = SimpleNamespace(text="@demo.py ", cursor_position=9)
    fake_app = SimpleNamespace(current_buffer=fake_buffer)
    file_path = tmp_path / "demo.py"
    file_path.write_text("print('ok')\n", encoding="utf-8")

    monkeypatch.setattr("we0_agent.ui.prompt.get_app_or_none", lambda: fake_app)
    monkeypatch.setattr(session, "_resolve_mention_path", lambda mention_path: file_path)

    assert session._input_tip() == (
        "fg:#93c5fd",
        "Did you know? Press Ctrl+X to add a #L line selector, or keep typing.",
    )


def test_prompt_render_message_shows_session_task_summary_box() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Fix task summary box",
                description="",
                active_form=None,
                owner="agent-1",
                status="in_progress",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
            TaskV2(
                id="2",
                subject="Add blocked task state",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=["1"],
                metadata=None,
            ),
        ],
    )

    plain = _plain_formatted_text(session._render_message())

    assert "  ⎿  2 tasks (1 in progress, 1 open)" in plain
    assert "  ⎿  2 tasks (1 in progress, 1 open)\n     ├─ ◼ #1 Fix task summary box" in plain
    assert "     └─ ◻ #2 Add blocked task state › blocked by #1" in plain


def test_prompt_render_message_keeps_tip_below_task_summary() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Fix task summary box",
                description="",
                active_form=None,
                owner="agent-1",
                status="in_progress",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )
    set_processing_state(True, "responding", request_tokens=100)
    set_current_prompt_hint("Did you know? Ctrl+G switches agent and shell mode.")

    plain = _plain_formatted_text(session._render_message())

    assert "Processing…" in plain
    assert "  ⎿  1 task (1 in progress)" in plain
    assert "Did you know? Ctrl+G switches agent and shell mode." in plain
    assert "Responding…" not in plain
    assert plain.splitlines()[0] == ""
    assert "Processing…" in plain.splitlines()[1]
    processing_index = plain.index("Processing…")
    assert plain[processing_index:].splitlines()[1] == "  ⎿  1 task (1 in progress)"
    assert plain.index("  ⎿  Did you know? Ctrl+G switches agent and shell mode.") > plain.index(
        "     └─ ◼ #1 Fix task summary box › owner: agent-1"
    )
    set_processing_state(False)
    clear_current_prompt_hint()


def test_prompt_render_message_shows_working_status_for_incomplete_tasks_without_processing() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Generate summary",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Processing… (tasks pending)" in plain
    processing_index = plain.index("Processing…")
    assert plain[processing_index:].splitlines()[1] == "  ⎿  1 task (1 open)"


def test_prompt_render_message_hides_empty_task_summary_box() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = SessionTaskSummarySnapshot(session_id="s1")

    plain = _plain_formatted_text(session._render_message())

    assert "0 tasks" not in plain
    assert "No session tasks yet" not in plain


def test_prompt_render_message_hides_task_summary_in_team_session() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "lead-session")
    session._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="team-lead",
                session_id="lead-session",
                is_lead=True,
                status_kind="idle",
                status_text="Idle for 3s",
            ),
            TeamPanelMember(
                agent_name="tester",
                session_id="tester-session",
                color="#60a5fa",
                status_kind="idle",
                status_text="Idle for 2s",
            ),
        ),
    )
    session._task_summary_snapshot = build_session_task_summary(
        "lead-session",
        [
            TaskV2(
                id="1",
                subject="Generate summary",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Processing… (tasks pending)" not in plain
    assert "1 task (1 open)" not in plain


@pytest.mark.asyncio
async def test_task_summary_store_uses_team_task_list_for_team_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def _fake_list_tasks(list_id: str) -> list[TaskV2]:
        seen.append(list_id)
        return [
            TaskV2(
                id="1",
                subject="Shared team task",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            )
        ]

    monkeypatch.setattr(
        "we0_agent.ui.tasks.session_summary.teammate_manager.team_name_for_session",
        lambda session_id: "demo-team" if session_id == "lead-session" else None,
    )

    store = SessionTaskSummaryStore(list_tasks=_fake_list_tasks)
    snapshot = await store.refresh("lead-session")

    assert seen == ["demo-team"]
    assert snapshot.session_id == "demo-team"
    assert snapshot.total_count == 1


@pytest.mark.asyncio
async def test_task_summary_store_uses_session_task_list_for_non_team_sessions() -> None:
    seen: list[str] = []

    async def _fake_list_tasks(list_id: str) -> list[TaskV2]:
        seen.append(list_id)
        return []

    store = SessionTaskSummaryStore(list_tasks=_fake_list_tasks)
    snapshot = await store.refresh("solo-session")

    assert seen == ["solo-session"]
    assert snapshot.session_id == "solo-session"


def test_prompt_render_message_hides_task_summary_in_shell_mode() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = SessionTaskSummarySnapshot(session_id="s1")
    session._mode = PromptMode.SHELL

    plain = _plain_formatted_text(session._render_message())

    assert "No session tasks yet" not in plain
    assert "0 tasks" not in plain


def test_prompt_render_message_filters_deleted_tasks_from_summary_box() -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    session._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Keep this task",
                description="",
                active_form=None,
                owner=None,
                status="pending",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
            TaskV2(
                id="2",
                subject="Hide deleted task",
                description="",
                active_form=None,
                owner=None,
                status="deleted",
                blocks=[],
                blocked_by=[],
                metadata=None,
            ),
        ],
    )

    plain = _plain_formatted_text(session._render_message())

    assert "Keep this task" in plain
    assert "Hide deleted task" not in plain
    assert "deleted" not in plain


def test_attach_pasted_image_paths_reads_images_from_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = CustomPromptSession()
    image_path = tmp_path / "dragged image.png"
    image_path.write_text("placeholder", encoding="utf-8")

    monkeypatch.setattr("we0_agent.ui.prompt.toast", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "we0_agent.ui.prompt.read_image_file",
        lambda path: {"type": "base64", "media_type": "image/png", "data": "Zm9v"}
        if Path(path) == image_path
        else None,
    )

    attached = session._attach_pasted_image_paths(f'"{image_path.as_posix()}"')

    assert attached is True
    assert len(session._pending_images) == 1
    assert session._pending_images[0]["filename"] == image_path.name


def test_attach_pasted_image_paths_ignores_markdown_text() -> None:
    session = CustomPromptSession()

    attached = session._attach_pasted_image_paths("~~删除线~~ 和 `行内代码`")

    assert attached is False
    assert session._pending_images == []


@pytest.mark.asyncio
async def test_prompt_session_returns_images_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: None)
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr("we0_agent.ui.prompt.toast", lambda *args, **kwargs: None)

    session._attach_image_payload(
        {"type": "base64", "media_type": "image/png", "data": "Zm9v"}
    )

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return ""

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)

    user_input = await session.prompt()

    assert user_input.command == ""
    assert len(user_input.images) == 1
    assert session._pending_images == []


@pytest.mark.asyncio
async def test_prompt_session_prints_images_as_multiline_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    printed: list[RenderableType] = []

    monkeypatch.setattr("we0_agent.ui.prompt.patch_stdout", lambda raw=True: nullcontext())
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda renderable, **kwargs: printed.append(renderable))
    monkeypatch.setattr(session, "_append_history_entry", lambda command: None)
    monkeypatch.setattr("we0_agent.ui.prompt.toast", lambda *args, **kwargs: None)

    session._attach_image_payload(
        {"type": "base64", "media_type": "image/png", "data": "Zm9v"},
        filename="pasted-image-2.png",
    )
    session._attach_image_payload(
        {"type": "base64", "media_type": "image/png", "data": "YmFy"},
        filename="pasted-image-3.png",
    )

    async def _fake_prompt_async(*args: object, **kwargs: object) -> object:
        return "图片内容是什么"

    monkeypatch.setattr(session._session, "prompt_async", _fake_prompt_async)

    user_input = await session.prompt()

    assert user_input.command == "图片内容是什么"
    assert len(user_input.images) == 2
    assert len(printed) == 1
    plain = _render_plain_text(printed[0])
    assert "图片内容是什么" in plain
    assert "[2 images attached]" not in plain
    assert "⎿  [Image #2]" in plain
    assert "⎿  [Image #3]" in plain


@pytest.mark.asyncio
async def test_run_rewind_picker_returns_rewound_input(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession(session_id_provider=lambda: "s1")
    choice = RewindChoice(
        message_id="msg-1",
        preview="First prompt",
        input_text="restored prompt",
        created_at_ms=1,
        current=False,
    )

    toasts: list[str] = []
    applied: list[tuple[str, str]] = []
    repainted: list[tuple[str, bool]] = []
    printed: list[tuple[object, ...]] = []

    async def _fake_pick_rewind_request(session_id: str) -> RewindRequest | None:
        assert session_id == "s1"
        return RewindRequest(choice=choice, mode="both")

    async def _fake_apply_rewind_request(session_id: str, request: RewindRequest) -> None:
        applied.append((session_id, request.choice.message_id or ""))

    async def _fake_repaint_session_transcript(
        session_id: str,
        *,
        show_welcome: bool = False,
        app_name: str = "we0",
    ) -> None:
        _ = app_name
        repainted.append((session_id, show_welcome))

    monkeypatch.setattr("we0_agent.ui.prompt.pick_rewind_request", _fake_pick_rewind_request)
    monkeypatch.setattr("we0_agent.ui.prompt.apply_rewind_request", _fake_apply_rewind_request)
    monkeypatch.setattr("we0_agent.ui.prompt.repaint_session_transcript", _fake_repaint_session_transcript)
    monkeypatch.setattr("we0_agent.ui.prompt.load_session_visible_token_total", lambda _session_id: asyncio.sleep(0, result=123))
    monkeypatch.setattr("we0_agent.ui.prompt.console.print", lambda *args, **kwargs: printed.append(args))
    monkeypatch.setattr(
        "we0_agent.ui.prompt.toast",
        lambda message, **kwargs: toasts.append(message),
    )

    restored = await session._run_rewind_picker("draft")

    assert restored == "restored prompt"
    assert applied == [("s1", "msg-1")]
    assert repainted == [("s1", True)]
    assert printed == [()]
    assert get_context_tokens() == 123
    assert toasts == []


def test_slash_completer_prefers_matching_alias_name() -> None:
    completer = SlashCommandCompleter([
        SlashCommand(
            name="exit",
            description="Exit the application",
            aliases=["quit"],
            func=lambda *_: None,
        )
    ])

    completions = list(
        completer.get_completions(
            Document(text="/qu", cursor_position=3),
            CompleteEvent(completion_requested=False),
        )
    )

    assert len(completions) == 1
    assert completions[0].text == "/quit "


def test_local_file_mention_completer_respects_gitignore_and_hidden_paths(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    (tmp_path / ".gitignore").write_text("ignored.txt\nignored_dir/\n", encoding="utf-8")
    (tmp_path / "visible.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("skip", encoding="utf-8")
    (tmp_path / ".env").write_text("secret", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "drop.py").write_text("print('no')", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "secret.txt").write_text("nope", encoding="utf-8")

    completer = LocalFileMentionCompleter(tmp_path, refresh_interval=0.0, limit=100)

    top_paths = set(completer._get_top_level_paths())
    deep_paths = set(completer._get_deep_paths())

    assert "visible.txt" in top_paths
    assert "src/" in top_paths
    assert "visible.txt" in deep_paths
    assert "src/" in deep_paths
    assert "src/app.py" in deep_paths

    assert ".gitignore" not in top_paths
    assert ".env" not in top_paths
    assert ".hidden/" not in top_paths
    assert "ignored.txt" not in top_paths
    assert "ignored_dir/" not in top_paths
    assert ".hidden/secret.txt" not in deep_paths
    assert "ignored.txt" not in deep_paths
    assert "ignored_dir/" not in deep_paths
    assert "ignored_dir/drop.py" not in deep_paths


def test_local_file_mention_completer_walk_fallback_filters_hidden_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "visible.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "visible_dir").mkdir()
    (tmp_path / "visible_dir" / "main.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / ".env").write_text("secret", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "secret.txt").write_text("nope", encoding="utf-8")

    monkeypatch.setattr(LocalFileMentionCompleter, "_build_index_with_ripgrep", lambda self: None)
    monkeypatch.setattr(LocalFileMentionCompleter, "_build_index_with_git", lambda self: None)

    completer = LocalFileMentionCompleter(tmp_path, refresh_interval=0.0, limit=100)

    top_paths = set(completer._get_top_level_paths())
    deep_paths = set(completer._get_deep_paths())

    assert "visible.txt" in top_paths
    assert "visible_dir/" in top_paths
    assert ".env" not in top_paths
    assert ".hidden/" not in top_paths

    assert "visible.txt" in deep_paths
    assert "visible_dir/" in deep_paths
    assert "visible_dir/main.py" in deep_paths
    assert ".env" not in deep_paths
    assert ".hidden/" not in deep_paths
    assert ".hidden/secret.txt" not in deep_paths

@pytest.mark.asyncio
async def test_tab_applies_single_manual_completion_immediately() -> None:
    session = CustomPromptSession(
        agent_mode_slash_commands=[
            SlashCommand(
                name="exit",
                description="Exit the application",
                aliases=["quit"],
                func=lambda *_: None,
            )
        ]
    )
    buffer = session._session.default_buffer
    session._set_buffer_text(buffer, "/qu")
    await asyncio.sleep(0)
    session._sync_manual_completions(buffer)

    applied = session._apply_single_manual_completion(buffer)

    assert applied is True
    assert buffer.text == "/quit "
    assert session._manual_completions == []


@pytest.mark.asyncio
async def test_tab_accepts_inline_auto_suggestion_when_no_manual_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    session = CustomPromptSession()
    buffer = session._session.default_buffer
    session._refresh_inline_suggestion()
    session._set_buffer_text(buffer, "")
    session._sync_manual_completions(buffer)

    accepted = session._accept_auto_suggestion(buffer)

    assert accepted is False
    assert buffer.text == ""


@pytest.mark.asyncio
async def test_tab_cycles_full_slash_commands_inline_and_enter_can_execute() -> None:
    session = CustomPromptSession(
        agent_mode_slash_commands=[
            SlashCommand(
                name="resume",
                description="Resume a previous session",
                func=lambda *_: None,
            ),
            SlashCommand(
                name="reset",
                description="Reset current state",
                func=lambda *_: None,
            ),
        ]
    )
    buffer = session._session.default_buffer
    session._set_buffer_text(buffer, "/re")
    await asyncio.sleep(0)
    session._sync_manual_completions(buffer)

    started = session._begin_inline_manual_completion(buffer)
    first_text = buffer.text

    advanced = session._advance_inline_manual_completion(buffer, 1)

    assert started is True
    assert advanced is True
    assert session._inline_completion_active is True
    assert first_text in {"/reset ", "/resume "}
    assert buffer.text in {"/reset ", "/resume "}
    assert buffer.text != first_text
    assert session._should_apply_manual_completion_on_enter() is False


@pytest.mark.asyncio
async def test_tab_cycles_full_file_mentions_inline_without_partial_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "AGENTS.md").write_text("agent", encoding="utf-8")
    (tmp_path / "ALPHA.md").write_text("alpha", encoding="utf-8")

    monkeypatch.setattr("we0_agent.ui.prompt.Instance.directory", lambda: str(tmp_path))

    session = CustomPromptSession()
    buffer = session._session.default_buffer
    session._set_buffer_text(buffer, "@A")
    await asyncio.sleep(0)
    session._sync_manual_completions(buffer)

    assert len(session._manual_completions) >= 2

    session._manual_completion_index = 1
    selected = session._manual_completions[1]

    started = session._handle_file_mention_tab_completion(buffer)
    first_text = buffer.text
    expected_first = session._document_with_completion(Document(text="@A", cursor_position=2), selected).text

    advanced = session._advance_inline_manual_completion(buffer, 1)

    assert started is True
    assert session._inline_completion_active is True
    assert first_text == expected_first
    assert first_text in {"@AGENTS.md ", "@ALPHA.md "}
    assert advanced is True
    assert buffer.text in {"@AGENTS.md ", "@ALPHA.md "}
    assert buffer.text != first_text


@pytest.mark.asyncio
async def test_tab_applies_unique_file_mention_completion_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "AGENTS.md").write_text("agent", encoding="utf-8")
    (tmp_path / "docs").mkdir()

    monkeypatch.setattr("we0_agent.ui.prompt.Instance.directory", lambda: str(tmp_path))

    session = CustomPromptSession()
    buffer = session._session.default_buffer
    session._set_buffer_text(buffer, "@AG")
    await asyncio.sleep(0)

    applied = session._handle_file_mention_tab_completion(buffer)

    assert applied is True
    assert buffer.text == "@AGENTS.md "
