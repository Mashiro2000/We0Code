import asyncio
from contextlib import asynccontextmanager
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from rich.console import Console, Group, RenderableType
from rich.text import Text
from types import SimpleNamespace

import pytest
from prompt_toolkit.styles.style import parse_color

from we0_agent.common.domain.entities.question import (
    QuestionAskedPayload,
    QuestionInfo,
    QuestionOption,
)
from we0_agent.common.domain.entities.bus_message import (
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.message import (
    AssistantMessage,
    CacheTokens,
    MessageModel,
    MessagePath,
    ReasoningPart,
    TextPart,
    TimeStartOnly,
    TimeStart,
    Tokens,
    TimeCreatedCompleted,
    TimeCreated,
    ToolPart,
    ToolStateCompleted,
    ToolStateRunning,
    UserMessage,
    TimeRangeCompacted,
)
from we0_agent.core.session.session import MessageWithParts
from we0_agent.ui.prompt import (
    PromptMode,
    PromptStatus,
    clear_current_prompt_hint,
    get_context_tokens,
    set_context_tokens,
    set_current_model_label,
    set_current_prompt_hint,
    set_current_prompt_indicator,
    set_processing_response_tokens,
    set_processing_state,
    set_thinking_stream_enabled,
)
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.console import _NEUTRAL_MARKDOWN_THEME, render_markdown
from we0_agent.ui import visualize as visualize_module
from we0_agent.ui.activity_animation import _scan_style_name, scan_activity_formatted_text
from we0_agent.ui.keyboard import KeyEvent
from we0_agent.ui.visualize import (
    LiveView,
    _ContentBlock,
    _PermissionPanel,
    _render_with_sticky_footer,
)
from we0_agent.ui.question_ui import QuestionSelectionUI
from we0_agent.ui.team_panel import TeamPanel, TeamPanelMember, TeamPanelSnapshot
from we0_agent.ui.tasks.live_preview import _duration_from_tool_start
from we0_agent.ui.tasks.session_summary import SessionTaskSummarySnapshot, build_session_task_summary


def _render_plain_text(console: Console, renderable: RenderableType) -> str:
    lines = console.render_lines(renderable, pad=False, new_lines=False)
    rendered: list[str] = []
    for line in lines:
        rendered.append("".join(segment.text for segment in line).rstrip())
    return "\n".join(rendered)


def _build_question_panel(
    *,
    question_id: str = "req_1",
    session_id: str = "s1",
) -> QuestionSelectionUI:
    panel = QuestionSelectionUI(
        QuestionAskedPayload(
            id=question_id,
            session_id=session_id,
            questions=[
                QuestionInfo(
                    question="Choose one?",
                    header="Choice",
                    options=[
                        QuestionOption(label="A", description="opt a"),
                        QuestionOption(label="B", description="opt b"),
                    ],
                )
            ],
        )
    )
    panel.setup()
    return panel


@pytest.fixture(autouse=True)
def _clear_foreground_session() -> Iterator[None]:
    foreground_session_store.clear()
    yield
    foreground_session_store.clear()


@pytest.fixture(autouse=True)
def _reset_prompt_runtime_state() -> Iterator[None]:
    set_processing_state(False)
    clear_current_prompt_hint()
    set_current_model_label("")
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
    set_context_tokens(0)
    set_processing_response_tokens(0)
    set_thinking_stream_enabled(True)
    yield
    set_processing_state(False)
    clear_current_prompt_hint()
    set_current_model_label("")
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
    set_context_tokens(0)
    set_processing_response_tokens(0)
    set_thinking_stream_enabled(True)


def _span_styles_covering_text(text: Text, needle: str) -> list[str]:
    start = text.plain.index(needle)
    end = start + len(needle)
    return [
        str(span.style)
        for span in text.spans
        if span.end > start and span.start < end
    ]


def test_sticky_footer_keeps_input_visible_when_body_overflows() -> None:
    render_console = Console(width=32, record=True)
    body = Group(*[Text(f"line {idx}") for idx in range(10)])
    footer = Group(
        Text("────────────────────────────────"),
        Text("❯ draft"),
        Text("──────────────── 12 tokens"),
    )

    renderable = _render_with_sticky_footer(
        Text(""),
        body,
        footer,
        width=32,
        height=5,
        render_console=render_console,
    )
    plain = _render_plain_text(render_console, renderable)

    assert "line 0" not in plain
    assert "line 9" in plain
    assert "❯ draft" in plain
    assert "12 tokens" in plain


def test_sticky_footer_keeps_header_pinned_when_body_overflows() -> None:
    render_console = Console(width=32, record=True)
    header = Group(Text("WELCOME"), Text("HEADER"))
    body = Group(*[Text(f"line {idx}") for idx in range(10)])
    footer = Group(
        Text("────────────────────────────────"),
        Text("❯ draft"),
        Text("──────────────── 12 tokens"),
    )

    renderable = _render_with_sticky_footer(
        header,
        body,
        footer,
        width=32,
        height=7,
        render_console=render_console,
    )
    plain = _render_plain_text(render_console, renderable)

    assert plain.splitlines()[0] == "WELCOME"
    assert plain.splitlines()[1] == "HEADER"
    assert "line 0" not in plain
    assert "line 9" in plain


def test_live_view_renders_input_frame_when_interactive() -> None:
    render_console = Console(width=32, record=True)
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())

    assert "❯" in plain


def test_live_view_team_session_colors_input_frame_border() -> None:
    view = LiveView("analyst-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    fragments = view._input_frame_renderer().render_top_border_formatted(32)

    assert any(style == "fg:#60a5fa" for style, _text, *_rest in fragments)


@pytest.mark.asyncio
async def test_live_view_run_enters_live_before_initial_state_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class _FakeLive:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            events.append("live_init")

        def __enter__(self) -> "_FakeLive":
            events.append("live_enter")
            return self

        def __exit__(self, *_args: object) -> None:
            events.append("live_exit")

        def update(self, *_args: object, **_kwargs: object) -> None:
            events.append("live_update")

    view = LiveView("s1", interactive_keyboard=False)

    async def _fake_load_initial_view_state() -> None:
        events.append("load_initial")
        view._need_recompose = True

    async def _fake_render_loop(_live: object, listener: object | None = None) -> None:
        _ = listener
        events.append("render_loop")

    monkeypatch.setattr(visualize_module, "Live", _FakeLive)
    monkeypatch.setattr(view, "subscribe", lambda: events.append("subscribe"))
    monkeypatch.setattr(view, "_load_initial_view_state", _fake_load_initial_view_state)
    monkeypatch.setattr(view, "_render_loop", _fake_render_loop)
    monkeypatch.setattr(view, "compose", lambda: Text("frame"))
    monkeypatch.setattr(view, "compose_final", lambda: Text("final"))
    monkeypatch.setattr(view, "unsubscribe", lambda: events.append("unsubscribe"))
    monkeypatch.setattr(view, "cleanup", lambda: events.append("cleanup"))

    await view.run()

    assert events[:4] == ["subscribe", "live_init", "live_enter", "load_initial"]


@pytest.mark.asyncio
async def test_live_view_run_uses_transient_live_and_prints_final_after_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    live_kwargs: dict[str, object] = {}
    printed: list[RenderableType] = []

    class _FakeLive:
        def __init__(self, *_args: object, **kwargs: object) -> None:
            live_kwargs.update(kwargs)
            events.append("live_init")

        def __enter__(self) -> "_FakeLive":
            events.append("live_enter")
            return self

        def __exit__(self, *_args: object) -> None:
            events.append("live_exit")

        def update(self, *_args: object, **_kwargs: object) -> None:
            events.append("live_update")

    view = LiveView("s1", interactive_keyboard=True)

    async def _fake_load_initial_view_state() -> None:
        events.append("load_initial")

    async def _fake_render_loop(_live: object, listener: object | None = None) -> None:
        _ = listener
        events.append("render_loop")

    @asynccontextmanager
    async def _fake_keyboard_listener(_handler):
        yield SimpleNamespace()

    monkeypatch.setattr(visualize_module, "Live", _FakeLive)
    monkeypatch.setattr(visualize_module, "console", SimpleNamespace(print=lambda renderable: printed.append(renderable)))
    monkeypatch.setattr(visualize_module, "_keyboard_listener", _fake_keyboard_listener)
    monkeypatch.setattr(view, "subscribe", lambda: events.append("subscribe"))
    monkeypatch.setattr(view, "_load_initial_view_state", _fake_load_initial_view_state)
    monkeypatch.setattr(view, "_render_loop", _fake_render_loop)
    monkeypatch.setattr(view, "compose", lambda: Text("frame"))
    monkeypatch.setattr(view, "compose_final", lambda: Text("final"))
    monkeypatch.setattr(view, "unsubscribe", lambda: events.append("unsubscribe"))
    monkeypatch.setattr(view, "cleanup", lambda: events.append("cleanup"))

    await view.run()

    assert live_kwargs["transient"] is True
    assert printed
    assert isinstance(printed[-1], Text)
    assert printed[-1].plain == "final"
    assert events.index("live_exit") < len(events)


def test_live_view_keeps_prompt_badge_visible_in_input_frame() -> None:
    render_console = Console(width=64, record=True)
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.PLAN)
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())

    assert "plan mode on" in plain
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)


def test_live_view_renders_waiting_hint_above_input_frame() -> None:
    render_console = Console(width=72, record=True)
    set_current_prompt_hint("Did you know? Shift+Tab cycles default, accept-edits, and plan.")
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())

    assert "⎿  Did you know? Shift+Tab cycles default, accept-edits, and plan." in plain
    assert plain.index("Did you know? Shift+Tab cycles default, accept-edits, and plan.") < plain.index("❯")
    tip_index = plain.index("⎿  Did you know? Shift+Tab cycles default, accept-edits, and plan.")
    assert plain[tip_index:].splitlines()[1] == ""
    clear_current_prompt_hint()


