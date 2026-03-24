from we0_agent.ui.tool_labels import (
    fallback_tool_label,
    format_glob_label,
    format_grep_label,
)


def test_fallback_tool_label_prefers_bash_command_over_description() -> None:
    label = fallback_tool_label(
        "Bash",
        {
            "command": "ls -la\npwd",
            "description": "List the current directory",
        },
    )

    assert label == "ls -la"


def test_fallback_tool_label_uses_file_path_for_file_tools() -> None:
    label = fallback_tool_label(
        "Read",
        {
            "file_path": "/tmp/example/src/app.py",
        },
    )

    assert label == "/tmp/example/src/app.py"


def test_glob_and_grep_labels_include_search_scope() -> None:
    assert format_glob_label("**/*.ts", path="src") == 'pattern: "**/*.ts", path: "src"'
    assert (
        format_grep_label("TODO", path="src", include="*.py")
        == 'pattern: "TODO", path: "src", include: "*.py"'
    )
