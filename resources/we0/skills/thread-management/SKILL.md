---
name: thread-management
description: Manage chat threads — create, list, switch, delete, and search conversations. Use when users want to organize their chats.
allowed-tools:
  - Bash
---

# Thread Management Skill

Manage We0 chat threads via the `we0` CLI.

## Commands

```bash
# List recent threads (default 20)
we0 threads [limit]

# Show thread details
we0 thread info <thread-id>

# Create a new thread
we0 thread create <title> [--model providerId:modelName]

# Delete a thread
we0 thread delete <thread-id>

# Read thread messages
we0 thread messages <thread-id> [--limit 20]

# Switch current chat to a different thread
we0 thread switch <thread-id>

# Search across threads (via API)
curl -s "http://localhost:23001/api/threads/search?q=QUERY&limit=10"
```

## Tips

- Use `we0 threads` for a quick overview
- Use `we0 thread switch <id>` to switch the current Telegram/Discord chat to a different thread (the WE0_THREAD_ID env is automatically set)
- When creating threads for the user, give them descriptive titles
- Always confirm before deleting threads
