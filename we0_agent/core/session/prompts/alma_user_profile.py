"""alma.user_profile — Wraps USER.md content for injection into ze."""

PROMPT = """\
USER PROFILE (your owner/primary user — read this to understand who you're helping):
{user_content}

PROFILE MAINTENANCE — When you learn something important about your owner through conversation (name, preferences, habits), proactively offer to save it to USER.md: "Want me to save this to your profile?"

WORKSPACE OVERRIDE — If a `USER.md` exists in the current workspace root, it takes priority over the global `~/.we0claw/alma/USER.md` for that workspace. Only update USER.md when your owner explicitly asks."""
