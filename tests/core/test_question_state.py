import asyncio
from types import SimpleNamespace

import pytest

from we0_agent.common.domain.entities.question import QuestionInfo, QuestionOption
from we0_agent.common.exceptions.exceptions import QuestionRejectedError
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.project.instance import Instance
from we0_agent.core.question.question import Question
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db


def _question() -> QuestionInfo:
    return QuestionInfo(
        header="Mode",
        question="Continue?",
        options=[
            QuestionOption(label="Yes", description="Continue"),
            QuestionOption(label="No", description="Stop"),
        ],
    )


@pytest.mark.asyncio
async def test_question_pending_is_isolated_per_instance(tmp_path) -> None:
    project_a = str(tmp_path / "a")
    project_b = str(tmp_path / "b")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def _ask_in_a() -> None:
        task = asyncio.create_task(Question.ask("session-a", [_question()]))
        await asyncio.sleep(0)
        pending = Question.list_pending()
        assert len(pending) == 1
        ready.set_result(pending[0].id)
        with pytest.raises(QuestionRejectedError):
            await task

    owner = asyncio.create_task(Instance.provide(project_a, _ask_in_a))
    request_id = await ready

    async def _check_in_b() -> None:
        assert Question.list_pending() == []

    await Instance.provide(project_b, _check_in_b)
    await Instance.provide(project_a, lambda: Question.reject(request_id))
    await owner


@pytest.mark.asyncio
async def test_question_from_subagent_of_teammate_routes_to_lead_scope(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    lead_id: dict[str, str] = {}
    project_root = tmp_path / "repo"
    project_root.mkdir()
    monkeypatch.setattr(storage_db, "_db_path", lambda: str(tmp_path / "question-runtime.db"))

    async def _run() -> None:
        lead = await Session.create(title="lead")
        worker = await Session.create(parent_id=lead.id, title="worker")
        subagent = await Session.create(parent_id=worker.id, title="subagent")
        lead_id["value"] = lead.id

        async def _fake_publish(event: str, payload: object) -> None:
            if event == BusEvents.QuestionAsked:
                captured["payload"] = payload
                await Question.reject(getattr(payload, "id"))

        monkeypatch.setattr(Bus, "publish", _fake_publish)
        monkeypatch.setattr(
            "we0_agent.core.team.teammate_manager.teammate_manager.get_teammate",
            lambda session_id: (
                SimpleNamespace(lead_session_id=lead.id)
                if session_id == worker.id
                else None
            ),
        )

        with pytest.raises(QuestionRejectedError):
            await Question.ask(subagent.id, [_question()])

    await Instance.provide(project_root.as_posix(), _run, init=storage_db.init)

    payload = captured["payload"]
    assert getattr(payload, "session_id") == lead_id["value"]
