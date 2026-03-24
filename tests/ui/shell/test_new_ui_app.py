from __future__ import annotations

import asyncio

import pytest
from prompt_toolkit.layout.controls import BufferControl

from we0_agent.new_ui import app as new_ui_app_module
from we0_agent.new_ui.app import NewUiAppModel, NewUiTerminalApp
from we0_agent.new_ui.app_runtime import (
    AppAgentToolProgress,
    AppRuntimeLine,
    AppSessionChoice,
    AppRuntimeSnapshot,
    AppTaskItem,
)
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.runtime_state import SessionMode
from we0_agent.new_ui.spec import ModalKind
from we0_agent.new_ui.window import WindowRole
from we0_agent.ui.mcp_panel import McpPanelSnapshot, McpSection, McpServerItem

_WELCOME_GREETINGS = (
    "Ready when you are.",
    "Here with you.",
    "We begin here.",
    "Start anywhere.",
    "Build from here.",
    "Let the work unfold.",
    "The signal is clear.",
    "In good company.",
)


def _sample_mcp_snapshot() -> McpPanelSnapshot:
    filesystem = McpServerItem(
        key="filesystem",
        name="filesystem",
        transport_kind="stdio",
        enabled=True,
        is_builtin=False,
        status="connected",
        status_text="✔ connected",
        status_style="fg:#34d399",
        active_tool_count=3,
        total_tool_count=3,
        command="uvx",
        args=("mcp-server-filesystem", "."),
        tools=("read_file", "write_file", "list_dir"),
    )
    docs = McpServerItem(
        key="docs",
        name="docs",
        transport_kind="builtin",
        enabled=False,
        is_builtin=True,
        status="disabled",
        status_text="○ disabled",
        status_style="fg:#9ca3af",
        tools=("search_docs", "open_reference"),
    )
    return McpPanelSnapshot(
        sections=(
            McpSection(title="stdio", items=(filesystem,)),
            McpSection(title="builtin", items=(docs,)),
        ),
        items=(filesystem, docs),
    )


def test_new_ui_app_model_renders_permission_overlay() -> None:
    model = NewUiAppModel()

    assert model.handle_key("f4") is True

    rendered = model.render_text(Size(96, 28))

    assert "Permission" in rendered
    assert "Permission: edit" in rendered
    assert "Do you want to make this edit to app.py?" in rendered
    assert "Allow once" in rendered
    assert "❯ Ask anything or type /help" not in rendered


def test_new_ui_app_model_default_render_uses_welcome_page_without_debug_runtime_text() -> None:
    model = NewUiAppModel()

    rendered = model.render_text(Size(96, 28))

    assert any(greeting in rendered for greeting in _WELCOME_GREETINGS)
    assert "we0 CLI" in rendered
    assert "new_ui host runtime" not in rendered
    assert "window: solo" not in rendered
    assert "Commands: /help" not in rendered


def test_new_ui_app_model_render_formatted_shows_cursor_when_input_is_active(monkeypatch: pytest.MonkeyPatch) -> None:
    model = NewUiAppModel()
    monkeypatch.setattr("we0_agent.new_ui.app.time.monotonic", lambda: 0.0)

    fragments = model.render_formatted(Size(96, 28))
    text = "".join(fragment for _style, fragment in fragments)

    assert "█" in text


def test_new_ui_app_model_render_formatted_hides_cursor_when_overlay_is_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = NewUiAppModel()
    monkeypatch.setattr("we0_agent.new_ui.app.time.monotonic", lambda: 0.0)

    assert model.handle_key("f4") is True

    fragments = model.render_formatted(Size(96, 28))
    assert ("fg:#9ca3af", "█") not in fragments


def test_new_ui_app_model_submits_input_and_renders_transcript() -> None:
    model = NewUiAppModel()

    for ch in "hello":
        assert model.handle_key(ch) is True
    assert model.handle_key("enter") is True

    rendered = model.render_text(Size(96, 28))

    assert "hello" in rendered
    assert "[new_ui] echo: hello" in rendered


