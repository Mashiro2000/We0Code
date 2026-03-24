"""Thread inspection CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import AlmaCliRuntime


@click.group()
def thread() -> None:
    """Inspect Alma conversation threads."""


@thread.command("messages")
@click.argument("session_id")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=20, type=int, show_default=True)
def thread_messages(session_id: str, project_dir: str, limit: int) -> None:
    """Show recent text messages from one thread."""
    from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
    from we0_agent.core.session.session import Session

    async def _run() -> str:
        row = await Session.get(session_id)
        if row is None:
            raise click.ClickException(f"thread not found: {session_id}")

        messages = await Session.stream_messages(session_id)

        visible = []
        for message in messages:
            parts = [
                part.text.strip()
                for part in message.parts
                if isinstance(part, TextPart)
                   and not part.synthetic
                   and part.text
                   and part.text.strip()
            ]
            text = "\n".join(parts).strip()
            if not text:
                continue
            if isinstance(message.info, UserMessage):
                role = "user"
            elif isinstance(message.info, AssistantMessage):
                role = "assistant"
            else:
                continue
            visible.append((role, " ".join(text.split())))

        tail = visible[-max(limit, 1):]
        header = AlmaCliRuntime.format_lines([
            ("thread_id", row.id),
            ("title", row.title),
            ("parent_id", row.parent_id or "(none)"),
            ("total_messages", len(visible)),
            ("showing", len(tail)),
        ])
        if not tail:
            return f"{header}\n\n(no visible text messages)"

        transcript = "\n".join(
            f"[{index}] {role}: {text}"
            for index, (role, text) in enumerate(tail, start=1)
        )
        return f"{header}\n\n{transcript}"

    AlmaCliRuntime.invoke_project(project_dir, _run)
