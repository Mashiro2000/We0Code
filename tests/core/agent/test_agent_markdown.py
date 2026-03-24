from __future__ import annotations

from pathlib import Path

import pytest

from we0_agent.acp.modes import list_session_modes
from we0_agent.common.constants.constants import Constants
from we0_agent.core.agent.agent import Agent
from we0_agent.core.project.instance import Instance


@pytest.mark.asyncio
async def test_markdown_agent_project_override_beats_global(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    project_agent = project_root / ".we0claw" / "agents" / "review"
    global_agent = global_root / "agents" / "review"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    global_agent.mkdir(parents=True)
    (global_agent / "security.md").write_text(
        "\n".join([
            "---",
            "description: Global review agent",
            "mode: subagent",
            "model: openai/gpt-5",
            "---",
            "",
            "Global prompt",
        ]),
        encoding="utf-8",
    )

    project_agent.mkdir(parents=True)
    (project_root / "src").mkdir(parents=True, exist_ok=True)
    (project_agent / "security.md").write_text(
        "\n".join([
            "---",
            "description: Project review agent",
            "temperature: 0.4",
            "---",
            "",
            "Project prompt",
        ]),
        encoding="utf-8",
    )

    async def _run() -> None:
        agent = await Agent.get("review/security")
        assert agent is not None
        assert agent.description == "Project review agent"
        assert agent.mode == "subagent"
        assert agent.prompt == "Project prompt"
        assert agent.temperature == 0.4
        assert agent.model is not None
        assert agent.model.provider_id == "openai"
        assert agent.model.model_id == "gpt-5"

    await Instance.provide(str(project_root / "src"), _run)


@pytest.mark.asyncio
async def test_markdown_agent_defaults_to_all_and_appears_in_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    agent_dir = project_root / ".we0claw" / "agents"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    agent_dir.mkdir(parents=True)
    (agent_dir / "reviewer.md").write_text(
        "\n".join([
            "---",
            "description: Workspace reviewer",
            "---",
            "",
            "Review the workspace changes carefully.",
        ]),
        encoding="utf-8",
    )

    async def _run() -> None:
        agent = await Agent.get("reviewer")
        assert agent is not None
        assert agent.mode == "all"
        modes = await list_session_modes()
        assert any(mode.id == "reviewer" for mode in modes)

    await Instance.provide(str(project_root), _run)


@pytest.mark.asyncio
async def test_markdown_agent_can_disable_builtin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    agent_dir = project_root / ".we0claw" / "agents"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    agent_dir.mkdir(parents=True)
    (agent_dir / "explore.md").write_text(
        "\n".join([
            "---",
            "disable: true",
            "---",
        ]),
        encoding="utf-8",
    )

    async def _run() -> None:
        assert await Agent.get("explore") is None
        names = [item.name for item in await Agent.list()]
        assert "explore" not in names

    await Instance.provide(str(project_root), _run)


@pytest.mark.asyncio
async def test_markdown_agent_merges_tools_and_permission_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    agent_dir = project_root / ".we0claw" / "agents"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    agent_dir.mkdir(parents=True)
    (agent_dir / "worker.md").write_text(
        "\n".join([
            "---",
            "tools:",
            "  bash: true",
            "  patch: false",
            "permission:",
            "  task: allow",
            "  edit:",
            "    src/*: ask",
            "---",
            "",
            "Use tools carefully.",
        ]),
        encoding="utf-8",
    )

    async def _run() -> None:
        agent = await Agent.get("worker")
        assert agent is not None
        assert agent.permission is not None
        rules = {(rule.permission, rule.pattern): rule.action for rule in agent.permission}
        assert rules[("bash", "*")] == "allow"
        assert rules[("edit", "*")] == "deny"
        assert rules[("task", "*")] == "allow"
        assert rules[("edit", "src/*")] == "ask"

    await Instance.provide(str(project_root), _run)


@pytest.mark.asyncio
async def test_markdown_agent_ignores_readme_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    agent_dir = project_root / ".we0claw" / "agents"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    agent_dir.mkdir(parents=True)
    (agent_dir / "README.md").write_text("# docs\n", encoding="utf-8")

    async def _run() -> None:
        assert await Agent.get("README") is None
        names = [item.name for item in await Agent.list()]
        assert "README" not in names

    await Instance.provide(str(project_root), _run)


@pytest.mark.asyncio
async def test_markdown_agent_collects_unknown_metadata_into_options_and_filters_session_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_root = tmp_path / ".we0claw-global"
    project_root = tmp_path / "repo"
    agent_dir = project_root / ".we0claw" / "agents"

    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(global_root))

    agent_dir.mkdir(parents=True)
    (agent_dir / "analyst.md").write_text(
        "\n".join([
            "---",
            "description: Workspace analyst",
            "theme: calm",
            "handoff:",
            "  enabled: true",
            "---",
            "",
            "Analyze the current workspace carefully.",
        ]),
        encoding="utf-8",
    )

    async def _run() -> None:
        agent = await Agent.get("analyst")
        assert agent is not None
        assert agent.options["theme"] == "calm"
        assert agent.options["handoff"] == {"enabled": True}

        mode_agents = await Agent.list_session_mode_agents()
        mode_names = {item.name for item in mode_agents}
        assert "analyst" in mode_names
        assert "general" not in mode_names
        assert "compaction" not in mode_names

    await Instance.provide(str(project_root), _run)
