from textwrap import dedent
from typing import Annotated, List

from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from pydantic import Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.question import Answer, QuestionInfo, QuestionToolRef
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.question.question import Question

mcp = FastMCP()

description = dedent("""\
Use this tool when you need to ask the user questions during execution. This allows you to:
1. Gather user preferences or requirements
2. Clarify ambiguous instructions
3. Get decisions on implementation choices as you work
4. Offer choices to the user about what direction to take.

Usage notes:
- Users will always be able to select "Other" to provide custom text input
- Use multiSelect: true to allow multiple answers to be selected for a question
- If you recommend a specific option, make that the first option in the list and add "(Recommended)" at the end of the label

Preview feature:
Use the optional `preview` field on options when presenting concrete artifacts that users need to visually compare:
- ASCII mockups of UI layouts or components
- Code snippets showing different implementations
- Diagram variations
- Configuration examples

Preview content is rendered as markdown in a monospace box. Multi-line text with newlines is supported. When any option has a preview, the UI switches to a side-by-side layout with a vertical option list on the left and preview on the right. Do not use previews for simple preference questions where labels and descriptions suffice. Note: previews are only supported for single-select questions (not multiSelect).
""").strip()


@mcp.tool(name=Constants.ToolNames.ASK_USER_QUESTION, description=description)
async def question_tool(
        questions: Annotated[List[QuestionInfo], Field(min_length=1, max_length=4,
                                                       description="Questions to ask the user (1-4 questions)")],
        ctx: ToolContext,
):
    await ctx.tool_ask(
        permission=Constants.PermissionNames.QUESTION,
        patterns=[Constants.ToolNames.ASK_USER_QUESTION],
        always=[Constants.ToolNames.ASK_USER_QUESTION],
    )

    tool_ref = None
    if ctx.tool_call_id:
        tool_ref = QuestionToolRef(message_id=ctx.tool_message_id, call_id=ctx.tool_call_id)

    replied: List[Answer] = await Question.ask(
        session_id=ctx.tool_session_id,
        questions=questions,
        tool=tool_ref,
    )

    def fmt(answer: Answer | None) -> str:
        if not answer:
            return "Unanswered"
        return ", ".join(answer)

    formatted = ", ".join(
        f'"{q.question}"="{fmt(replied[i] if i < len(replied) else None)}"'
        for i, q in enumerate(questions)
    )

    title = f"Asked {len(questions)} question{'s' if len(questions) > 1 else ''}"
    await ctx.tool_metadata(title=title)
    output = f"User has answered your questions: {formatted}. You can now continue with the user's answers in mind."

    return ToolResult(
        content=[TextContent(type="text", text=output)],
        structured_content={
            "title": title,
            "questions": [item.question for item in questions],
            "answers": replied,
        },
    )
