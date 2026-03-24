import pytest

from we0_agent.core.im.runtime import We0AgentIMRuntime


@pytest.mark.asyncio
async def test_reply_permission_runs_inside_project_context(monkeypatch) -> None:
    calls: list[tuple[str, str, str | None]] = []

    async def _fake_reply(request_id: str, reply: str, note: str | None) -> None:
        calls.append((request_id, reply, note))

    async def _fake_provide(project_dir: str, fn, init=None):
        assert project_dir == "/tmp/project"
        return await fn()

    monkeypatch.setattr("we0_agent.core.im.runtime.PermissionNext.reply", _fake_reply)
    monkeypatch.setattr("we0_agent.core.im.runtime.Instance.provide", _fake_provide)

    runtime = We0AgentIMRuntime()
    await runtime.reply_permission("permission-1", "once", None, "/tmp/project")

    assert calls == [("permission-1", "once", None)]


@pytest.mark.asyncio
async def test_reply_question_runs_inside_project_context(monkeypatch) -> None:
    calls: list[tuple[str, list[list[str]]]] = []

    async def _fake_reply(request_id: str, answers: list[list[str]]) -> None:
        calls.append((request_id, answers))

    async def _fake_provide(project_dir: str, fn, init=None):
        assert project_dir == "/tmp/project"
        return await fn()

    monkeypatch.setattr("we0_agent.core.im.runtime.Question.reply", _fake_reply)
    monkeypatch.setattr("we0_agent.core.im.runtime.Instance.provide", _fake_provide)

    runtime = We0AgentIMRuntime()
    await runtime.reply_question("question-1", [["yes"]], "/tmp/project")

    assert calls == [("question-1", [["yes"]])]


@pytest.mark.asyncio
async def test_reject_question_runs_inside_project_context(monkeypatch) -> None:
    calls: list[str] = []

    async def _fake_reject(request_id: str) -> None:
        calls.append(request_id)

    async def _fake_provide(project_dir: str, fn, init=None):
        assert project_dir == "/tmp/project"
        return await fn()

    monkeypatch.setattr("we0_agent.core.im.runtime.Question.reject", _fake_reject)
    monkeypatch.setattr("we0_agent.core.im.runtime.Instance.provide", _fake_provide)

    runtime = We0AgentIMRuntime()
    await runtime.reject_question("question-1", "/tmp/project")

    assert calls == ["question-1"]
