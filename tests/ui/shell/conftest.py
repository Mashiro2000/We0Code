from collections.abc import Iterator

import pytest

from we0_agent.ui.prompt import (
    clear_current_prompt_hint,
    set_context_tokens,
    set_current_model_label,
    set_processing_state,
    set_thinking_stream_enabled,
)


@pytest.fixture(autouse=True)
def _reset_prompt_ui_state() -> Iterator[None]:
    set_context_tokens(0)
    set_current_model_label("")
    clear_current_prompt_hint()
    set_processing_state(False)
    set_thinking_stream_enabled(False)
    try:
        yield
    finally:
        set_context_tokens(0)
        set_current_model_label("")
        clear_current_prompt_hint()
        set_processing_state(False)
        set_thinking_stream_enabled(False)
