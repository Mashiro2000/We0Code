from __future__ import annotations

from os import PathLike

from we0_agent.common.settings.settings import SettingsStore


class LanguagePreferencePrompt:
    @staticmethod
    def resolve(
            project_root: str | PathLike[str] | None = None,
    ) -> str:
        settings = (
            SettingsStore.current()
            if project_root is None
            else SettingsStore.current(project_root)
        )
        common = getattr(settings, "common", None)
        if common is not None:
            language = str(getattr(common, "language", "") or "").strip()
            if language:
                return language

        legacy = getattr(settings, "setting", None)
        language = str(getattr(legacy, "language", "") or "").strip()
        return language or "English"

    @staticmethod
    def render(
            language_preference: str,
    ) -> str:
        return (
            "# Language\n"
            f"Always respond in {language_preference}. "
            f"Use {language_preference} for all explanations, comments, and communications with the user. "
            "Technical terms and code identifiers should remain in their original form."
        )

    @staticmethod
    def render_for_current(
            project_root: str | PathLike[str] | None = None,
    ) -> str:
        return LanguagePreferencePrompt.render(
            LanguagePreferencePrompt.resolve(project_root=project_root)
        )
