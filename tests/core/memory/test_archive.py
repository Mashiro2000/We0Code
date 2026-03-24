from pathlib import Path

import pytest

from we0_agent.common.constants.constants import AgentMode
from we0_agent.core.memory.archive import ThreadArchiveService
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import MessageModel, TextPart, TimeCreated, UserMessage
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db


@pytest.mark.asyncio
async def test_archive_and_grep_threads(tmp_path: Path) -> None:
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()

    async def _run() -> None:
        session = await Session.create(title="Memory Archive Test")
        message = UserMessage(
            id="msg-user-1",
            session_id=session.id,
            time=TimeCreated(created=1000.0),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5"),
            mode=AgentMode.IM,
        )
        part = TextPart(
            id="part-text-1",
            session_id=session.id,
            message_id=message.id,
            text="We discussed the React migration plan.",
        )

        await Session.update_message(message)
        await Session.update_part(part)

        archived = await ThreadArchiveService.archive_all()
        matches = await ThreadArchiveService.grep("React migration", limit=5)

        assert archived == 1
        assert len(matches) == 1
        assert "React migration plan" in matches[0].line
        assert matches[0].path.endswith(".md")

    await Instance.provide(project_dir.as_posix(), _run, init=storage_db.init)
