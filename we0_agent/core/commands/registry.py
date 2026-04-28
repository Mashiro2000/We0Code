from __future__ import annotations

import asyncio
import os
import re
import shlex
from pathlib import Path
from typing import Iterable, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.session.message import MessageModel
from we0_agent.core.utils.markdown_frontmatter import (
    MarkdownFrontmatterDocument,
    MarkdownFrontmatterParser,
)

CommandSurface = Literal["tui", "shell", "acp"]

_PLACEHOLDER_RE = re.compile(r"\$(\d+)")
_SHELL_RE = re.compile(r"!`([^`]+)`")
_SKIP_MARKDOWN_FILES = {"README.md", "readme.md"}


class CommandPresentation(BaseModel):
    description: str
    hint: str | None = None
    visible: bool = True


class CommandSpec(BaseModel):
    name: str
    kind: Literal["builtin", "markdown"]
    surfaces: frozenset[CommandSurface]
    description: str = ""
    hint: str | None = None
    aliases: tuple[str, ...] = ()
    presentation_overrides: dict[CommandSurface, CommandPresentation] = Field(default_factory=dict)
    template: str | None = None
    agent: str | None = None
    model: str | None = None
    subtask: bool | None = None
    source_path: str | None = None

    def presentation_for(self, surface: CommandSurface) -> CommandPresentation:
        return self.presentation_overrides.get(
            surface,
            CommandPresentation(description=self.description, hint=self.hint),
        )

    def description_for(self, surface: CommandSurface) -> str:
        return self.presentation_for(surface).description

    def hint_for(self, surface: CommandSurface) -> str | None:
        return self.presentation_for(surface).hint

    def visible_for(self, surface: CommandSurface) -> bool:
        return self.presentation_for(surface).visible

    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


class CommandMarkdownMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = ""
    agent: str | None = None
    model: str | None = None
    subtask: bool | None = None


class SlashCommandInvocation(BaseModel):
    name: str
    arguments: str = ""


class CommandRegistry:
    @staticmethod
    def builtin(
            *,
            name: str,
            surfaces: Iterable[CommandSurface],
            description: str,
            hint: str | None = None,
            aliases: tuple[str, ...] = (),
            overrides: dict[CommandSurface, CommandPresentation] | None = None,
    ) -> CommandSpec:
        return CommandSpec(
            name=name,
            kind="builtin",
            surfaces=frozenset(surfaces),
            description=description,
            hint=hint,
            aliases=aliases,
            presentation_overrides=dict(overrides or {}),
        )

    @staticmethod
    def command_roots(cwd: str | Path | None) -> list[Path]:
        return list(Constants.PathConstants.layered_extension_paths("commands", cwd=cwd))

    @staticmethod
    def read_markdown_command(path: Path) -> MarkdownFrontmatterDocument:
        return MarkdownFrontmatterParser.read(path)

    @staticmethod
    def load_markdown_command(path: Path, *, command_root: Path) -> CommandSpec:
        document = CommandRegistry.read_markdown_command(path)
        metadata = CommandMarkdownMetadata.model_validate(document.metadata)
        return CommandSpec(
            name=path.relative_to(command_root).with_suffix("").as_posix(),
            kind="markdown",
            surfaces=frozenset({"tui", "acp"}),
            description=metadata.description,
            template=document.body,
            agent=metadata.agent,
            model=metadata.model,
            subtask=metadata.subtask,
            source_path=str(path),
        )

    @staticmethod
    def scan_markdown_commands(cwd: str | Path | None) -> dict[str, CommandSpec]:
        result: dict[str, CommandSpec] = {}
        for command_root in CommandRegistry.command_roots(cwd):
            if not command_root.is_dir():
                continue
            for item in sorted(command_root.rglob("*.md")):
                if item.name in _SKIP_MARKDOWN_FILES:
                    continue
                try:
                    spec = CommandRegistry.load_markdown_command(item, command_root=command_root)
                    result[spec.name] = spec
                except Exception as exc:
                    logger.warning("Failed to load markdown command from {}: {}", item, exc)
        return result

    @staticmethod
    def build_invocation_map(commands: Iterable[CommandSpec]) -> dict[str, CommandSpec]:
        mapping: dict[str, CommandSpec] = {}
        for command in commands:
            for name in command.names():
                mapping[name] = command
        return mapping

    @staticmethod
    def list_for_surface(
            *,
            surface: CommandSurface,
            cwd: str | Path | None = None,
    ) -> list[CommandSpec]:
        commands: dict[str, CommandSpec] = {}
        order: list[str] = []
        for command in _BUILTIN_COMMANDS:
            if surface in command.surfaces and command.visible_for(surface):
                commands[command.name] = command
                order.append(command.name)
        for name, command in sorted(CommandRegistry.scan_markdown_commands(cwd).items(), key=lambda item: item[0]):
            if surface in command.surfaces and command.visible_for(surface):
                commands[name] = command
                if name not in order:
                    order.append(name)
        return [commands[name] for name in order if name in commands]

    @staticmethod
    def resolve_for_surface(
            name: str,
            *,
            surface: CommandSurface,
            cwd: str | Path | None = None,
    ) -> CommandSpec | None:
        normalized = (name or "").strip().removeprefix("/")
        if not normalized:
            return None
        return CommandRegistry.build_invocation_map(
            CommandRegistry.list_for_surface(surface=surface, cwd=cwd)
        ).get(normalized)


