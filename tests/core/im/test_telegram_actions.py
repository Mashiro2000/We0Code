from __future__ import annotations

import pytest
from pydantic import SecretStr

from we0_agent.core.im.config import TelegramIMConfig
from we0_agent.core.im.telegram_actions import TelegramBotApiClient, TelegramNativeControl
from we0_agent.core.im.telegram_native import TelegramStickerStore


def _config(**overrides) -> TelegramIMConfig:
    return TelegramIMConfig(
        bot_token=SecretStr("123:abc"),
        download_attachments=False,
        **overrides,
    )


@pytest.mark.asyncio
async def test_bot_api_client_react_calls_set_message_reaction() -> None:
    client = TelegramBotApiClient(_config())
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    client._call = _fake_call  # type: ignore[method-assign]

    await client.react(chat_id="-1001886218691", message_id="396599", emoji="👌")

    assert calls == [
        (
            "setMessageReaction",
            {
                "chat_id": -1001886218691,
                "message_id": 396599,
                "reaction": [{"type": "emoji", "emoji": "👌"}],
                "is_big": False,
            },
        )
    ]


@pytest.mark.asyncio
async def test_bot_api_client_send_sticker_calls_send_sticker() -> None:
    client = TelegramBotApiClient(_config())
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    client._call = _fake_call  # type: ignore[method-assign]

    await client.send_sticker(
        chat_id="100",
        sticker_file_id="sticker-1",
        thread_id="9",
        reply_to_message_id="321",
    )

    assert calls == [
        (
            "sendSticker",
            {
                "chat_id": 100,
                "sticker": "sticker-1",
                "message_thread_id": 9,
                "reply_to_message_id": 321,
            },
        )
    ]


@pytest.mark.asyncio
async def test_bot_api_client_pin_chat_message_calls_pin_chat_message() -> None:
    client = TelegramBotApiClient(_config())
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    client._call = _fake_call  # type: ignore[method-assign]

    await client.pin_chat_message(
        chat_id="-1001886218691",
        message_id="396599",
        disable_notification=True,
    )

    assert calls == [
        (
            "pinChatMessage",
            {
                "chat_id": -1001886218691,
                "message_id": 396599,
                "disable_notification": True,
            },
        )
    ]


@pytest.mark.asyncio
async def test_bot_api_client_unpin_chat_message_calls_unpin_chat_message() -> None:
    client = TelegramBotApiClient(_config())
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    client._call = _fake_call  # type: ignore[method-assign]

    await client.unpin_chat_message(chat_id="-1001886218691", message_id="396599")

    assert calls == [
        (
            "unpinChatMessage",
            {
                "chat_id": -1001886218691,
                "message_id": 396599,
            },
        )
    ]


@pytest.mark.asyncio
async def test_bot_api_client_leave_chat_calls_leave_chat() -> None:
    client = TelegramBotApiClient(_config())
    calls: list[tuple[str, dict]] = []

    async def _fake_call(method: str, payload: dict | None = None):
        calls.append((method, payload or {}))
        return True

    client._call = _fake_call  # type: ignore[method-assign]

    await client.leave_chat(chat_id="-1001886218691")

    assert calls == [
        (
            "leaveChat",
            {
                "chat_id": -1001886218691,
            },
        )
    ]


@pytest.mark.asyncio
async def test_native_control_find_stickers_returns_cached_matches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(TelegramStickerStore, "_PATH", tmp_path / "stickers.json")
    await TelegramStickerStore.remember_raw_update({
        "message": {
            "message_id": 1,
            "sticker": {
                "file_id": "sticker-1",
                "emoji": "😂",
                "set_name": "funny-pack",
            },
        }
    })

    matches = await TelegramNativeControl.find_stickers("😂")

    assert len(matches) == 1
    assert matches[0].file_id == "sticker-1"
    assert matches[0].set_name == "funny-pack"