def test_new_ui_app_model_keeps_welcome_card_visible_for_early_conversation() -> None:
    model = NewUiAppModel()

    for ch in "hello":
        assert model.handle_key(ch) is True
    assert model.handle_key("enter") is True

    rendered = model.render_text(Size(96, 28))

    assert "we0 CLI" in rendered
    assert "[new_ui] echo: hello" in rendered


def test_new_ui_app_model_submits_first_message_to_backend_without_snapshot() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    for ch in "hello":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    assert submitted == ["hello"]


def test_new_ui_app_model_renders_processing_banner_after_backend_submit() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    for ch in "hello":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    busy_render = model.render_text(Size(96, 28))

    assert submitted == ["hello"]
    assert "Processing…" in busy_render
    assert "esc to interrupt" in busy_render
    assert "⎿  Did you know?" in busy_render

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
        )
    )
    idle_render = model.render_text(Size(96, 28))

    assert "Processing…" not in idle_render


def test_new_ui_app_model_processing_banner_keeps_one_blank_line_above_and_below() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    for ch in "hello":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True

    chrome_lines = model._input_chrome_lines(96)

    assert submitted == ["hello"]
    assert chrome_lines[0] == tuple()
    assert chrome_lines[-2] == tuple()


def test_new_ui_app_model_keeps_welcome_card_during_first_backend_turn() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    for ch in "hello":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True

    rendered = model.render_text(Size(96, 28))

    assert submitted == ["hello"]
    assert "we0 CLI" in rendered
    assert "Tips for getting started" in rendered
    assert "Processing…" in rendered