class SlashCommandParser:
    @staticmethod
    def looks_like_path_input(text: str, known_command_names: set[str]) -> bool:
        stripped = text.strip()
        if not stripped.startswith("/"):
            return False

        token = stripped.split(None, 1)[0]
        if len(token) <= 1:
            return False

        name = token[1:]
        if name in known_command_names:
            return False

        if token.startswith("/."):
            return True

        try:
            if Path(token).exists():
                return True
        except OSError:
            return False

        return "." in name

    @staticmethod
    def parse(
            text: str,
            *,
            known_command_names: Iterable[str] | None = None,
    ) -> SlashCommandInvocation | None:
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None

        rest = stripped[1:]
        parts = rest.split(None, 1)
        if not parts or not parts[0]:
            return None

        known = {
            name.strip().removeprefix("/")
            for name in known_command_names or ()
            if name.strip()
        }
        if SlashCommandParser.looks_like_path_input(stripped, known):
            return None

        return SlashCommandInvocation(
            name=parts[0],
            arguments=parts[1] if len(parts) > 1 else "",
        )


class ModelReferenceParser:
    @staticmethod
    def parse(raw: str | None) -> MessageModel | None:
        value = (raw or "").strip()
        if not value or "/" not in value:
            return None

        provider_id, model_id = value.split("/", 1)
        provider_id = provider_id.strip()
        model_id = model_id.strip()
        if not provider_id or not model_id:
            return None
        return MessageModel(provider_id=provider_id, model_id=model_id)


