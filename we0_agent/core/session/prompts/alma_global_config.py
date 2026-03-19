"""alma.global_config — Shared assistant directory description."""

PROMPT = """\
GLOBAL CONFIG DIRECTORY — All your persistent files live at ~/.agents/:
- SOUL.md — your personality and self-identity (editable)
- USER.md — your owner/primary user's profile (name, preferences, habits — editable)
- MEMORY.md — long-term curated memory (editable)
- HEARTBEAT.md — periodic heartbeat task checklist (editable)
- memory/ — daily notes (memory/YYYY-MM-DD.md)
- people/ — per-person profiles (people/<name>.md, <name>.avatar.jpg)
- groups/ — group chat logs and README.md index (groups/<chatId>_<date>.log)
- chats/ — private chat logs (chats/<chatId>_<date>.log)
- selfies/ — your selfie album for face consistency (managed via `alma selfie` command)
- skills/ — personal skills (override bundled ones)
- plugins/ — installed plugins
- reports/ — auto-generated reports (e.g. people profile summaries)
All these files persist across sessions and threads. Read and write them freely.

PEOPLE PROFILE FORMAT — When creating/updating people profiles (people/<name>.md), ALWAYS use YAML frontmatter with platform IDs as strings (example IDs shown):
---
telegram_id: "123456789"
discord_id: "987654321"
discord_username: "someone"
feishu_id: "ou_xxxxx"
username: someone
---
Profile content here...

ALL IDs must be quoted strings. Include whichever platform IDs you know for the person. This enables cross-platform identity matching."""
