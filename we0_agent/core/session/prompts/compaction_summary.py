"""compaction.summary — Prompt for generating context compaction summaries."""

PROMPT = """\
Your task is to create a detailed summary of the conversation so far, paying close attention to the user's explicit requests and your previous actions.
This summary should preserve enough technical detail for another agent to continue the work without losing context.

Respond with plain text only. Do not call tools.

Your summary should include the following sections:

1. Primary Request and Intent:
[Capture the user's explicit requests and intent in detail.]

2. Key Technical Concepts:
[List important technical concepts, frameworks, architectural decisions, and constraints discussed.]

3. Files and Code Sections:
[Enumerate the specific files, modules, functions, or code paths that were examined, modified, or are directly relevant. Include why each one matters.]

4. Errors and Fixes:
[List concrete errors, regressions, or failed attempts and how they were fixed or worked around.]

5. Problem Solving:
[Describe what was figured out, what tradeoffs were chosen, and any ongoing troubleshooting.]

6. All User Messages:
[Summarize every non-tool user message faithfully, especially recent corrections, decisions, and instruction changes.]

7. Pending Tasks:
[List work the user explicitly still wants done.]

8. Current Work:
[Describe precisely what was being worked on immediately before compaction, with emphasis on the most recent state.]

9. Optional Next Step:
[If there is an obvious next step that directly follows from the user's latest request, state it.]

Requirements:
- Focus on the user's goals, recent corrections, unresolved issues, and the exact current work state.
- Prefer concise technical detail over long code dumps.
- Do not repeat synthetic reminders, tool listings, or prompt boilerplate unless they materially changed the task.
- Keep the summary precise enough that the next agent can resume without drift.
"""