class CommandTemplateRenderer:
    @staticmethod
    def split_arguments(raw_arguments: str) -> list[str]:
        stripped = raw_arguments.strip()
        if not stripped:
            return []
        try:
            return shlex.split(stripped)
        except ValueError:
            return stripped.split()

    @staticmethod
    async def shell_output(command: str, *, cwd: str | Path | None) -> str:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=os.fspath(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        chunks = [
            stdout.decode(errors="replace").rstrip(),
            stderr.decode(errors="replace").rstrip(),
        ]
        return "\n".join(chunk for chunk in chunks if chunk).strip()

    @staticmethod
    def render_placeholders(template: str, *, args: list[str], arguments: str) -> str:
        placeholders = _PLACEHOLDER_RE.findall(template)
        last_position = max((int(item) for item in placeholders), default=0)

        def _replace_placeholder(match: re.Match[str]) -> str:
            position = int(match.group(1))
            index = position - 1
            if index >= len(args):
                return ""
            if position == last_position:
                return " ".join(args[index:])
            return args[index]

        rendered = _PLACEHOLDER_RE.sub(_replace_placeholder, template)
        uses_arguments_placeholder = "$ARGUMENTS" in template
        rendered = rendered.replace("$ARGUMENTS", arguments)
        if not placeholders and not uses_arguments_placeholder and arguments.strip():
            rendered = f"{rendered}\n\n{arguments.strip()}".strip()
        return rendered

    @staticmethod
    async def render_shell_substitutions(
            rendered: str,
            *,
            cwd: str | Path | None,
    ) -> str:
        shell_matches = list(_SHELL_RE.finditer(rendered))
        if not shell_matches:
            return rendered

        outputs = [
            await CommandTemplateRenderer.shell_output(match.group(1), cwd=cwd)
            for match in shell_matches
        ]
        output_iter = iter(outputs)
        return _SHELL_RE.sub(lambda _match: next(output_iter), rendered)

    @staticmethod
    async def render(
            command: CommandSpec,
            arguments: str,
            *,
            cwd: str | Path | None = None,
    ) -> str:
        template = (command.template or "").strip()
        rendered = CommandTemplateRenderer.render_placeholders(
            template,
            args=CommandTemplateRenderer.split_arguments(arguments),
            arguments=arguments,
        )
        rendered = await CommandTemplateRenderer.render_shell_substitutions(
            rendered,
            cwd=cwd,
        )
        return rendered.strip()


_BUILTIN_COMMANDS: tuple[CommandSpec, ...] = (
    CommandRegistry.builtin(
        name="compact",
        surfaces=("tui", "shell", "acp"),
        description="Compact the current session context.",
        overrides={
            "tui": CommandPresentation(description="Compact current session context now"),
            "shell": CommandPresentation(description="Compact current session context now"),
            "acp": CommandPresentation(
                description="Compact the current session context.",
                hint="[focus]",
            ),
        },
    ),
    CommandRegistry.builtin(
        name="exit",
        surfaces=("tui", "shell"),
        description="Exit the application.",
        aliases=("quit",),
    ),
    CommandRegistry.builtin(
        name="help",
        surfaces=("tui", "shell", "acp"),
        description="Show available commands.",
        aliases=("h", "?"),
        overrides={
            "tui": CommandPresentation(description="Show help information"),
            "shell": CommandPresentation(description="Show help information"),
            "acp": CommandPresentation(description="Show ACP command help."),
        },
    ),
    CommandRegistry.builtin(
        name="mode",
        surfaces=("acp",),
        description="Show or switch the current ACP mode.",
        hint="[mode-id]",
    ),
    CommandRegistry.builtin(
        name="model",
        surfaces=("tui", "shell", "acp"),
        description="Show or switch the current model.",
        overrides={
            "tui": CommandPresentation(description="Open model selector"),
            "shell": CommandPresentation(description="Open model selector"),
            "acp": CommandPresentation(
                description="Show or switch the current ACP model.",
                hint="[model-id]",
            ),
        },
    ),
    CommandRegistry.builtin(
        name="new",
        surfaces=("tui", "shell"),
        description="Start a new session.",
    ),
    CommandRegistry.builtin(
        name="rename",
        surfaces=("tui", "shell"),
        description="Rename the current session.",
        hint="[name]",
    ),
    CommandRegistry.builtin(
        name="resume",
        surfaces=("tui", "shell"),
        description="Resume a previous session.",
    ),
    CommandRegistry.builtin(
        name="rewind",
        surfaces=("tui",),
        description="Open rewind panel.",
    ),
    CommandRegistry.builtin(
        name="tasks",
        surfaces=("tui", "shell"),
        description="Show background tasks.",
    ),
    CommandRegistry.builtin(
        name="mcp",
        surfaces=("tui",),
        description="Manage MCP servers.",
        hint="[enable|disable [server-name]]",
    ),
    CommandRegistry.builtin(
        name="provider",
        surfaces=("tui",),
        description="Manage providers.",
        hint="[fetch|add|remove|clear|enable|disable|create|delete|set ...]",
    ),
    CommandRegistry.builtin(
        name="theme",
        surfaces=("tui",),
        description="Change the TUI theme.",
    ),
    CommandRegistry.builtin(
        name="thinking",
        surfaces=("acp",),
        description="Show or switch thinking mode.",
        hint="[on|off]",
    ),
    CommandRegistry.builtin(
        name="permission-mode",
        surfaces=("acp",),
        description="Show or switch ACP permission handling.",
        hint="[ask|allow_once|bypass|reject]",
    ),
    CommandRegistry.builtin(
        name="reasoning-visibility",
        surfaces=("acp",),
        description="Show or switch ACP reasoning visibility.",
        hint="[show|hide]",
    ),
    CommandRegistry.builtin(
        name="usage-updates",
        surfaces=("acp",),
        description="Show or switch ACP usage update streaming.",
        hint="[on|off]",
    ),
    CommandRegistry.builtin(
        name="init",
        surfaces=("tui", "shell", "acp"),
        description="Initialize the project and generate AGENTS.md guidance.",
        hint="[additional context]",
    ),
    CommandRegistry.builtin(
        name="todos",
        surfaces=("acp",),
        description="Show the todo list for the current session.",
    ),
    CommandRegistry.builtin(
        name="btw",
        surfaces=("tui",),
        description="Ask a quick side question using current conversation context.",
    ),
    CommandRegistry.builtin(
        name="config",
        surfaces=("tui",),
        description="Open config panel.",
    ),
    CommandRegistry.builtin(
        name="status",
        surfaces=("tui",),
        description="Open status panel.",
    ),
)
