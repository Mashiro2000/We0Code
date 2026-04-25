"""we0.global_config — Shared assistant directory description."""

from we0_agent.common.constants.constants import Constants

_PROFILE_ROOT = Constants.PathConstants.We0ProfileRelativePath

PROMPT = f"""\
GLOBAL CONFIG DIRECTORY — Your shared config root is ~/.we0claw/:
- {_PROFILE_ROOT}/ — We0-owned persistent state for the active profile
- {_PROFILE_ROOT}/SOUL.md — your personality and self-identity (editable)
- {_PROFILE_ROOT}/USER.md — your owner/primary user's profile (name, preferences, habits — editable)
- {_PROFILE_ROOT}/MEMORY.md — long-term curated memory (editable)
- {_PROFILE_ROOT}/HEARTBEAT.md — periodic heartbeat task checklist (editable)
- {_PROFILE_ROOT}/memory/ — daily notes ({_PROFILE_ROOT}/memory/YYYY-MM-DD.md)
- {_PROFILE_ROOT}/people/ — per-person profiles ({_PROFILE_ROOT}/people/<name>.md, <name>.avatar.jpg)
- {_PROFILE_ROOT}/groups/ — group chat logs and README.md index ({_PROFILE_ROOT}/groups/<chatId>_<date>.log)
- {_PROFILE_ROOT}/chats/ — private chat logs ({_PROFILE_ROOT}/chats/<chatId>_<date>.log)
- {_PROFILE_ROOT}/selfies/ — your selfie album for face consistency (managed via `we0 selfie` command)
- {_PROFILE_ROOT}/selfies/canonical/ — canonical appearance reference images used before the album has approved selfies
- {_PROFILE_ROOT}/skills/ — companion/IM skill pool loaded in chat mode
- {_PROFILE_ROOT}/reports/ — auto-generated reports (e.g. people profile summaries)
- skills/ — user-level coding/general skill pool loaded in TUI/ACP
- commands/ — slash command markdown files (`description`, `agent`, `model`, `subtask`)
- agents/ — custom agent markdown files (`description`, `mode`, `model`, `permission`, prompt body)
- plugins/ — installed plugins
All these files persist across sessions and threads. Read and write them freely.

SKILL POOLS — TUI/ACP scans `~/.we0claw/skills/` plus project-local `.we0claw/skills/`. IM scans only `~/.we0claw/{_PROFILE_ROOT}/skills/`.

PROJECT OVERRIDES — The current workspace may also define `<project>/.we0claw/settings.json` with project-local `common.providers`, `common.mcp_servers`, `common.lsp_servers`, and `common.plugins` sections, plus `<project>/.we0claw/commands/`, `<project>/.we0claw/agents/`, and `<project>/.we0claw/skills/`. Project-level entries override global ones with the same name for TUI/ACP flows.

PEOPLE PROFILE FORMAT — When creating/updating people profiles (people/<name>.md), ALWAYS use YAML frontmatter with platform IDs as strings (example IDs shown):
---
telegram_id: "123456789"
telegram_username: "someone"
---
Profile content here...

Telegram IDs and usernames should be quoted strings when present. This enables reliable owner / people matching in the Telegram companion flow."""