def test_live_view_keeps_blank_line_between_body_and_input_frame() -> None:
    render_console = Console(width=72, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._queued_blocks["queued-1"] = "任务说明"
    view._render_order.append(("queued", "queued-1"))

    plain = _render_plain_text(render_console, view.compose())

    assert "› 任务说明\n\n────────────────" in plain


def test_live_view_shows_assistant_text_when_interactive_text_part_completes() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("s1", interactive_keyboard=True)

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=0),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    ))))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="text-1",
        session_id="s1",
        message_id="a1",
        text="先创建团队，然后再添加队友。",
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert "⏺ 先创建团队，然后再添加队友。" in plain
    assert plain.index("先创建团队，然后再添加队友。") < plain.index("❯")


def test_live_view_keeps_pre_tool_assistant_text_visible_in_interactive_mode() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("s1", interactive_keyboard=True)

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=0),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    ))))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="text-1",
        session_id="s1",
        message_id="a1",
        text="团队已创建，现在生成一个专注于测试的 teammate：",
    ))))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=ToolPart(
        id="tool-1",
        session_id="s1",
        message_id="a1",
        call_id="call-1",
        tool="Agent",
        state=ToolStateRunning(
            input={},
            title="创建一个专注于协助开发者测试的 teammate",
            time=TimeStartOnly(start=1),
        ),
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert "⏺ 团队已创建，现在生成一个专注于测试的 teammate：" in plain
    assert "⏺ Agent(创建一个专注于协助开发者测试的 teammate)" in plain
    assert plain.index("团队已创建，现在生成一个专注于测试的 teammate：") < plain.index(
        "Agent(创建一个专注于协助开发者测试的 teammate)"
    )


def test_live_view_uses_shared_thinking_state_in_input_frame() -> None:
    render_console = Console(width=48, record=True)
    set_thinking_stream_enabled(False)
    set_context_tokens(0)
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view._thinking_footer())

    assert view._thinking_enabled is False
    assert "0 tokens | think off" in plain
    set_thinking_stream_enabled(True)


def test_inline_markdown_code_renders_blue() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)

    code_block = _ContentBlock()
    code_block.raw_text = "`hello`"
    code_block.done = True

    rendered_lines = render_console.render_lines(code_block.compose_final(), pad=False, new_lines=False)
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if segment.text.strip() == "hello"
    ]

    assert styles
    assert any(style is not None and "#60a5fa" in str(style) for style in styles)


def test_markdown_block_quote_renders_tinted_text() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)
    rendered_lines = render_console.render_lines(render_markdown("> 引用内容"), pad=False, new_lines=False)
    plain = _render_plain_text(render_console, render_markdown("> 引用内容"))
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if "引用内容" in segment.text
    ]

    assert "│ 引用内容" in plain
    assert styles
    assert any(style is not None and "#9ca3af" in str(style) for style in styles)


def test_markdown_h1_is_left_aligned_and_keeps_prefix() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)
    block = _ContentBlock()
    block.raw_text = "# 一级标题"
    block.done = True

    plain = _render_plain_text(render_console, block.compose_final())
    rendered_lines = render_console.render_lines(block.compose_final(), pad=False, new_lines=False)
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if "一级标题" in segment.text
    ]

    assert "⏺ 一级标题" in plain
    assert "# 一级标题" not in plain
    assert styles
    assert any(style is not None and "bold" in str(style) for style in styles)


def test_interrupted_assistant_text_renders_red() -> None:
    render_console = Console(width=60, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)
    block = _ContentBlock()
    block.raw_text = "[Request interrupted by user]"
    block.done = True

    plain = _render_plain_text(render_console, block.compose_final())
    rendered_lines = render_console.render_lines(block.compose_final(), pad=False, new_lines=False)
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if "Request interrupted by user" in segment.text
    ]

    assert "⏺ [Request interrupted by user]" in plain
    assert styles
    assert any(style is not None and "red" in str(style) for style in styles)


def test_markdown_strikethrough_renders_tinted_strike() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)
    rendered_lines = render_console.render_lines(render_markdown("~~删除线~~"), pad=False, new_lines=False)
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if "删除线" in segment.text
    ]

    assert styles
    assert any(
        style is not None and "#9ca3af" in str(style) and "strike" in str(style)
        for style in styles
    )


def test_markdown_horizontal_rule_renders_literal_dashes() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)

    plain = _render_plain_text(render_console, render_markdown("---"))

    assert plain.strip() == "---"


def test_markdown_link_renders_blue_underlined_text() -> None:
    render_console = Console(width=40, record=True, theme=_NEUTRAL_MARKDOWN_THEME, highlight=False)
    rendered_lines = render_console.render_lines(
        render_markdown("[GitHub](https://github.com)"),
        pad=False,
        new_lines=False,
    )
    styles = [
        segment.style
        for line in rendered_lines
        for segment in line
        if "GitHub" in segment.text
    ]

    assert styles
    assert any(
        style is not None and "#60a5fa" in str(style) and "underline" in str(style)
        for style in styles
    )


def test_live_view_keeps_model_label_visible_in_input_frame() -> None:
    render_console = Console(width=96, record=True)
    set_context_tokens(1234)
    set_thinking_stream_enabled(False)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())

    lines = [line for line in plain.splitlines() if line]
    assert "1234 tokens | model: anthropic-like/claude-sonnet-4-6 | think off" in plain
    assert len(lines) >= 4
    assert lines[-2].strip("─") == ""
    assert lines[-1].endswith("1234 tokens | model: anthropic-like/claude-sonnet-4-6 | think off")
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_live_view_places_badge_and_status_on_same_line_without_team() -> None:
    render_console = Console(width=180, record=True)
    set_context_tokens(0)
    set_thinking_stream_enabled(False)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.ACCEPT_EDITS)
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
    set_current_model_label("")
    set_thinking_stream_enabled(True)

    lines = [line for line in plain.splitlines() if line]
    assert len(lines) >= 4
    assert lines[-2].strip("─") == ""
    assert lines[-1].startswith("⏵⏵ accept")
    assert "0 tokens | model: anthropic-like/" in lines[-1]


def test_live_view_renders_compact_team_toolbar_in_footer_when_available() -> None:
    render_console = Console(width=280, record=True)
    set_context_tokens(43875)
    set_thinking_stream_enabled(False)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")
    set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
            ),
        ),
    )

    plain = _render_plain_text(render_console, view.compose())

    footer_line = plain.splitlines()[-1]
    assert footer_line.startswith("@main ")
    assert "43875 tokens | model: anthropic-like/" in footer_line
    set_context_tokens(0)
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_live_view_keeps_gap_between_input_underline_and_compact_team_toolbar_for_lead_session() -> None:
    render_console = Console(width=120, record=True)
    set_context_tokens(43875)
    set_thinking_stream_enabled(False)
    set_current_model_label("anthropic-like/claude-sonnet-4-6")
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
                status_kind="busy",
                status_text="Busy for 8s",
            ),
        ),
    )

    plain = _render_plain_text(render_console, view.compose())
    lines = plain.splitlines()

    assert lines[-2].strip("─") == ""
    assert lines[-1].startswith("@main @tes")
    set_context_tokens(0)
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_live_view_hides_compact_team_toolbar_when_only_lead_remains() -> None:
    render_console = Console(width=180, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "@main · ↓ to expand" not in plain
    assert "↓ to expand" not in plain
    assert view._can_expand_team_panel_with_down() is False


def test_live_view_renders_expanded_team_panel_above_prompt_when_active() -> None:
    render_console = Console(width=240, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
                agent_name="analyst",
                session_id="analyst-session",
                color="#60a5fa",
                status_kind="busy",
                status_text="Gesticulating for 8s",
                token_count=450,
                tool_use_count=1,
                pending_permission_count=1,
                permission_mode="plan",
            ),
        ),
    )
    view._team_panel_selection_active = True
    view._team_panel_selected_name = "analyst"

    plain = _render_plain_text(render_console, view.compose())

    assert "┌─ team-lead: Idle for 3s" in plain
    assert "❯╞═ @analyst:  · 1 permission request · plan · 1 tool uses · 450 tokens" in plain
    assert "└─ hide" in plain
    assert "@main @analyst · ↓ to expand" not in plain


@pytest.mark.asyncio
async def test_live_view_switch_live_session_updates_foreground_session_and_draft() -> None:
    drafts = {
        "lead-session": "draft for lead",
        "analyst-session": "draft for analyst",
    }
    switched: list[str] = []
    hydrated: list[str] = []

    view = LiveView(
        "lead-session",
        interactive_keyboard=True,
        session_draft_provider=lambda session_id: drafts.get(session_id, ""),
        session_draft_setter=lambda session_id, text: drafts.__setitem__(session_id, text),
        session_switch_cb=lambda session_id: _record_switch(switched, session_id),
    )
    view._content_blocks["content-1"] = _ContentBlock(message_id="a1")
    view._queued_blocks["queued-1"] = "pending"
    view._assistant_message_total_tokens["a1"] = 99
    view._team_panel_selection_active = True
    view._team_panel_selected_name = TeamPanel.HIDE_SELECTION
    view._input_buffer = "edited lead draft"

    async def _hydrate_stub() -> None:
        hydrated.append(view._session_id)

    async def _refresh_task_summary_stub() -> None:
        return None

    async def _refresh_team_panel_stub() -> None:
        return None

    view._hydrate_history = _hydrate_stub  # type: ignore[method-assign]
    view._refresh_task_summary = _refresh_task_summary_stub  # type: ignore[method-assign]
    view._refresh_team_panel = _refresh_team_panel_stub  # type: ignore[method-assign]

    changed = await view._switch_live_session("analyst-session")

    assert changed is True
    assert switched == ["analyst-session"]
    assert hydrated == ["analyst-session"]
    assert drafts["lead-session"] == "edited lead draft"
    assert view._session_id == "analyst-session"
    assert view._input_buffer == "draft for analyst"
    assert view._content_blocks == {}
    assert view._queued_blocks == {}
    assert view._assistant_message_total_tokens == {}
    assert view._team_panel_selection_active is False
    assert view._team_panel_selected_name is None


