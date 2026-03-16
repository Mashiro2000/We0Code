"""loop.build_switch — Injected when switching from plan mode to build mode."""

PROMPT = """\
<system-reminder>
Your operational mode has changed from plan to build.
You are no longer in read-only mode.
You are permitted to make file changes, run shell commands, and utilize your arsenal of tools as needed.
</system-reminder>"""
