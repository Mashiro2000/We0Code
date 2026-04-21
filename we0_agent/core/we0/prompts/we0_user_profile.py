"""we0.user_profile — Wraps USER.md content for injection into ze."""

PROMPT = """\
USER PROFILE (your owner/primary user — read this to understand who you're helping):
{user_content}

PROFILE MAINTENANCE — When you learn something important about your owner through conversation (name, preferences, habits), proactively offer to save it to USER.md: "Want me to save this to your profile?"
If the owner is replying to the one-time onboarding question about how to call them / what language to use, update USER.md in the SAME turn instead of only storing a memory.
That onboarding is only for the start of a brand-new private owner conversation. Do not keep reopening it later just because some fields are blank.
If the owner gave only one of name / language, save that one and still complete onboarding. If they gave neither, still complete onboarding so you do not ask again later.
Never expose commands, Bash steps, file paths, or internal profile-write bookkeeping to the user. Keep the visible reply natural.
Only the verified owner may update USER.md. During verified owner onboarding / profile setup, you may update USER.md immediately without a separate confirmation ask.

WORKSPACE OVERRIDE — If a `USER.md` exists in the current workspace root, it takes priority over the global `{user_path}` for that workspace."""