def test_new_ui_app_model_keeps_welcome_card_until_backend_emits_non_user_content() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            transcript=(
                AppRuntimeLine(line_id="user:1", source="user", text="hello"),
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "we0 CLI" in rendered
    assert "Tips for getting started" in rendered
    assert "❯ hello" in rendered


def test_new_ui_app_model_keeps_welcome_card_after_first_backend_content_arrives() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            transcript=(
                AppRuntimeLine(line_id="user:1", source="user", text="hello"),
                AppRuntimeLine(line_id="assistant:2", source="assistant", text="hi"),
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "we0 CLI" in rendered
    assert "Tips for getting started" in rendered
    assert "Tips for getting started" in rendered


def test_new_ui_app_model_switches_to_compact_brand_after_longer_transcript() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
            transcript=tuple(
                AppRuntimeLine(
                    line_id=f"assistant:{index}",
                    source="assistant",
                    text=f"line {index}",
                )
                for index in range(6)
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "██╗    ██╗███████╗" in rendered
    assert "we0 CLI" not in rendered
    assert "line 5" in rendered


def test_new_ui_app_model_renders_backend_assistant_markdown_in_body() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
            transcript=(
                AppRuntimeLine(
                    line_id="assistant:1",
                    source="assistant",
                    text="# Title\n\n```python\nprint('hi')\n```",
                ),
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "Title" in rendered
    assert "# Title" not in rendered
    assert "print('hi')" in rendered
    assert "```" not in rendered


def test_new_ui_app_model_renders_backend_team_markdown_with_teammate_chrome() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
            transcript=(
                AppRuntimeLine(
                    line_id="team:1",
                    source="team",
                    text='<teammate-message teammate_id="analyst" summary="thinking">- item</teammate-message>',
                ),
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "@analyst❯ thinking" in rendered
    assert "│ - item" in rendered


def test_new_ui_app_model_body_defaults_to_latest_lines_and_supports_scrollback() -> None:
    model = NewUiAppModel()

    for index in range(12):
        model._append_body("assistant", f"line {index}")

    latest = model.render_text(Size(40, 8))

    assert "line 11" in latest
    assert "line 0" not in latest
    assert "↑" in latest

    assert model.handle_key("pageup") is True
    scrolled = model.render_text(Size(40, 8))

    assert "↓" in scrolled
    assert "line 11" not in scrolled

    assert model.handle_key("home") is True
    oldest = model.render_text(Size(40, 8))

    assert "██╗    ██╗███████╗" in oldest
    assert "↓" in oldest


def test_new_ui_app_model_processing_banner_prefers_running_task_detail_over_waiting_hint() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            task_items=(
                AppTaskItem(
                    job_id="shell:1",
                    kind="shell",
                    title="pytest",
                    status="running",
                    description="tests/ui/shell",
                ),
            ),
        )
    )

    rendered = model.render_text(Size(96, 28))

    assert "Responding…" in rendered
    assert "⎿  ⏺ pytest · tests/ui/shell" in rendered
    assert "⎿  Did you know?" not in rendered


def test_new_ui_app_model_renders_idle_hint_and_plan_badge() -> None:
    model = NewUiAppModel()

    idle_render = model.render_text(Size(96, 28))
    assert "Did you know? Shift+Tab cycles default, accept-edits, and plan." not in idle_render
    assert "❯" in idle_render
    assert "Ask anything or type /help" not in idle_render

    model._runtime_for(model.current_session_id).set_mode(SessionMode.PLAN)
    plan_render = model.render_text(Size(96, 28))

    assert "⏸ plan mode on (shift+tab to cycle)" in plan_render


def test_new_ui_app_model_escape_dismisses_overlay_before_panel_and_input() -> None:
    model = NewUiAppModel()

    assert model.insert_text("x") is True
    panel_kind = model._panel_kind_from_arg("team")
    overlay_kind = model._overlay_kind_from_arg("permission")
    assert panel_kind is not None
    assert overlay_kind is not None
    model._open_panel(panel_kind)
    model._open_overlay(overlay_kind)

    assert model.dismiss_topmost() is True
    assert model._interaction_snapshot().overlay_lane.active is None
    assert model._interaction_snapshot().panel is not None
    assert model.dismiss_topmost() is True
    assert model._interaction_snapshot().panel is None
    assert model.dismiss_topmost() is True
    input_state = model._interaction_snapshot().input_state
    assert input_state is not None
    assert input_state.text == ""


def test_new_ui_app_model_teammate_overlay_routes_owner_to_lead() -> None:
    model = NewUiAppModel()

    model._activate_window(WindowRole.TEAMMATE)
    permission_kind = model._overlay_kind_from_arg("permission")

    assert permission_kind is not None

    model._open_overlay(permission_kind)

    active = model._interaction_snapshot().overlay_lane.active

    assert active is not None
    assert active.owner_session_id == "lead-session"


def test_new_ui_app_model_preserves_draft_when_switching_windows() -> None:
    model = NewUiAppModel()

    for ch in "solo":
        assert model.handle_key(ch) is True

    model._activate_window(WindowRole.TEAMMATE)
    for ch in "team":
        assert model.handle_key(ch) is True

    teammate_input = model._interaction_snapshot().input_state
    assert teammate_input is not None
    assert teammate_input.text == "team"

    model._activate_window(WindowRole.SOLO)
    solo_input = model._interaction_snapshot().input_state
    assert solo_input is not None
    assert solo_input.text == "solo"


def test_new_ui_app_model_applies_backend_snapshot_into_runtime_and_panels() -> None:
    model = NewUiAppModel()

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            model_label="openai/gpt-5.4",
            transcript=(
                AppRuntimeLine(line_id="assistant:1", source="assistant", text="backend hello"),
            ),
            task_items=(
                AppTaskItem(
                    job_id="shell:1",
                    kind="shell",
                    title="pytest",
                    status="running",
                    description="tests/ui/shell",
                ),
            ),
        )
    )

    runtime_snapshot = model._runtime_for(model.current_session_id).snapshot()
    first_render = model.render_text(Size(96, 28))

    assert runtime_snapshot.activity.kind.value == "busy"
    assert runtime_snapshot.background_jobs[0].job_id == "shell:1"
    assert "backend hello" in first_render
    assert "openai/gpt-5.4" in first_render

    panel_kind = model._panel_kind_from_arg("tasks")
    assert panel_kind is not None
    model._open_panel(panel_kind)
    rendered = model.render_text(Size(96, 28))

    assert "pytest" in rendered


def test_new_ui_app_model_handles_builtin_slash_commands_locally() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
        )
    )
    for ch in "/help":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    rendered = model.render_text(Size(96, 28))

    assert submitted == []
    assert "/mcp [enable|disable [server-name]]" in rendered
    assert "/resume — Resume a previous session." in rendered


