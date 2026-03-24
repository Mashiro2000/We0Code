from __future__ import annotations

from enum import Enum


class SurfaceMode(str, Enum):
    PROMPT = "prompt"
    LIVE = "live"
    MODAL = "modal"


class BodyAnchorMode(str, Enum):
    TOP = "top"
    BOTTOM = "bottom"


class BoxSlot(str, Enum):
    VIEWPORT = "viewport"
    BODY = "body"
    PANEL = "panel"
    OVERLAY = "overlay"
    INPUT = "input"
    FOOTER = "footer"
    MODAL = "modal"


class BoxVisibility(str, Enum):
    VISIBLE = "visible"
    COLLAPSED = "collapsed"
    HIDDEN = "hidden"


class FocusPolicy(str, Enum):
    ACTIVE = "active"
    PASSIVE = "passive"
    BLOCKED = "blocked"


class CoverageMode(str, Enum):
    FLOW = "flow"
    COVER_INPUT = "cover_input"
    FLOAT = "float"
    EXCLUSIVE = "exclusive"


class PromptPanelKind(str, Enum):
    PROMPT_PERMISSION = "prompt_permission"
    TASKS = "tasks"
    MCP = "mcp"
    TEAM = "team"
    CONFIG = "config"


class LiveOverlayKind(str, Enum):
    PERMISSION = "permission"
    QUESTION = "question"
    BTW = "btw"


class ModalKind(str, Enum):
    MODEL_SELECTOR = "model_selector"
    SESSION_SELECTOR = "session_selector"
    REWIND_SELECTOR = "rewind_selector"
    BTW_STANDALONE = "btw_standalone"
