from we0_agent.core.mcp.builtins.utils.shell_result import build_shell_result


def test_build_shell_result_promotes_status_lines_before_output() -> None:
    output, metadata = build_shell_result(
        "line-1\nline-2\n",
        transport="acp-terminal",
        timed_out=True,
        timeout_seconds=12,
        exit_code=124,
        signal="SIGKILL",
        transport_output_truncated=True,
        transport_output_byte_limit=512,
    )

    assert output == (
        "Command timed out after 12s.\n"
        "Terminal output truncated at 512 bytes.\n"
        "Terminated by signal: SIGKILL\n"
        "Exit code: 124\n\n"
        "line-1\nline-2"
    )
    assert metadata == {
        "detail_kind": "shell",
        "transport": "acp-terminal",
        "timed_out": True,
        "timeout_seconds": 12,
        "exit_code": 124,
        "signal": "SIGKILL",
        "transport_output_truncated": True,
        "transport_output_byte_limit": 512,
    }


def test_build_shell_result_keeps_machine_metadata_when_output_is_empty() -> None:
    output, metadata = build_shell_result(
        "",
        transport="local-shell",
        output_file="/tmp/bash.log",
        exit_code=0,
    )

    assert output == ""
    assert metadata == {
        "detail_kind": "shell",
        "transport": "local-shell",
        "output_file": "/tmp/bash.log",
        "exit_code": 0,
    }
