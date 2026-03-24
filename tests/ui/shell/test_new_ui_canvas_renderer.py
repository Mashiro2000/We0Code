from __future__ import annotations

from we0_agent.new_ui import (
    BoxLayoutEngine,
    BoxSlot,
    LiveOverlayKind,
    LivePageState,
    ModalKind,
    ModalPageState,
    OverlayLane,
    OverlayTicket,
    PromptPageState,
    RootBoxResolver,
    Size,
)
from we0_agent.new_ui.canvas_renderer import CanvasRenderer
from we0_agent.new_ui.surface import SurfaceAssembler, WidgetBundle
from we0_agent.new_ui.widget import ChoiceItem, CommandItem, StreamLine, WidgetFactory


def test_canvas_renderer_draws_input_and_footer_at_bottom() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState()),
        widgets=WidgetBundle(
            body=(
                WidgetFactory.stream(
                    widget_id="body",
                    title="body",
                    lines=(StreamLine(line_id="1", source="assistant", text="hello body"),),
                ),
            ),
            input=(WidgetFactory.input(widget_id="input", prompt="❯", text="draft"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="ready",
                    items=(ChoiceItem(option_id="1", label="mode"),),
                    blocking=False,
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=40, height=12))

    result = CanvasRenderer().render(tree, plan).lines
    input_row = plan.frame(BoxSlot.INPUT).rect.y + plan.frame(BoxSlot.INPUT).rect.height - 1
    footer_row = plan.frame(BoxSlot.FOOTER).rect.y + 1

    assert "hello body" in result[0]
    assert "❯ draft" in result[input_row]
    assert "ready" in result[footer_row]
    assert footer_row > input_row


def test_canvas_renderer_draws_overlay_above_input() -> None:
    lane = OverlayLane()
    lane.enqueue(
        OverlayTicket(
            overlay_id="permission-1",
            kind=LiveOverlayKind.PERMISSION,
            owner_session_id="lead",
            scope_session_id="lead",
            created_at_ms=1,
        )
    )
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_live(LivePageState(interactive=True, overlay_lane=lane.snapshot())),
        widgets=WidgetBundle(
            overlay=(
                WidgetFactory.choice(
                    widget_id="overlay",
                    title="permission",
                    question="allow this command?",
                    items=(ChoiceItem(option_id="1", label="Allow once"),),
                ),
            ),
            input=(WidgetFactory.input(widget_id="input", prompt="❯", text="queued"),),
            footer=(
                WidgetFactory.choice(
                    widget_id="footer",
                    title="footer",
                    question="status",
                    items=(ChoiceItem(option_id="1", label="busy"),),
                    blocking=False,
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=50, height=16))
    rendered = CanvasRenderer().render(tree, plan).lines

    overlay_row = next(index for index, line in enumerate(rendered) if "allow this command?" in line)
    assert not any("❯ queued" in line for line in rendered)
    assert not any("status" in line for line in rendered)
    assert overlay_row >= 0


def test_canvas_renderer_draws_modal_after_other_surfaces() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_modal(ModalPageState(kind=ModalKind.MODEL_SELECTOR)),
        widgets=WidgetBundle(
            modal=(
                WidgetFactory.command_browser(
                    widget_id="modal",
                    title="model",
                    scope_id="models",
                    items=(),
                    detail_text="gpt-5.4",
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=60, height=18))
    rendered = CanvasRenderer().render(tree, plan).text()

    assert "Model" in rendered
    assert "gpt-5.4" in rendered


def test_canvas_renderer_renders_task_detail_view_footer_and_output_box() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState(tasks_open=True)),
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="tasks-detail",
                    title="tasks",
                    scope_id="tasks",
                    items=(),
                    header_lines=(
                        "  Shell details",
                        "",
                        "  Status: running",
                        "  Runtime: 12s",
                        "  Command: pytest -q",
                        "",
                        "  Output:",
                    ),
                    detail_text="\n".join((
                        "  ╭────╮",
                        "  │ ok │",
                        "  ╰────╯",
                        "  Showing 1 lines",
                    )),
                    footer_hint="  ← to go back · x to stop",
                    view_kind="tasks_shell_detail",
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=50, height=16))

    rendered = CanvasRenderer().render(tree, plan).text()

    assert "Shell details" in rendered
    assert "╭" in rendered
    assert "← to go back" in rendered