@pytest.mark.asyncio
async def test_live_view_switch_live_session_updates_local_state_before_callback() -> None:
    drafts = {
        "lead-session": "draft for lead",
        "analyst-session": "draft for analyst",
    }
    callback_entered = asyncio.Event()
    allow_callback_finish = asyncio.Event()

    view = LiveView(
        "lead-session",
        interactive_keyboard=True,
        session_draft_provider=lambda session_id: drafts.get(session_id, ""),
        session_draft_setter=lambda session_id, text: drafts.__setitem__(session_id, text),
    )
    view._content_blocks["content-1"] = _ContentBlock(message_id="a1")
    view._queued_blocks["queued-1"] = "pending"
    view._assistant_message_total_tokens["a1"] = 99
    view._input_buffer = "edited lead draft"

    async def _switch_callback(session_id: str) -> None:
        assert session_id == "analyst-session"
        assert view._session_id == "analyst-session"
        assert view._input_buffer == "draft for analyst"
        assert view._content_blocks == {}
        assert view._queued_blocks == {}
        assert view._assistant_message_total_tokens == {}
        callback_entered.set()
        await allow_callback_finish.wait()

    async def _hydrate_stub() -> None:
        return None

    async def _refresh_task_summary_stub() -> None:
        return None

    async def _refresh_team_panel_stub() -> None:
        return None

    view._session_switch_cb = _switch_callback
    view._hydrate_history = _hydrate_stub  # type: ignore[method-assign]
    view._refresh_task_summary = _refresh_task_summary_stub  # type: ignore[method-assign]
    view._refresh_team_panel = _refresh_team_panel_stub  # type: ignore[method-assign]

    switch_task = asyncio.create_task(view._switch_live_session("analyst-session"))
    await asyncio.wait_for(callback_entered.wait(), timeout=1)
    allow_callback_finish.set()

    changed = await asyncio.wait_for(switch_task, timeout=1)

    assert changed is True
    assert drafts["lead-session"] == "edited lead draft"


async def _record_switch(switches: list[str], session_id: str) -> None:
    switches.append(session_id)


@pytest.mark.asyncio
async def test_live_view_switches_deleted_teammate_back_to_lead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = LiveView("alice-session", interactive_keyboard=True)
    previous_snapshot = TeamPanelSnapshot(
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

    switched: list[str] = []

    async def _switch_stub(session_id: str) -> bool:
        switched.append(session_id)
        return True

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_by_session",
        lambda _session_id: SimpleNamespace(
            session_id="alice-session",
            lead_session_id="lead-session",
            team_name="demo",
            agent_name="alice",
            is_lead=False,
        ),
    )
    view._switch_live_session = _switch_stub  # type: ignore[method-assign]

    changed = await view._maybe_switch_from_deleted_teammate(previous_snapshot)

    assert changed is True
    assert switched == ["lead-session"]


def test_live_view_team_panel_plain_down_expands_only_on_empty_input() -> None:
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    assert view._can_expand_team_panel_with_down() is True
    assert view._open_team_panel_selection() is True
    assert view._team_panel_selection_active is True
    assert view._team_panel_selected_name == "team-lead"

    view._team_panel_selection_active = False
    view._team_panel_selected_name = None
    view._input_buffer = "draft"

    assert view._can_expand_team_panel_with_down() is False


def test_live_view_hides_input_frame_for_notification_mode() -> None:
    render_console = Console(width=32, record=True)
    view = LiveView("s1", interactive_keyboard=False)

    plain = _render_plain_text(render_console, view.compose())

    assert "❯" not in plain


def test_live_view_renders_idle_status_for_noninteractive_mode() -> None:
    render_console = Console(width=48, record=True)
    view = LiveView("s1", interactive_keyboard=False, idle_status="compacting")

    plain = _render_plain_text(render_console, view.compose())

    assert "Compacting…" in plain
    assert "think off" in plain
    assert "❯" not in plain


def test_live_view_can_hide_footer_for_background_notification_mode() -> None:
    render_console = Console(width=48, record=True)
    view = LiveView(
        "s1",
        interactive_keyboard=False,
        idle_status="responding",
        show_thinking_footer=False,
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Responding…" in plain
    assert "think off" not in plain
    assert "❯" not in plain


def test_live_view_noninteractive_keeps_welcome_renderable_above_body() -> None:
    render_console = Console(width=72, record=True)
    view = LiveView(
        "s1",
        interactive_keyboard=False,
        idle_status="responding",
        show_thinking_footer=False,
        welcome_renderable_provider=lambda: Text("WELCOME-CARD"),
    )

    plain = _render_plain_text(render_console, view.compose())

    assert plain.startswith("WELCOME-CARD")
    assert "Responding…" in plain


def test_live_view_interactive_keeps_intro_renderable_above_live_body() -> None:
    render_console = Console(width=72, record=True)
    set_processing_state(True, "responding", request_tokens=10)
    view = LiveView(
        "s1",
        interactive_keyboard=True,
        intro_renderable=Group(Text("WELCOME-CARD"), Text(""), Text("❯ 你好")),
    )
    view._assistant_message_ids.add("a1")
    view._assistant_parent_ids["a1"] = "u1"
    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="s1",
                message_id="a1",
                part_id="text-1",
                field="text",
                delta="我是模型回复",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert plain.startswith("WELCOME-CARD")
    assert "❯ 你好" in plain
    assert "我是模型回复" not in plain
    set_processing_state(False)


def test_summary_content_block_uses_compacting_label() -> None:
    render_console = Console(width=48, record=True)
    block = _ContentBlock(is_summary=True)

    plain = _render_plain_text(render_console, block.compose())

    assert "Compacting…" in plain


def test_live_view_uses_default_content_status_for_pending_assistant_message() -> None:
    view = LiveView("s1", interactive_keyboard=True, default_content_status="processing")
    message = AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=1),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    )

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=message)))

    placeholder = view._content_blocks["__pending__a1"]
    assert placeholder.status_kind == "processing"


