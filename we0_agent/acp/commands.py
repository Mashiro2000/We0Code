from __future__ import annotations

import acp
from acp.schema import (
    AvailableCommand,
    AvailableCommandInput,
    SessionModeState,
    SessionModelState,
    TextContentBlock,
)

from we0_agent.common.constants.constants import Constants
from we0_agent.core.commands import (
    CommandRegistry,
    CommandSpec,
    SlashCommandParser,
)
from we0_agent.core.session.message import CompactionPart
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from .models import PromptBlock

_INIT_PROJECT_PROMPT = (
        prompts.get(Constants.PromptKeys.SLASH_INIT_PROJECT)
        or "Initialize the project and generate AGENTS.md guidance."
)


def _acp_commands(cwd: str | None) -> list[CommandSpec]:
    return CommandRegistry.list_for_surface(surface="acp", cwd=cwd)


def build_available_commands(cwd: str | None = None) -> list[AvailableCommand]:
    commands: list[AvailableCommand] = []
    seen: set[str] = set()
    for command in _acp_commands(cwd):
        seen.add(command.name)
        command_input = None
        if hint := command.hint_for("acp"):
            command_input = AvailableCommandInput.model_validate({"hint": hint})
        commands.append(
            AvailableCommand(
                name=command.name,
                description=command.description_for("acp"),
                input=command_input,
            )
        )
    for skill in skill_scanner.skills:
        if skill.name not in seen:
            commands.append(
                AvailableCommand(
                    name=skill.name,
                    description=skill.description,
                )
            )
    return commands


def parse_command_prompt(
        prompt: list[PromptBlock],
        *,
        cwd: str | None = None,
) -> tuple[CommandSpec, str] | None:
    if len(prompt) != 1:
        return None

    block = prompt[0]
    if not isinstance(block, TextContentBlock):
        return None

    known_names: list[str] = []
    for command in _acp_commands(cwd):
        known_names.extend(command.names())
    for skill in skill_scanner.skills:
        known_names.append(skill.name)

    parsed = SlashCommandParser.parse(block.text.strip(), known_command_names=known_names)
    if parsed is None:
        return None

    command = next(
        (
            item for item in _acp_commands(cwd)
            if parsed.name in item.names()
        ),
        None,
    )
    if command is None:
        return None

    return command, parsed.arguments


def parse_skill_prompt(
        prompt: list[PromptBlock],
) -> tuple[str, str] | None:
    """Parse a /skill-name invocation. Returns (skill_name, arguments) or None."""
    if len(prompt) != 1:
        return None

    block = prompt[0]
    if not isinstance(block, TextContentBlock):
        return None

    stripped = block.text.strip()
    if not stripped.startswith("/"):
        return None

    rest = stripped[1:]
    parts = rest.split(None, 1)
    if not parts:
        return None

    name = parts[0]
    skill_card = next((s for s in skill_scanner.skills if s.name == name), None)
    if skill_card is None:
        return None

    return name, parts[1] if len(parts) > 1 else ""


def command_help_text(cwd: str | None = None) -> str:
    lines = ["Available ACP commands:"]
    seen: set[str] = set()
    for command in _acp_commands(cwd):
        seen.add(command.name)
        line = f"- /{command.name}: {command.description_for('acp')}"
        if hint := command.hint_for("acp"):
            line += f" Input: {hint}."
        if command.aliases:
            line += f" Alias: {', '.join(f'/{alias}' for alias in command.aliases)}."
        lines.append(line)
    for skill in skill_scanner.skills:
        if skill.name not in seen:
            lines.append(f"- /{skill.name}: {skill.description}")
    return "\n".join(lines)


def build_mode_summary(mode_state: SessionModeState) -> str:
    lines = [
        f"Current mode: {mode_state.current_mode_id}",
        "",
        "Available modes:",
    ]
    for mode in mode_state.available_modes:
        line = f"- {mode.id}"
        if mode.name and mode.name != mode.id:
            line += f" — {mode.name}"
        if mode.description:
            line += f": {mode.description}"
        lines.append(line)
    lines.extend([
        "",
        "Use /mode <mode-id> to switch modes.",
    ])
    return "\n".join(lines)


def build_model_summary(model_state: SessionModelState) -> str:
    lines = [
        f"Current model: {model_state.current_model_id}",
        "",
        "Available models:",
    ]
    for model in model_state.available_models:
        line = f"- {model.model_id}"
        if model.name and model.name != model.model_id:
            line += f" — {model.name}"
        if model.description:
            line += f": {model.description}"
        lines.append(line)
    lines.extend([
        "",
        "Use /model <model-id> to switch models.",
    ])
    return "\n".join(lines)


def build_thinking_summary(enabled: bool) -> str:
    state = "on" if enabled else "off"
    return "\n".join([
        f"Current thinking mode: {state}",
        "",
        "Use /thinking on to enable thinking mode.",
        "Use /thinking off to disable thinking mode.",
    ])


def build_permission_mode_summary(current_value: str) -> str:
    return "\n".join([
        f"Current permission mode: {current_value}",
        "",
        "Available values:",
        "- ask: Forward permission requests to the ACP client.",
        "- allow_once: Automatically approve each permission request once.",
        "- bypass: Automatically approve requests and persist the approval rule.",
        "- reject: Automatically reject permission requests.",
        "",
        "Use /permission-mode <value> to switch modes.",
    ])


def build_reasoning_visibility_summary(current_value: str) -> str:
    return "\n".join([
        f"Current reasoning visibility: {current_value}",
        "",
        "Available values:",
        "- show: Stream reasoning updates when the runtime emits them.",
        "- hide: Suppress reasoning updates while keeping final answers unchanged.",
        "",
        "Use /reasoning-visibility <value> to switch modes.",
    ])


def build_usage_updates_summary(current_value: str) -> str:
    return "\n".join([
        f"Current usage updates: {current_value}",
        "",
        "Available values:",
        "- on: Stream token and cost usage updates.",
        "- off: Do not stream usage updates.",
        "",
        "Use /usage-updates <value> to switch modes.",
    ])


def build_compaction_parts(args: str) -> list[CompactionPart]:
    prompt = args.strip() or None
    return [
        CompactionPart(
            id="",
            message_id="",
            session_id="",
            auto=False,
            prompt=prompt,
        )
    ]


def build_init_prompt(args: str) -> list[PromptBlock]:
    prompt = _INIT_PROJECT_PROMPT
    extra = args.strip()
    if extra:
        prompt = f"{prompt}\n\nAdditional context from the user:\n{extra}"
    return [acp.text_block(prompt)]
