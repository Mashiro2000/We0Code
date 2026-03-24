from rich.text import Text

from we0_agent.common.constants.constants import Constants
from we0_agent.ui.tool_result_preview import ToolResultPreviewFormatter
from we0_agent.ui import visualize as visualize_module


def test_build_preview_for_read_only_shows_line_count() -> None:
    preview = ToolResultPreviewFormatter.build_preview(
        Constants.ToolNames.READ,
        "<file>\nalpha\nbeta\n\ngamma\n</file>",
    )

    assert len(preview.lines) == 1
    assert preview.lines[0].text == "Read 3 lines"
    assert preview.lines[0].style == "grey50"
    assert preview.overflow_count == 0


def test_build_preview_for_write_shows_green_added_lines() -> None:
    preview = ToolResultPreviewFormatter.build_preview(
        Constants.ToolNames.WRITE,
        "Wrote 2 lines to /tmp/demo.txt\nfirst line\nsecond line",
    )

    assert [line.text for line in preview.lines] == [
        "Wrote 2 lines to /tmp/demo.txt",
        "+ first line",
        "+ second line",
    ]
    assert [line.style for line in preview.lines] == ["grey50", "green", "green"]


def test_build_preview_for_edit_preserves_diff_colors() -> None:
    preview = ToolResultPreviewFormatter.build_preview(
        Constants.ToolNames.EDIT,
        "--- a/demo.py\n+++ b/demo.py\n-old_value\n+new_value\n@@ section @@",
    )

    assert [line.text for line in preview.lines] == [
        "--- a/demo.py",
        "+++ b/demo.py",
        "-old_value",
        "+new_value",
    ]
    assert [line.style for line in preview.lines] == ["red", "green", "red", "green"]
    assert preview.overflow_count == 1


def test_visualize_tool_block_renders_preview_line_styles() -> None:
    block = visualize_module._ToolCallBlock(Constants.ToolNames.EDIT, "call-1")
    block.finish("--- a/demo.py\n+++ b/demo.py\n-old_value\n+new_value")

    renderable = block.compose()
    renderables = list(getattr(renderable, "renderables", ()))

    assert len(renderables) == 5
    assert isinstance(renderables[1], Text)
    assert isinstance(renderables[2], Text)
    assert isinstance(renderables[3], Text)
    assert isinstance(renderables[4], Text)
    assert renderables[1].plain == "  ⎿ --- a/demo.py"
    assert renderables[2].plain == "  ⎿ +++ b/demo.py"
    assert renderables[3].plain == "  ⎿ -old_value"
    assert renderables[4].plain == "  ⎿ +new_value"
    assert str(renderables[1].style) == "red"
    assert str(renderables[2].style) == "green"
    assert str(renderables[3].style) == "red"
    assert str(renderables[4].style) == "green"