def test_live_view_hides_input_frame_while_question_panel_active() -> None:
    render_console = Console(width=60, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    set_processing_state(True, "responding", request_tokens=100)
    panel = QuestionSelectionUI(
        QuestionAskedPayload(
            id="req_1",
            session_id="s1",
            questions=[
                QuestionInfo(
                    question="Choose one?",
                    header="Choice",
                    options=[
                        QuestionOption(label="A", description="opt a"),
                        QuestionOption(label="B", description="opt b"),
                    ],
                )
            ],
        )
    )
    panel._states = panel.build_states()
    view._question_panel = panel

    plain = _render_plain_text(render_console, view.compose())

    assert "Choose one?" in plain
    assert "Responding…" not in plain
    assert "\n❯\n" not in plain
    assert "❯ █" not in plain
    set_processing_state(False)


def test_live_view_hides_input_frame_while_permission_panel_active() -> None:
    render_console = Console(width=60, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    set_processing_state(True, "responding", request_tokens=100)
    view._permission_panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.EDIT,
        patterns=["demo_file_ops.txt"],
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Do you want to make this edit to demo_file_ops.txt?" in plain
    assert "Responding…" not in plain
    assert "\n❯\n" not in plain
    assert "❯ █" not in plain
    set_processing_state(False)


def test_live_view_restores_existing_draft_buffer() -> None:
    view = LiveView(
        "s1",
        interactive_keyboard=True,
        draft_provider=lambda: "draft from store",
    )

    assert view._input_buffer == "draft from store"


def test_live_view_renders_session_task_summary_above_input() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Track current session tasks",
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
                subject="Wait for dependency",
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

    plain = _render_plain_text(render_console, view.compose())

    assert "  ⎿  2 tasks (1 in progress, 1 open)" in plain
    assert "  ⎿  2 tasks (1 in progress, 1 open)\n     ├─ ◼ #1 Track current session tasks" in plain
    assert "     └─ ◻ #2 Wait for dependency › blocked by #1" in plain
    assert "❯" in plain


def test_live_view_prioritizes_task_summary_over_tip() -> None:
    render_console = Console(width=80, record=True)
    set_processing_state(True, "responding", request_tokens=100)
    set_current_prompt_hint("Did you know? Tab accepts the inline gray suggestion when one is visible.")
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Track current session tasks",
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

    plain = _render_plain_text(render_console, view.compose())

    assert "  ⎿  1 task (1 in progress)" in plain
    assert "Processing…" in plain
    assert "Did you know? Tab accepts the inline gray suggestion when one is visible." not in plain
    assert "Responding…" not in plain
    assert "\n\n" in plain[:plain.index("Processing…")]
    processing_index = plain.index("Processing…")
    assert plain[processing_index:].splitlines()[1] == "  ⎿  1 task (1 in progress)"
    set_processing_state(False)
    clear_current_prompt_hint()


def test_live_view_shows_processing_status_for_incomplete_tasks_without_processing() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = build_session_task_summary(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "Processing… (tasks pending)" in plain
    processing_index = plain.index("Processing…")
    assert plain[processing_index:].splitlines()[1] == "  ⎿  1 task (1 open)"


def test_live_view_hides_empty_task_summary_for_session() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = SessionTaskSummarySnapshot(session_id="s1")

    plain = _render_plain_text(render_console, view.compose())

    assert "0 tasks" not in plain
    assert "No session tasks yet" not in plain


def test_live_view_hides_task_summary_in_team_session() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
    view._task_summary_snapshot = build_session_task_summary(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "Processing… (tasks pending)" not in plain
    assert "1 task (1 open)" not in plain


def test_live_view_filters_deleted_tasks_from_session_task_summary() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = build_session_task_summary(
        "s1",
        [
            TaskV2(
                id="1",
                subject="Visible task",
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
                subject="Removed task",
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

    plain = _render_plain_text(render_console, view.compose())

    assert "Visible task" in plain
    assert "Removed task" not in plain
    assert "deleted" not in plain


def test_live_view_renders_system_messages() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    view._append_system_message("No background tasks.")

    plain = _render_plain_text(render_console, view.compose())

    assert "Note: No background tasks." in plain


def test_live_view_does_not_render_team_message_sent_bus_notice_in_body() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    view._on_team_message_sent(SimpleNamespace(payload=TeamMessageSentPayload(
        message_id="msg-1",
        team_name="demo",
        recipient_agent="beta",
        from_agent="alpha",
        summary="Need help with task #2",
        structured=False,
        message_type=None,
    )))

    plain = _render_plain_text(render_console, view.compose())

    assert "@alpha❯ To @beta · Need help with task #2" not in plain


def test_live_view_ignores_direct_team_message_notice_for_lead_session() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    view._on_team_message_sent(SimpleNamespace(payload=TeamMessageSentPayload(
        message_id="msg-2",
        team_name="demo",
        recipient_agent="team-lead",
        from_agent="beta",
        summary=None,
        structured=True,
        message_type="shutdown_approved",
    )))

    plain = _render_plain_text(render_console, view.compose())

    assert "@beta❯ To @main" not in plain


def test_live_view_ignores_team_message_received_notice_for_lead_session() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    view._on_team_message_received(SimpleNamespace(payload=TeamMessageReceivedPayload(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "@beta❯ Received @alpha's message · Need help with task #2" not in plain


def test_live_view_hides_team_message_received_notice_for_teammate_session() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("beta-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    view._on_team_message_received(SimpleNamespace(payload=TeamMessageReceivedPayload(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "@beta❯ Received @alpha's message · Need help with task #2" not in plain


def test_live_view_compose_final_adds_extra_gap_before_team_notice() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)

    first = _ContentBlock(message_id="a1")
    first.raw_text = "你现在可以去 UI 界面直接跟 dev-assistant 对话测试了。"
    first.done = True
    second = _ContentBlock(message_id="a2")
    second.raw_text = "队友 dev-assistant 已就绪，处于待命状态。你可以去 UI 界面跟他对话了。"
    second.done = True

    view._content_blocks["content-1"] = first
    view._content_blocks["content-2"] = second
    view._team_notice_blocks["notice-1"] = (
        '<teammate-message teammate_id="dev-assistant" summary="Idle notification">\n'
        "Idle and available for more work.\n"
        "</teammate-message>"
    )
    view._render_order.extend([
        ("content", "content-1"),
        ("team_notice", "notice-1"),
        ("content", "content-2"),
    ])

    plain = _render_plain_text(render_console, view.compose_final())

    assert "⏺ 你现在可以去 UI 界面直接跟 dev-assistant 对话测试了。\n\n@dev-assistant❯ Idle notification" in plain
    assert "│ Idle and available for more work.\n\n⏺ 队友 dev-assistant 已就绪，处于待命状态。你可以去 UI 界面跟他对话了。" in plain


def test_live_view_ignores_team_message_sent_bus_notice_duplicates() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    payload = TeamMessageSentPayload(
        message_id="msg-dup",
        team_name="demo",
        recipient_agent="beta",
        from_agent="alpha",
        summary="Need help with task #2",
        structured=False,
        message_type=None,
    )
    view._on_team_message_sent(SimpleNamespace(payload=payload))
    view._on_team_message_sent(SimpleNamespace(payload=payload))

    plain = _render_plain_text(render_console, view.compose())

    assert "@alpha❯ To @beta · Need help with task #2" not in plain


def test_live_view_renders_synthetic_teammate_message_part() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)

    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="team-part-1",
        message_id="message-team-1",
        session_id="lead-session",
        text=(
            '<teammate-message teammate_id="buddy" color="#60a5fa" summary="Buddy says hi">\n'
            "你好，我是 buddy。\n"
            "</teammate-message>"
        ),
        synthetic=True,
        metadata={"source": "team_message"},
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert "@buddy❯ Buddy says hi" in plain
    assert "│ 你好，我是 buddy。" in plain


def test_live_view_renders_initial_team_notice_seed() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView(
        "worker-session",
        interactive_keyboard=True,
        initial_team_notices=[
            (
                "team-part-1",
                '<teammate-message teammate_id="team-lead" summary="Lead message">\n'
                "请继续测试。\n"
                "</teammate-message>",
            )
        ],
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "@team-lead❯ Lead message" in plain
    assert "│ 请继续测试。" in plain


def test_live_view_renders_synthetic_teammate_message_part_in_teammate_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("buddy-session", interactive_keyboard=True)

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_by_session",
        lambda session_id: SimpleNamespace(
            team_name="demo",
            agent_name="buddy",
            is_lead=False,
            color="#60a5fa",
        ) if session_id == "buddy-session" else None,
    )

    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="team-part-1",
        message_id="message-team-1",
        session_id="buddy-session",
        text=(
            '<teammate-message teammate_id="team-lead" color="#22d3ee" summary="Lead message">\n'
            "请向开发者打个招呼。\n"
            "</teammate-message>"
        ),
        synthetic=True,
        metadata={"source": "team_message"},
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert "@team-lead❯ Lead message" in plain
    assert "请向开发者打个招呼。" in plain


def test_live_view_renders_assistant_summary_for_team_message_turn() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=False)

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=UserMessage(
        id="u-team-1",
        session_id="lead-session",
        time=TimeCreated(created=1),
        agent="main",
        model=MessageModel(provider_id="p", model_id="m"),
        variant="team_message",
    ))))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="u-team-1-text",
        message_id="u-team-1",
        session_id="lead-session",
        text=(
            '<teammate-message teammate_id="tester" summary="发送 zxcv 给 team-lead">\n'
            "zxcv\n"
            "</teammate-message>"
        ),
        synthetic=True,
        metadata={"source": "team_message"},
    ))))
    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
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
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="a-team-1-text",
        message_id="a-team-1",
        session_id="lead-session",
        text="`tester` 已发来消息：`zxcv`，反向通信测试成功。",
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert "@tester❯ 发送 zxcv 给 team-lead" in plain
    assert "│ zxcv" in plain
    assert "反向通信测试成功" in plain


def test_live_view_ignores_team_message_received_notice_for_direct_message_to_lead() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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

    view._on_team_message_received(SimpleNamespace(payload=TeamMessageReceivedPayload(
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

    plain = _render_plain_text(render_console, view.compose())

    assert "@main❯ Read @beta's message" not in plain


def test_permission_panel_renders_project_scope_actions() -> None:
    render_console = Console(width=80, record=True)
    panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.EDIT,
        patterns=["src/app.py"],
    )

    plain = _render_plain_text(render_console, panel.render())

    assert "Permission" in plain
    assert "❯ Allow once" in plain
    assert "Always allow in this project" in plain
    assert "Reject" in plain
    assert "↑/↓ navigate · Enter confirm · Esc reject" in plain
    assert "Type note directly" not in plain


def test_permission_panel_does_not_show_inline_note_cursor() -> None:
    render_console = Console(width=80, record=True)
    panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.EDIT,
        patterns=["src/app.py"],
    )

    plain = _render_plain_text(render_console, panel.render())

    assert "█" not in plain


@pytest.mark.asyncio
async def test_live_view_permission_panel_ignores_freeform_typing() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.EDIT,
        patterns=["src/app.py"],
    )
    view._permission_panel = panel

    await view._handle_permission_panel_key("保")
    await view._handle_permission_panel_key("留")
    await view._handle_permission_panel_key(KeyEvent.SPACE)
    await view._handle_permission_panel_key(KeyEvent.NUM_1)
    await view._handle_permission_panel_key(KeyEvent.BACKSPACE)

    assert panel.is_editing_selected_input() is False
    assert panel.selected_input() == ""


@pytest.mark.asyncio
async def test_live_view_overlay_priority_prefers_permission_over_question_and_btw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = LiveView("s1", interactive_keyboard=True)
    view._enqueue_overlay("permission", _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
    ))
    view._enqueue_overlay("question", _build_question_panel())
    view._enqueue_overlay("btw", BtwPanel("hello"))

    events: list[str] = []

    async def _fake_permission(event: KeyEvent | str) -> None:
        _ = event
        events.append("permission")

    async def _fake_question(_live: object, _listener: object, event: KeyEvent | str) -> bool:
        _ = event
        events.append("question")
        return True

    def _fake_btw(event: KeyEvent | str) -> bool:
        _ = event
        events.append("btw")
        return True

    monkeypatch.setattr(view, "_handle_permission_panel_key", _fake_permission)
    monkeypatch.setattr(view, "_handle_question_panel_key", _fake_question)
    monkeypatch.setattr(view, "_handle_btw_overlay_key", _fake_btw)

    handled = await view._handle_overlay_key(object(), object(), KeyEvent.ENTER)  # type: ignore[arg-type]

    assert handled is True
    assert events == ["permission"]
    assert [item.kind for item in view._overlay_queue] == ["question", "btw"]


@pytest.mark.asyncio
async def test_live_view_promotes_queued_question_after_permission_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = LiveView("s1", interactive_keyboard=True)
    view._enqueue_overlay("permission", _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
    ))
    question_panel = _build_question_panel(question_id="question-queued")
    view._enqueue_overlay("question", question_panel)

    replies: list[tuple[str, str, str | None]] = []

    async def _fake_reply(*, request_id: str, reply: str, message: str | None = None) -> None:
        replies.append((request_id, reply, message))

    monkeypatch.setattr("we0_agent.ui.visualize.PermissionNext.reply", _fake_reply)

    await view.submit_permission(0)

    assert replies == [("c1", "once", None)]
    assert view._permission_panel is None
    assert view._question_panel is question_panel
    assert not view._overlay_queue


@pytest.mark.asyncio
async def test_live_view_edit_question_input_uses_prompt_text_input(monkeypatch: pytest.MonkeyPatch) -> None:
    view = LiveView("s1", interactive_keyboard=True)
    panel = QuestionSelectionUI(
        QuestionAskedPayload(
            id="req_1",
            session_id="s1",
            questions=[
                QuestionInfo(
                    question="Choose one?",
                    header="Choice",
                    options=[
                        QuestionOption(label="A", description="opt a"),
                        QuestionOption(label="B", description="opt b"),
                    ],
                )
            ],
        )
    )
    panel._states = panel.build_states()
    panel._states[0].focused = 2
    view._question_panel = panel

    async def _fake_prompt(*_args, **_kwargs) -> str:
        return "自定义答案"

    monkeypatch.setattr(view, "_prompt_text_input", _fake_prompt)

    await view._edit_question_input(object(), object())  # type: ignore[arg-type]

    assert panel._states[0].selected == [2]
    assert panel._page == 1


