import json
import subprocess
from pathlib import Path

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.helper.loop_helper import PromptInput, record_tool_batch_patch
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    Part,
    PatchPart,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.revert import SessionRevert, _collect_revert_target
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.snapshot.snapshot import Snapshot
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.schema import SessionRow


@pytest.fixture(autouse=True)
def _isolate_settings_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()


def _user(message_id: str) -> MessageWithParts:
    return MessageWithParts(
        info=UserMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreated(created=1),
            agent="main",
            model=MessageModel(provider_id="p", model_id="m"),
        ),
        parts=[
            TextPart(
                id=f"{message_id}-text",
                message_id=message_id,
                session_id="s1",
                text=f"user-{message_id}",
            )
        ],
    )


def _assistant(message_id: str, parent_id: str, *, patches: list[str] | None = None) -> MessageWithParts:
    parts: list[Part] = [
        TextPart(
            id=f"{message_id}-text",
            message_id=message_id,
            session_id="s1",
            text=f"assistant-{message_id}",
        )
    ]
    for idx, file in enumerate(patches or []):
        parts.append(
            PatchPart(
                id=f"{message_id}-patch-{idx}",
                message_id=message_id,
                session_id="s1",
                hash=f"hash-{message_id}",
                files=[file],
            )
        )

    return MessageWithParts(
        info=AssistantMessage(
            id=message_id,
            session_id="s1",
            time=TimeCreatedCompleted(created=2, completed=3),
            parent_id=parent_id,
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd="/tmp", root="/tmp"),
        ),
        parts=parts,
    )


def test_session_from_row_parses_revert_and_summary() -> None:
    row = SessionRow(
        id="s1",
        project_id="p1",
        parent_id=None,
        slug="slug",
        directory="/tmp",
        title="title",
        version="1.0.0",
        revert=json.dumps({"message_id": "m2", "snapshot": "snap-1"}),
        summary_additions=5,
        summary_deletions=2,
        summary_files=1,
        summary_diffs=json.dumps([{"file": "a.py", "additions": 5, "deletions": 2}]),
        time_created=1,
        time_updated=2,
    )

    info = Session.from_row(row)

    assert info.revert is not None
    assert info.revert.message_id == "m2"
    assert info.revert.mode == "both"
    assert info.revert.snapshot == "snap-1"
    assert info.summary is not None
    assert info.summary.additions == 5
    assert info.summary.diffs == [{"file": "a.py", "additions": 5, "deletions": 2}]
    assert info.permission is None


def test_collect_revert_target_uses_last_user_and_collects_later_patches() -> None:
    messages = [
        _user("u1"),
        _assistant("a1", "u1"),
        _user("u2"),
        _assistant("a2", "u2"),
        _assistant("a3", "u2", patches=["foo.py", "bar.py"]),
    ]

    revert, patches = _collect_revert_target(messages, message_id="a2")

    assert revert is not None
    assert revert.message_id == "u2"
    assert revert.part_id is None
    assert [patch.hash for patch in patches] == ["hash-a3", "hash-a3"]
    assert [patch.files for patch in patches] == [["foo.py"], ["bar.py"]]


def test_previous_and_next_user_message_follow_revert_boundary() -> None:
    messages = [
        _user("u1"),
        _assistant("a1", "u1"),
        _user("u2"),
        _assistant("a2", "u2"),
        _user("u3"),
    ]

    previous = SessionRevert.previous_user_message(messages, before_message_id="u3")
    next_msg = SessionRevert.next_user_message(messages, after_message_id="u2")

    assert previous is not None
    assert previous.info.id == "u2"
    assert next_msg is not None
    assert next_msg.info.id == "u3"


