import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.commands import CommandRegistry, CommandSpec, CommandTemplateRenderer


@pytest.mark.asyncio
async def test_render_command_template_substitutes_positional_arguments() -> None:
    command = CommandSpec(
        name="review/component",
        kind="markdown",
        surfaces=frozenset({"tui"}),
        template="Review $1 in $2",
    )

    rendered = await CommandTemplateRenderer.render(command, 'Button src/components extra context')

    assert rendered == "Review Button in src/components extra context"


@pytest.mark.asyncio
async def test_render_command_template_appends_arguments_when_no_placeholders() -> None:
    command = CommandSpec(
        name="review",
        kind="markdown",
        surfaces=frozenset({"tui"}),
        template="Review the following changes.",
    )

    rendered = await CommandTemplateRenderer.render(command, "focus on tests")

    assert rendered == "Review the following changes.\n\nfocus on tests"


def test_list_commands_for_surface_loads_nested_project_markdown_commands(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        Constants.PathConstants,
        "We0clawDir",
        str(tmp_path / ".we0claw-global"),
    )

    command_dir = tmp_path / ".we0claw" / "commands" / "review"
    command_dir.mkdir(parents=True)
    (command_dir / "component.md").write_text(
        "\n".join([
            "---",
            "description: Review component",
            "agent: build",
            "model: openai/gpt-5",
            "---",
            "",
            "Review $1",
        ]),
        encoding="utf-8",
    )

    commands = {
        command.name: command
        for command in CommandRegistry.list_for_surface(
            surface="tui",
            cwd=tmp_path / "src" / "nested",
        )
    }

    assert "review/component" in commands
    assert commands["review/component"].description == "Review component"
    assert commands["review/component"].agent == "build"
    assert commands["review/component"].model == "openai/gpt-5"


def test_list_commands_for_surface_ignores_readme_files(
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        Constants.PathConstants,
        "We0clawDir",
        str(tmp_path / ".we0claw-global"),
    )
    command_dir = tmp_path / ".we0claw" / "commands"
    command_dir.mkdir(parents=True)
    (command_dir / "README.md").write_text("# docs\n", encoding="utf-8")

    commands = {
        command.name: command
        for command in CommandRegistry.list_for_surface(surface="tui", cwd=tmp_path)
    }

    assert "README" not in commands


def test_mcp_command_is_only_available_in_tui(tmp_path) -> None:
    tui_commands = {
        command.name
        for command in CommandRegistry.list_for_surface(surface="tui", cwd=tmp_path)
    }
    shell_commands = {
        command.name
        for command in CommandRegistry.list_for_surface(surface="shell", cwd=tmp_path)
    }

    assert "mcp" in tui_commands
    assert "mcp" not in shell_commands