def test_permission_panel_renders_teammate_request_context() -> None:
    render_console = Console(width=96, record=True)
    panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.BASH,
        patterns=["npm test"],
        metadata={
            "requesting_agent_name": "alice",
            "team_name": "demo",
        },
    )

    plain = _render_plain_text(render_console, panel.render())

    assert 'Teammate "alice" in team "demo" is requesting permission.' in plain
    assert "Do you want to run this command?" in plain


def test_live_view_routes_teammate_permission_to_current_team_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreground_session_store.set("worker-2")
    view = LiveView("worker-2", interactive_keyboard=True)

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id in {"worker-1", "worker-2"}
            else None
        ),
    )

    view._permission_scope_session_id = "lead-session"

    view._on_permission_asked(SimpleNamespace(payload=SimpleNamespace(
        id="perm-1",
        session_id="lead-session",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
        metadata={"requesting_agent_name": "alice", "team_name": "demo"},
        message=None,
    )))

    assert view._permission_panel is not None
    assert view._permission_panel.call_id == "perm-1"


@pytest.mark.asyncio
async def test_live_view_routes_subagent_permission_to_current_team_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreground_session_store.set("worker-2")
    view = LiveView("worker-2", interactive_keyboard=True)

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id == "worker-2"
            else None
        ),
    )

    await view._refresh_permission_scope_session_id()
    view._on_permission_asked(SimpleNamespace(payload=SimpleNamespace(
        id="perm-2",
        session_id="lead-session",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
        metadata={
            "requesting_agent_name": "researcher",
            "team_name": "demo",
            "permission_scope_session_id": "lead-session",
        },
        message=None,
    )))

    assert view._permission_panel is not None
    assert view._permission_panel.call_id == "perm-2"


@pytest.mark.asyncio
async def test_live_view_routes_teammate_question_to_current_team_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreground_session_store.set("worker-2")
    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id in {"worker-1", "worker-2"}
            else None
        ),
    )
    view = LiveView("worker-2", interactive_keyboard=True)
    view._permission_scope_session_id = "lead-session"

    view._on_question_asked(SimpleNamespace(payload=QuestionAskedPayload(
        id="question-1",
        session_id="worker-1",
        questions=[
            QuestionInfo(
                question="Choose one?",
                header="Choice",
                options=[
                    QuestionOption(label="A", description="opt a"),
                    QuestionOption(label="B", description="opt b"),
                ],
            )
        ],
    )))

    assert view._question_panel is not None
    assert view._question_panel._payload.id == "question-1"


@pytest.mark.asyncio
async def test_live_view_routes_scoped_subagent_question_to_current_team_window() -> None:
    foreground_session_store.set("subagent-session")
    view = LiveView("subagent-session", interactive_keyboard=True)
    view._permission_scope_session_id = "lead-session"

    view._on_question_asked(SimpleNamespace(payload=QuestionAskedPayload(
        id="question-2",
        session_id="lead-session",
        questions=[
            QuestionInfo(
                question="Choose one?",
                header="Choice",
                options=[
                    QuestionOption(label="A", description="opt a"),
                    QuestionOption(label="B", description="opt b"),
                ],
            )
        ],
    )))

    assert view._question_panel is not None
    assert view._question_panel._payload.id == "question-2"


def test_live_view_ignores_permission_for_background_scope_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreground_session_store.set("lead-session")
    view = LiveView("worker-2", interactive_keyboard=True)

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_teammate",
        lambda session_id: (
            SimpleNamespace(lead_session_id="lead-session")
            if session_id in {"worker-1", "worker-2"}
            else None
        ),
    )

    view._permission_scope_session_id = "lead-session"
    view._on_permission_asked(SimpleNamespace(payload=SimpleNamespace(
        id="perm-3",
        session_id="lead-session",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
        metadata={"requesting_agent_name": "alice", "team_name": "demo"},
        message=None,
    )))

    assert view._permission_panel is None


@pytest.mark.asyncio
async def test_live_view_ignores_question_for_background_scope_window() -> None:
    foreground_session_store.set("lead-session")
    view = LiveView("worker-2", interactive_keyboard=True)
    view._permission_scope_session_id = "lead-session"

    view._on_question_asked(SimpleNamespace(payload=QuestionAskedPayload(
        id="question-3",
        session_id="lead-session",
        questions=[
            QuestionInfo(
                question="Choose one?",
                header="Choice",
                options=[
                    QuestionOption(label="A", description="opt a"),
                    QuestionOption(label="B", description="opt b"),
                ],
            )
        ],
    )))

    assert view._question_panel is None


def test_live_view_shows_simple_permission_actions_only() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    panel = _PermissionPanel(
        call_id="c1",
        permission=Constants.PermissionNames.EDIT,
        patterns=["src/app.py"],
    )
    view._permission_panel = panel

    plain = _render_plain_text(render_console, view.compose())

    assert "❯ Allow once" in plain
    assert "Always allow in this project" in plain
    assert "Reject" in plain
    assert "█" not in plain


def test_live_view_renders_btw_panel_in_footer_and_hides_input_frame() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    panel = view.show_btw("hello")
    panel.finish("short answer")

    footer_plain = _render_plain_text(render_console, view._compose_footer())
    composed_plain = _render_plain_text(render_console, view.compose())

    assert "/btw hello" in footer_plain
    assert "short answer" in composed_plain
    assert "❯" not in composed_plain


def test_live_view_queues_permission_behind_active_btw() -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=True)
    panel = view.show_btw("hello")
    panel.finish("short answer")

    view._on_permission_asked(SimpleNamespace(payload=SimpleNamespace(
        id="perm-1",
        session_id="s1",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
        metadata={},
        message=None,
    )))

    plain = _render_plain_text(render_console, view.compose())

    assert "/btw hello" in plain
    assert "Permission" not in plain
    assert [item.kind for item in view._overlay_queue] == ["permission"]


def test_live_view_promotes_queued_permission_after_btw_dismiss() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    panel = view.show_btw("hello")
    panel.finish("short answer")

    view._on_permission_asked(SimpleNamespace(payload=SimpleNamespace(
        id="perm-1",
        session_id="s1",
        permission=Constants.PermissionNames.BASH,
        patterns=["git status"],
        metadata={},
        message=None,
    )))

    handled = view._handle_btw_overlay_key(KeyEvent.ENTER)

    assert handled is True
    assert view._btw_panel is None
    assert view._permission_panel is not None
    assert view._permission_panel.call_id == "perm-1"
    assert not view._overlay_queue


def test_btw_panel_scrolls_when_height_is_limited() -> None:
    render_console = Console(width=80, record=True)
    panel = BtwPanel("hello")
    panel.finish("\n".join(f"line {idx}" for idx in range(1, 10)))

    initial_plain = _render_plain_text(render_console, panel.render(max_height=10))

    assert "line 1" in initial_plain
    assert "line 6" not in initial_plain
    assert "Up/Down scroll 1-4/9" in initial_plain

    changed = panel.scroll_down(viewport_height=panel.viewport_height_for(10), step=2)
    scrolled_plain = _render_plain_text(render_console, panel.render(max_height=10))

    assert changed is True
    assert "line 1" not in scrolled_plain
    assert "line 3" in scrolled_plain
    assert "Up/Down scroll 3-6/9" in scrolled_plain


def test_btw_panel_stays_compact_while_answering() -> None:
    render_console = Console(width=80, record=True)
    panel = BtwPanel("hello")

    lines = render_console.render_lines(panel.render(max_height=20), pad=False, new_lines=False)

    assert len(lines) == 6


def test_btw_panel_short_answer_does_not_fill_full_available_height() -> None:
    render_console = Console(width=80, record=True)
    panel = BtwPanel("hello")
    panel.finish("short answer")

    lines = render_console.render_lines(panel.render(max_height=20), pad=False, new_lines=False)

    assert len(lines) == 7


def test_live_view_shows_question_input_text_only_inside_question_when_type_option_focused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    monkeypatch.setattr("we0_agent.ui.question_ui.time.monotonic", lambda: 0.0)
    view = LiveView("s1", interactive_keyboard=True)
    panel = QuestionSelectionUI(
        QuestionAskedPayload(
            id="req_1",
            session_id="s1",
            questions=[
                QuestionInfo(
                    question="Choose one?",
                    header="Choice",
                    options=[
                        QuestionOption(label="A", description="opt a"),
                        QuestionOption(label="B", description="opt b"),
                    ],
                )
            ],
        )
    )
    panel._states = panel.build_states()
    panel._states[0].focused = 2
    panel.update_focused_type_text("功能回滚")
    view._question_panel = panel
    view._sync_question_input_from_panel()

    plain = _render_plain_text(render_console, view.compose())

    assert plain.count("功能回滚") == 1
    assert "3. 功能回滚█" in plain
    assert "\n❯\n" not in plain
    assert "❯ 功能回滚█" not in plain


def test_live_view_request_interrupt_supports_ctrl_c_with_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled: list[str] = []
    event = asyncio.Event()

    view = LiveView("s1", interactive_keyboard=True, cancel_event=event)
    view._input_buffer = "draft"

    monkeypatch.setattr(
        "we0_agent.ui.visualize.SessionPrompt.cancel",
        lambda session_id: cancelled.append(session_id),
    )

    handled = view._request_interrupt("CtrlC")

    assert handled is True
    assert cancelled == ["s1"]
    assert event.is_set() is False


def test_live_view_request_interrupt_keeps_interactive_view_open_until_owner_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled: list[str] = []
    event = asyncio.Event()

    view = LiveView("s1", interactive_keyboard=True, cancel_event=event)

    monkeypatch.setattr(
        "we0_agent.ui.visualize.SessionPrompt.cancel",
        lambda session_id: cancelled.append(session_id),
    )

    handled = view._request_interrupt(KeyEvent.ESCAPE)

    assert handled is True
    assert cancelled == ["s1"]
    assert event.is_set() is False


