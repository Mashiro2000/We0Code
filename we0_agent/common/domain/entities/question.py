"""
Question namespace 的 schema 定义

Question.Option / Question.Info / Question.Request / Question.Answer / Question.Reply
+ Bus event payloads: Asked / Replied / Rejected
"""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class QuestionOption(BaseModel):
    label: str = Field(
        description="The display text for this option that the user will see and select. Should be concise (1-5 words) and clearly describe the choice.")
    description: str = Field(
        description="Explanation of what this option means or what will happen if chosen. Useful for providing context about trade-offs or implications.")
    preview: Optional[str] = Field(default=None,
                                   description="Optional preview content rendered when this option is focused. Use for mockups, code snippets, or visual comparisons that help users compare options.")


class QuestionInfo(BaseModel):
    question: str = Field(
        description="The complete question to ask the user. Should be clear, specific, and end with a question mark.")
    header: str = Field(
        description="Very short label displayed as a chip/tag (max 12 chars). Examples: \"Auth method\", \"Library\", \"Approach\".")
    options: List[QuestionOption] = Field(description="The available choices for this question. Must have 2-4 options.",
                                          min_length=2, max_length=4)
    multiSelect: Optional[bool] = Field(default=False,
                                        description="Set to true to allow the user to select multiple options instead of just one. Use when choices are not mutually exclusive.")


class QuestionToolRef(BaseModel):
    message_id: str = Field(description="Message ID")
    call_id: str = Field(description="Tool call ID")


Answer = List[str]


class QuestionAskedPayload(BaseModel):
    id: str = Field(description="Question request ID")
    session_id: str = Field(description="Session ID")
    questions: List[QuestionInfo] = Field(description="Questions to ask")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Extra metadata")
    tool: Optional[QuestionToolRef] = Field(default=None, description="Tool reference")


class QuestionRepliedPayload(BaseModel):
    session_id: str = Field(description="Session ID")
    request_id: str = Field(description="Question request ID")
    answers: List[Answer] = Field(description="User answers in order of questions")


class QuestionRejectedPayload(BaseModel):
    session_id: str = Field(description="Session ID")
    request_id: str = Field(description="Question request ID")
