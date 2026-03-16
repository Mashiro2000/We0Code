from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.models import IMAction, IMInboundMessage, IMRoute
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.ui.tasks_panel import build_task_snapshot

if TYPE_CHECKING:
    from we0_agent.core.im.service import IMService


class TelegramCommandSpec(BaseModel):
    """User-facing Telegram command metadata."""

    name: str
    description: str
    aliases: list[str] = Field(default_factory=list)


class TelegramCommandInvocation(BaseModel):
    """Parsed Telegram slash command."""

    name: str
    args: str = ""
    raw: str = ""


class TelegramCommandResult(BaseModel):
    """Handled Telegram command result."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    text: str
    actions: list[IMAction] = Field(default_factory=list)
    route: IMRoute | None = None


@dataclass(slots=True)
class TelegramCommandContext:
    service: IMService
    channel: BaseIMChannel
    message: IMInboundMessage
    command: TelegramCommandInvocation
    project_dir: str | None = None
    session_id: str | None = None


class BaseTelegramCommand(ABC):
    """Base class for one Telegram slash command."""

    spec: TelegramCommandSpec

    def matches(self, name: str) -> bool:
        lowered = name.strip().lower()
        return lowered == self.spec.name or lowered in self.spec.aliases

    @abstractmethod
    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        """Execute one Telegram slash command."""


class TelegramCommandProcessor:
    """Telegram slash command registry and dispatcher."""

    def __init__(
        self,
        commands: Sequence[BaseTelegramCommand] | None = None,
    ) -> None:
        self._commands = list(commands or _default_commands())

    def specs(self) -> list[TelegramCommandSpec]:
        return [command.spec for command in self._commands]

    def help_text(self) -> str:
        return self._help_text()

    async def handle(
        self,
        service: IMService,
        channel: BaseIMChannel,
        message: IMInboundMessage,
        *,
        project_dir: str | None = None,
        session_id: str | None = None,
    ) -> TelegramCommandResult | None:
        invocation = self.parse(message)
        if invocation is None:
            return None

        command = self._find(invocation.name)
        if command is None:
            return TelegramCommandResult(
                text=f"Unknown Telegram command `/{invocation.name}`.\n\n{self._help_text()}",
            )

        return await command.run(TelegramCommandContext(
            service=service,
            channel=channel,
            message=message,
            command=invocation,
            project_dir=project_dir,
            session_id=session_id,
        ))

    @staticmethod
    def parse(message: IMInboundMessage) -> TelegramCommandInvocation | None:
        if message.conversation.platform != "telegram":
            return None
        name = str(message.metadata.get("telegram_command_name") or "").strip().lower()
        if not name:
            return None
        if not bool(message.metadata.get("telegram_command_targeted")):
            return None
        return TelegramCommandInvocation(
            name=name,
            args=str(message.metadata.get("telegram_command_args") or "").strip(),
            raw=str(message.metadata.get("telegram_command_raw") or message.text or ""),
        )

    def _find(self, name: str) -> BaseTelegramCommand | None:
        lowered = name.strip().lower()
        for command in self._commands:
            if command.matches(lowered):
                return command
        return None

    def _help_text(self) -> str:
        lines = ["Available Telegram commands:"]
        for spec in self.specs():
            lines.append(f"- `/{spec.name}`: {spec.description}")
        return "\n".join(lines)


class _StartTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="start",
        description="Show Telegram bot usage.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        processor = ctx.service.telegram_commands
        lines = [
            "Telegram IM is connected.",
            "",
            processor.help_text(),
        ]
        return TelegramCommandResult(text="\n".join(lines).strip())


class _HelpTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="help",
        description="Show available Telegram commands.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text=ctx.service.telegram_commands.help_text())


class _PingTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="ping",
        description="Check whether the bot is alive.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text="pong")


class _SessionTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="session",
        description="Show the current project and session binding.",
        aliases=["status"],
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        ctx.service.remember_route_target(ctx.channel, route, ctx.message)
        return TelegramCommandResult(
            text=_format_route_summary(route, created=route.created_session),
            route=route,
        )


class _ModelTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="model",
        description="Show or update the project default model.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        ctx.service.remember_route_target(ctx.channel, route, ctx.message)

        selector = ctx.command.args.strip()
        if not selector:
            provider_id = model_card_manager.default_provider
            model_id = model_card_manager.default_model
            actions = [
                IMAction(
                    id=f"model:{model.provider_id}/{model.id}",
                    label=f"{model.provider_id}/{model.id}",
                    value=f"/model {model.provider_id}/{model.id}",
                    style="primary" if model.provider_id == provider_id and model.id == model_id else "default",
                )
                for model in model_card_manager.get_all_models()
                if model.provider_id
            ]
            return TelegramCommandResult(
                text=(
                    "Project default model:\n"
                    f"- model: `{provider_id}/{model_id}`\n"
                    f"- project: `{route.project_dir}`\n\n"
                    "Tap a model below to switch the project default."
                ),
                actions=actions,
                route=route,
            )

        try:
            provider_id, model_id = model_card_manager.resolve_model_ids(selector)
        except KeyError as exc:
            return TelegramCommandResult(
                text=(
                    f"Unknown model selector `{selector}`.\n"
                    f"Reason: {exc}\n\n"
                    "Use `/model` to open the picker, or `/model provider/model` to switch directly."
                ),
                route=route,
            )

        SettingsStore.set_default_model_selection(
            provider_id,
            model_id,
            project_root=route.project_dir,
        )
        return TelegramCommandResult(
            text=(
                "Updated project default model.\n"
                f"- model: `{provider_id}/{model_id}`\n"
                f"- project: `{route.project_dir}`\n"
                "- note: existing sessions may keep their current model history; use `/new` for a fresh session."
            ),
            route=route,
        )


class _TasksTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="tasks",
        description="Show current background shell and agent tasks.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        snapshot = build_task_snapshot()
        if not snapshot.items:
            return TelegramCommandResult(text="No background tasks.")

        lines: list[str] = []
        counts: list[str] = []
        if snapshot.active_shells:
            counts.append(f"{snapshot.active_shells} shell")
        if snapshot.active_agents:
            counts.append(f"{snapshot.active_agents} agent")
        lines.append("Background tasks: " + " · ".join(counts or ["0 active tasks"]))
        for item in snapshot.items[:8]:
            lines.append(f"- [{item.kind}] {item.title} ({item.status})")
        if len(snapshot.items) > 8:
            lines.append(f"- ... {len(snapshot.items) - 8} more")
        return TelegramCommandResult(text="\n".join(lines))


class _NewTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="new",
        description="Start a new session in the current project.",
        aliases=["reset"],
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        new_route = await ctx.service.start_new_session(
            ctx.message.conversation,
            project_dir=route.project_dir,
            title=ctx.command.args or None,
        )
        ctx.service.remember_route_target(ctx.channel, new_route, ctx.message)
        return TelegramCommandResult(
            text=_format_route_summary(new_route, created=True, prefix="Started a new session."),
            route=new_route,
        )


def _default_commands() -> list[BaseTelegramCommand]:
    return [
        _StartTelegramCommand(),
        _HelpTelegramCommand(),
        _PingTelegramCommand(),
        _TasksTelegramCommand(),
        _SessionTelegramCommand(),
        _ModelTelegramCommand(),
        _NewTelegramCommand(),
    ]


def _format_route_summary(
    route: IMRoute,
    *,
    created: bool,
    prefix: str | None = None,
) -> str:
    lines: list[str] = []
    if prefix:
        lines.append(prefix)
    elif created:
        lines.append("Current session binding:")
    else:
        lines.append("Current session binding:")
    lines.extend([
        f"- session: `{route.session_id}`",
        f"- project: `{route.project_dir}`",
    ])
    return "\n".join(lines)
