---
name: mission-control
description: "Lightweight multi-step work orchestration using existing we0 tasks plus TaskCreate/TaskOutput. Use when work spans multiple turns, needs delegation, or needs periodic review. This is guidance only — there is no separate mission runtime."
allowed-tools:
  - Bash
  - TaskCreate
  - TaskOutput
  - Read
  - Write
---

# Mission Control Skill

We0 does **not** have a separate mission runtime. For orchestration, use the tools that already exist:
- `we0 tasks` for high-level companion/work tracking
- `TaskCreate` for delegated coding/background work
- `TaskOutput` for checking delegated work

Think of this as a **project-manager workflow**, not a new subsystem.

## When to Use

- The user gives you a complex goal with multiple steps
- Work will span multiple turns or require follow-up later
- You want a lightweight source of truth for ongoing progress
- You need to delegate one part while you continue coordinating

## Source of Truth

For this repo, the source of truth is `we0 tasks`, not `mission` objects.

```bash
we0 tasks list
we0 tasks add "Ship the new feature"
we0 tasks update <id> --steps "Research,Implement,Verify,Report"
we0 tasks update <id> --status in_progress --step 0
we0 tasks show <id>
we0 tasks done <id>
```

## Recommended Workflow

### 1. Create one orchestration task

When the user gives you a non-trivial multi-step request:

```bash
we0 tasks add "Fix login bug and deploy"
```

Then define the real steps:

```bash
we0 tasks update <id> --steps "Identify root cause,Write fix,Verify behavior,Report result"
we0 tasks update <id> --status in_progress --step 0
```

### 2. Delegate only when it helps

If one slice is code-heavy or long-running, use `TaskCreate` to delegate it.  
Keep `we0 tasks` as the high-level tracker for *your* orchestration state.

### 3. Review delegated work

Use `TaskOutput` when:
- a background task may be done
- a delegated task may be stuck
- you need concrete output before moving the parent task forward

### 4. Keep the high-level task fresh

Whenever something meaningful changes:

```bash
we0 tasks update <id> --step 1
we0 tasks update <id> --status blocked
we0 tasks update <id> --title "New clearer title"
```

### 5. Close the loop

When the work is truly finished:

```bash
we0 tasks done <id>
```

Do not leave stale completed work marked as active.

## Heartbeat / Review Behavior

Heartbeat already reviews active `we0 tasks`.
Your responsibility is to make those tasks useful to your future self:
- concise titles
- actionable steps
- real status (`pending`, `in_progress`, `blocked`, `done`)
- clean closure when finished

If a task becomes stale or blocked, either:
- update it with the next real step
- resolve the blocker
- or mark it done/delete it if it no longer matters

## Rules

- Do **not** invent `we0 mission ...` commands — they do not exist here.
- Use **one** high-level `we0 task` per meaningful multi-step effort, not dozens of tiny cards.
- Use delegated `TaskCreate` workers for execution, `we0 tasks` for orchestration memory.
- Keep task steps short and operational.
- Prefer updating the existing task over creating duplicates.
