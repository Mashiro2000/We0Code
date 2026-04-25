from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.we0.im.base import BaseIMChannel
from we0_agent.core.we0.im.models import IMAction, IMInboundMessage, IMRoute
from we0_agent.core.we0.im.telegram_sessions import TelegramSessionDirectoryService
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db
from we0_agent.core.we0.storage.profile_permission_store import We0ProfilePermissionStore
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage
from we0_agent.tui.tasks_panel import build_task_snapshot

if TYPE_CHECKING:
    from we0_agent.core.we0.im.service import IMService


class TelegramCommandSpec(BaseModel):
    """User-facing Telegram command metadata."""

    name: str
    description: str
    aliases: list[str] = Field(default_factory=list)
    visibility: Literal["public", "owner"] = "public"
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
    is_owner: bool = False
    project_dir: str | None = None
    session_id: str | None = None


class BaseTelegramCommand(ABC):
    """Base class for one Telegram slash command."""

    spec: TelegramCommandSpec

    def matches(self, name: str) -> bool:
        lowered = name.strip().lower()
        return lowered == self.spec.name or lowered in self.spec.aliases

    @property
    def is_owner_only(self) -> bool:
        return self.spec.visibility == "owner"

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

    def specs(self, *, include_owner: bool = True, menu_only: bool = False) -> list[TelegramCommandSpec]:
        specs: list[TelegramCommandSpec] = []
        for command in self._commands:
            if not include_owner and command.is_owner_only:
                continue
            if menu_only and not command.spec.menu_visible:
                continue
            specs.append(command.spec)
        return specs

    def menu_specs(self) -> list[TelegramCommandSpec]:
        return self.specs(include_owner=False, menu_only=True)

    def help_text(self, *, is_owner: bool = False) -> str:
        return self._help_text(is_owner=is_owner)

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

        is_owner = await self._is_owner_request(channel, message)
        command = self._find(invocation.name)
        if command is None:
            return TelegramCommandResult(
                text=f"Unknown command: /{invocation.name}\nSend /start for help.",
            )
        if command.is_owner_only and not is_owner:
            return TelegramCommandResult(text=self._owner_only_text())
        return await command.run(TelegramCommandContext(
            service=service,
            channel=channel,
            message=message,
            command=invocation,
            is_owner=is_owner,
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

    def _help_text(self, *, is_owner: bool) -> str:
        lines = ["Available Telegram commands:"]
        for spec in self.specs(include_owner=False):
            if spec.name == "help":
                continue
            lines.append(f"- `/{spec.name}`: {spec.description}")
        if is_owner:
            lines.append("")
            lines.append("Owner commands:")
            for spec in self.specs(include_owner=True):
                if spec.visibility == "owner":
                    lines.append(f"- `/{spec.name}`: {spec.description}")
        return "\n".join(lines)

    async def _is_owner_request(self, channel: BaseIMChannel, message: IMInboundMessage) -> bool:
        del channel
        sender_id = (message.sender_id or "").strip()
        if not sender_id:
            return False
        return sender_id in await self._owner_telegram_ids()

    @staticmethod
    async def _owner_telegram_ids() -> set[str]:
        telegram_id = (await UserProfileStorage.read()).frontmatter.get("telegram_id", "").strip()
        return {telegram_id} if telegram_id else set()

    @staticmethod
    def _owner_only_text() -> str:
        return (
            "That command is reserved for my owner. "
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
            processor.help_text(is_owner=ctx.is_owner),
        ]
        return TelegramCommandResult(text="\n".join(lines).strip())


class _HelpTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="help",
        description="Show available chat commands.",
        menu_visible=False,
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text=ctx.service.telegram_commands.help_text(is_owner=ctx.is_owner))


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
        if not ctx.service.can_control_route(route, ctx.message, is_owner=ctx.is_owner):
            return TelegramCommandResult(
                text="Only the person who started this group interaction, or my owner, can stop it.",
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


class _ModelTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="model",
        description="Show the current model.",
        visibility="owner",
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
            available_models = self._available_chat_models(project_dir=route.project_dir)
            if not available_models:
                settings_path = SettingsStore.resolve_user_settings_path().as_posix()
                return TelegramCommandResult(
                    text=(
                        "No enabled chat models are available right now.\n"
                        f"Enable at least one provider/model in `{settings_path}`, then run `/model` again."
                    ),
                    route=route,
                )
            return TelegramCommandResult(
                text=self._render_model_overview(
                    current_model=current_model,
                    available_models=available_models,
                ),
                actions=self._build_model_actions(
                    current_model=current_model,
                    available_models=available_models,
                ),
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
                    "Use `/model` to view the current model, or `/model provider/model` to switch the workspace directly."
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
                "Updated current workspace model.\n"
                f"- model: `{provider_id}/{model_id}`\n"
                f"- session: `{route.session_id}`\n"
                f"- workspace: `{route.project_dir}`\n"
            ),
            route=route,
        )

    @staticmethod
    async def _current_session_model(
            *,
            project_dir: str,
            session_id: str,
    ) -> MessageModel | None:
        async def _run() -> MessageModel | None:
            await storage_db.init()
            try:
                return await Session.get_last_model(session_id)
            except Exception:
                try:
                    return MessageModel(
                        provider_id=model_card_manager.default_provider_for_project(project_dir),
                        model_id=model_card_manager.default_model_for_project(project_dir),
                    )
                except KeyError:
                    return None

        return await Instance.provide(project_dir, _run, init=instance_bootstrap)

    @staticmethod
    def _first_available_chat_model(*, project_dir: str) -> MessageModel | None:
        models = _ModelTelegramCommand._available_chat_models(project_dir=project_dir)
        if not models:
            return None
        return models[0]

    @staticmethod
    def _available_chat_models(*, project_dir: str) -> list[MessageModel]:
        try:
            cards = model_card_manager.get_all_models(kind="chat", project_root=project_dir)
        except Exception:
            return []
        models: list[MessageModel] = []
        seen: set[tuple[str, str]] = set()
        for card in cards:
            provider_id = str(card.provider_id or "").strip()
            model_id = str(card.id or "").strip()
            if not provider_id or not model_id:
                continue
            key = (provider_id, model_id)
            if key in seen:
                continue
            seen.add(key)
            models.append(MessageModel(provider_id=provider_id, model_id=model_id))
        return models

    @staticmethod
    def _render_model_overview(
            *,
            current_model: MessageModel | None,
            available_models: list[MessageModel],
    ) -> str:
        lines: list[str] = []
        if current_model is None:
            lines.append("No current model is configured for this workspace yet.")
        else:
            lines.append(f"Current model: {current_model.provider_id}/{current_model.model_id}")
        lines.extend([
            "",
            "Available chat models:",
        ])
        current_key = (
            (current_model.provider_id, current_model.model_id)
            if current_model is not None
            else None
        )
        for model in available_models:
            key = (model.provider_id, model.model_id)
            suffix = " (current)" if current_key == key else ""
            lines.append(f"- {model.provider_id}/{model.model_id}{suffix}")
        lines.extend([
            "",
            "Tap a button below to switch, or use `/model provider/model`.",
        ])
        return "\n".join(lines)

    @staticmethod
    def _build_model_actions(
            *,
            current_model: MessageModel | None,
            available_models: list[MessageModel],
    ) -> list[IMAction]:
        current_key = (
            (current_model.provider_id, current_model.model_id)
            if current_model is not None
            else None
        )
        actions: list[IMAction] = []
        for model in available_models:
            key = (model.provider_id, model.model_id)
            if key == current_key:
                continue
            selector = f"{model.provider_id}/{model.model_id}"
            actions.append(IMAction(
                id=f"model:{model.provider_id}:{model.model_id}",
                label=selector,
                value=f"/model {selector}",
                style="primary",
            ))
        return actions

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


class _PingTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="ping",
        description="Check whether the bot is alive.",
        visibility="owner",
        menu_visible=False,
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        return TelegramCommandResult(text="pong")


class _SessionTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="session",
        description="Show the current workspace and session binding.",
        visibility="owner",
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


class _TasksTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="tasks",
        description="Show current background shell and agent tasks.",
        visibility="owner",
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


class _PermissionsTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="permissions",
        description="Show or clear remembered IM approvals for this profile.",
        visibility="owner",
        menu_visible=False,
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        action = ctx.command.args.strip().lower()
        if action in {"", "list", "show"}:
            rules = await We0ProfilePermissionStore.read_rules()
            if not rules:
                return TelegramCommandResult(text="No remembered IM permissions for this profile.")

            lines = [f"Remembered IM permissions for this profile: {len(rules)}"]
            for rule in rules:
                lines.append(f"- {rule.permission} · {rule.pattern} · {rule.action}")
            lines.append("")
            lines.append("Use `/permissions clear` to forget all remembered IM approvals.")
            return TelegramCommandResult(text="\n".join(lines))

        if action == "clear":
            removed = await We0ProfilePermissionStore.clear_rules()
            if removed == 0:
                return TelegramCommandResult(text="No remembered IM permissions to clear.")
            return TelegramCommandResult(
                text=f"Cleared {removed} remembered IM permission rule(s) for this profile."
            )

        return TelegramCommandResult(
            text="Usage: /permissions [list|clear]\nUse `/permissions` to inspect remembered approvals."
        )


class _NewTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="new",
        description="Start a fresh session for this chat.",
        visibility="public",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        if _is_group_telegram_message(ctx.message) and not ctx.is_owner:
            return TelegramCommandResult(
                text=(
                    "Starting a fresh session for a group chat is reserved for my owner. "
                    "In private chat, `/new` is always available."
                )
            )
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        await TelegramSessionDirectoryService.remember_route(
            route=route,
            message=ctx.message,
        )
        new_route = await ctx.service.start_new_session(
            ctx.message.conversation,
            project_dir=route.project_dir,
            title=ctx.command.args or None,
        )
        await TelegramSessionDirectoryService.remember_route(
            route=new_route,
            message=ctx.message,
        )
        ctx.service.remember_route_target(ctx.channel, new_route, ctx.message)
        return TelegramCommandResult(
            text=_format_route_summary(new_route, created=True, prefix="Started a new session."),
            route=new_route,
        )


class _ThreadsTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="threads",
        description="List your recent Telegram chat sessions.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        if _is_group_telegram_message(ctx.message) and not ctx.is_owner:
            return TelegramCommandResult(
                text=(
                    "Listing chat sessions for a group chat is reserved for my owner. "
                    "In private chat, `/threads` is always available."
                )
            )
        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        ctx.service.remember_route_target(ctx.channel, route, ctx.message)
        views = await TelegramSessionDirectoryService.list_views(
            route=route,
            message=ctx.message,
        )
        if not views:
            return TelegramCommandResult(
                text="No conversations yet. Just send a message to start one!",
                route=route,
            )

        lines = ["📋 Your conversations:", ""]
        for index, view in enumerate(views, start=1):
            suffix = " ✅" if view.active else ""
            lines.append(f'{index}. {view.title}{suffix}')
        lines.append("")
        lines.append("Use /thread <number> to switch.")
        return TelegramCommandResult(text="\n".join(lines), route=route)


class _ThreadTelegramCommand(BaseTelegramCommand):
    spec = TelegramCommandSpec(
        name="thread",
        description="Switch to one Telegram chat session from `/threads`.",
    )

    async def run(self, ctx: TelegramCommandContext) -> TelegramCommandResult:
        if _is_group_telegram_message(ctx.message) and not ctx.is_owner:
            return TelegramCommandResult(
                text=(
                    "Switching chat sessions for a group chat is reserved for my owner. "
                    "In private chat, `/thread` is always available."
                )
            )
        raw_index = ctx.command.args.strip()
        try:
            selected_index = int(raw_index)
        except (TypeError, ValueError):
            selected_index = 0
        if selected_index < 1:
            return TelegramCommandResult(text="Usage: /thread <number>\nUse /threads to see the list.")

        route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=ctx.project_dir,
            session_id=ctx.session_id,
        )
        views = await TelegramSessionDirectoryService.list_views(
            route=route,
            message=ctx.message,
        )
        if selected_index > len(views):
            return TelegramCommandResult(
                text=f"Thread #{selected_index} not found. Use /threads to see available conversations.",
                route=route,
            )

        selected = views[selected_index - 1]
        switched_route = await ctx.service.resolve_route(
            ctx.message,
            project_dir=selected.project_dir,
            session_id=selected.session_id,
        )
        await TelegramSessionDirectoryService.remember_route(
            route=switched_route,
            message=ctx.message,
        )
        ctx.service.remember_route_target(ctx.channel, switched_route, ctx.message)
        return TelegramCommandResult(
            text=f'✅ Switched to: "{selected.title}"',
            route=switched_route,
        )


def _default_commands() -> list[BaseTelegramCommand]:
    return [
        _StartTelegramCommand(),
        _HelpTelegramCommand(),
        _NewTelegramCommand(),
        _ThreadsTelegramCommand(),
        _ThreadTelegramCommand(),
        _StopTelegramCommand(),
        _ModelTelegramCommand(),
        _PingTelegramCommand(),
        _TasksTelegramCommand(),
        _PermissionsTelegramCommand(),
        _SessionTelegramCommand(),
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
        f"- workspace: `{route.project_dir}`",
    ])
    return "\n".join(lines)


def _is_group_telegram_message(message: IMInboundMessage) -> bool:
    chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
    return chat_type in {"group", "supergroup"}
