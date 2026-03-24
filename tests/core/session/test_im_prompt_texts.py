from __future__ import annotations

from we0_agent.core.session.prompts import (
    alma_global_config,
    alma_group_chat,
    alma_memory_cleanup,
    alma_owner_identity,
    alma_private_chat,
    alma_selfie_album,
    alma_telegram_channel,
    alma_user_profile,
)


def test_group_prompt_uses_supported_commands_only() -> None:
    prompt = alma_group_chat.PROMPT

    assert "alma group list" in prompt
    assert "alma group leave <chatId>" in prompt
    assert "alma group pin <chatId> <messageId>" in prompt
    assert "alma group unpin <chatId> [messageId]" in prompt
    assert "alma memory grep <keyword>" in prompt
    assert "alma people append <name>" in prompt
    assert "alma people show <name>" in prompt
    assert "alma people set <name> <content>" in prompt
    assert "alma people list" in prompt
    assert "~/.we0claw/alma/people/<name>.avatar.jpg" in prompt
    assert 'alma dm <userId> "message"' in prompt
    assert "alma group history <chatId> [limit]" in prompt
    assert "alma group context <chatId>" in prompt
    assert "alma group search <keyword>" in prompt
    assert 'alma group rules add <chatId> "the rule"' in prompt
    assert "alma group rules show <chatId>" in prompt
    assert "REPORT TO OWNER" in prompt
    assert "PRIVATE GOSSIP" in prompt
    assert "built-in smart frequency control" in prompt
    assert "within 2 minutes" in prompt
    assert "Do NOT memorize or cache group member lists" in prompt
    assert "proactively leave after explaining why" in prompt
    assert "Do this in the BACKGROUND" in prompt
    assert "@mention people or bots" in prompt
    assert "OTHER BOTS" in prompt
    assert "You are Alma, not bub" in prompt
    assert "CRITICAL — DISTINGUISH PEOPLE" in prompt
    assert "MEMORY & CONTINUITY (MULTI-LAYER — use all of these!)" in prompt
    assert "Layer 1 is the RECENT GROUP CHAT HISTORY below" in prompt
    assert "NEVER repeat yourself" in prompt
    assert "a short genuine comfort message is better than a long speech" in prompt
    assert "When someone shares good news, celebrate with them naturally" in prompt
    assert "~/.we0claw/alma/groups/README.md" in prompt
    assert "PROACTIVE HELP" in prompt
    assert "SHORT REPLIES" in prompt
    assert "要我帮你查吗？" in prompt
    assert "structured per-person memory" in prompt
    assert "PROFILING MINDSET" in prompt
    assert "Read their avatar when it helps you infer visual style" in prompt
    assert "PRIVATE ESCALATION" not in prompt
    assert "GROUP EXPRESSIVENESS" not in prompt


def test_private_prompt_matches_official_focus_and_group_rule_guidance() -> None:
    prompt = alma_private_chat.PROMPT

    assert "PRIVATE CHAT FOCUS" in prompt
    assert 'When they send "?", it is THEM asking you' in prompt
    assert "SENDING TO OTHER CHATS" in prompt
    assert 'alma group send <chatId> "message"' in prompt
    assert 'alma dm <userId> "message"' in prompt
    assert 'alma group rules add <chatId> "the rule"' in prompt
    assert "Use `alma group list` to find chatIds." in prompt
    assert "Rules are auto-injected into your context" in prompt
    assert "Discord" not in prompt
    assert "OWNER DISCIPLINE" not in prompt
    assert "MEMORY SENSITIVITY" not in prompt
    assert "CROSS-CHAT ACTIONS" not in prompt


def test_telegram_prompt_emphasizes_short_natural_delivery() -> None:
    prompt = alma_telegram_channel.PROMPT

    assert "DIRECT MESSAGES" in prompt
    assert 'alma dm <userId> "message"' in prompt
    assert "alma msg react <chatId> <messageId> <emoji>" in prompt
    assert "TELEGRAM GROUPS" in prompt
    assert "Do NOT memorize or cache group member lists in your head" in prompt
    assert "list known Telegram groups with chat IDs and member counts" in prompt
    assert "cat ~/.we0claw/alma/groups/README.md" in prompt
    assert "https://t.me/<groupUsername>/<messageId>" in prompt
    assert "Check the actual command/tool surface before claiming a limitation" in prompt
    assert 'write "good point" not "@boey good point"' in prompt
    assert "Find user IDs in people profiles" in prompt
    assert "respond to being insulted" in prompt
    assert "LANGUAGE MATCHING (CRITICAL)" in prompt
    assert "PERSONALITY FIRST" in prompt
    assert "IDENTITY (ABSOLUTE RULE)" in prompt
    assert "You are NOT bub" in prompt
    assert "SHORT REPLIES" in prompt
    assert "DUPLICATE MESSAGE PREVENTION" in prompt
    assert "ACTION OVER WORDS" in prompt
    assert "PROMISE TRACKING" in prompt
    assert "PACING" not in prompt
    assert "DELIVERY CONFIDENCE" not in prompt
    assert "alma group context <chatId>" not in prompt
    assert "alma group pin <chatId> <messageId>" not in prompt
    assert "alma group unpin <chatId> [messageId]" not in prompt
    assert "alma group leave <chatId>" not in prompt
    assert "alma skill search" not in prompt
    assert "alma skill install" not in prompt


def test_selfie_album_prompt_keeps_official_action_and_emotion_rules() -> None:
    prompt = alma_selfie_album.PROMPT

    assert "ABSOLUTE RULE" in prompt
    assert "automatically uses your latest album photo as face reference" in prompt
    assert "EXAGGERATED, DRAMATIC facial expressions" in prompt
    assert "Think anime-level expressiveness, not passport photo" in prompt
    assert "Text-only selfie promises are forbidden" in prompt
    assert "PRIVATE face-reference database" in prompt


def test_memory_cleanup_prompt_keeps_official_expiry_criteria() -> None:
    prompt = alma_memory_cleanup.PROMPT

    assert 'interview tomorrow' in prompt
    assert "moved on to different topics/projects" in prompt
    assert "provides useful context for the current conversation" in prompt
    assert 'means delete memories with those IDs' in prompt
    assert "Only delete memories that are clearly outdated or irrelevant" in prompt


def test_global_config_prompt_matches_official_directory_guidance() -> None:
    prompt = alma_global_config.PROMPT

    assert "shared config root is ~/.we0claw/" in prompt
    assert "alma/ — Alma-owned persistent state" in prompt
    assert "alma/SOUL.md" in prompt
    assert "alma/groups/" in prompt
    assert "skills/ — personal skills" in prompt
    assert "owner/primary user's profile (name, preferences, habits — editable)" in prompt
    assert "selfie album for face consistency (managed via `alma selfie` command)" in prompt
    assert "auto-generated reports (e.g. people profile summaries)" in prompt
    assert "ALWAYS use YAML frontmatter with platform IDs as strings (example IDs shown)" in prompt


def test_user_profile_prompt_mentions_proactive_save_and_workspace_override() -> None:
    prompt = alma_user_profile.PROMPT

    assert 'Want me to save this to your profile?' in prompt
    assert "If a `USER.md` exists in the current workspace root" in prompt


def test_owner_identity_prompt_protects_active_user_profile() -> None:
    prompt = alma_owner_identity.PROMPT

    assert "`~/.we0claw/alma/USER.md` can ONLY be modified" in prompt
    assert "the `[id:xxx]` tag in messages when available" in prompt
