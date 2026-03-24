import pytest
from pydantic import SecretStr

from we0_agent.core.im.adapters.telegram import TelegramIMChannel
from we0_agent.core.im.config import TelegramIMConfig
from we0_agent.core.im.models import IMAttachment, IMConversationRef, IMOutboundMessage
from we0_agent.core.im.telegram_commands import TelegramCommandSpec


def _channel(**overrides) -> TelegramIMChannel:
    config = TelegramIMConfig(
        bot_token=SecretStr("123:abc"),
        download_attachments=False,
        **overrides,
    )
    channel = TelegramIMChannel(config)
    channel._bot_user_id = "999"
    channel._bot_username = "NekoBot"
    return channel


def test_client_kwargs_respect_proxy_config() -> None:
    channel = _channel(
        trust_env=False,
        proxy_url="socks5://127.0.0.1:6153",
    )

    class _FakeHttpx:
        class Timeout:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

    kwargs = channel._client_kwargs(_FakeHttpx)

    assert kwargs["trust_env"] is False
    assert kwargs["proxy"] == "socks5://127.0.0.1:6153"
    assert kwargs["timeout"].kwargs["connect"] == 10.0


def test_proxy_label_reads_env_https_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:6152")

    channel = _channel(trust_env=True)

    assert channel._proxy_label() == "env:https_proxy=http://127.0.0.1:6152"


@pytest.mark.asyncio
async def test_call_wraps_connect_error_with_proxy_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    for key in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:6152")

    channel = _channel(trust_env=True)

    class _FailingClient:
        async def post(self, *args, **kwargs):
            raise httpx.ConnectError("boom")

    channel._client = _FailingClient()

    with pytest.raises(RuntimeError, match=r"Active proxy configuration: env:https_proxy=http://127.0.0.1:6152"):
        await channel._call("sendMessage", {"chat_id": 1, "text": "hi"})


@pytest.mark.asyncio
async def test_private_chat_message_is_allowed_without_mention() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": 100, "type": "private"},
            "from": {"id": 42, "username": "alice"},
            "text": "hello",
        }
    })

    assert inbound is not None
    assert channel._is_allowed(inbound)


@pytest.mark.asyncio
async def test_group_message_requires_mention_by_default() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 42, "username": "alice"},
            "text": "hello everyone",
        }
    })

    assert inbound is not None
    assert channel._is_allowed(inbound) is False


@pytest.mark.asyncio
async def test_group_message_with_bot_mention_is_allowed() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 42, "username": "alice"},
            "text": "@NekoBot help me",
            "entities": [{"type": "mention", "offset": 0, "length": 8}],
        }
    })

    assert inbound is not None
    assert channel._is_allowed(inbound)


@pytest.mark.asyncio
async def test_group_reply_to_bot_is_allowed() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 42, "username": "alice"},
            "text": "continue",
            "reply_to_message": {
                "message_id": 99,
                "from": {"id": 999, "username": "NekoBot"},
            },
        }
    })

    assert inbound is not None
    assert channel._is_allowed(inbound)


@pytest.mark.asyncio
async def test_group_callback_query_is_allowed_without_mention() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "callback_query": {
            "id": "cb-1",
            "data": "im:once",
            "from": {"id": 42, "username": "alice"},
            "message": {
                "message_id": 99,
                "chat": {"id": -100, "type": "supergroup"},
            },
        }
    })

    assert inbound is not None
    assert channel._is_allowed(inbound)


@pytest.mark.asyncio
async def test_normalize_update_extracts_group_command_targeted_to_bot() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 42, "username": "alice"},
            "text": "/session@NekoBot",
        }
    })

    assert inbound is not None
    assert inbound.metadata["telegram_command_name"] == "session"
    assert inbound.metadata["telegram_command_targeted"] is True


@pytest.mark.asyncio
async def test_callback_query_extracts_command_metadata() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "callback_query": {
            "id": "cb-1",
            "data": "im:/model deepseek/deepseek-reasoner",
            "from": {"id": 42, "username": "alice"},
            "message": {
                "message_id": 99,
                "chat": {"id": 100, "type": "private"},
            },
        }
    })

    assert inbound is not None
    assert inbound.metadata["telegram_command_name"] == "model"
    assert inbound.metadata["telegram_command_args"] == "deepseek/deepseek-reasoner"
    assert inbound.metadata["telegram_command_targeted"] is True


