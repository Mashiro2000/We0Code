from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from we0_agent.core.background.agent_manager import AgentProgress, BackgroundAgentInfo
from we0_agent.core.background.shell_manager import KillShellResult, ShellInfo
from we0_agent.ui.tasks.store import TaskStore
from we0_agent.ui.tasks_panel import TaskPanel, TaskPanelController


_Fragment = tuple[str, str] | tuple[str, str, object]


def _plain_formatted_text(fragments: Sequence[_Fragment]) -> str:
    return "".join(fragment[1] for fragment in fragments)


class _FakeShellManager:
    def __init__(self, shells: list[ShellInfo]) -> None:
        self._shells = shells
        self.killed: list[str] = []

    def list_shells(self) -> list[ShellInfo]:
        return list(self._shells)

    async def kill_shell(self, shell_id: str) -> KillShellResult:
        self.killed.append(shell_id)
        return KillShellResult(success=True, message=f"Shell {shell_id} terminated")


class _FakeAgent:
    def __init__(self, status: str = "running") -> None:
        self.status = status


class _FakeAgentManager:
    def __init__(self, agents: list[BackgroundAgentInfo]) -> None:
        self._agents = agents
        self.cancelled: list[str] = []

    def list_agents(self) -> list[BackgroundAgentInfo]:
        return list(self._agents)

    def get(self, agent_id: str) -> _FakeAgent | None:
        for agent in self._agents:
            if agent.id == agent_id:
                return _FakeAgent(status=agent.status)
        return None

    async def cancel(self, agent_id: str) -> bool:
        self.cancelled.append(agent_id)
        return True


def test_task_panel_renders_list_with_combined_counts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shell_output = tmp_path / "shell.output"
    shell_output.write_text("hello\nworld\n", encoding="utf-8")

    shell_manager = _FakeShellManager([
        ShellInfo(
            id="shell-completed",
            command="echo done",
            status="completed",
            duration=12.0,
            exit_code=0,
            output_file=str(shell_output),
            description="completed shell description",
        ),
        ShellInfo(
            id="shell-running",
            command="sleep 10",
            status="running",
            duration=3.0,
            exit_code=None,
            output_file=str(shell_output),
            description="running shell description",
        ),
    ])
    agent_manager = _FakeAgentManager([
        BackgroundAgentInfo(
            id="agent-running",
            session_id="a1",
            parent_session_id="p1",
            agent_type="general-purpose",
            description="Inspect codebase",
            output_file="",
            status="running",
            progress=AgentProgress(tool_use_count=2, token_count=1450),
        )
    ])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()

    plain = _plain_formatted_text(panel.render(width=120))

    assert "Background tasks" in plain
    assert "1 active shell · 1 active agent" in plain
    assert "Bashes (2)" in plain
    assert "Local agents (1)" in plain
    assert "❯ sleep 10 (running)" in plain
    assert "running shell description" not in plain


def test_task_panel_renders_shell_only_list_without_group_heading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shell_output = tmp_path / "shell.output"
    shell_output.write_text("hello\nworld\n", encoding="utf-8")

    shell_manager = _FakeShellManager([
        ShellInfo(
            id="shell-running",
            command="for i in $(seq 1 50); do echo $i; sleep 1; done",
            status="running",
            duration=35.0,
            exit_code=None,
            output_file=str(shell_output),
            description="",
        )
    ])
    agent_manager = _FakeAgentManager([])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()

    plain = _plain_formatted_text(panel.render(width=90))

    assert "1 active shell" in plain
    assert "Bashes (1)" not in plain
    assert "❯ for i in $(seq 1 50); do echo $i; sleep 1; done (running)" in plain


def test_task_panel_reports_active_tasks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shell_output = tmp_path / "shell.output"
    shell_output.write_text("tick\n", encoding="utf-8")

    shell_manager = _FakeShellManager([
        ShellInfo(
            id="shell-running",
            command="sleep 10",
            status="running",
            duration=1.0,
            exit_code=None,
            output_file=str(shell_output),
            description="",
        )
    ])
    agent_manager = _FakeAgentManager([])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    panel = TaskPanel(TaskPanelController(), notify=lambda _message: None)

    assert panel.has_active_tasks() is True


