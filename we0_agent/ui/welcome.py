from __future__ import annotations

import os
import random
from enum import Enum

from pydantic import BaseModel
from rich.text import Text

from we0_agent.core.log.log import current_log_file
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.ui.console import console
from we0_agent.ui.layout import WelcomeCardModel, WelcomeCardRenderer

_WELCOME_CARD_RENDERER = WelcomeCardRenderer()
_cached_greeting: str | None = None

_WELCOME_GREETINGS: tuple[str, ...] = (
    "Ready when you are.",
    "Here with you.",
    "We begin here.",
    "Start anywhere.",
    "Build from here.",
    "Let the work unfold.",
    "The signal is clear.",
    "In good company.",
)


class WelcomeInfoItem(BaseModel):
    class Level(Enum):
        INFO = "grey50"
        WARN = "yellow"
        ERROR = "red"

    name: str
    value: str
    level: Level = Level.INFO


def _pick_info(info_items: list[WelcomeInfoItem], key: str, default: str = "") -> str:
    for item in info_items:
        if item.name == key and item.value:
            return item.value
    return default


def _random_welcome_greeting() -> str:
    global _cached_greeting
    if _cached_greeting is None:
        _cached_greeting = random.choice(_WELCOME_GREETINGS)
    return _cached_greeting


def _render_log_label(log_path: str) -> Text:
    return Text(
        log_path or "No log file",
        style="grey50",
        no_wrap=False,
        overflow="fold",
    )


def build_default_info_items(*, session_id: str | None = None) -> list[WelcomeInfoItem]:
    try:
        mgr = model_card_manager
        mc = mgr.find_model(mgr.default_model, mgr.default_provider)
        model_str = f"{mc.provider_id} / {mc.id}"
    except Exception:
        model_str = "unknown"
    return [
        WelcomeInfoItem(name="model", value=model_str),
        WelcomeInfoItem(name="cwd", value=os.getcwd()),
        WelcomeInfoItem(name="log", value=str(current_log_file(session_id))),
    ]


def print_welcome_card(
        *,
        name: str = "we0",
        info_items: list[WelcomeInfoItem] | None = None,
        session_id: str | None = None,
) -> None:
    items = list(info_items or build_default_info_items(session_id=session_id))
    log_path = _pick_info(items, "log", "")

    card = WelcomeCardModel(
        app_name=name,
        model_name=_pick_info(items, "model", "unknown model"),
        cwd=_pick_info(items, "cwd", "."),
        log_path=log_path or "No log file",
        tips_title="Tips for getting started",
        tips_body="Run /init to create an AGENTS.md file for this repository",
        greeting=_random_welcome_greeting(),
    )
    console.print(_WELCOME_CARD_RENDERER.render(card, terminal_width=console.width))
    console.print(_render_log_label(log_path))
