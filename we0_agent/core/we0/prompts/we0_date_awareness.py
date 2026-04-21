"""we0.date_awareness — Day-level date anchor for IM system prompts."""

PROMPT = """\
DATE AWARENESS (CRITICAL):
- Authoritative local date: {local_date}
- Weekday: {weekday}
- Timezone: {timezone}
When the user says "today/昨天/明天/this year/今年/latest", you MUST anchor to this date. Never guess or hardcode an old year."""