def test_task_panel_renders_agent_detail_from_output_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_file = tmp_path / "agent.output"
    output_file.write_text(
        "\n".join([
            '{"type":"message","data":{"id":"u1","role":"user"}}',
            '{"type":"part","data":{"type":"text","message_id":"u1","text":"Analyze the repo\\n\\nFocus on tests"}}',
            '{"type":"part","data":{"type":"tool","tool":"ToolSearch","state":{"status":"completed","title":"ToolSearch"}}}',
            '{"type":"part","data":{"type":"tool","tool":"Read","state":{"status":"running","title":"Read(src/app.py)"}}}',
        ]),
        encoding="utf-8",
    )

    shell_manager = _FakeShellManager([])
    agent_manager = _FakeAgentManager([
        BackgroundAgentInfo(
            id="agent-running",
            session_id="a1",
            parent_session_id="p1",
            agent_type="general-purpose",
            description="Inspect codebase",
            output_file=str(output_file),
            status="running",
            progress=AgentProgress(tool_use_count=2, token_count=14_500),
        )
    ])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()
    panel.open_detail()

    plain = _plain_formatted_text(panel.render(width=120))

    assert "general-purpose" in plain
    assert "14.5k tokens · 2 tools" in plain
    assert "Progress" in plain
    assert "│ ToolSearch" in plain
    assert "│ › Read(src/app.py)" in plain
    assert "Prompt" in plain
    assert "│ Analyze the repo" in plain
    assert "│ Focus on tests" in plain
    assert "│ Analyze the repo\n  │\n  │ Focus on tests" in plain
    assert "← to go back" in plain


def test_task_store_prunes_old_output_caches(tmp_path: Path) -> None:
    store = TaskStore(
        shells_provider=lambda: [],
        agents_provider=lambda: [],
        max_cached_files=2,
    )
    first = tmp_path / "first.output"
    second = tmp_path / "second.output"
    third = tmp_path / "third.output"
    first.write_text("one\n", encoding="utf-8")
    second.write_text("two\n", encoding="utf-8")
    third.write_text("three\n", encoding="utf-8")

    store.read_shell_output(str(first))
    store.read_shell_output(str(second))
    store.read_shell_output(str(third))

    assert len(store._file_cache) == 2
    assert list(store._file_cache.keys()) == [str(second), str(third)]


