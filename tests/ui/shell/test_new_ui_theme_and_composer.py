from __future__ import annotations

import random

from we0_agent.new_ui import (
    BoxSlot,
    ChromeTheme,
    CompositionContext,
    Contribution,
    ContributionRegistry,
    DefaultWidgetPresenter,
    LiveInputContribution,
    LivePageState,
    ModalBrowserContribution,
    ModalKind,
    PageComposer,
    PageContribution,
    PromptInputContribution,
    RuntimeQueuedEventContribution,
    RootBoxResolver,
    RuntimeTaskPreviewContribution,
    SessionMode,
    SessionRuntimeController,
    SurfaceMode,
    ThemeLibrary,
)
from we0_agent.new_ui.page import ModalPageState, PromptPageState
from we0_agent.new_ui.runtime_state import BackgroundJobKind, BackgroundJobState, QueuedEvent, QueuedEventKind
from we0_agent.new_ui.widget import ChoiceItem, StreamLine, WidgetFactory


def test_theme_defaults_match_existing_prompt_tokens() -> None:
    theme = ChromeTheme()

    assert theme.prompt_symbol == "❯"
    assert theme.active_pointer == "❯"
    assert theme.activity_bullet == "⏺"
    assert theme.horizontal == "─"


def test_presenter_uses_theme_pointer_and_bullet() -> None:
    presenter = DefaultWidgetPresenter(ChromeTheme(active_pointer=">", activity_bullet="*"))
    choice_lines = presenter.present(
        WidgetFactory.choice(
            widget_id="choice",
            title="choice",
            question="pick one",
            items=(
                ChoiceItem(option_id="a", label="Allow once"),
                ChoiceItem(option_id="b", label="Reject"),
            ),
        ),
        width=24,
    )
    task_lines = presenter.present(
        WidgetFactory.task_preview(
            widget_id="tasks",
            jobs=(
                BackgroundJobState(
                    job_id="job-1",
                    kind=BackgroundJobKind.SHELL,
                    owner_session_id="s1",
                    title="lint",
                    preview="running",
                    created_at_ms=1,
                ),
            ),
        ),
        width=24,
    )

    assert choice_lines[1].startswith("> ")
    assert task_lines[0].startswith("* ")


def test_theme_library_we0_randomized_uses_old_welcome_palettes(monkeypatch) -> None:
    picks = iter((
        "fg:#67e8f9",
        "bold fg:#f9a8d4",
        "bold fg:#facc15",
        "bold fg:#60a5fa",
    ))
    monkeypatch.setattr(random, "choice", lambda _seq: next(picks))

    theme = ThemeLibrary.we0_randomized()

    assert theme.chrome_border_style == "fg:#67e8f9"
    assert theme.hero_title_style == "bold fg:#f9a8d4"
    assert theme.hero_greeting_style == "bold fg:#facc15"
    assert theme.hero_logo_style == "bold fg:#60a5fa"


class _StaticBodyContribution(PageContribution):
    priority = 10

    def build(self, context: CompositionContext) -> tuple[Contribution, ...]:
        del context
        return (
            Contribution(
                slot=BoxSlot.BODY,
                widgets=(
                    WidgetFactory.stream(
                        widget_id="body-stream",
                        title="body",
                        lines=(StreamLine(line_id="1", source="assistant", text="hello"),),
                    ),
                ),
                priority=self.priority,
            ),
        )


def test_page_composer_collects_contributions_by_slot() -> None:
    registry = ContributionRegistry()
    registry.register(_StaticBodyContribution())
    registry.register(PromptInputContribution(draft="hello"))
    runtime = SessionRuntimeController(session_id="s1", mode=SessionMode.DEFAULT)
    runtime.add_background_job(
        BackgroundJobState(
            job_id="job-1",
            kind=BackgroundJobKind.SHELL,
            owner_session_id="s1",
            title="lint",
            preview="running",
            created_at_ms=1,
        )
    )
    registry.register(RuntimeTaskPreviewContribution())
    runtime.queue_event(
        QueuedEvent(
            event_id="queued-1",
            kind=QueuedEventKind.USER_MESSAGE,
            source_session_id="s1",
            text="follow up",
            created_at_ms=2,
        )
    )
    registry.register(RuntimeQueuedEventContribution())

    composer = PageComposer(registry=registry)
    result = composer.compose(
        CompositionContext(
            mode=SurfaceMode.PROMPT,
            layout=RootBoxResolver.resolve_prompt(PromptPageState()),
            runtime=runtime.snapshot(),
            prompt_state=PromptPageState(),
        )
    )

    assert result.widgets.input[0].widget_id == "prompt-input"
    assert result.widgets.body[0].widget_id == "runtime-task-preview"
    assert result.widgets.body[1].widget_id == "runtime-queued-events"
    assert result.widgets.body[2].widget_id == "body-stream"


def test_modal_browser_contribution_targets_modal_slot() -> None:
    registry = ContributionRegistry()
    registry.register(ModalBrowserContribution(widget_id="model", title="model", detail_text="gpt-5.4"))
    composer = PageComposer(registry=registry)

    result = composer.compose(
        CompositionContext(
            mode=SurfaceMode.MODAL,
            layout=RootBoxResolver.resolve_modal(ModalPageState(kind=ModalKind.MODEL_SELECTOR)),
            modal_state=ModalPageState(kind=ModalKind.MODEL_SELECTOR),
        )
    )

    assert result.widgets.modal[0].widget_id == "model"


def test_live_input_contribution_only_applies_in_live_mode() -> None:
    live_contribution = LiveInputContribution(draft="queued")

    prompt_widgets = live_contribution.build(
        CompositionContext(
            mode=SurfaceMode.PROMPT,
            layout=RootBoxResolver.resolve_prompt(PromptPageState()),
        )
    )
    live_widgets = live_contribution.build(
        CompositionContext(
            mode=SurfaceMode.LIVE,
            layout=RootBoxResolver.resolve_live(LivePageState()),
            live_state=LivePageState(),
        )
    )

    assert prompt_widgets == tuple()
    assert live_widgets[0].widgets[0].widget_id == "live-input"
