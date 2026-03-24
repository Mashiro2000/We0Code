from __future__ import annotations

import pytest

from we0_agent.core.im.models import IMConversationRef, IMInboundMessage
from we0_agent.core.im.telegram_native import TelegramNativeExperience, TelegramStickerStore


@pytest.mark.asyncio
async def test_sticker_store_indexes_and_finds_sticker(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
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

    record = await TelegramStickerStore.find_first(["😂"])

    assert record is not None
    assert record.file_id == "sticker-1"
    assert record.set_name == "funny-pack"


@pytest.mark.asyncio
async def test_native_experience_plans_reaction_and_sticker(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(TelegramStickerStore, "_PATH", tmp_path / "stickers.json")
    await TelegramStickerStore.remember_raw_update({
        "message": {
            "message_id": 1,
            "sticker": {
                "file_id": "sticker-1",
                "emoji": "😂",
            },
        }
    })

    planner = TelegramNativeExperience()
    plan = await planner.plan_reply(
        inbound=IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="100"),
            sender_id="42",
            text="哈哈哈哈",
            message_id="tg-1",
        ),
        response_text="笑死我了",
    )

    assert plan.chat_action == "typing"
    assert plan.reaction_emoji == "😂"
    assert plan.sticker_file_id == "sticker-1"


@pytest.mark.asyncio
async def test_native_experience_skips_reaction_for_commands() -> None:
    planner = TelegramNativeExperience()
    plan = await planner.plan_reply(
        inbound=IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="100"),
            sender_id="42",
            text="/help",
            message_id="tg-1",
            metadata={"telegram_command_name": "help"},
        ),
        response_text="Available Telegram commands...",
    )

    assert plan.chat_action == "typing"
    assert plan.reaction_emoji is None
    assert plan.sticker_file_id is None


@pytest.mark.asyncio
async def test_native_experience_skips_sticker_in_group_chats(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(TelegramStickerStore, "_PATH", tmp_path / "stickers.json")
    await TelegramStickerStore.remember_raw_update({
        "message": {
            "message_id": 1,
            "sticker": {
                "file_id": "sticker-1",
                "emoji": "😂",
            },
        }
    })

    planner = TelegramNativeExperience()
    plan = await planner.plan_reply(
        inbound=IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="-100"),
            sender_id="42",
            text="哈哈哈",
            message_id="tg-2",
            metadata={"telegram_chat_type": "supergroup"},
        ),
        response_text="笑死",
    )

    assert plan.chat_action == "typing"
    assert plan.reaction_emoji == "😂"
    assert plan.sticker_file_id is None
