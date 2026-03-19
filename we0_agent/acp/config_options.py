from __future__ import annotations

from typing import Literal

from acp.schema import (
    ConfigOptionUpdate,
    SessionModeState,
    SessionModelState,
    SessionConfigOption,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
)
from pydantic import BaseModel

from we0_agent.core.session.thinking_state import get_thinking_enabled

PermissionMode = Literal["ask", "allow_once", "bypass", "reject"]
ReasoningVisibility = Literal["show", "hide"]
UsageUpdatesMode = Literal["on", "off"]
ThinkingMode = Literal["on", "off"]


class ACPConfigState(BaseModel):
    permission_mode: PermissionMode = "ask"
    reasoning_visibility: ReasoningVisibility = "show"
    usage_updates: UsageUpdatesMode = "on"


def build_config_options(
        config: ACPConfigState,
        *,
        mode_state: SessionModeState | None = None,
        model_state: SessionModelState | None = None,
) -> list[SessionConfigOption]:
    options: list[SessionConfigOption] = []

    if mode_state is not None:
        options.append(SessionConfigOption(
            SessionConfigOptionSelect(
                id="mode",
                name="Session Mode",
                description="The current operating mode for this ACP session.",
                category="session",
                type="select",
                current_value=mode_state.current_mode_id,
                options=[
                    SessionConfigSelectOption(
                        name=mode.name,
                        value=mode.id,
                        description=mode.description,
                    )
                    for mode in mode_state.available_modes
                ],
            )
        ))

    if model_state is not None:
        options.append(SessionConfigOption(
            SessionConfigOptionSelect(
                id="model",
                name="Model",
                description="The current model used for this ACP session.",
                category="model",
                type="select",
                current_value=model_state.current_model_id,
                options=[
                    SessionConfigSelectOption(
                        name=model.name,
                        value=model.model_id,
                        description=model.description,
                    )
                    for model in model_state.available_models
                ],
            )
        ))

    options.extend([
        SessionConfigOption(
            SessionConfigOptionSelect(
                id="thinking_mode",
                name="Thinking Mode",
                description="Whether model thinking/reasoning should be requested. This reuses the current global runtime setting.",
                category="model",
                type="select",
                current_value="on" if get_thinking_enabled() else "off",
                options=[
                    SessionConfigSelectOption(
                        name="On",
                        value="on",
                        description="Request model thinking/reasoning when the runtime supports it.",
                    ),
                    SessionConfigSelectOption(
                        name="Off",
                        value="off",
                        description="Do not request model thinking/reasoning.",
                    ),
                ],
            )
        ),
        SessionConfigOption(
            SessionConfigOptionSelect(
                id="permission_mode",
                name="Permission Handling",
                description="How ACP permission requests should be handled for this session.",
                category="permissions",
                type="select",
                current_value=config.permission_mode,
                options=[
                    SessionConfigSelectOption(
                        name="Ask",
                        value="ask",
                        description="Forward permission requests to the ACP client.",
                    ),
                    SessionConfigSelectOption(
                        name="Allow Once",
                        value="allow_once",
                        description="Automatically approve each permission request once.",
                    ),
                    SessionConfigSelectOption(
                        name="Bypass",
                        value="bypass",
                        description="Automatically approve requests and persist the approval rule.",
                    ),
                    SessionConfigSelectOption(
                        name="Reject",
                        value="reject",
                        description="Automatically reject permission requests.",
                    ),
                ],
            )
        ),
        SessionConfigOption(
            SessionConfigOptionSelect(
                id="reasoning_visibility",
                name="Reasoning Visibility",
                description="Whether hidden reasoning chunks should be streamed to the ACP client.",
                category="output",
                type="select",
                current_value=config.reasoning_visibility,
                options=[
                    SessionConfigSelectOption(
                        name="Show",
                        value="show",
                        description="Stream reasoning updates when the runtime emits them.",
                    ),
                    SessionConfigSelectOption(
                        name="Hide",
                        value="hide",
                        description="Suppress reasoning updates while keeping final answers unchanged.",
                    ),
                ],
            )
        ),
        SessionConfigOption(
            SessionConfigOptionSelect(
                id="usage_updates",
                name="Usage Updates",
                description="Whether token and cost updates should be streamed to the ACP client.",
                category="output",
                type="select",
                current_value=config.usage_updates,
                options=[
                    SessionConfigSelectOption(
                        name="On",
                        value="on",
                        description="Stream token and cost usage updates.",
                    ),
                    SessionConfigSelectOption(
                        name="Off",
                        value="off",
                        description="Do not stream usage updates.",
                    ),
                ],
            )
        ),
    ])
    return options


def apply_config_option(config: ACPConfigState, config_id: str, value: str) -> ACPConfigState:
    if config_id == "permission_mode":
        if value not in {"ask", "allow_once", "bypass", "reject"}:
            raise ValueError(f"Invalid permission_mode: {value}")
        return config.model_copy(update={"permission_mode": value})

    if config_id == "reasoning_visibility":
        if value not in {"show", "hide"}:
            raise ValueError(f"Invalid reasoning_visibility: {value}")
        return config.model_copy(update={"reasoning_visibility": value})

    if config_id == "usage_updates":
        if value not in {"on", "off"}:
            raise ValueError(f"Invalid usage_updates: {value}")
        return config.model_copy(update={"usage_updates": value})

    raise ValueError(f"Unknown config option: {config_id}")


def build_config_option_update(config_options: list[SessionConfigOption]) -> ConfigOptionUpdate:
    return ConfigOptionUpdate(
        session_update="config_option_update",
        config_options=config_options,
    )