def test_live_view_request_interrupt_keeps_escape_guard_when_draft_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled: list[str] = []
    event = asyncio.Event()

    view = LiveView(
        "s1",
        interactive_keyboard=True,
        cancel_event=event,
        session_queue_user_message_cb=lambda *_args: None,
    )
    view._input_buffer = "draft"

    monkeypatch.setattr(
        "we0_agent.ui.visualize.SessionPrompt.cancel",
        lambda session_id: cancelled.append(session_id),
    )

    handled = view._request_interrupt(KeyEvent.ESCAPE)

    assert handled is False
    assert cancelled == []
    assert event.is_set() is False


def test_live_view_interactive_idle_defers_exit_until_owner_flow_finishes() -> None:
    event = asyncio.Event()
    view = LiveView("s1", interactive_keyboard=True, cancel_event=event)

    view._on_session_status(
        SimpleNamespace(payload=SimpleNamespace(session_id="s1", status={"type": "idle"}))
    )

    assert event.is_set() is False
    assert view._pending_idle_exit is True

    view._on_session_status(
        SimpleNamespace(payload=SimpleNamespace(session_id="s1", status={"type": "busy"}))
    )

    assert event.is_set() is False
    assert view._pending_idle_exit is False


def test_live_view_non_interactive_idle_exits_immediately() -> None:
    event = asyncio.Event()
    view = LiveView("s1", interactive_keyboard=False, cancel_event=event)

    view._on_session_status(
        SimpleNamespace(payload=SimpleNamespace(session_id="s1", status={"type": "idle"}))
    )

    assert event.is_set() is True


def test_live_view_streams_reasoning_delta_block() -> None:
    render_console = Console(width=80, record=True)
    set_thinking_stream_enabled(True)
    view = LiveView("s1", interactive_keyboard=False)
    view._assistant_message_ids.add("a1")

    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="s1",
                message_id="a1",
                part_id="reasoning-1",
                field="reasoning",
                delta="Step 1: compute speed",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Step 1: compute speed" in plain
    assert "∴ Reasoning…" in plain


def test_live_view_hides_reasoning_chunks_during_interactive_stream() -> None:
    render_console = Console(width=80, record=True)
    set_processing_state(True, "responding", request_tokens=100)
    set_current_prompt_hint("Did you know? Tab accepts the inline gray suggestion when one is visible.")
    view = LiveView("s1", interactive_keyboard=True)
    view._assistant_message_ids.add("a1")
    view._assistant_parent_ids["a1"] = "u1"

    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="s1",
                message_id="a1",
                part_id="reasoning-1",
                field="reasoning",
                delta="Step 1: compute speed",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Step 1: compute speed" not in plain
    assert "Thinking…" not in plain
    assert "Responding…" in plain
    assert "\n\n" in plain[:plain.index("Responding…")]
    responding_index = plain.index("Responding…")
    assert plain[responding_index:].splitlines()[1] == "  ⎿  Did you know? Tab accepts the inline gray suggestion when one is visible."
    set_processing_state(False)
    clear_current_prompt_hint()


def test_live_view_shows_reasoning_chunks_for_interactive_teammate_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    set_thinking_stream_enabled(True)
    view = LiveView("alice-session", interactive_keyboard=True)
    view._assistant_message_ids.add("a1")

    monkeypatch.setattr(
        "we0_agent.ui.visualize.teammate_manager.get_by_session",
        lambda session_id: (
            SimpleNamespace(agent_name="alice", color="#60a5fa", is_lead=False)
            if session_id == "alice-session"
            else None
        ),
    )

    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="alice-session",
                message_id="a1",
                part_id="reasoning-1",
                field="reasoning",
                delta="Step 1: compute speed",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Step 1: compute speed" in plain
    assert "∴ Reasoning…" in plain


def test_live_view_shows_completed_reasoning_block_during_interactive_stream() -> None:
    render_console = Console(width=80, record=True)
    set_thinking_stream_enabled(True)
    view = LiveView("s1", interactive_keyboard=True)
    view._assistant_message_ids.add("a1")

    view._on_part_updated(
        SimpleNamespace(
            payload=SimpleNamespace(
                part=ReasoningPart(
                    id="reasoning-1",
                    session_id="s1",
                    message_id="a1",
                    text="The user is asking what I can do.",
                    time=TimeStart(start=1, end=2),
                )
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "∴ Reasoning…" in plain
    assert "The user is asking what I can do." in plain


def test_thinking_status_scans_entire_status_line() -> None:
    status = _ContentBlock._compose_scanned_status("Reasoning…", 3, frame="·")

    assert status.plain == "· Reasoning… (3s)"
    label_styles = _span_styles_covering_text(status, "Reasoning…")
    detail_styles = _span_styles_covering_text(status, "3s")
    assert any(style for style in label_styles)
    assert not detail_styles


def test_scan_activity_formatted_text_uses_prompt_toolkit_legal_colors() -> None:
    rendered = scan_activity_formatted_text("Responding…", now=0.0)

    for style, text, *_ in rendered:
        if not text or "fg:" not in style:
            continue
        for token in style.split():
            if token.startswith("fg:"):
                parse_color(token[3:])


def test_scan_activity_style_palette_uses_prompt_toolkit_legal_colors() -> None:
    for distance in (0.0, 1.0, 2.0, 3.0):
        prompt_style, _ = _scan_style_name(distance)
        for token in prompt_style.split():
            if token.startswith("fg:"):
                parse_color(token[3:])


def test_streaming_status_keeps_scanned_label_for_regular_content() -> None:
    block = _ContentBlock(status_kind="responding")
    block.raw_text = "partial response"

    renderable = block.compose()

    assert isinstance(renderable, Group)
    status = renderable.renderables[1]
    assert isinstance(status, Text)
    assert status.plain.endswith("Responding… (0s)")
    label_styles = _span_styles_covering_text(status, "Responding…")
    assert any(style for style in label_styles)


def test_streaming_status_prefers_live_response_token_count() -> None:
    block = _ContentBlock(status_kind="responding")
    block.raw_text = "partial response"
    set_processing_state(True, "responding", request_tokens=100)
    set_processing_response_tokens(7)

    renderable = block.compose()

    assert isinstance(renderable, Group)
    status = renderable.renderables[1]
    assert isinstance(status, Text)
    assert status.plain.endswith("Responding… (0s · ↓ 7 tokens)")
    detail_styles = _span_styles_covering_text(status, "↓ 7 tokens")
    assert not detail_styles
    set_processing_state(False)


def test_live_view_interactive_text_delta_does_not_render_partial_response() -> None:
    render_console = Console(width=80, record=True)
    set_processing_state(True, "responding", request_tokens=100)
    view = LiveView("s1", interactive_keyboard=True)
    view._assistant_message_ids.add("a1")
    view._assistant_parent_ids["a1"] = "u1"

    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="s1",
                message_id="a1",
                part_id="text-1",
                field="text",
                delta="partial response",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "partial response" not in plain
    assert plain.count("Responding…") == 1
    set_processing_state(False)


def test_live_view_interactive_pending_assistant_uses_only_footer_status_line() -> None:
    render_console = Console(width=80, record=True)
    set_processing_state(True, "responding", request_tokens=1)
    view = LiveView("s1", interactive_keyboard=True)

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=0),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    ))))

    plain = _render_plain_text(render_console, view.compose())

    assert plain.count("Responding…") == 1
    assert "esc to interrupt" in plain
    set_processing_state(False)


@pytest.mark.asyncio
async def test_live_view_background_hydrate_history_shows_current_user_turn_and_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    view = LiveView("s1", interactive_keyboard=False)

    history = [
        MessageWithParts(
            info=UserMessage(
                id="u-cron-1",
                session_id="s1",
                time=TimeCreated(created=1),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
            ),
            parts=[
                TextPart(
                    id="u-cron-1-text",
                    message_id="u-cron-1",
                    session_id="s1",
                    text="提醒用户：1分钟提醒到时！",
                    metadata={"source": "cron", "task_id": "job-1"},
                )
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a-cron-1",
                session_id="s1",
                time=TimeCreatedCompleted(created=2, completed=None),
                parent_id="u-cron-1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish=None,
            ),
            parts=[
                TextPart(
                    id="a-cron-1-text",
                    message_id="a-cron-1",
                    session_id="s1",
                    text="时间到了！你的 1 分钟提醒已触发。",
                )
            ],
        ),
    ]

    async def _fake_stream_messages(_session_id: str) -> list[MessageWithParts]:
        return history

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _fake_stream_messages)

    await view._hydrate_history()

    plain = _render_plain_text(render_console, view.compose_final())

    assert "❯ 提醒用户：1分钟提醒到时！" in plain
    assert "时间到了！你的 1 分钟提醒已触发。" in plain


def test_live_view_processing_banner_keeps_input_frame_tight_without_extra_blank_lines() -> None:
    render_console = Console(width=120, record=True)
    set_processing_state(True, "responding", request_tokens=12)
    set_context_tokens(13784)
    set_current_model_label("zenmux/claude-sonnet-4-6")
    set_thinking_stream_enabled(False)
    view = LiveView("s1", interactive_keyboard=True)

    plain = _render_plain_text(render_console, view.compose())
    lines = plain.splitlines()
    status_idx = next(i for i, line in enumerate(lines) if "Responding…" in line)
    prompt_idx = next(i for i, line in enumerate(lines) if "❯" in line)
    footer_idx = next(i for i, line in enumerate(lines) if "tokens | model: zenmux/claude-sonnet-4-6 | think off" in line)

    assert prompt_idx - status_idx == 2
    assert footer_idx - prompt_idx == 2
    set_processing_state(False)
    set_context_tokens(0)
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_live_view_processing_banner_does_not_add_gap_before_compact_team_toolbar() -> None:
    render_console = Console(width=120, record=True)
    set_processing_state(True, "responding", request_tokens=12)
    set_context_tokens(47916)
    set_current_model_label("zenmux/claude-sonnet-4-6")
    set_thinking_stream_enabled(False)
    view = LiveView("lead-session", interactive_keyboard=True)
    view._team_panel_snapshot = TeamPanelSnapshot(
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
                status_kind="busy",
                status_text="Busy for 8s",
            ),
        ),
    )

    plain = _render_plain_text(render_console, view.compose())
    lines = plain.splitlines()
    prompt_idx = next(i for i, line in enumerate(lines) if line.startswith("❯"))
    underline_idx = next(
        i for i, line in enumerate(lines[prompt_idx + 1:], start=prompt_idx + 1)
        if line and line.strip("─") == ""
    )
    toolbar_idx = next(i for i, line in enumerate(lines) if line.startswith("@main @tes"))

    assert toolbar_idx - underline_idx == 1
    set_processing_state(False)
    set_context_tokens(0)
    set_current_model_label("")
    set_thinking_stream_enabled(True)


