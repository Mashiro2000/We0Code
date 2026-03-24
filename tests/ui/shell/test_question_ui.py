import pytest
from rich.console import Console, RenderableType

from we0_agent.common.domain.entities.question import (
    QuestionAskedPayload,
    QuestionInfo,
    QuestionOption,
)
from we0_agent.ui.keyboard import KeyEvent
from we0_agent.ui.question_ui import (
    QuestionSelectionUI,
    TypeSomethingOption,
)


def _render_plain_text(renderable: RenderableType) -> str:
    console = Console(width=80, record=True)
    lines = console.render_lines(renderable, pad=False, new_lines=False)
    rendered: list[str] = []
    for line in lines:
        rendered.append("".join(segment.text for segment in line).rstrip())
    return "\n".join(rendered)


def _payload(*, multi_select: bool = False) -> QuestionAskedPayload:
    return QuestionAskedPayload(
        id="req_1",
        session_id="s1",
        questions=[
            QuestionInfo(
                question="Choose one?",
                header="Choice",
                multiSelect=multi_select,
                options=[
                    QuestionOption(label="A", description="opt a"),
                    QuestionOption(label="B", description="opt b"),
                ],
            )
        ],
    )


@pytest.mark.asyncio
async def test_question_ui_type_option_uses_external_prompt_flow() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2

    assert isinstance(state.options[state.focused], TypeSomethingOption)
    assert ui.needs_external_text_prompt(KeyEvent.ENTER) is True


@pytest.mark.asyncio
async def test_question_ui_focus_can_move_into_type_option() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    ui.handle_key(KeyEvent.DOWN)
    ui.handle_key(KeyEvent.DOWN)

    assert ui.is_type_option_focused() is True


@pytest.mark.asyncio
async def test_question_ui_apply_focused_type_text_selects_and_advances_single_select() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2

    ui.apply_focused_type_text("功能回滚")

    assert state.custom_answer == "功能回滚"
    assert state.selected == [2]
    assert ui._page == 1


@pytest.mark.asyncio
async def test_question_ui_apply_empty_type_text_clears_selection() -> None:
    ui = QuestionSelectionUI(_payload(multi_select=True))
    ui.setup()

    state = ui._states[0]
    state.focused = 2
    ui.apply_focused_type_text("备注")
    ui.apply_focused_type_text("")

    assert state.custom_answer is None
    assert state.selected == []


@pytest.mark.asyncio
async def test_question_ui_type_option_accepts_inline_typing_and_enter() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2
    ui.handle_key("内")
    ui.handle_key("联")
    ui.handle_key("输")
    ui.handle_key("入")

    assert state.custom_answer == "内联输入"
    assert state.selected == []

    ui.handle_key(KeyEvent.ENTER)

    assert state.custom_answer == "内联输入"
    assert state.selected == [2]
    assert ui._page == 1


@pytest.mark.asyncio
async def test_question_ui_focused_empty_type_option_hides_placeholder_text() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2

    plain = _render_plain_text(ui.render())

    assert "█ype something" not in plain
    assert "❯ 3. █" in plain


@pytest.mark.asyncio
async def test_question_ui_empty_type_option_requests_external_prompt_on_enter() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2

    assert ui.needs_external_text_prompt(KeyEvent.ENTER) is True


@pytest.mark.asyncio
async def test_question_ui_existing_type_text_keeps_inline_enter_commit() -> None:
    ui = QuestionSelectionUI(_payload())
    ui.setup()

    state = ui._states[0]
    state.focused = 2
    ui.update_focused_type_text("现有答案")

    assert ui.needs_external_text_prompt(KeyEvent.ENTER) is False
    ui.handle_key(KeyEvent.ENTER)
    assert state.selected == [2]
