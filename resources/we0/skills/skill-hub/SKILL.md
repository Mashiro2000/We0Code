---
name: skill-hub
description: Search, install, and manage We0 skills from the skills.sh ecosystem. Use when the user needs a capability We0 doesn't have yet, or when you encounter a task you can't do with current skills.
allowed-tools:
  - Bash
  - Read
  - Write
---

# Skill Hub

Discover, install, and manage skills to extend We0's capabilities.

## Search for Skills

```bash
# Search the skills.sh ecosystem
we0 skill search <query>

# Examples:
we0 skill search weather
we0 skill search email
we0 skill search calendar
```

## Install a Skill

```bash
# Install from skills.sh
we0 skill install <user/repo>

# Example:
we0 skill install openclaw/weather
```

## List Installed Skills

```bash
we0 skill list
```

## Uninstall a Skill

```bash
we0 skill uninstall <skill-name>
```

## Update Skills

```bash
we0 skill update
```

## When to Use

- User asks you to do something you can't do with current tools/skills
- You encounter a task that would benefit from a specialized skill
- User explicitly asks to install or find new capabilities
- **Be proactive**: if a task fails because you lack a capability, search for a skill before giving up

## Self-Evolution Flow

1. User asks: "Check the weather for me"
2. You don't have a weather skill → search: `we0 skill search weather`
3. Found one → install: `we0 skill install openclaw/weather`
4. Now use the new skill to complete the task
5. Next time, the skill is already available

## Create a Custom Skill

```bash
mkdir -p ~/.we0claw/skills/my-skill
cat > ~/.we0claw/skills/my-skill/SKILL.md << 'EOF'
---
name: my-skill
description: What this skill does
allowed-tools:
  - Bash
  - Read
---

# My Skill

Instructions for the AI on how to use this skill...
EOF
```

## Tips

- Skills from skills.sh are installed to `~/.we0claw/skills/` and become available from there directly
- Project-local skills can live in `.we0/skills/` within any project directory
- After installing a skill, it's available in the next conversation turn
- **Don't give up on the first failure** — search for skills, install them, and try again
