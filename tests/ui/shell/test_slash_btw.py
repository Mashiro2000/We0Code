from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.keyboard import KeyEvent
from we0_agent.ui.slash import _handle_btw_panel_key


def test_answered_btw_panel_escape_dismisses_panel() -> None:
    panel = BtwPanel("hello")
    panel.finish("done")

    action = _handle_btw_panel_key(panel, KeyEvent.ESCAPE)

    assert action == "dismiss"
    assert panel.is_visible is False


def test_answering_btw_panel_escape_requests_cancel() -> None:
    panel = BtwPanel("hello")

    action = _handle_btw_panel_key(panel, KeyEvent.ESCAPE)

    assert action == "cancel"
    assert panel.is_visible is True


def test_answered_btw_panel_down_scroll_requests_refresh() -> None:
    panel = BtwPanel("hello")
    panel.finish("line1\nline2\nline3\nline4")
    panel.render(max_height=8)

    action = _handle_btw_panel_key(panel, KeyEvent.DOWN)

    assert action == "refresh"