def test_canvas_renderer_renders_grouped_task_panel_sections() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState(tasks_open=True)),
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="tasks",
                    title="tasks",
                    scope_id="tasks",
                    items=(
                        CommandItem(command_id="shell:1", label="pytest -q", status="running", section_title="    Bashes (1)", line_style="fg:#ffffff"),
                        CommandItem(command_id="agent:1", label="Review changes", status="running", section_title="    Local agents (1)", line_style="fg:#ffffff"),
                    ),
                    focused_index=1,
                    header_lines=("  Background tasks", "  2 active tasks"),
                    footer_hint="  ↑/↓ to select · Enter to view · x to stop · Esc to close",
                    view_kind="tasks_list",
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=60, height=16))

    scene = CanvasRenderer().render(tree, plan)
    rendered = scene.text()

    assert "    Bashes (1)" in rendered
    assert "    Local agents (1)" in rendered
    assert "pytest -q (running)" in rendered
    assert any(style == "fg:#ffffff" and "pytest -q (running)" in text for line in scene.formatted_lines for style, text in line)


def test_canvas_renderer_clips_mcp_panel_with_scroll_markers() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState(mcp_open=True)),
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="mcp",
                    title="mcp",
                    scope_id="mcp",
                    items=tuple(
                        CommandItem(
                            command_id=f"mcp:{index}",
                            label=f"server-{index}",
                            status="✔ connected",
                            section_title="    stdio" if index == 0 else "",
                        )
                        for index in range(20)
                    ),
                    focused_index=10,
                    header_lines=("  Manage MCP servers", "  20 servers", "", "  mcp"),
                    footer_hint="  ↑↓ to navigate · Enter to confirm · Esc to cancel",
                    view_kind="mcp_list",
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=60, height=10))

    rendered = CanvasRenderer().render(tree, plan).text()

    assert "  ↑" in rendered
    assert "  ↓" in rendered


def test_canvas_renderer_renders_footer_status_with_left_and_right_alignment() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState()),
        widgets=WidgetBundle(
            input=(WidgetFactory.input(widget_id="input", prompt="❯", text=""),),
            footer=(
                WidgetFactory.stream(
                    widget_id="footer",
                    title="footer",
                    lines=(
                        StreamLine(
                            line_id="footer:1",
                            source="system",
                            text="⏸ plan mode on (shift+tab to cycle)    0 tokens | think off",
                        ),
                    ),
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=96, height=10))

    scene = CanvasRenderer().render(tree, plan)
    footer_line = scene.lines[plan.frame(BoxSlot.FOOTER).rect.y + 1]

    assert "[ ⏸ plan mode on (shift+tab to cycle) ]" in footer_line
    assert footer_line.rstrip().endswith("0 tokens | think off")


def test_canvas_renderer_uses_scope_specific_status_colors_for_tasks_and_mcp() -> None:
    tree = SurfaceAssembler.assemble(
        RootBoxResolver.resolve_prompt(PromptPageState(tasks_open=True)),
        widgets=WidgetBundle(
            panel=(
                WidgetFactory.command_browser(
                    widget_id="tasks",
                    title="tasks",
                    scope_id="tasks",
                    items=(
                        CommandItem(command_id="shell:1", label="pytest", status="running"),
                        CommandItem(command_id="shell:2", label="lint", status="completed"),
                    ),
                    focused_index=99,
                    header_lines=("  Background tasks", "  2 active tasks"),
                ),
                WidgetFactory.command_browser(
                    widget_id="mcp",
                    title="mcp",
                    scope_id="mcp",
                    items=(
                        CommandItem(command_id="mcp:1", label="filesystem", status="✔ connected"),
                        CommandItem(command_id="mcp:2", label="docs", status="○ disabled"),
                    ),
                    focused_index=99,
                    header_lines=("  Manage MCP servers", "  2 servers"),
                ),
            ),
        ),
    )
    plan = BoxLayoutEngine().layout(tree, viewport=Size(width=72, height=18))

    scene = CanvasRenderer().render(tree, plan)
    fragments = [fragment for line in scene.formatted_lines for fragment in line]

    assert ("fg:#ffffff", "    pytest (running)") in fragments
    assert ("fg:#9ca3af", "    lint (completed)") in fragments
    assert ("fg:#34d399", "    filesystem · ✔ connected") in fragments
    assert ("fg:#9ca3af", "    docs · ○ disabled") in fragments
