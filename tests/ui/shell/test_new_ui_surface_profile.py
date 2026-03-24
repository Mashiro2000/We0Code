from __future__ import annotations

import asyncio
from pathlib import Path

from prompt_toolkit.enums import EditingMode

from we0_agent.new_ui.surface_profile import ShellSurfaceProfileBuilder
from we0_agent.ui.inline_completer import CompletionItem


def test_prompt_surface_profile_builds_prompt_session_config() -> None:
    config = ShellSurfaceProfileBuilder.prompt_session(
        agent_mode_slash_commands=(),
        shell_mode_slash_commands=(),
        editing_mode=EditingMode.VI,
        session_id_provider=lambda: "prompt-session",
        draft_provider=lambda: "draft",
        draft_setter=lambda _text: None,
        app_name="we0",
    )

    assert config.editing_mode == EditingMode.VI
    assert config.session_id_provider() == "prompt-session"
    assert config.draft_provider() == "draft"
    assert config.app_name == "we0"


def test_interactive_live_surface_profile_builds_interactive_config() -> None:
    cancel_event = asyncio.Event()

    config = ShellSurfaceProfileBuilder.interactive_live(
        session_id="live-session",
        cancel_event=cancel_event,
        processing_status="responding",
        streaming_updates=False,
        session_queue_user_message_cb=lambda _sid, _text: asyncio.sleep(0),
        session_command_handler=lambda _sid, _text: asyncio.sleep(0, result=None),
        session_btw_handler=lambda _sid, _text, _panel: asyncio.sleep(0),
        draft_provider=lambda: "draft",
        draft_setter=lambda _text: None,
        session_draft_provider=lambda _sid: "session-draft",
        session_draft_setter=lambda _sid, _text: None,
        session_switch_cb=lambda _sid: asyncio.sleep(0),
        slash_completions=(
            CompletionItem(text="/model ", display="/model", description="switch model"),
        ),
        file_root=Path("/tmp/demo"),
    )

    assert config.interactive_keyboard is True
    assert config.assume_busy_until_session_status is True
    assert config.streaming_updates is False
    assert config.idle_status is None
    assert config.default_content_status == "responding"
    assert config.file_root == Path("/tmp/demo")
    assert tuple(item.text for item in config.slash_completions) == ("/model ",)


def test_background_live_surface_profile_builds_background_config() -> None:
    cancel_event = asyncio.Event()

    config = ShellSurfaceProfileBuilder.background_live(
        session_id="background-session",
        cancel_event=cancel_event,
        processing_status="compacting",
        draft_provider=lambda: "draft",
        draft_setter=lambda _text: None,
    )

    assert config.interactive_keyboard is False
    assert config.streaming_updates is True
    assert config.idle_status == "compacting"
    assert config.default_content_status == "compacting"
    assert config.show_thinking_footer is False
