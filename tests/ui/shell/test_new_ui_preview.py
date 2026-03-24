from __future__ import annotations

from we0_agent.new_ui.preview import render_preview


def test_preview_renders_prompt_permission_scenario() -> None:
    rendered = render_preview("prompt-permission", width=90, height=24)

    assert "Need to patch the routing layer." in rendered
    assert "Do you want to make this edit to window_hub.py?" in rendered


def test_preview_renders_live_team_scenario() -> None:
    rendered = render_preview("live-team", width=100, height=28)

    assert "team" in rendered
    assert "analyst" in rendered
