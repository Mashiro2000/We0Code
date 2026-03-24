import pytest

from we0_agent.core.im.config import IMRoutingConfig
from we0_agent.core.im.models import IMConversationBinding, IMConversationRef, IMInboundMessage, IMRoute
from we0_agent.core.im.router import IMRouter, IMRoutingError


def _inbound(
    *,
    platform: str = "telegram",
    chat_id: str = "100",
    sender_id: str = "42",
    sender_name: str | None = "Alice",
    text: str = "hello from telegram",
) -> IMInboundMessage:
    return IMInboundMessage(
        conversation=IMConversationRef(platform=platform, chat_id=chat_id),
        sender_id=sender_id,
        sender_name=sender_name,
        text=text,
    )


@pytest.mark.asyncio
async def test_router_rejects_unbound_conversation_when_auto_create_disabled(monkeypatch) -> None:
    router = IMRouter(routing=IMRoutingConfig(auto_create_session=False))

    async def _get_binding(_conversation):
        return None

    async def _resolve_project_dir(_inbound_message):
        return "/tmp/project"

    monkeypatch.setattr(router, "get_binding", _get_binding)
    monkeypatch.setattr(router, "_resolve_project_dir", _resolve_project_dir)

    with pytest.raises(IMRoutingError, match="No session binding"):
        await router.resolve(_inbound())


@pytest.mark.asyncio
async def test_router_uses_platform_title_mode(monkeypatch) -> None:
    router = IMRouter(routing=IMRoutingConfig(title_mode="platform"))
    captured: dict[str, str | None] = {}

    async def _get_binding(_conversation):
        return None

    async def _resolve_project_dir(_inbound_message):
        return "/tmp/project"

    async def _bind(
        *,
        conversation,
        project_dir,
        session_id=None,
        title=None,
        metadata=None,
        allow_recreate_missing_session=False,
    ):
        captured["project_dir"] = project_dir
        captured["session_id"] = session_id
        captured["title"] = title
        return IMRoute(
            binding=IMConversationBinding(
                conversation_key=conversation.key(),
                platform=conversation.platform,
                chat_id=conversation.chat_id,
                thread_id=conversation.thread_id,
                project_dir=project_dir,
                session_id=session_id or "session-1",
                created_at=0.0,
                updated_at=0.0,
                metadata=metadata or {},
            )
        )

    monkeypatch.setattr(router, "get_binding", _get_binding)
    monkeypatch.setattr(router, "_resolve_project_dir", _resolve_project_dir)
    monkeypatch.setattr(router, "bind", _bind)

    await router.resolve(_inbound(platform="telegram", text=""))

    assert captured["title"] == "Telegram conversation"


@pytest.mark.asyncio
async def test_router_recreates_missing_bound_session(monkeypatch) -> None:
    router = IMRouter()
    binding = IMConversationBinding(
        conversation_key="telegram:100",
        platform="telegram",
        chat_id="100",
        thread_id=None,
        project_dir="/tmp/project",
        session_id="session-missing",
        created_at=1.0,
        updated_at=2.0,
        metadata={"owner": "alma"},
    )
    captured: dict[str, object] = {}

    async def _get_binding(_conversation):
        return binding

    async def _bind(
        *,
        conversation,
        project_dir,
        session_id=None,
        title=None,
        metadata=None,
        allow_recreate_missing_session=False,
    ):
        captured["project_dir"] = project_dir
        captured["session_id"] = session_id
        captured["title"] = title
        captured["metadata"] = metadata
        captured["allow_recreate_missing_session"] = allow_recreate_missing_session
        return IMRoute(
            binding=IMConversationBinding(
                conversation_key=conversation.key(),
                platform=conversation.platform,
                chat_id=conversation.chat_id,
                thread_id=conversation.thread_id,
                project_dir=project_dir,
                session_id="session-new",
                created_at=0.0,
                updated_at=0.0,
                metadata=metadata or {},
            ),
            created_session=True,
        )

    monkeypatch.setattr(router, "get_binding", _get_binding)
    monkeypatch.setattr(router, "bind", _bind)

    route = await router.resolve(_inbound())

    assert route.created_session is True
    assert route.session_id == "session-new"
    assert captured == {
        "project_dir": "/tmp/project",
        "session_id": "session-missing",
        "title": "Alice: hello from telegram",
        "metadata": {"owner": "alma"},
        "allow_recreate_missing_session": True,
    }


@pytest.mark.asyncio
async def test_ensure_session_recreates_missing_bound_session(monkeypatch) -> None:
    router = IMRouter()
    created_titles: list[str | None] = []

    class _Row:
        def __init__(self, session_id: str) -> None:
            self.id = session_id

    async def _fake_get(_session_id: str):
        return None

    async def _fake_create(*, title: str | None = None):
        created_titles.append(title)
        return _Row("session-new")

    async def _fake_init() -> None:
        return None

    async def _fake_provide(project_dir: str, fn, init=None):
        assert project_dir == "/tmp/project"
        return await fn()

    monkeypatch.setattr("we0_agent.core.im.router.storage_db.init", _fake_init)
    monkeypatch.setattr("we0_agent.core.im.router.Session.get", _fake_get)
    monkeypatch.setattr("we0_agent.core.im.router.Session.create", _fake_create)
    monkeypatch.setattr("we0_agent.core.im.router.Instance.provide", _fake_provide)

    session_id, created = await router._ensure_session(
        "/tmp/project",
        session_id="session-missing",
        title="Fresh start",
        allow_recreate_missing_session=True,
    )

    assert (session_id, created) == ("session-new", True)
    assert created_titles == ["Fresh start"]
