from types import SimpleNamespace

import pytest
from rich.console import Console, RenderableType
from rich.text import Text

from we0_agent.common.domain.entities.bus_message import SessionRevert, TeamMessageSentPayload
from we0_agent.core.session.message import (
    AssistantMessage,
    CacheTokens,
    FilePart,
    MessageModel,
    MessagePath,
    Part,
    StepFinishPart,
    TextPart,
    Tokens,
    ToolPart,
    ToolStateCompleted,
    TimeCreated,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts
from we0_agent.ui.team_message_notice import TeamMessageNoticeFormatter, TeamViewIdentity
from we0_agent.ui.team_panel import TeamPanelMember, TeamPanelSnapshot
from we0_agent.ui import transcript as transcript_module
from we0_agent.ui.transcript import (
    load_session_visible_token_total,
    render_teammate_messages,
    render_repaint_view,
    render_session_transcript,
    visible_messages,
    visible_token_total,
)


def _render_plain_text(console: Console, renderable: RenderableType) -> str:
    lines = console.render_lines(renderable, pad=False, new_lines=False)
    rendered: list[str] = []
    for line in lines:
        rendered.append("".join(segment.text for segment in line).rstrip())
    return "\n".join(rendered)


def _user(message_id: str, text: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreated(created=1),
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


def _assistant(message_id: str, parent_id: str, text: str) -> MessageWithParts:
    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreatedCompleted(created=2, completed=3),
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
                text=text,
            )
        ],
    )


def _assistant_with_tokens(
        message_id: str,
        parent_id: str,
        *,
        total: int,
        part_ids: tuple[str, ...] | None = None,
) -> MessageWithParts:
    part_ids = part_ids or (f"{message_id}-text", f"{message_id}-finish")
    parts: list[Part] = [
        TextPart(
            id=part_ids[0],
            message_id=message_id,
            session_id="s1",
            text="tokenized reply",
        )
    ]
    if len(part_ids) > 1:
        parts.append(
            StepFinishPart(
                id=part_ids[1],
                message_id=message_id,
                session_id="s1",
                reason="stop",
                tokens=Tokens(total=total),
            )
        )
    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id=parent_id,
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
            tokens=Tokens(total=total),
        ),
        parts=parts,
    )


def test_visible_messages_hides_boundary_and_later_messages() -> None:
    messages = [
        _user("u1", "first"),
        _assistant("a1", "u1", "reply first"),
        _user("u2", "second"),
        _assistant("a2", "u2", "reply second"),
    ]

    visible = visible_messages(
        messages,
        SessionRevert(message_id="u2"),
    )

    assert [msg.info.id for msg in visible] == ["u1", "a1"]


def test_render_session_transcript_uses_visible_messages() -> None:
    render_console = Console(width=40, record=True)
    messages = [
        _user("u1", "hello"),
        _assistant("a1", "u1", "hi"),
        _user("u2", "second"),
    ]

    plain = _render_plain_text(
        render_console,
        render_session_transcript(messages, revert=SessionRevert(message_id="u2")),
    )

    assert "hello" in plain
    assert "hi" in plain
    assert "second" not in plain


def test_render_session_transcript_shows_cron_wakeup_like_normal_user_message() -> None:
    render_console = Console(width=60, record=True)
    cron_message = MessageWithParts(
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
                text="提醒用户：该休息了！",
                metadata={"source": "cron", "task_id": "job-1"},
            )
        ],
    )

    plain = _render_plain_text(render_console, render_session_transcript([cron_message]))

    assert "提醒用户：该休息了！" in plain


def test_visible_token_total_respects_rewind_boundary_inside_assistant_message() -> None:
    messages = [
        _user("u1", "hello"),
        _assistant_with_tokens("a1", "u1", total=12),
        _user("u2", "second"),
        _assistant_with_tokens("a2", "u2", total=30, part_ids=("a2-text", "a2-finish")),
    ]

    total = visible_token_total(
        messages,
        SessionRevert(message_id="a2", part_id="a2-text"),
    )

    assert total == 12


