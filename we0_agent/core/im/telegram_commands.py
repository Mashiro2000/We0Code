from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.models import IMAction, IMInboundMessage, IMRoute
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.user_profile_storage import UserProfileStorage
from we0_agent.ui.tasks_panel import build_task_snapshot

if TYPE_CHECKING:
    from we0_agent.core.im.service import IMService


class TelegramCommandSpec(BaseModel):
    """User-facing Telegram command metadata."""

    name: str
    description: str
    aliases: list[str] = Field(default_factory=list)
    visibility: Literal["public", "admin"] = "public"
    menu_visible: bool = True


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
    is_admin: bool = False
    project_dir: str | None = None
    session_id: str | None = None


class BaseTelegramCommand(ABC):
    """Base class for one Telegram slash command."""

    spec: TelegramCommandSpec

    def matches(self, name: str) -> bool:
        lowered = name.strip().lower()
        return lowered == self.spec.name or lowered in self.spec.aliases

    @property
    def is_admin_only(self) -> bool:
        return self.spec.visibility == "admin"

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

    def specs(self, *, include_admin: bool = True, menu_only: bool = False) -> list[TelegramCommandSpec]:
        specs: list[TelegramCommandSpec] = []
        for command in self._commands:
            if not include_admin and command.is_admin_only:
                continue
            if menu_only and not command.spec.menu_visible:
                continue
            specs.append(command.spec)
        return specs

    def menu_specs(self) -> list[TelegramCommandSpec]:
        return self.specs(include_admin=False, menu_only=True)

    def help_text(self, *, is_admin: bool = False) -> str:
        return self._help_text(is_admin=is_admin)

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

        is_admin = await self._is_admin_request(channel, message)
        command = self._find(invocation.name)
        if command is None:
            return TelegramCommandResult(
                text=f"Unknown Telegram command `/{invocation.name}`.\n\n{self._help_text(is_admin=is_admin)}",
            )
        if command.is_admin_only and not is_admin:
            return TelegramCommandResult(text=self._admin_only_text())

        return await command.run(TelegramCommandContext(
            service=service,
            channel=channel,
            message=message,
            command=invocation,
            is_admin=is_admin,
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

    def _help_text(self, *, is_admin: bool) -> str:
        lines = ["Available Telegram commands:"]
        for spec in self.specs(include_admin=False):
            lines.append(f"- `/{spec.name}`: {spec.description}")
        if is_admin:
            lines.append("")
            lines.append("Admin commands:")
            for spec in self.specs(include_admin=True):
                if spec.visibility == "admin":
                    lines.append(f"- `/{spec.name}`: {spec.description}")
        return "\n".join(lines)

    async def _is_admin_request(self, channel: BaseIMChannel, message: IMInboundMessage) -> bool:
        sender_id = (message.sender_id or "").strip()
        if not sender_id:
            return False
        return sender_id in await self._resolve_admin_user_ids(channel)

    async def _resolve_admin_user_ids(self, channel: BaseIMChannel) -> set[str]:
        admin_ids = set(self._configured_admin_user_ids(channel))
        admin_ids.update(await self._owner_telegram_ids())
        return admin_ids

    @staticmethod
    def _configured_admin_user_ids(channel: BaseIMChannel) -> set[str]:
        config = getattr(channel, "config", None)
        allowed_user_ids = getattr(config, "allowed_user_ids", [])
        return {str(item).strip() for item in allowed_user_ids if str(item).strip()}

    @staticmethod
    async def _owner_telegram_ids() -> set[str]:
        telegram_id = (await UserProfileStorage.read()).frontmatter.get("telegram_id", "").strip()
        return {telegram_id} if telegram_id else set()

    @staticmethod
    def _admin_only_text() -> str:
        return (
            "That command is reserved for my owner/admin. "
            "For normal chats, just talk to me naturally."
        )


class _StartTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="start",
        description="Show how to chat with me here.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        processor = ctx.service.telegram_commands
        lines = [
            "You can just talk to me naturally here.",
            "Use `/new` any time you want a fresh session without reusing the current chat thread.",
            "",
            processor.help_text(is_admin=ctx.is_admin),
        ]
        return TelegramCommandResult(text="\n".join(lines).strip())


class _HelpTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="help",
        description="Show available chat commands.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text=ctx.service.telegram_commands.help_text(is_admin=ctx.is_admin))


class _StopTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="stop",
        description="Stop the current reply or generation.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        if not ctx.service.can_control_route(route, ctx.message, is_admin=ctx.is_admin):
            return TelegramCommandResult(
                text="Only the person who started this group interaction, or my owner/admin, can stop it.",
                route=route,
            )

        stopped = await ctx.service.cancel_session(
            project_dir=route.project_dir,
            session_id=route.session_id,
        )
        text = (
            "Stopped the current generation."
            if stopped
            else "Nothing is currently running in this chat."
        )
        return TelegramCommandResult(text=text, route=route)


class _PingTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="ping",
        description="Check whether the bot is alive.",
        visibility="admin",
        menu_visible=False,
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text="pong")


class _SessionTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="session",
        description="Show the current project and session binding.",
        aliases=["status"],
        visibility="admin",
        menu_visible=False,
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
        description="Show or update the current chat session model.",
        visibility="admin",
        menu_visible=False,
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
            current_model = await self._current_session_model(
                project_dir=route.project_dir,
                session_id=route.session_id,
            )
            actions = [
                IMAction(
                    id=f"model:{model.provider_id}/{model.id}",
                    label=f"{model.provider_id}/{model.id}",
                    value=f"/model {model.provider_id}/{model.id}",
                    style=(
                        "primary"
                        if model.provider_id == current_model.provider_id and model.id == current_model.model_id
                        else "default"
                    ),
                )
                for model in model_card_manager.get_all_models(kind="chat")
                if model.provider_id
            ]
            return TelegramCommandResult(
                text=(
                    "Current project model:\n"
                    f"- model: `{current_model.provider_id}/{current_model.model_id}`\n"
                    f"- session: `{route.session_id}`\n"
                    f"- project: `{route.project_dir}`\n\n"
                    "Tap a model below to switch this project."
                ),
                actions=actions,
                route=route,
            )

        try:
            provider_id, model_id = model_card_manager.resolve_model_ids(
                selector,
                kind="chat",
                project_root=route.project_dir,
            )
        except KeyError as exc:
            return TelegramCommandResult(
                text=(
                    f"Unknown model selector `{selector}`.\n"
                    f"Reason: {exc}\n\n"
                    "Use `/model` to open the picker, or `/model provider/model` to switch the project directly."
                ),
                route=route,
            )

        await self._set_session_model(
            project_dir=route.project_dir,
            session_id=route.session_id,
            model=MessageModel(provider_id=provider_id, model_id=model_id),
        )
        return TelegramCommandResult(
            text=(
                "Updated current project model.\n"
                f"- model: `{provider_id}/{model_id}`\n"
                f"- session: `{route.session_id}`\n"
                f"- project: `{route.project_dir}`\n"
            ),
            route=route,
        )

    @staticmethod
    async def _current_session_model(
            *,
            project_dir: str,
            session_id: str,
    ) -> MessageModel:
        async def _run() -> MessageModel:
            await storage_db.init()
            try:
                return await Session.get_last_model(session_id)
            except Exception:
                return MessageModel(
                    provider_id=model_card_manager.default_provider_for_project(project_dir),
                    model_id=model_card_manager.default_model_for_project(project_dir),
                )

        return await Instance.provide(project_dir, _run, init=instance_bootstrap)

    @staticmethod
    async def _set_session_model(
            *,
            project_dir: str,
            session_id: str,
            model: MessageModel,
    ) -> None:
        async def _run() -> None:
            await storage_db.init()
            await Session.set_model(session_id, model)

        await Instance.provide(project_dir, _run, init=instance_bootstrap)


class _TasksTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="tasks",
        description="Show current background shell and agent tasks.",
        visibility="admin",
        menu_visible=False,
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
        description="Start a fresh session for this chat.",
        aliases=["reset"],
        visibility="public",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        if _is_group_telegram_message(ctx.message) and not ctx.is_admin:
            return TelegramCommandResult(
                text=(
                    "Starting a fresh session for a group chat is reserved for my owner/admin. "
                    "In private chat, `/new` is always available."
                )
            )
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
        _StopTelegramCommand(),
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


def _is_group_telegram_message(message: IMInboundMessage) -> bool:
    chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
    return chat_type in {"group", "supergroup"}