def test_live_view_active_content_animation_is_false_for_completed_blocks() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    finished = _ContentBlock(message_id="a1")
    finished.done = True
    view._content_blocks["text-1"] = finished

    assert view._has_active_content_animation() is False


def test_live_view_active_content_animation_is_true_for_unfinished_blocks() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    active = _ContentBlock(message_id="a1")
    view._content_blocks["text-1"] = active

    assert view._has_active_content_animation() is True


def test_live_view_animation_tick_ignores_tool_preview_only_state() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    view._tool_blocks["tool-1"] = cast(Any, SimpleNamespace(needs_polling=True))

    assert view._needs_animation_tick() is False


def test_live_view_animation_tick_tracks_active_content_stream() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    active = _ContentBlock(message_id="a1")
    view._content_blocks["text-1"] = active
    view._active_content_id = "text-1"

    assert view._needs_animation_tick() is True


def test_live_view_footer_processing_banner_scans_responding_label() -> None:
    set_processing_state(True, "responding", request_tokens=100)
    view = LiveView("s1", interactive_keyboard=True)

    banner = view._compose_processing_banner()

    assert isinstance(banner, Text)
    assert banner.plain.endswith("Responding… (esc to interrupt · 0s · ↑ 100 tokens)")
    label_styles = _span_styles_covering_text(banner, "Responding…")
    assert any(style for style in label_styles)
    interrupt_styles = _span_styles_covering_text(banner, "esc to interrupt")
    assert not interrupt_styles
    set_processing_state(False)


def test_live_view_footer_processing_banner_scans_compacting_label() -> None:
    set_processing_state(True, "compacting", request_tokens=100)
    view = LiveView("s1", interactive_keyboard=True)

    banner = view._compose_processing_banner()

    assert isinstance(banner, Text)
    assert banner.plain.endswith("Compacting… (esc to interrupt · 0s · ↑ 100 tokens)")
    label_styles = _span_styles_covering_text(banner, "Compacting…")
    assert any(style for style in label_styles)
    set_processing_state(False)


def test_live_view_footer_processing_banner_scans_processing_label() -> None:
    set_processing_state(True, "processing", request_tokens=100)
    view = LiveView("s1", interactive_keyboard=True)

    banner = view._compose_processing_banner()

    assert isinstance(banner, Text)
    assert banner.plain.endswith("Processing… (esc to interrupt · 0s · ↑ 100 tokens)")
    label_styles = _span_styles_covering_text(banner, "Processing…")
    assert any(style for style in label_styles)
    set_processing_state(False)


def test_live_view_shows_processing_banner_immediately_before_busy_status_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    set_processing_state(True, "responding", request_tokens=1)
    set_current_prompt_hint("Did you know? Esc then Enter inserts a newline.")
    monkeypatch.setattr(
        "we0_agent.core.session.status.SessionStatus.get",
        lambda _session_id: SimpleNamespace(type="idle"),
    )

    view = LiveView(
        "s1",
        interactive_keyboard=True,
        assume_busy_until_session_status=True,
    )

    plain = _render_plain_text(render_console, view.compose())

    assert "Responding… (esc to interrupt · 0s · ↑ 1 tokens)" in plain
    assert "⎿  Did you know? Esc then Enter inserts a newline." in plain
    assert plain.index("Responding…") < plain.index("⎿  Did you know?")
    set_processing_state(False)
    clear_current_prompt_hint()


def test_live_view_footer_processing_pending_banner_is_static() -> None:
    view = LiveView("s1", interactive_keyboard=True)
    view._task_summary_snapshot = build_session_task_summary(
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

    banner = view._compose_processing_banner()

    assert isinstance(banner, Text)
    assert banner.plain.endswith("Processing… (tasks pending)")
    assert banner.style == "grey70"
    label_styles = _span_styles_covering_text(banner, "Processing…")
    detail_styles = _span_styles_covering_text(banner, "tasks pending")
    assert not label_styles
    assert detail_styles == ["grey50"]


def test_live_view_processing_banner_freezes_elapsed_while_permission_panel_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}

    def _now() -> float:
        return clock["now"]

    monkeypatch.setattr("we0_agent.ui.prompt.time.monotonic", _now)
    monkeypatch.setattr("we0_agent.ui.visualize.time.monotonic", _now)

    set_processing_state(True, "responding", request_tokens=100)
    view = LiveView("s1", interactive_keyboard=True)

    clock["now"] = 105.0
    banner = view._compose_processing_banner()
    assert isinstance(banner, Text)
    assert "Responding… (esc to interrupt · 5s · ↑ 100 tokens)" in banner.plain

    view._permission_panel = _PermissionPanel(
        call_id="call-1",
        permission="bash",
        patterns=["*"],
    )
    view._sync_processing_pause_state()
    clock["now"] = 125.0
    banner = view._compose_processing_banner()
    assert isinstance(banner, Text)
    assert banner.plain == ""

    view._permission_panel = None
    view._sync_processing_pause_state()
    clock["now"] = 135.0
    banner = view._compose_processing_banner()
    assert isinstance(banner, Text)
    assert "Responding… (esc to interrupt · 15s · ↑ 100 tokens)" in banner.plain
    set_processing_state(False)


def test_live_view_preserves_started_at_across_assistant_continuations() -> None:
    view = LiveView("s1", interactive_keyboard=False)
    first = AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=1),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    )
    second = AssistantMessage(
        id="a2",
        session_id="s1",
        time=TimeCreatedCompleted(created=2, completed=2),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish=None,
    )

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=first)))
    first_started_at = view._content_blocks["__pending__a1"]._started_at

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=second)))
    second_started_at = view._content_blocks["__pending__a2"]._started_at

    assert second_started_at == first_started_at


def test_live_view_cumulative_token_total_replaces_existing_message_total() -> None:
    view = LiveView("s1", interactive_keyboard=False)
    first = AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=1),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish="stop",
        tokens=Tokens(total=10, input=4, output=6),
    )
    second = AssistantMessage(
        id="a2",
        session_id="s1",
        time=TimeCreatedCompleted(created=2, completed=2),
        parent_id="u2",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish="stop",
        tokens=Tokens(total=20, input=8, output=12),
    )
    second_updated = second.model_copy(update={"tokens": Tokens(total=25, input=10, output=15)})

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=first)))
    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=second)))
    assert get_context_tokens() == 30

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=second_updated)))
    assert get_context_tokens() == 35


def test_live_view_cumulative_token_total_excludes_cache_read_tokens() -> None:
    view = LiveView("s1", interactive_keyboard=False)
    message = AssistantMessage(
        id="a1",
        session_id="s1",
        time=TimeCreatedCompleted(created=1, completed=1),
        parent_id="u1",
        model_id="m",
        provider_id="p",
        agent="main",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        finish="stop",
        tokens=Tokens(
            total=127,
            input=10,
            output=15,
            reasoning=0,
            cache=CacheTokens(read=100, write=2),
        ),
    )

    view._on_message_updated(SimpleNamespace(payload=SimpleNamespace(info=message)))

    assert get_context_tokens() == 27


@pytest.mark.asyncio
async def test_live_view_hydrates_history_token_total_for_resume_and_rewind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history_full = [
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="s1",
                time=TimeCreatedCompleted(created=1, completed=1),
                parent_id="u1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
                tokens=Tokens(total=11, input=5, output=6, cache=CacheTokens()),
            ),
            parts=[],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a2",
                session_id="s1",
                time=TimeCreatedCompleted(created=2, completed=2),
                parent_id="u2",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
                tokens=Tokens(total=19, input=9, output=10, cache=CacheTokens()),
            ),
            parts=[],
        ),
    ]
    history_rewound = history_full[:1]

    async def _stream_messages(_session_id: str):
        return history_full

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages)
    resumed_view = LiveView("s1", interactive_keyboard=False)
    await resumed_view._hydrate_history()
    assert get_context_tokens() == 30

    async def _stream_messages_rewound(_session_id: str):
        return history_rewound

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages_rewound)
    rewound_view = LiveView("s1", interactive_keyboard=False)
    await rewound_view._hydrate_history()
    assert get_context_tokens() == 11


@pytest.mark.asyncio
async def test_live_view_hydrate_history_does_not_re_render_finished_assistant_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    history = [
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="s1",
                time=TimeCreatedCompleted(created=1, completed=1),
                parent_id="u1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
                tokens=Tokens(total=11, input=5, output=6, cache=CacheTokens()),
            ),
            parts=[],
        ),
    ]

    async def _stream_messages(_session_id: str):
        return history

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages)
    view = LiveView("s1", interactive_keyboard=False)

    await view._hydrate_history()
    plain = _render_plain_text(render_console, view.compose())

    assert get_context_tokens() == 11
    assert "⏺" not in plain


