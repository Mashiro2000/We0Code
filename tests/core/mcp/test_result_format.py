from we0_agent.core.mcp.builtins.utils.result_format import (
    build_agent_result,
    build_lsp_result,
)


def test_build_lsp_result_uses_plain_target_header_and_stable_metadata() -> None:
    output, metadata = build_lsp_result(
        operation="hover",
        target="src/app.py:12:4",
        body='{"kind":"Function"}',
        metadata={"filepath": "/tmp/src/app.py", "line": 12, "character": 4, "result_count": 1},
    )

    assert output == 'Target: src/app.py:12:4\n\n{"kind":"Function"}'
    assert metadata == {
        "detail_kind": "lsp",
        "operation": "hover",
        "target": "src/app.py:12:4",
        "filepath": "/tmp/src/app.py",
        "line": 12,
        "character": 4,
        "result_count": 1,
    }


def test_build_agent_result_foreground_keeps_task_context_and_output_file() -> None:
    output, metadata = build_agent_result(
        session_id="task-123",
        agent_type="reviewer",
        description="Inspect the diff",
        model={"provider_id": "openai", "model_id": "gpt-5"},
        background=False,
        result_text="Found one regression risk.",
        output_file="/tmp/task-123.output",
    )

    assert output == (
        "Task ID: task-123\n"
        "Status: completed\n"
        "Agent: reviewer\n"
        "Description: Inspect the diff\n\n"
        "Reuse this task ID to resume the same subagent session if needed.\n\n"
        "Found one regression risk."
    )
    assert metadata == {
        "detail_kind": "agent",
        "sessionId": "task-123",
        "agent_type": "reviewer",
        "description": "Inspect the diff",
        "model": {"provider_id": "openai", "model_id": "gpt-5"},
        "background": False,
        "output_file": "/tmp/task-123.output",
    }


def test_build_agent_result_background_keeps_taskoutput_hint() -> None:
    output, metadata = build_agent_result(
        session_id="task-456",
        agent_type="researcher",
        description="Map the repo",
        model={"provider_id": "anthropic", "model_id": "claude-sonnet"},
        background=True,
    )

    assert output == (
        "Task ID: task-456\n"
        "Status: running in background\n"
        "Agent: researcher\n"
        "Description: Map the repo\n\n"
        "Use TaskOutput with this task ID to check status and retrieve results."
    )
    assert metadata == {
        "detail_kind": "agent",
        "sessionId": "task-456",
        "agent_type": "researcher",
        "description": "Map the repo",
        "model": {"provider_id": "anthropic", "model_id": "claude-sonnet"},
        "background": True,
    }
