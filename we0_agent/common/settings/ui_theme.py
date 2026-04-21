from __future__ import annotations

from typing import Literal, get_args


ThemeName = Literal[
    "dark",
    "light",
    "dark-daltonized",
    "light-daltonized",
    "dark-ansi",
    "light-ansi",
]

ThemeSetting = Literal[
    "auto",
    "dark",
    "light",
    "dark-daltonized",
    "light-daltonized",
    "dark-ansi",
    "light-ansi",
]

THEME_NAMES: tuple[ThemeName, ...] = get_args(ThemeName)
THEME_SETTINGS: tuple[ThemeSetting, ...] = get_args(ThemeSetting)