@pytest.mark.asyncio
async def test_live_view_hydrate_history_does_not_replay_finished_teammate_messages_from_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=100, record=True)
    history = [
        MessageWithParts(
            info=UserMessage(
                id="u-team-1",
                session_id="lead-session",
                time=TimeCreated(created=1),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
                variant="team_message",
            ),
            parts=[
                TextPart(
                    id="u-team-1-text",
                    message_id="u-team-1",
                    session_id="lead-session",
                    text=(
                        '<teammate-message teammate_id="helper" color="#60a5fa" summary="回应问候，待命中">\n'
                        "你好！用户这边目前没有新需求，随时待命。\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
            ],
        ),
    ]

    async def _stream_messages(_session_id: str):
        return history

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages)
    view = LiveView("lead-session", interactive_keyboard=True)

    await view._hydrate_history()
    plain = _render_plain_text(render_console, view.compose())

    assert "@helper❯ 回应问候，待命中" not in plain
    assert "│ 你好！用户这边目前没有新需求，随时待命。" not in plain


@pytest.mark.asyncio
async def test_live_view_switch_session_replays_finished_lead_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=100, record=True)
    history = [
        MessageWithParts(
            info=UserMessage(
                id="u-team-1",
                session_id="lead-session",
                time=TimeCreated(created=1),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
                variant="team_message",
            ),
            parts=[
                TextPart(
                    id="u-team-1-text",
                    message_id="u-team-1",
                    session_id="lead-session",
                    text=(
                        '<teammate-message teammate_id="tester" summary="Tester 上线，询问当前测试任务">\n'
                        "你好！我是测试专员 tester，现已上线就绪。\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a-team-1",
                session_id="lead-session",
                time=TimeCreatedCompleted(created=2, completed=3),
                parent_id="u-team-1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
            ),
            parts=[
                TextPart(
                    id="a-team-1-text",
                    message_id="a-team-1",
                    session_id="lead-session",
                    text="tester 已上线就绪。",
                ),
            ],
        ),
    ]

    async def _stream_messages(session_id: str):
        assert session_id == "lead-session"
        return history

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages)
    view = LiveView("tester-session", interactive_keyboard=True)

    async def _noop() -> None:
        return None

    view._refresh_task_summary = _noop  # type: ignore[method-assign]
    view._refresh_team_panel = _noop  # type: ignore[method-assign]

    changed = await view._switch_live_session("lead-session")
    plain = _render_plain_text(render_console, view.compose())

    assert changed is True
    assert "@tester❯ Tester 上线，询问当前测试任务" in plain
    assert "│ 你好！我是测试专员 tester，现已上线就绪。" in plain
    assert "⏺ tester 已上线就绪。" in plain


@pytest.mark.asyncio
async def test_live_view_hydrate_history_replays_teammate_messages_for_unfinished_team_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=100, record=True)
    history = [
        MessageWithParts(
            info=UserMessage(
                id="u-team-1",
                session_id="lead-session",
                time=TimeCreated(created=1),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
                variant="team_message",
            ),
            parts=[
                TextPart(
                    id="u-team-1-text",
                    message_id="u-team-1",
                    session_id="lead-session",
                    text=(
                        '<teammate-message teammate_id="helper" color="#60a5fa" summary="回应问候，待命中">\n'
                        "你好！用户这边目前没有新需求，随时待命。\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="a-team-1",
                session_id="lead-session",
                time=TimeCreatedCompleted(created=2),
                parent_id="u-team-1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish=None,
            ),
            parts=[],
        ),
    ]

    async def _stream_messages(_session_id: str):
        return history

    monkeypatch.setattr("we0_agent.ui.visualize.Session.stream_messages", _stream_messages)
    view = LiveView("lead-session", interactive_keyboard=True)

    await view._hydrate_history()
    plain = _render_plain_text(render_console, view.compose())

    assert "@helper❯ 回应问候，待命中" in plain
    assert "│ 你好！用户这边目前没有新需求，随时待命。" in plain


def test_live_view_compose_final_omits_thinking_footer_when_interactive() -> None:
    render_console = Console(width=80, record=True)
    set_context_tokens(3048)
    view = LiveView("s1", interactive_keyboard=True)
    view._assistant_message_ids.add("a1")
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=TextPart(
        id="text-1",
        session_id="s1",
        message_id="a1",
        text="Hello! How can I help you today?",
    ))))

    plain = _render_plain_text(render_console, view.compose_final())

    assert "Hello! How can I help you today?" in plain
    assert "3,048 tokens | think on" not in plain


def test_live_view_renders_foreground_agent_detail_preview(tmp_path: Path) -> None:
    render_console = Console(width=100, record=True)
    output_file = tmp_path / "agent.output"
    output_file.write_text(
        "\n".join([
            '{"type":"message","data":{"id":"u1","role":"user"}}',
            '{"type":"part","data":{"type":"text","message_id":"u1","text":"Analyze the repo\\n\\nFocus on tests"}}',
            '{"type":"part","data":{"id":"tp1","call_id":"call1","type":"tool","tool":"ToolSearch","state":{"status":"completed","title":"ToolSearch","input":{},"output":"","metadata":{},"time":{"start":1,"end":2}}}}',
            '{"type":"part","data":{"type":"step-finish","tokens":{"total":14500}}}',
            '{"type":"part","data":{"id":"tp2","call_id":"call2","type":"tool","tool":"Read","state":{"status":"running","title":"Read(src/app.py)","input":{},"time":{"start":3}}}}',
        ]),
        encoding="utf-8",
    )
    view = LiveView("s1", interactive_keyboard=False)
    tool_part = ToolPart(
        id="tool-parent-1",
        session_id="s1",
        message_id="a1",
        call_id="call-parent-1",
        tool="Agent",
        state=ToolStateRunning(
            input={},
            title="general › Inspect codebase",
            metadata={
                "detail_kind": "agent",
                "output_file": str(output_file),
                "agent_type": "general",
                "tool_use_count": 0,
                "token_count": 0,
                "sessionId": "agent-s1",
            },
            time=TimeStartOnly(start=1),
        ),
    )
    view._assistant_message_ids.add("a1")
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=tool_part)))

    plain = _render_plain_text(render_console, view.compose())

    assert "⏺ Agent(general › Inspect codebase)" in plain
    assert "14.5k tokens · 2 tools" in plain
    assert "Progress" in plain
    assert "│ ToolSearch" in plain
    assert "│ › Read(src/app.py)" in plain
    assert "Prompt" in plain
    assert "│ Analyze the repo" in plain


def test_duration_from_tool_start_supports_millisecond_timestamps(monkeypatch) -> None:
    monkeypatch.setattr("we0_agent.ui.tasks.live_preview.time.time", lambda: 20_000_033.0)

    assert _duration_from_tool_start(20_000_000_000) == 33.0


def test_live_view_renders_foreground_bash_detail_preview(tmp_path: Path) -> None:
    render_console = Console(width=100, record=True)
    output_file = tmp_path / "bash.output"
    output_file.write_text("28\n29\n30\n", encoding="utf-8")
    view = LiveView("s1", interactive_keyboard=False)
    tool_part = ToolPart(
        id="tool-bash-1",
        session_id="s1",
        message_id="a1",
        call_id="call-bash-1",
        tool="Bash",
        state=ToolStateRunning(
            input={"command": 'for i in $(seq 1 50); do echo "$i"; sleep 1; done'},
            title='for i in $(seq 1 50); do echo "$i"; sleep 1; done',
            metadata={
                "detail_kind": "shell",
                "output_file": str(output_file),
            },
            time=TimeStartOnly(start=1),
        ),
    )
    view._assistant_message_ids.add("a1")
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=tool_part)))

    plain = _render_plain_text(render_console, view.compose())

    assert '⏺ Bash(for i in $(seq 1 50); do echo "$i"; sleep 1; done)' in plain
    assert "Status: running" in plain
    assert 'Command: for i in $(seq 1 50); do echo "$i"; sleep 1; done' in plain
    assert "Output" in plain
    assert "28" in plain
    assert "Showing 3 lines" in plain


def test_live_view_adds_extra_gap_after_tool_before_assistant_text() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("s1", interactive_keyboard=False)
    view._assistant_message_ids.add("a1")
    running_tool = ToolPart(
        id="tool-1",
        session_id="s1",
        message_id="a1",
        call_id="call-1",
        tool="ToolSearch",
        state=ToolStateRunning(
            input={},
            title="Tool search: select:Glob",
            time=TimeStartOnly(start=1),
        ),
    )
    completed_tool = ToolPart(
        id="tool-1",
        session_id="s1",
        message_id="a1",
        call_id="call-1",
        tool="ToolSearch",
        state=ToolStateCompleted(
            input={},
            output="",
            title="Tool search: select:Glob",
            time=TimeRangeCompacted(start=1, end=2),
        ),
    )

    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=running_tool)))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=completed_tool)))
    view._on_part_delta(
        SimpleNamespace(
            payload=SimpleNamespace(
                session_id="s1",
                message_id="a1",
                part_id="text-1",
                field="text",
                delta="已经看过日志了。",
            )
        )
    )

    plain = _render_plain_text(render_console, view.compose_final())

    assert "⎿ Done\n\n\n⏺ 已经看过日志了。" in plain


def test_live_view_task_output_preview_shows_status_and_log_tail() -> None:
    render_console = Console(width=100, record=True)
    view = LiveView("s1", interactive_keyboard=False)
    view._assistant_message_ids.add("a1")
    running_tool = ToolPart(
        id="tool-task-1",
        session_id="s1",
        message_id="a1",
        call_id="call-task-1",
        tool=Constants.ToolNames.TASK_OUTPUT,
        state=ToolStateRunning(
            input={"task_id": "task-1"},
            title="task-1",
            time=TimeStartOnly(start=1),
        ),
    )
    completed_tool = ToolPart(
        id="tool-task-1",
        session_id="s1",
        message_id="a1",
        call_id="call-task-1",
        tool=Constants.ToolNames.TASK_OUTPUT,
        state=ToolStateCompleted(
            input={"task_id": "task-1"},
            output=(
                "<retrieval_status>success</retrieval_status>\n\n"
                "<task_id>task-1</task_id>\n\n"
                "<task_type>background_agent</task_type>\n\n"
                "<agent_type>reviewer</agent_type>\n\n"
                "<status>completed</status>\n\n"
                "<duration>12.3s</duration>\n\n"
                "<usage>tool_uses=3 total_tokens=14500</usage>\n\n"
                "<output>\n"
                "第一行日志\n"
                "第二行日志\n"
                "第三行日志\n"
                "</output>"
            ),
            title="task-1",
            time=TimeRangeCompacted(start=1, end=2),
        ),
    )

    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=running_tool)))
    view._on_part_updated(SimpleNamespace(payload=SimpleNamespace(part=completed_tool)))

    plain = _render_plain_text(render_console, view.compose_final())

    assert "Status: completed · Type: background agent" in plain
    assert "Agent: reviewer · Runtime: 12.3s · 3 tools · 14.5k tokens" in plain
    assert "第二行日志" in plain
    assert "第三行日志" in plain
    assert "<retrieval_status>" not in plain
