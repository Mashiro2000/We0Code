from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.helper.loop_helper import _should_restart_after_mode_switch
from we0_agent.core.session.message import TimeStartOnly, ToolPart, ToolStateRunning


def _tool_part(tool_name: str) -> ToolPart:
    return ToolPart(
        id=f"{tool_name}-part",
        message_id="m1",
        session_id="s1",
        call_id=f"{tool_name}-call",
        tool=tool_name,
        state=ToolStateRunning(input={}, time=TimeStartOnly(start=1)),
    )


def test_restart_after_enter_plan_mode_success() -> None:
    pending_calls = [("call-1", _tool_part(Constants.ToolNames.ENTER_PLAN_MODE))]
    raw_results = [{"role": "tool", "content": "ok"}]

    assert _should_restart_after_mode_switch(pending_calls, raw_results) is True


def test_restart_after_exit_plan_mode_success() -> None:
    pending_calls = [("call-1", _tool_part(Constants.ToolNames.EXIT_PLAN_MODE))]
    raw_results = [{"role": "tool", "content": "ok"}]

    assert _should_restart_after_mode_switch(pending_calls, raw_results) is True


def test_no_restart_when_mode_switch_tool_fails() -> None:
    pending_calls = [("call-1", _tool_part(Constants.ToolNames.ENTER_PLAN_MODE))]
    raw_results = [RuntimeError("permission denied")]

    assert _should_restart_after_mode_switch(pending_calls, raw_results) is False


def test_no_restart_for_regular_tools() -> None:
    pending_calls = [("call-1", _tool_part(Constants.ToolNames.READ))]
    raw_results = [{"role": "tool", "content": "ok"}]

    assert _should_restart_after_mode_switch(pending_calls, raw_results) is False
