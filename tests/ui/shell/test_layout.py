from rich.console import Console

from we0_agent.ui.layout import WelcomeCardModel, WelcomeCardRenderer
from we0_agent.ui.welcome import (
    _random_welcome_greeting,
    _render_log_label,
    resolve_welcome_render_state,
)


def _render_plain_text(renderable) -> str:
    render_console = Console(width=120, record=True)
    lines = render_console.render_lines(renderable, pad=False, new_lines=False)
    return "\n".join("".join(segment.text for segment in line).rstrip() for line in lines)


def _build_model(*, cwd: str, log_path: str, tips_body: str = "Run /init to create an AGENTS.md file for this repository") -> WelcomeCardModel:
    return WelcomeCardModel(
        app_name="we0",
        model_name="anthropic-like/claude-sonnet-4-6",
        cwd=cwd,
        log_path=log_path,
        tips_title="Tips for getting started",
        tips_body=tips_body,
        greeting="Ready when you are.",
    )


def test_welcome_card_width_is_content_driven_not_terminal_wide() -> None:
    renderer = WelcomeCardRenderer()
    panel = renderer.render(
        _build_model(
            cwd="/Users/demo/project",
            log_path="/Users/demo/.we0claw/logs/demo.log",
        ),
        terminal_width=180,
    )

    assert panel.width is not None
    assert panel.width < 178


def test_welcome_card_width_expands_for_longer_content() -> None:
    renderer = WelcomeCardRenderer()
    short_panel = renderer.render(
        _build_model(
            cwd="/Users/demo/project",
            log_path="/Users/demo/.we0claw/logs/demo.log",
        ),
        terminal_width=180,
    )
    long_panel = renderer.render(
        _build_model(
            cwd="/Users/demo/projects/agent-loop-with-a-very-long-path-segment/feature/team-ui",
            log_path="/Users/demo/.we0claw/logs/20260319-very-long-session-log-name-that-should-expand.log",
            tips_body="Run /init to create an AGENTS.md file for this repository and start your first team workflow.",
        ),
        terminal_width=180,
    )

    assert short_panel.width is not None
    assert long_panel.width is not None
    assert long_panel.width > short_panel.width


def test_random_welcome_greeting_uses_supported_pool() -> None:
    greetings = {
        "Ready when you are.",
        "Here with you.",
        "We begin here.",
        "Start anywhere.",
        "Build from here.",
        "Let the work unfold.",
        "The signal is clear.",
        "In good company.",
    }

    assert _random_welcome_greeting() in greetings


def test_welcome_card_aligns_greeting_and_cwd_with_logo_indent() -> None:
    renderer = WelcomeCardRenderer()
    panel = renderer.render(
        _build_model(
            cwd="/Users/demo/project",
            log_path="/Users/demo/.we0claw/logs/demo.log",
        ),
        terminal_width=120,
    )

    plain = _render_plain_text(panel)

    assert "    Ready when you are." in plain
    assert "    /Users/demo/project" in plain


def test_log_label_renders_plain_path_text() -> None:
    rendered = _render_log_label("/tmp/demo.log")

    assert rendered.plain == "/tmp/demo.log"
    assert rendered.no_wrap is False


def test_welcome_render_state_is_stable_per_session() -> None:
    first = resolve_welcome_render_state(session_id="session-a")
    second = resolve_welcome_render_state(session_id="session-a")
    third = resolve_welcome_render_state(session_id="session-b")

    assert first is second
    assert third is not first