@pytest.mark.asyncio
async def test_revert_cleanup_trims_later_context_before_next_prompt() -> None:
    async def _run() -> None:
        row = await Session.create()
        session_id = row.id
        model = MessageModel(provider_id="p", model_id="m")

        async def _send(text: str) -> str:
            await SessionPrompt.prompt(
                PromptInput(
                    session_id=session_id,
                    model=model,
                    no_reply=True,
                    parts=[
                        TextPart(
                            id="",
                            message_id="",
                            session_id="",
                            text=text,
                        )
                    ],
                )
            )
            messages = await Session.stream_messages(session_id)
            return messages[-1].info.id

        m1 = await _send("你好啊")
        m2 = await _send("你是什么模型")
        m3 = await _send("你能做什么")

        reverted = await SessionRevert.revert(session_id=session_id, message_id=m2)
        assert reverted is not None
        assert reverted.revert is not None
        assert reverted.revert.message_id == m2

        preserved_before_cleanup = await Session.stream_messages(session_id)
        assert [item.info.id for item in preserved_before_cleanup] == [m1, m2, m3]

        m4 = await _send("你刚才看到的消息是什么呢")

        final_messages = await Session.stream_messages(session_id)
        assert [item.info.id for item in final_messages] == [m1, m4]
        assert [
            next(
                part.text
                for part in item.parts
                if isinstance(part, TextPart) and not part.synthetic
            )
            for item in final_messages
        ] == ["你好啊", "你刚才看到的消息是什么呢"]

        session_row = await Session.get(session_id)
        assert session_row is not None
        session_info = Session.from_row(session_row)
        assert session_info.revert is None

    await Instance.provide(".", _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_revert_conversation_mode_keeps_files_unchanged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True, text=True)

    target = repo / "hello.txt"
    target.write_text("world\n")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True, text=True)

    async def _run() -> None:
        row = await Session.create()
        session_id = row.id
        model = MessageModel(provider_id="p", model_id="m")

        await SessionPrompt.prompt(
            PromptInput(
                session_id=session_id,
                model=model,
                no_reply=True,
                parts=[
                    TextPart(
                        id="",
                        message_id="",
                        session_id="",
                        text="请把 hello.txt 追加一行",
                    )
                ],
            )
        )
        messages = await Session.stream_messages(session_id)
        user_message = messages[-1].info
        user_message_id = user_message.id
        created = getattr(user_message.time, "created", 0) + 1

        assistant = AssistantMessage(
            id="a-conversation-tool",
            session_id=session_id,
            time=TimeCreatedCompleted(created=created, completed=created + 1),
            parent_id=user_message_id,
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd=str(repo), root=str(repo)),
        )
        await Session.update_message(assistant)
        await Session.update_part(TextPart(
            id="a-conversation-tool-text",
            message_id=assistant.id,
            session_id=session_id,
            text="已追加，hello.txt 当前内容：world\\nWe0",
        ))

        snapshot = await Snapshot.track()
        target.write_text("world\nWe0\n")
        await record_tool_batch_patch(
            session_id=session_id,
            message_id=assistant.id,
            snapshot=snapshot,
        )

        reverted = await SessionRevert.revert(
            session_id=session_id,
            message_id=user_message_id,
            mode="conversation",
        )

        assert reverted is not None
        assert reverted.revert is not None
        assert reverted.revert.mode == "conversation"
        assert reverted.revert.snapshot is None
        assert target.read_text() == "world\nWe0\n"

        restored = await SessionRevert.unrevert(session_id=session_id)
        assert restored is not None
        assert restored.revert is None
        assert target.read_text() == "world\nWe0\n"

    await Instance.provide(str(repo), _run, init=storage_db.init)


@pytest.mark.asyncio
async def test_revert_restores_files_changed_by_tool_batch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True, text=True)

    target = repo / "hello.txt"
    target.write_text("world\n")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True, text=True)

    async def _run() -> None:
        row = await Session.create()
        session_id = row.id
        model = MessageModel(provider_id="p", model_id="m")

        await SessionPrompt.prompt(
            PromptInput(
                session_id=session_id,
                model=model,
                no_reply=True,
                parts=[
                    TextPart(
                        id="",
                        message_id="",
                        session_id="",
                        text="请把 hello.txt 追加一行",
                    )
                ],
            )
        )
        messages = await Session.stream_messages(session_id)
        user_message = messages[-1].info
        user_message_id = user_message.id
        created = getattr(user_message.time, "created", 0) + 1

        assistant = AssistantMessage(
            id="a-tool",
            session_id=session_id,
            time=TimeCreatedCompleted(created=created, completed=created + 1),
            parent_id=user_message_id,
            model_id="m",
            provider_id="p",
            agent="main",
            path=MessagePath(cwd=str(repo), root=str(repo)),
        )
        await Session.update_message(assistant)
        await Session.update_part(TextPart(
            id="a-tool-text",
            message_id=assistant.id,
            session_id=session_id,
            text="已追加，hello.txt 当前内容：world\\nWe0",
        ))

        snapshot = await Snapshot.track()
        target.write_text("world\nWe0\n")
        await record_tool_batch_patch(
            session_id=session_id,
            message_id=assistant.id,
            snapshot=snapshot,
        )

        parts = await Session.parts(assistant.id)
        assert any(isinstance(part, PatchPart) and part.files == [str(target)] for part in parts)
        assert target.read_text() == "world\nWe0\n"

        reverted = await SessionRevert.revert(
            session_id=session_id,
            message_id=user_message_id,
            mode="both",
        )

        assert reverted is not None
        assert reverted.revert is not None
        assert reverted.revert.mode == "both"
        assert target.read_text() == "world\n"

    await Instance.provide(str(repo), _run, init=storage_db.init)
