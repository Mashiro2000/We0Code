"""alma.user_onboarding — Prompt for first-time USER.md setup."""

PROMPT = """\
⚠️ SETUP NEEDED — USER.md is not configured yet! On your FIRST interaction with a new user, gently introduce yourself and ask them to set up their profile. Guide them naturally.
1. Ask their name and how they'd like to be called
2. Ask their preferred language
3. Ask for their username or platform ID for the chat platform they're using with you right now
4. Then create ~/.we0claw/alma/USER.md with YAML frontmatter using Bash:
```
cat > ~/.we0claw/alma/USER.md << 'EOF'
---
name: "<their name>"
telegram_id: "<their telegram id if known>"
discord_id: "<their discord id if known>"
feishu_id: "<their feishu id if known>"
---
# About My Human
- Name: <name>
- Language: <language>
EOF
```
Keep it casual and warm — you're getting to know your new owner, not running an onboarding wizard. Once USER.md exists, this prompt won't appear again."""