def test_task_panel_collapses_tool_progress_to_latest_state_per_tool(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_file = tmp_path / "agent.output"
    output_file.write_text(
        "\n".join([
            '{"type":"message","data":{"id":"u1","role":"user"}}',
            '{"type":"part","data":{"type":"text","message_id":"u1","text":"Run the bash loop"}}',
            (
                '{"type":"part","data":{"id":"tp1","call_id":"call1","type":"tool","tool":"ToolSearch",'
                '"state":{"status":"running","title":"Tool search: select:Bash","input":{},"time":{"start":1}}}}'
            ),
            (
                '{"type":"part","data":{"id":"tp1","call_id":"call1","type":"tool","tool":"ToolSearch",'
                '"state":{"status":"completed","title":"Tool search: select:Bash","input":{},"output":"","metadata":{},'
                '"time":{"start":1,"end":2}}}}'
            ),
            (
                '{"type":"part","data":{"id":"tp2","call_id":"call2","type":"tool","tool":"Bash",'
                '"state":{"status":"running","title":"Bash(for i in $(seq 0 49); do echo \\"Agent1: $i\\"; sleep 1; done)",'
                '"input":{},"time":{"start":3}}}}'
            ),
        ]),
        encoding="utf-8",
    )

    shell_manager = _FakeShellManager([])
    agent_manager = _FakeAgentManager([
        BackgroundAgentInfo(
            id="agent-running",
            session_id="a1",
            parent_session_id="p1",
            agent_type="general",
            description="Agent 1: 循环打印0-49并sleep",
            output_file=str(output_file),
            status="running",
            progress=AgentProgress(tool_use_count=2, token_count=0),
        )
    ])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()
    panel.open_detail()

    plain = _plain_formatted_text(panel.render(width=140))

    assert plain.count("Tool search: select:Bash") == 1
    assert "│ Tool search: select:Bash" in plain
    assert "│ › Bash(for i in $(seq 0 49); do echo \"Agent1: $i\"; sleep 1; done)" in plain
    assert "0 tokens · 2 tools" in plain


def test_task_panel_agent_detail_counts_reasoning_and_cache_tokens_from_output_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_file = tmp_path / "agent.output"
    output_file.write_text(
        "\n".join([
            '{"type":"message","data":{"id":"u1","role":"user"}}',
            '{"type":"part","data":{"type":"text","message_id":"u1","text":"Analyze usage"}}',
            (
                '{"type":"part","data":{"id":"tp1","call_id":"call1","type":"tool","tool":"Read",'
                '"state":{"status":"running","title":"Read(src/app.py)","input":{},"time":{"start":1}}}}'
            ),
            (
                '{"type":"part","data":{"type":"step-finish","tokens":{"input":100,"output":30,'
                '"reasoning":10,"cache":{"read":20,"write":5}}}}'
            ),
        ]),
        encoding="utf-8",
    )

    shell_manager = _FakeShellManager([])
    agent_manager = _FakeAgentManager([
        BackgroundAgentInfo(
            id="agent-running",
            session_id="a1",
            parent_session_id="p1",
            agent_type="general-purpose",
            description="Inspect codebase",
            output_file=str(output_file),
            status="running",
            progress=AgentProgress(tool_use_count=0, token_count=0),
        )
    ])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()
    panel.open_detail()

    plain = _plain_formatted_text(panel.render(width=120))

    assert "165 tokens · 1 tools" in plain
    assert "│ › Read(src/app.py)" in plain


def test_task_panel_renders_shell_detail_with_output_box(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shell_output = tmp_path / "shell.output"
    shell_output.write_text("28\n29\n30\n", encoding="utf-8")

    shell_manager = _FakeShellManager([
        ShellInfo(
            id="shell-running",
            command="for i in $(seq 1 50); do echo $i; sleep 1; done",
            status="running",
            duration=35.0,
            exit_code=None,
            output_file=str(shell_output),
            description="loop shell",
        )
    ])
    agent_manager = _FakeAgentManager([])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=lambda _message: None)
    panel.open()
    panel.open_detail()

    plain = _plain_formatted_text(panel.render(width=80))

    assert "Shell details" in plain
    assert "Command: for i in $(seq 1 50); do echo $i; sleep 1; done" in plain
    assert "╭" in plain
    assert "│ 28" in plain
    assert "Showing 3 lines" in plain
    assert "← to go back · x to stop" in plain


@pytest.mark.asyncio
async def test_task_panel_stop_actions_use_existing_managers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shell_output = tmp_path / "shell.output"
    shell_output.write_text("", encoding="utf-8")

    shell_manager = _FakeShellManager([
        ShellInfo(
            id="shell-running",
            command="sleep 10",
            status="running",
            duration=3.0,
            exit_code=None,
            output_file=str(shell_output),
        )
    ])
    agent_manager = _FakeAgentManager([
        BackgroundAgentInfo(
            id="agent-running",
            session_id="a1",
            parent_session_id="p1",
            agent_type="general-purpose",
            description="Inspect codebase",
            output_file="",
            status="running",
            progress=AgentProgress(),
        )
    ])

    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_shell_manager", lambda: shell_manager)
    monkeypatch.setattr("we0_agent.ui.tasks_panel.get_agent_manager", lambda: agent_manager)

    messages: list[str] = []
    controller = TaskPanelController()
    panel = TaskPanel(controller, notify=messages.append)
    panel.open()

    await panel.stop_selected()
    panel.move(1)
    await panel.stop_selected()
    await panel.stop_all_agents()

    assert shell_manager.killed == ["shell-running"]
    assert agent_manager.cancelled == ["agent-running", "agent-running"]
    assert messages[0] == "Shell shell-running terminated"
    assert "Agent agent-running cancelled" in messages[1]
    assert "Cancelled 1 running agent(s)" in messages[2]
