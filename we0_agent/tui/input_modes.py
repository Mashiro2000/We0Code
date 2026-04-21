from __future__ import annotations

from we0_agent.tui.prompt import PromptMode


class PromptInputModeCodec:
    @staticmethod
    def prepend_mode_character_to_input(input_text: str, mode: PromptMode) -> str:
        if mode == PromptMode.SHELL:
            return f"!{input_text}"
        return input_text

    @staticmethod
    def mode_from_input(input_text: str) -> PromptMode:
        if input_text.startswith("!"):
            return PromptMode.SHELL
        return PromptMode.AGENT

    @staticmethod
    def value_from_input(input_text: str) -> str:
        if PromptInputModeCodec.mode_from_input(input_text) == PromptMode.AGENT:
            return input_text
        return input_text[1:]

    @staticmethod
    def is_input_mode_character(input_text: str) -> bool:
        return input_text == "!"
