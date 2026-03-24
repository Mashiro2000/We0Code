from __future__ import annotations

from we0_agent.core.config.alma_init import AlmaConfigInitializer, ensure_alma_config


def test_ensure_alma_config_migrates_legacy_tree_without_overwriting(
    monkeypatch,
    tmp_path,
) -> None:
    we0claw_dir = tmp_path / ".we0claw"
    config_dir = we0claw_dir / "alma"
    legacy_config_dir = tmp_path / ".config" / "alma"
    templates_dir = tmp_path / "resources" / "alma"

    (config_dir / "USER.md").parent.mkdir(parents=True, exist_ok=True)
    (config_dir / "USER.md").write_text("custom user\n", encoding="utf-8")

    (legacy_config_dir / "SOUL.md").parent.mkdir(parents=True, exist_ok=True)
    (legacy_config_dir / "SOUL.md").write_text("legacy soul\n", encoding="utf-8")
    (legacy_config_dir / "people" / "alice.md").parent.mkdir(parents=True, exist_ok=True)
    (legacy_config_dir / "people" / "alice.md").write_text("# Alice\n", encoding="utf-8")
    (legacy_config_dir / "skills" / "demo" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (legacy_config_dir / "skills" / "demo" / "SKILL.md").write_text("demo skill\n", encoding="utf-8")

    for rel_path, content in {
        "SOUL.md": "template soul\n",
        "USER.md": "template user\n",
        "MEMORY.md": "template memory\n",
        "HEARTBEAT.md": "template heartbeat\n",
        "emotions/base.md": "template emotion\n",
        "skills/self-reflection/SKILL.md": "template reflection skill\n",
        "commands/README.md": "command docs\n",
        "agents/README.md": "agent docs\n",
    }.items():
        path = templates_dir / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    monkeypatch.setattr(AlmaConfigInitializer, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(
        AlmaConfigInitializer,
        "LEGACY_CONFIG_DIRS",
        (legacy_config_dir,),
    )
    monkeypatch.setattr(AlmaConfigInitializer, "TEMPLATES_DIR", templates_dir)

    ensure_alma_config()

    assert (config_dir / "SOUL.md").read_text(encoding="utf-8") == "legacy soul\n"
    assert (config_dir / "USER.md").read_text(encoding="utf-8") == "custom user\n"
    assert (config_dir / "MEMORY.md").read_text(encoding="utf-8") == "template memory\n"
    assert (config_dir / "people" / "alice.md").read_text(encoding="utf-8") == "# Alice\n"
    assert (we0claw_dir / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8") == "demo skill\n"
    assert (we0claw_dir / "skills" / "self-reflection" / "SKILL.md").read_text(encoding="utf-8") == "template reflection skill\n"
    assert (we0claw_dir / "commands" / "README.md").read_text(encoding="utf-8") == "command docs\n"
    assert (we0claw_dir / "agents" / "README.md").read_text(encoding="utf-8") == "agent docs\n"
    assert (we0claw_dir / "agents").is_dir()
    assert (we0claw_dir / "plugins").is_dir()
    assert (config_dir / "emotions" / "context").is_dir()
