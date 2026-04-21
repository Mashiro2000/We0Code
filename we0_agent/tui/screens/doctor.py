from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.margins import ScrollbarMargin

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.commands import CommandRegistry
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.tui.components.standalone import StandaloneChrome, StandaloneStyleFactory
from we0_agent.tui.fullscreen import (
    FullscreenCapabilityResolver,
    PromptToolkitOutputFactory,
    SmoothResizeApplication,
)
from we0_agent.tui.screen import TuiScreen


@dataclass(frozen=True, slots=True)
class DoctorRow:
    label: str
    value: str
    tone: Literal["value", "meta", "warning", "error"] = "value"


@dataclass(frozen=True, slots=True)
class DoctorSection:
    title: str
    rows: list[DoctorRow]


class DoctorScreen(TuiScreen):
    """Diagnostics screen for the new TUI module."""

    name = "doctor"

    async def run(self) -> None:
        await skill_scanner.scan()
        cwd = str(Instance.directory())
        capability = FullscreenCapabilityResolver.resolve()
        settings = SettingsStore.current(cwd)
        provider_id = model_card_manager.default_provider_for_project(cwd)
        model_id = model_card_manager.default_model_for_project(cwd)
        commands = CommandRegistry.list_for_surface(surface="tui", cwd=cwd)
        sections = self._build_sections(
            cwd=cwd,
            provider_id=provider_id,
            model_id=model_id,
            thinking_enabled=bool(settings.common.chat.reasoning.enabled),
            command_count=len(commands),
            skill_count=len(skill_scanner.skills),
            command_preview=[
                DoctorRow(
                    label=f"/{command.name}",
                    value=command.description or "No description",
                    tone="meta",
                )
                for command in commands[:6]
            ],
            skill_preview=[
                DoctorRow(
                    label=skill.name,
                    value=skill.description or "No description",
                    tone="meta",
                )
                for skill in skill_scanner.skills[:6]
            ],
        )
        kb = KeyBindings()

        @kb.add("enter")
        @kb.add("escape")
        @kb.add("c-c")
        def _exit(event) -> None:
            event.app.exit()

        body = HSplit(
            [
                Window(height=1, char=" ", style="class:panel"),
                StandaloneChrome.divider(),
                StandaloneChrome.build_panel(
                    title=lambda: [
                        ("class:subheader", " Diagnostics "),
                        ("class:standalone.meta", " environment / skills / commands "),
                    ],
                    body=Window(
                        content=FormattedTextControl(lambda: self._render_sections(sections)),
                        wrap_lines=True,
                        always_hide_cursor=True,
                        right_margins=[ScrollbarMargin(display_arrows=False)],
                        style="class:panel",
                    ),
                    style="class:panel",
                ),
            ],
            style="class:panel",
        )
        app = SmoothResizeApplication(
            layout=Layout(
                StandaloneChrome.build_shell(
                    title="Doctor",
                    meta="environment diagnostics",
                    focus_label="doctor",
                    body=body,
                    footer=self._render_footer,
                )
            ),
            key_bindings=kb,
            full_screen=True,
            mouse_support=capability.mouse_tracking_enabled,
            min_redraw_interval=capability.min_redraw_interval,
            style=StandaloneStyleFactory.build(),
            output=PromptToolkitOutputFactory.create(capability),
        )
        await app.run_async()

    @staticmethod
    def _build_sections(
            *,
            cwd: str,
            provider_id: str,
            model_id: str,
            thinking_enabled: bool,
            command_count: int,
            skill_count: int,
            command_preview: list[DoctorRow],
            skill_preview: list[DoctorRow],
    ) -> list[DoctorSection]:
        return [
            DoctorSection(
                title="Diagnostics",
                rows=[
                    DoctorRow(label="cwd", value=cwd),
                    DoctorRow(label="entrypoint", value="we0"),
                    DoctorRow(label="default model", value=f"{provider_id}/{model_id}"),
                    DoctorRow(
                        label="thinking",
                        value="enabled" if thinking_enabled else "disabled",
                    ),
                ],
            ),
            DoctorSection(
                title="Runtime",
                rows=[
                    DoctorRow(label="skills loaded", value=str(skill_count)),
                    DoctorRow(label="commands loaded", value=str(command_count)),
                    DoctorRow(
                        label="status",
                        value=(
                            "Skill catalog is empty"
                            if skill_count == 0
                            else "Skill catalog scanned successfully"
                        ),
                        tone="warning" if skill_count == 0 else "meta",
                    ),
                    DoctorRow(
                        label="status",
                        value=(
                            "No surface commands are available"
                            if command_count == 0
                            else "Surface commands resolved for tui"
                        ),
                        tone="warning" if command_count == 0 else "meta",
                    ),
                ],
            ),
            DoctorSection(
                title="Skills Preview",
                rows=skill_preview or [
                    DoctorRow(
                        label="preview",
                        value="No skills were discovered in the current runtime",
                        tone="warning",
                    ),
                ],
            ),
            DoctorSection(
                title="Commands Preview",
                rows=command_preview or [
                    DoctorRow(
                        label="preview",
                        value="No commands were registered for the tui surface",
                        tone="warning",
                    ),
                ],
            ),
        ]

    @staticmethod
    def _render_sections(sections: list[DoctorSection]) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        for section_index, section in enumerate(sections):
            if section_index > 0:
                fragments.extend([("", "\n"), ("", "\n")])
            fragments.append(("class:doctor.section", section.title))
            for row in section.rows:
                fragments.extend([
                    ("", "\n"),
                    ("class:doctor.item.key", "└ "),
                    ("class:doctor.item.key", f"{row.label}: "),
                    (DoctorScreen._row_style(row.tone), row.value),
                ])
        return fragments

    @staticmethod
    def _row_style(tone: Literal["value", "meta", "warning", "error"]) -> str:
        if tone == "warning":
            return "class:doctor.item.warning"
        if tone == "error":
            return "class:doctor.item.error"
        if tone == "meta":
            return "class:doctor.item.meta"
        return "class:doctor.item.value"

    @staticmethod
    def _render_footer() -> list[tuple[str, str]]:
        return [
            ("class:footer.badge.mode", " DOCTOR "),
            ("class:footer.text", " Enter/Esc exit "),
            ("class:footer.meta", " we0 "),
        ]