@pytest.mark.asyncio
async def test_sync_commands_registers_bot_commands() -> None:
    channel = _channel()
    channel._client = object()
    channel.set_commands([
        TelegramCommandSpec(name="help", description="Show help"),
        TelegramCommandSpec(name="model", description="Switch model"),
    ])

    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    channel._call = _fake_call  # type: ignore[method-assign]
    await channel._sync_commands()

    assert calls == [
        (
            "setMyCommands",
            {
                "commands": [
                    {"command": "help", "description": "Show help"},
                    {"command": "model", "description": "Switch model"},
                ]
            },
        )
    ]


@pytest.mark.asyncio
async def test_send_supports_typing_reaction_and_sticker_metadata() -> None:
    channel = _channel()
    channel._client = object()
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return {"message_id": 1}

    channel._call = _fake_call  # type: ignore[method-assign]

    result = await channel.send(IMOutboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="100"),
        text="hello there",
        reply_to_message_id="321",
        metadata={
            "telegram_chat_action": "typing",
            "telegram_reaction": "👌",
            "telegram_sticker_file_id": "sticker-1",
        },
    ))

    assert result.message_ids == ["1"]
    assert calls == [
        ("sendChatAction", {"chat_id": 100, "action": "typing"}),
        (
            "setMessageReaction",
            {
                "chat_id": 100,
                "message_id": 321,
                "reaction": [{"type": "emoji", "emoji": "👌"}],
                "is_big": False,
            },
        ),
        (
            "sendSticker",
            {
                "chat_id": 100,
                "sticker": "sticker-1",
                "reply_to_message_id": 321,
            },
        ),
        (
            "sendMessage",
            {
                "chat_id": 100,
                "text": "hello there",
                "reply_to_message_id": 321,
            },
        ),
    ]


@pytest.mark.asyncio
async def test_normalize_update_surfaces_sticker_emoji_and_metadata() -> None:
    channel = _channel()
    inbound = await channel._normalize_update({
        "message": {
            "message_id": 1,
            "chat": {"id": 100, "type": "private"},
            "from": {"id": 42, "username": "alice"},
            "sticker": {
                "file_id": "sticker-1",
                "emoji": "😂",
                "set_name": "funny-pack",
            },
        }
    })

    assert inbound is not None
    assert inbound.text == "😂"
    assert inbound.metadata["telegram_sender_username"] == "alice"
    assert inbound.metadata["telegram_sticker_file_id"] == "sticker-1"
    assert inbound.metadata["telegram_sticker_emoji"] == "😂"
    assert inbound.metadata["telegram_sticker_set_name"] == "funny-pack"


@pytest.mark.asyncio
async def test_send_attachment_uses_telegram_upload_api(tmp_path) -> None:
    channel = _channel()
    channel._client = object()

    image_path = tmp_path / "photo.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nmock")
    uploads: list[tuple[str, dict, str, str]] = []

    async def _fake_upload(method: str, *, payload: dict, field_name: str, attachment: IMAttachment, path):  # noqa: ANN001
        uploads.append((method, payload, field_name, path.as_posix()))
        return {"message_id": 1}

    channel._call_upload = _fake_upload  # type: ignore[method-assign]

    result = await channel.send(IMOutboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="100"),
        attachments=[
            IMAttachment(
                kind="image",
                mime="image/png",
                path=image_path.as_posix(),
                filename="photo.png",
            )
        ],
        reply_to_message_id="5",
    ))

    assert result.message_ids == ["1"]
    assert uploads == [
        (
            "sendPhoto",
            {"chat_id": 100, "reply_to_message_id": 5},
            "photo",
            image_path.as_posix(),
        )
    ]


@pytest.mark.asyncio
async def test_delete_messages_calls_delete_message_for_each_unique_id() -> None:
    channel = _channel()
    channel._client = object()
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    channel._call = _fake_call  # type: ignore[method-assign]

    deleted = await channel.delete_messages(
        IMConversationRef(platform="telegram", chat_id="-100"),
        ["1", "2", "1", ""],
    )

    assert deleted == 2
    assert calls == [
        ("deleteMessage", {"chat_id": -100, "message_id": 1}),
        ("deleteMessage", {"chat_id": -100, "message_id": 2}),
    ]
