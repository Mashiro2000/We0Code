# Agents

Global agents live in `~/.we0claw/agents/**/*.md`.
Project agents live in `<project>/.we0claw/agents/**/*.md`.
Project-level entries override global ones with the same name.

Supported frontmatter:

```yaml
description: Review code with a security focus
mode: subagent
model: openai/gpt-5
variant: balanced
temperature: 0.2
top_p: 0.95
hidden: false
color: "#4f46e5"
steps: 8
permission:
  bash: allow
  edit:
    src/*: ask
tools:
  patch: false
disable: false
```

Rules:

- The markdown body becomes the agent prompt.
- If `mode` is omitted, it defaults to `all`.
- `disable: true` removes a same-named built-in or inherited agent.
- `permission` uses the normal permission config shape.
- `tools` is accepted as a legacy shortcut and is translated into permissions.

Example:

```md
---
description: Review code with a security focus
mode: subagent
model: openai/gpt-5
temperature: 0.2
permission:
  bash: allow
  edit: deny
---

You are a security reviewer.
Prioritize auth, secrets, trust boundaries, injection risks, and unsafe shell usage.
Return concise findings ordered by severity.
```
