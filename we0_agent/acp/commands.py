from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import acp
from acp.schema import (
    AvailableCommand,
    AvailableCommandInput,
    SessionModeState,
    SessionModelState,
    TextContentBlock,
)

from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.message import CompactionPart
from we0_agent.core.session.prompt_registry import prompts
from .models import PromptBlock


@dataclass(frozen=True, slots=True)
class ACPCommandSpec:
    name: str
    description: str
    hint: str | None = None
    aliases: tuple[str, ...] = ()
    visible: bool = True


_COMMANDS: tuple[ACPCommandSpec, ...] = (
    ACPCommandSpec(
        name="/compact",
        description="Compact the current session context.",
        hint="[focus]",
    ),
    ACPCommandSpec(
        name="/help",
        description="Show ACP command help.",
    ),
    ACPCommandSpec(
        name="/mode",
        description="Show or switch the current ACP mode.",
        hint="[mode-id]",
    ),
    ACPCommandSpec(
        name="/model",
        description="Show or switch the current ACP model.",
        hint="[model-id]",
    ),
    ACPCommandSpec(
        name="/thinking",
        description="Show or switch thinking mode.",
        hint="[on|off]",
    ),
    ACPCommandSpec(
        name="/init",
        description="Initialize the project and generate AGENT.md instructions.",
        hint="[additional context]",
    ),
    ACPCommandSpec(
        name="/todos",
        description="Show the todo list for the current session.",
    ),
)
_COMMAND_MAP = {
    alias: command
    for command in _COMMANDS
    for alias in (command.name, *command.aliases)
}
_INIT_PROJECT_PROMPT = (
        prompts.get(Constants.PromptKeys.SLASH_INIT_PROJECT)
        or "Initialize the project and generate AGENT.md instructions."
)


def build_available_commands() -> list[AvailableCommand]:
    commands: list[AvailableCommand] = []
    for command in _COMMANDS:
        if not command.visible:
            continue
        command_input = None
        if command.hint:
            command_input = AvailableCommandInput.model_validate({"hint": command.hint})
        commands.append(
            AvailableCommand(
                name=command.name.removeprefix("/"),
                description=command.description,
                input=command_input,
            )
        )
    return commands


def parse_command_prompt(prompt: list[PromptBlock]) -> tuple[ACPCommandSpec, str] | None:
    if len(prompt) != 1:
        return None

    block = prompt[0]
    if not isinstance(block, TextContentBlock):
        return None

    text = block.text.strip()
    if not text.startswith("/") or _looks_like_path_input(text):
        return None

    rest = text[1:]
    parts = rest.split(None, 1)
    if not parts:
        return None

    name = f"/{parts[0]}"
    command = _COMMAND_MAP.get(name)
    if command is None:
        return None

    return command, parts[1] if len(parts) > 1 else ""


def command_help_text() -> str:
    lines = ["Available ACP commands:"]
    for command in _COMMANDS:
        if not command.visible:
            continue
        line = f"- {command.name}: {command.description}"
        if command.hint:
            line += f" Input: {command.hint}."
        if command.aliases:
            line += f" Alias: {', '.join(command.aliases)}."
        lines.append(line)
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


def _looks_like_path_input(text: str) -> bool:
    token = text.strip().split(None, 1)[0]
    if not token.startswith("/") or len(token) <= 1:
        return False
    if "/" in token[1:] or token.startswith("/.") or "." in token[1:]:
        return True
    try:
        return Path(token).exists()
    except OSError:
        return False