def test_new_ui_app_model_renders_slash_completion_list_and_tab_accepts() -> None:
    model = NewUiAppModel()

    assert model.handle_key("/") is True
    rendered = model.render_text(Size(96, 28))

    assert "/help" in rendered
    assert "/mcp" in rendered

    assert model.handle_key("tab") is True
    input_state = model._interaction_snapshot().input_state
    assert input_state is not None
    assert input_state.text.startswith("/")


def test_new_ui_app_model_hides_slash_completion_on_exact_alias_hit() -> None:
    model = NewUiAppModel()

    assert model.handle_key("/") is True
    assert model.handle_key("h") is True

    rendered = model.render_text(Size(96, 28))

    assert "/help" not in rendered


def test_new_ui_app_model_ctrl_g_toggles_shell_prompt() -> None:
    model = NewUiAppModel()

    assert model.handle_key("c-g") is True
    assert model._runtime_for(model.current_session_id).snapshot().mode == SessionMode.SHELL
    assert "$" in model.render_text(Size(96, 20))
    assert model.handle_key("c-g") is True
    assert model._runtime_for(model.current_session_id).snapshot().mode == SessionMode.DEFAULT


def test_new_ui_terminal_app_registers_main_session_control_bindings() -> None:
    app = NewUiTerminalApp()

    registered = {
        getattr(key, "value", str(key))
        for binding in app._bindings.bindings
        for key in binding.keys
    }

    assert {"c-d", "c-g", "c-j", "c-t"}.issubset(registered)


def test_new_ui_terminal_app_uses_real_buffer_input_control() -> None:
    app = NewUiTerminalApp()

    assert isinstance(app._input_control, BufferControl)


def test_new_ui_terminal_app_does_not_force_scene_to_fill_available_height_when_content_is_short() -> None:
    app = NewUiTerminalApp()
    app._current_terminal_size = lambda: Size(96, 30)  # type: ignore[method-assign]

    assert app._scene_window_height() < app._scene_available_height()


def test_new_ui_terminal_app_pins_input_once_scene_reaches_available_height() -> None:
    model = NewUiAppModel()
    for index in range(40):
        model._append_body("assistant", f"line {index}")
    app = NewUiTerminalApp(model)
    app._current_terminal_size = lambda: Size(96, 12)  # type: ignore[method-assign]

    assert app._scene_window_height() == app._scene_available_height()


def test_new_ui_terminal_scene_render_excludes_input_and_footer_docks() -> None:
    app = NewUiTerminalApp()

    scene_text = "".join(fragment for _style, fragment in app._render_scene_text())

    assert "0 tokens | think off" not in scene_text
    assert "\n ❯" not in scene_text


def test_new_ui_app_model_ctrl_j_and_escape_enter_insert_newline() -> None:
    model = NewUiAppModel()

    assert model.handle_key("a") is True
    assert model.handle_key("c-j") is True
    input_state = model._interaction_snapshot().input_state
    assert input_state is not None
    assert input_state.text == "a\n"

    assert model.handle_key("escape") is True
    assert model.handle_key("enter") is True
    input_state = model._interaction_snapshot().input_state
    assert input_state is not None
    assert input_state.text == "a\n\n"


def test_new_ui_app_model_double_escape_opens_rewind_modal() -> None:
    model = NewUiAppModel()

    assert model.handle_key("escape") is True
    assert model.handle_key("escape") is True

    modal = model._interaction_snapshot().modal
    assert modal is not None
    assert modal.kind == ModalKind.REWIND_SELECTOR


def test_new_ui_app_model_opens_mcp_panel_for_builtin_slash_command() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)
    model.apply_mcp_snapshot(_sample_mcp_snapshot())

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
        )
    )
    for ch in "/mcp":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    rendered = model.render_text(Size(96, 28))

    assert submitted == []
    assert "Manage MCP servers" in rendered


