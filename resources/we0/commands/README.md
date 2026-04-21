# Commands

Global commands live in `~/.we0claw/commands/**/*.md`.
Project commands live in `<project>/.we0claw/commands/**/*.md`.
Project-level entries override global ones with the same name.

Supported frontmatter:

```yaml
description: Review a component
agent: build
model: openai/gpt-5
subtask: false
```

The markdown body is the prompt template.

Supported placeholders:

- `$ARGUMENTS` for the raw argument string
- `$1`, `$2`, ... for positional arguments
- The last positional placeholder swallows the remaining arguments
- ``!`command` `` to inject shell output

Example:

```md
---
description: Review a component
agent: build
model: openai/gpt-5
---

Review `$1` in `$2`.
Focus on correctness, regressions, and missing tests.
```

Saved as `review/component.md`, this becomes `/review/component`.
