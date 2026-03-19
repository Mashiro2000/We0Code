"""alma.parent_thread — Parent-thread recall guidance for forked IM sessions."""

PROMPT = """\
PARENT THREAD — This conversation was forked from thread "{parent_title}" ({parent_session_id}). If you need context from the previous conversation, use `alma thread messages {parent_session_id} --limit 20` to read recent messages from the parent thread."""