def test_new_ui_app_model_new_command_uses_bound_session_callback() -> None:
    model = NewUiAppModel()
    created: list[str] = []
    model.bind_session_actions(new_session=lambda: created.append("new"))

    for ch in "/new":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    assert created == ["new"]


def test_new_ui_app_model_resume_modal_uses_recent_sessions() -> None:
    model = NewUiAppModel()
    resumed: list[str] = []
    model.bind_session_actions(resume_session=resumed.append)
    model.set_recent_sessions((
        AppSessionChoice(session_id="session-a", title="Session A"),
        AppSessionChoice(session_id="session-b", title="Session B"),
    ))

    for ch in "/resume":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    assert model.handle_key("enter") is True
    assert resumed == ["session-a"]


def test_new_ui_app_model_routes_path_like_slash_input_to_backend() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
        )
    )
    for ch in "/tmp/example.py":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    assert submitted == ["/tmp/example.py"]


def test_new_ui_main_does_not_implicitly_read_sys_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[object] = []
    original_run = asyncio.run

    async def _fake_async_main(session_id: str | None = None) -> None:
        captured.append(session_id)

    monkeypatch.setattr(new_ui_app_module, "_async_main", _fake_async_main)
    monkeypatch.setattr(new_ui_app_module.asyncio, "run", lambda coro: original_run(coro))
    monkeypatch.setattr(new_ui_app_module.sys, "argv", ["we0", "--new-ui"])

    new_ui_app_module.main(None)

    assert captured == [None]


def test_new_ui_app_model_handles_internal_prefixed_debug_commands_locally() -> None:
    model = NewUiAppModel()
    submitted: list[str] = []
    model.bind_runtime_submitter(submitted.append)

    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="idle",
        )
    )
    for ch in "/__ui help":
        assert model.handle_key(ch) is True

    assert model.handle_key("enter") is True
    rendered = model.render_text(Size(96, 28))

    assert submitted == []
    assert "/__ui role solo|lead|teammate" in rendered


def test_new_ui_app_model_tasks_panel_supports_detail_back_and_stop() -> None:
    model = NewUiAppModel()
    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            task_items=(
                AppTaskItem(
                    job_id="shell:1",
                    kind="shell",
                    title="pytest",
                    status="running",
                    duration_seconds=12,
                    command="pytest -q",
                    output_lines=("line 1", "line 2"),
                    output_line_count=2,
                ),
                AppTaskItem(
                    job_id="agent:1",
                    kind="agent",
                    title="Review changes",
                    status="running",
                    duration_seconds=33,
                    agent_type="reviewer",
                    token_count=1234,
                    tool_use_count=3,
                    prompt_lines=("Check diff", "Summarize risk"),
                    recent_tools=(
                        AppAgentToolProgress(title="read_file", status="completed"),
                        AppAgentToolProgress(title="grep", status="running"),
                    ),
                    result="looks good",
                ),
            ),
        )
    )

    panel_kind = model._panel_kind_from_arg("tasks")
    assert panel_kind is not None
    model._open_panel(panel_kind)
    assert model.handle_key("enter") is True
    rendered = model.render_text(Size(96, 28))
    assert "Shell details" in rendered
    assert "pytest -q" in rendered
    assert "Showing 2 lines" in rendered

    assert model.handle_key("x") is True
    rendered_after_stop = model.render_text(Size(96, 28))
    assert "pytest" not in rendered_after_stop

    assert model.handle_key("j") is True
    assert model.handle_key("enter") is True
    agent_render = model.render_text(Size(96, 28))
    assert "reviewer › Review changes" in agent_render
    assert "Progress" in agent_render
    assert "Prompt" in agent_render

    assert model.handle_key("backspace") is True
    list_render = model.render_text(Size(96, 28))
    assert "Background tasks" in list_render
    assert "Review changes" in list_render