def test_visible_token_total_excludes_cache_read_tokens() -> None:
    messages = [
        _user("u1", "hello"),
        MessageWithParts(
            info=AssistantMessage(
                id="a1",
                session_id="s1",
                time=TimeCreatedCompleted(created=2, completed=3),
                parent_id="u1",
                model_id="m",
                provider_id="p",
                agent="main",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
                tokens=Tokens(
                    total=132,
                    input=20,
                    output=10,
                    reasoning=0,
                    cache=CacheTokens(read=100, write=2),
                ),
            ),
            parts=[
                TextPart(
                    id="a1-text",
                    message_id="a1",
                    session_id="s1",
                    text="tokenized reply",
                ),
                StepFinishPart(
                    id="a1-finish",
                    message_id="a1",
                    session_id="s1",
                    reason="stop",
                    tokens=Tokens(
                        total=132,
                        input=20,
                        output=10,
                        reasoning=0,
                        cache=CacheTokens(read=100, write=2),
                    ),
                ),
            ],
        ),
    ]

    total = visible_token_total(messages, None)

    assert total == 32


@pytest.mark.asyncio
async def test_load_session_visible_token_total_uses_visible_history(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_get(session_id: str) -> object:
        assert session_id == "s1"
        return SimpleNamespace(id="s1")

    async def _fake_stream_messages(session_id: str) -> list[MessageWithParts]:
        assert session_id == "s1"
        return [
            _user("u1", "hello"),
            _assistant_with_tokens("a1", "u1", total=12),
            _user("u2", "second"),
            _assistant_with_tokens("a2", "u2", total=30),
        ]

    monkeypatch.setattr(transcript_module.Session, "get", _fake_get)
    monkeypatch.setattr(
        transcript_module.Session,
        "from_row",
        lambda row: SimpleNamespace(revert=SessionRevert(message_id="u2")),
    )
    monkeypatch.setattr(transcript_module.Session, "stream_messages", _fake_stream_messages)

    assert await load_session_visible_token_total("s1") == 12


def test_render_session_transcript_renders_user_images_below_text() -> None:
    render_console = Console(width=60, record=True)
    message = MessageWithParts(
        info=UserMessage(
            id="u1",
            session_id="s1",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id="u1-text",
                message_id="u1",
                session_id="s1",
                text="图片内容是什么",
            ),
            FilePart(
                id="u1-file-1",
                message_id="u1",
                session_id="s1",
                mime="image/png",
                filename="pasted-image-2.png",
                url="data:image/png;base64,Zm9v",
            ),
            FilePart(
                id="u1-file-2",
                message_id="u1",
                session_id="s1",
                mime="image/png",
                filename="pasted-image-3.png",
                url="data:image/png;base64,YmFy",
            ),
        ],
    )

    plain = _render_plain_text(render_console, render_session_transcript([message]))

    assert "❯ 图片内容是什么" in plain
    assert "⎿  [Image #2]" in plain
    assert "⎿  [Image #3]" in plain


def test_render_session_transcript_renders_teammate_messages_from_synthetic_turns() -> None:
    render_console = Console(width=80, record=True)
    message = MessageWithParts(
        info=UserMessage(
            id="u-team-1",
            session_id="s1",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id="u-team-1-text",
                message_id="u-team-1",
                session_id="s1",
                text=(
                    '<teammate-message teammate_id="alice" color="#60a5fa" summary="Alice update">\n'
                    '完成了目录梳理，建议先看 `core/session`。\n'
                    "</teammate-message>\n\n"
                    '<teammate-message teammate_id="bob" summary="Plan review">\n'
                    "Plan approval requested.\n"
                    "request_id: req-1\n"
                    "</teammate-message>"
                ),
                synthetic=True,
                metadata={"source": "team_message"},
            ),
        ],
    )

    plain = _render_plain_text(render_console, render_session_transcript([message]))

    assert "@alice❯ Alice update" in plain
    assert "│ 完成了目录梳理" in plain
    assert "完成了目录梳理" in plain
    assert "@bob❯ Plan review" in plain
    assert "│ Plan approval requested." in plain
    assert "request_id: req-1" in plain
    assert "<teammate-message" not in plain


