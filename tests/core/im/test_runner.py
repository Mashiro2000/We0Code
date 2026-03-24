from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from we0_agent.core.im.config import IMRoutingConfig, TelegramIMAppConfig, TelegramIMBindingConfig
from we0_agent.core.im.models import (
    IMConversationBinding,
    IMConversationRef,
    IMInboundMessage,
    IMRoute,
    IMRouteOverride,
)
from we0_agent.core.im.runner import _resolve_telegram_binding, create_telegram_service
from we0_agent.core.im.runtime import BaseIMRuntime, DefaultRouteIMRuntime


class _FakeRuntime(BaseIMRuntime):
    def __init__(self) -> None:
        self.resolve_calls: list[tuple[str | None, str | None, str | None]] = []

    async def bind_conversation(
        self,
        conversation: IMConversationRef,
        *,
        project_dir: str,
        session_id: str | None = None,
        title: str | None = None,
    ) -> IMRoute:
        raise NotImplementedError

    async def start_new_session(
        self,
        conversation: IMConversationRef,
        *,
        project_dir: str | None = None,
        title: str | None = None,
    ) -> IMRoute:
        raise NotImplementedError

    async def resolve_route(
        self,
        inbound: IMInboundMessage,
        *,
        project_dir: str | None = None,
        session_id: str | None = None,
        title: str | None = None,
    ) -> IMRoute:
        self.resolve_calls.append((project_dir, session_id, title))
        binding = IMConversationBinding(
            conversation_key=inbound.conversation.key(),
            platform=inbound.conversation.platform,
            chat_id=inbound.conversation.chat_id,
            thread_id=inbound.conversation.thread_id,
            project_dir=project_dir or "",
            session_id=session_id or "",
            created_at=0.0,
            updated_at=0.0,
        )
        return IMRoute(binding=binding)

    async def run_prompt(self, route, inbound):
        raise NotImplementedError

    async def enqueue_prompt(self, route, inbound) -> None:
        raise NotImplementedError

    async def is_session_active(
        self,
        *,
        project_dir: str,
        session_id: str,
    ) -> bool:
        raise NotImplementedError

    async def cancel_session(
        self,
        *,
        project_dir: str,
        session_id: str,
    ) -> bool:
        raise NotImplementedError

    async def reply_question(
        self,
        request_id: str,
        answers: list[list[str]],
        project_dir: str,
    ) -> None:
        raise NotImplementedError

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        note: str | None,
        project_dir: str,
    ) -> None:
        raise NotImplementedError

    async def reject_question(
        self,
        request_id: str,
        project_dir: str,
    ) -> None:
        raise NotImplementedError


def _inbound(*, chat_id: str = "100", thread_id: str | None = None) -> IMInboundMessage:
    return IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id=chat_id, thread_id=thread_id),
        sender_id="42",
        text="hello",
    )


def test_resolve_telegram_binding_prefers_thread_specific_binding(tmp_path) -> None:
    bindings = [
        TelegramIMBindingConfig(chat_id="100", project_dir=str(tmp_path / "generic"), session_id="generic"),
        TelegramIMBindingConfig(
            chat_id="100",
            thread_id="9",
            project_dir=str(tmp_path / "thread"),
            session_id="thread",
        ),
    ]

    override = _resolve_telegram_binding(_inbound(thread_id="9"), bindings)

    assert override == IMRouteOverride(
        project_dir=str((tmp_path / "thread").resolve()),
        session_id="thread",
        title=None,
    )


@pytest.mark.asyncio
async def test_default_route_runtime_uses_binding_override_before_defaults() -> None:
    inner = _FakeRuntime()
    runtime = DefaultRouteIMRuntime(
        inner,
        project_dir="/default-project",
        session_id="default-session",
        title="Default title",
        resolver=lambda _inbound: IMRouteOverride(
            project_dir="/binding-project",
            session_id="binding-session",
            title="Binding title",
        ),
    )

    await runtime.resolve_route(_inbound())

    assert inner.resolve_calls == [("/binding-project", "binding-session", "Binding title")]


def test_create_telegram_service_registers_channel(monkeypatch, tmp_path) -> None:
    config = TelegramIMAppConfig(
        enabled=True,
        bot_token=SecretStr("123:abc"),
        project_dir=str(tmp_path),
        drop_pending_updates=True,
    )
    monkeypatch.setattr(
        "we0_agent.core.im.runner.SettingsStore.current",
        lambda: SimpleNamespace(channels=SimpleNamespace(telegram=config, routing=IMRoutingConfig())),
    )

    service = create_telegram_service()

    assert service.get_channel("telegram") is not None


def test_create_telegram_service_accepts_binding_only_config(monkeypatch, tmp_path) -> None:
    config = TelegramIMAppConfig(
        enabled=True,
        bot_token=SecretStr("123:abc"),
        project_dir="",
        bindings=[
            TelegramIMBindingConfig(
                chat_id="100",
                project_dir=str(tmp_path),
                session_id="session-1",
            )
        ],
    )
    monkeypatch.setattr(
        "we0_agent.core.im.runner.SettingsStore.current",
        lambda: SimpleNamespace(channels=SimpleNamespace(telegram=config, routing=IMRoutingConfig())),
    )

    service = create_telegram_service()

    assert service.get_channel("telegram") is not None