def test_new_ui_app_model_mcp_panel_supports_detail_tools_and_back() -> None:
    model = NewUiAppModel()
    model.apply_mcp_snapshot(_sample_mcp_snapshot())

    panel_kind = model._panel_kind_from_arg("mcp")
    assert panel_kind is not None
    model._open_panel(panel_kind)
    assert model.handle_key("enter") is True
    detail_render = model.render_text(Size(96, 28))
    assert "filesystem MCP Server" in detail_render
    assert "1. View tools" in detail_render

    assert model.handle_key("enter") is True
    tools_render = model.render_text(Size(96, 28))
    assert "Tools for filesystem" in tools_render
    assert "1. read_file" in tools_render

    assert model.handle_key("left") is True
    detail_again = model.render_text(Size(96, 28))
    assert "filesystem MCP Server" in detail_again

    assert model.handle_key("left") is True
    list_render = model.render_text(Size(96, 28))
    assert "Manage MCP servers" in list_render
    assert "filesystem" in list_render


def test_new_ui_app_model_tasks_panel_supports_detail_back_and_stop() -> None:
    model = NewUiAppModel()
    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            transcript=(),
            task_items=(
                AppTaskItem(
                    job_id="shell:1",
                    kind="shell",
                    title="pytest -q",
                    status="running",
                    description="line one\nline two",
                ),
                AppTaskItem(
                    job_id="agent:1",
                    kind="agent",
                    title="Review changes",
                    status="running",
                    description="checking presenter routing",
                ),
            ),
        )
    )

    panel_kind = model._panel_kind_from_arg("tasks")
    assert panel_kind is not None
    model._open_panel(panel_kind)

    list_render = model.render_text(Size(96, 28))
    assert "Background tasks" in list_render
    assert "pytest -q" in list_render
    assert "Review changes" in list_render

    assert model.handle_key("enter") is True
    detail_render = model.render_text(Size(96, 28))

    assert "Shell details" in detail_render
    assert "Output:" in detail_render
    assert "Showing 2 lines" in detail_render

    assert model.handle_key("backspace") is True
    back_render = model.render_text(Size(96, 28))
    assert "Background tasks" in back_render

    assert model.handle_key("x") is True
    stopped_render = model.render_text(Size(96, 28))
    assert "pytest -q" not in stopped_render
    assert "Review changes" in stopped_render


def test_new_ui_app_model_tasks_panel_ctrl_f_stops_all_agent_tasks() -> None:
    model = NewUiAppModel()
    model.apply_backend_snapshot(
        AppRuntimeSnapshot(
            session_id=model.current_session_id,
            status_kind="busy",
            transcript=(),
            task_items=(
                AppTaskItem(
                    job_id="shell:1",
                    kind="shell",
                    title="pytest -q",
                    status="running",
                    description="tests/ui/shell",
                ),
                AppTaskItem(
                    job_id="agent:1",
                    kind="agent",
                    title="Review changes",
                    status="running",
                    description="checking presenter routing",
                ),
            ),
        )
    )

    panel_kind = model._panel_kind_from_arg("tasks")
    assert panel_kind is not None
    model._open_panel(panel_kind)

    assert model.handle_key("c-f") is True
    rendered = model.render_text(Size(96, 28))

    assert "Review changes" not in rendered
    assert "pytest -q" in rendered


def test_new_ui_app_model_mcp_panel_supports_detail_tools_back_and_close() -> None:
    model = NewUiAppModel()
    model.apply_mcp_snapshot(_sample_mcp_snapshot())

    panel_kind = model._panel_kind_from_arg("mcp")
    assert panel_kind is not None
    model._open_panel(panel_kind)

    list_render = model.render_text(Size(96, 28))
    assert "Manage MCP servers" in list_render
    assert "filesystem" in list_render

    assert model.handle_key("enter") is True
    detail_render = model.render_text(Size(96, 28))
    assert "filesystem MCP Server" in detail_render
    assert "1. View tools" in detail_render

    assert model.handle_key("enter") is True
    tools_render = model.render_text(Size(96, 28))
    assert "Tools for filesystem" in tools_render
    assert "read_file" in tools_render

    assert model.handle_key("backspace") is True
    detail_again = model.render_text(Size(96, 28))
    assert "Reconnect" in detail_again

    assert model.handle_key("backspace") is True
    list_again = model.render_text(Size(96, 28))
    assert "Manage MCP servers" in list_again

    assert model.handle_key("q") is True
    assert model._interaction_snapshot().panel is None