def test_render_session_transcript_renders_teammate_messages_for_teammate_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_console = Console(width=80, record=True)
    message = MessageWithParts(
        info=UserMessage(
            id="u-team-1",
            session_id="buddy-session",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id="u-team-1-text",
                message_id="u-team-1",
                session_id="buddy-session",
                text=(
                    '<teammate-message teammate_id="team-lead" color="#22d3ee" summary="Lead message">\n'
                    "请向开发者打个招呼。\n"
                    "</teammate-message>"
                ),
                synthetic=True,
                metadata={"source": "team_message"},
            ),
        ],
    )

    plain = _render_plain_text(
        render_console,
        render_session_transcript([message], session_id="buddy-session"),
    )

    assert "@team-lead❯ Lead message" in plain
    assert "请向开发者打个招呼。" in plain


def test_render_session_transcript_renders_assistant_summary_for_team_message_turn() -> None:
    render_console = Console(width=80, record=True)
    messages = [
        MessageWithParts(
            info=UserMessage(
                id="u-team-1",
                session_id="s1",
                time=TimeCreated(created=1),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
                variant="team_message",
            ),
            parts=[
                TextPart(
                    id="u-team-1-text",
                    message_id="u-team-1",
                    session_id="s1",
                    text=(
                        '<teammate-message teammate_id="tester" summary="发送 zxcv 给 team-lead">\n'
                        "zxcv\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
            ],
        ),
        _assistant("a-team-1", "u-team-1", "`tester` 已发来消息：`zxcv`，反向通信测试成功。"),
    ]

    plain = _render_plain_text(render_console, render_session_transcript(messages))

    assert "@tester❯ 发送 zxcv 给 team-lead" in plain
    assert "│ zxcv" in plain
    assert "反向通信测试成功" in plain


def test_render_session_transcript_renders_interrupted_text_in_red() -> None:
    render_console = Console(width=80, record=True)
    rendered = render_session_transcript([
        _user("u1", "hello"),
        _assistant("a1", "u1", "[Request interrupted by user]"),
    ])

    plain = _render_plain_text(render_console, rendered)
    lines = render_console.render_lines(rendered, pad=False, new_lines=False)
    styles = [
        segment.style
        for line in lines
        for segment in line
        if "Request interrupted by user" in segment.text
    ]

    assert "⏺ [Request interrupted by user]" in plain
    assert styles
    assert any(style is not None and "red" in str(style) for style in styles)


def test_render_teammate_messages_uses_team_color_for_header() -> None:
    markup = TeamMessageNoticeFormatter.format_sent_teammate_message(
        TeamMessageSentPayload(
            message_id="msg-1",
            team_name="demo",
            recipient_agent="beta",
            from_agent="alpha",
            summary="Need help with task #2",
            structured=False,
            message_type=None,
        ),
        identity=TeamViewIdentity(team_name="demo", agent_name="team-lead", is_lead=True),
        snapshot=TeamPanelSnapshot(
            team_name="demo",
            members=(
                TeamPanelMember(agent_name="team-lead", is_lead=True, color="#22d3ee"),
                TeamPanelMember(agent_name="alpha", color="#34d399"),
                TeamPanelMember(agent_name="beta", color="#f59e0b"),
            ),
        ),
    )

    assert markup is not None
    assert 'color="#34d399"' in markup

    renderable = render_teammate_messages(markup)
    renderables = list(getattr(renderable, "renderables", ()))
    assert renderables
    header = renderables[0]
    assert isinstance(header, Text)
    header_styles = [
        str(span.style)
        for span in header.spans
        if span.start < len("@alpha") and span.end > 0
    ]

    assert any("#34d399" in style for style in header_styles)
    assert all("bold" not in style for style in header_styles)


def test_render_user_message_uses_neutral_text_style() -> None:
    renderable = transcript_module._render_user_message_with_images("hello", [])
    assert isinstance(renderable, Text)
    assert str(renderable.style) == "#d1d5db"


def test_render_teammate_messages_keeps_header_and_body_tight() -> None:
    render_console = Console(width=80, record=True)

    plain = _render_plain_text(
        render_console,
        render_teammate_messages(
            '<teammate-message teammate_id="test-assistant" summary="Idle notification">\n'
            'Idle and available for more work.\n'
            "</teammate-message>"
        ),
    )

    assert "@test-assistant❯ Idle notification\n│ Idle and available for more work." in plain


def test_render_session_transcript_adds_extra_gap_around_teammate_notice() -> None:
    render_console = Console(width=100, record=True)
    messages = [
        _assistant("a1", "u0", "你现在可以去 UI 界面与他直接对话了。"),
        MessageWithParts(
            info=UserMessage(
                id="u-team-gap",
                session_id="s1",
                time=TimeCreated(created=3),
                agent="main",
                model=MessageModel(provider_id="p", model_id="m"),
            ),
            parts=[
                TextPart(
                    id="u-team-gap-text",
                    message_id="u-team-gap",
                    session_id="s1",
                    text=(
                        '<teammate-message teammate_id="test-assistant" summary="Idle notification">\n'
                        "Idle and available for more work.\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
            ],
        ),
        _assistant("a2", "u-team-gap", "队友处于空闲待命状态，正常现象，随时可以接收消息。"),
    ]

    plain = _render_plain_text(render_console, render_session_transcript(messages))

    assert "⏺ 你现在可以去 UI 界面与他直接对话了。\n\n@test-assistant❯ Idle notification" in plain
    assert "│ Idle and available for more work." in plain
    assert "队友处于空闲待命状态" in plain


def test_render_session_transcript_adds_extra_gap_after_tool_before_text() -> None:
    render_console = Console(width=80, record=True)
    message = MessageWithParts(
        info=AssistantMessage(
            id="a1",
            session_id="s1",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id="u1",
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
        ),
        parts=[
            ToolPart(
                id="a1-tool",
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
            ),
            TextPart(
                id="a1-text",
                message_id="a1",
                session_id="s1",
                text="已经看过日志了。",
            ),
        ],
    )

    plain = _render_plain_text(render_console, render_session_transcript([message]))

    assert "⏺ ToolSearch(Tool search: select:Glob)" in plain
    assert "⎿ Done\n\n\n⏺ 已经看过日志了。" in plain


def test_render_repaint_view_prepends_logo() -> None:
    render_console = Console(width=40, record=True)

    plain = _render_plain_text(
        render_console,
        render_repaint_view(Text("hello")),
    )

    assert "███" in plain
    assert "hello" in plain


def test_render_repaint_view_can_skip_logo() -> None:
    render_console = Console(width=40, record=True)

    plain = _render_plain_text(
        render_console,
        render_repaint_view(Text("hello"), include_brand=False),
    )

    assert "███" not in plain
    assert plain == "hello"


def test_render_repaint_view_uses_stable_session_logo_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_styles: list[str | None] = []

    monkeypatch.setattr(
        transcript_module,
        "resolve_welcome_render_state",
        lambda *, session_id=None: SimpleNamespace(style=SimpleNamespace(logo_style=f"logo:{session_id}")),
    )
    monkeypatch.setattr(
        transcript_module,
        "render_brand_mark",
        lambda *, accent_color="light_pink1", style=None: seen_styles.append(style) or Text("LOGO"),
    )

    render_repaint_view(Text("hello"), session_id="s1")

    assert seen_styles == ["logo:s1"]


@pytest.mark.asyncio
async def test_repaint_session_transcript_resets_terminal_before_print(monkeypatch: pytest.MonkeyPatch) -> None:
    writes: list[str] = []
    clears: list[bool] = []
    printed: list[RenderableType] = []

    class _FakeFile:
        def write(self, value: str) -> None:
            writes.append(value)

        def flush(self) -> None:
            writes.append("<flush>")

    fake_console = SimpleNamespace(
        file=_FakeFile(),
        clear=lambda *, home=False: clears.append(home),
        print=lambda renderable: printed.append(renderable),
    )

    async def _fake_get(session_id: str) -> object:
        assert session_id == "s1"
        return SimpleNamespace(id="s1")

    async def _fake_stream_messages(session_id: str) -> list[MessageWithParts]:
        assert session_id == "s1"
        return [_user("u1", "hello")]

    monkeypatch.setattr(transcript_module, "console", fake_console)
    monkeypatch.setattr(transcript_module.Session, "get", _fake_get)
    monkeypatch.setattr(transcript_module.Session, "from_row", lambda row: SimpleNamespace(revert=None))
    monkeypatch.setattr(transcript_module.Session, "stream_messages", _fake_stream_messages)

    await transcript_module.repaint_session_transcript("s1")

    assert writes == ["\x1b[3J", "<flush>"]
    assert clears == [True]
    assert printed


@pytest.mark.asyncio
async def test_repaint_session_transcript_skips_second_logo_when_showing_welcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed: list[RenderableType] = []
    welcome_calls: list[tuple[str, str]] = []

    fake_console = SimpleNamespace(
        file=SimpleNamespace(write=lambda _value: None, flush=lambda: None),
        clear=lambda *, home=False: None,
        print=lambda renderable=None: printed.append(renderable) if renderable is not None else None,
    )

    async def _fake_get(session_id: str) -> object:
        assert session_id == "s1"
        return SimpleNamespace(id="s1")

    async def _fake_stream_messages(session_id: str) -> list[MessageWithParts]:
        assert session_id == "s1"
        return [_user("u1", "hello")]

    monkeypatch.setattr(transcript_module, "console", fake_console)
    monkeypatch.setattr(transcript_module.Session, "get", _fake_get)
    monkeypatch.setattr(transcript_module.Session, "from_row", lambda row: SimpleNamespace(revert=None))
    monkeypatch.setattr(transcript_module.Session, "stream_messages", _fake_stream_messages)
    monkeypatch.setattr(
        transcript_module,
        "print_welcome_card",
        lambda *, name, session_id: welcome_calls.append((name, session_id)),
    )

    await transcript_module.repaint_session_transcript("s1", show_welcome=True, app_name="we0")

    assert welcome_calls == [("we0", "s1")]
    render_console = Console(width=40, record=True)
    plain = _render_plain_text(render_console, printed[-1])
    assert "███" not in plain
    assert "hello" in plain


def test_print_repainted_session_view_uses_welcome_card_for_empty_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed: list[RenderableType] = []
    welcome_calls: list[tuple[str, str]] = []

    fake_console = SimpleNamespace(
        file=SimpleNamespace(write=lambda _value: None, flush=lambda: None),
        clear=lambda *, home=False: None,
        print=lambda renderable=None: printed.append(renderable) if renderable is not None else None,
    )

    monkeypatch.setattr(transcript_module, "console", fake_console)
    monkeypatch.setattr(
        transcript_module,
        "print_welcome_card",
        lambda *, name, session_id: welcome_calls.append((name, session_id)),
    )

    transcript_module.print_repainted_session_view(Text(""), app_name="we0", session_id="s1")

    assert welcome_calls == [("we0", "s1")]
    assert printed == []
