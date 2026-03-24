import asyncio
import os
from types import SimpleNamespace

import pytest

from we0_agent.common.domain.entities.bus_message import MessageUpdatedPayload
from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.common.domain.entities.question import QuestionAskedPayload, QuestionInfo, QuestionOption
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.config import IMRoutingConfig
from we0_agent.core.im.current_chat_delivery import (
    CurrentChatToolDelivery,
    CurrentChatToolDeliveryInspector,
)
from we0_agent.core.im.models import (
    IMConversationBinding,
    IMConversationRef,
    IMInboundMessage,
    IMOutboundMessage,
    IMRoute,
    IMSendResult,
)
from we0_agent.core.im.telegram_native import TelegramNativePlan
from we0_agent.core.im.service import IMService
from we0_agent.core.im.runtime import BaseIMRuntime
from we0_agent.core.storage import db as storage_db
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    ToolPart,
    ToolStateCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts


@pytest.fixture(autouse=True)
def _patch_db_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(storage_db, "_db_path", lambda: str(tmp_path / "im-runtime.db"))


class _CollectingChannel(BaseIMChannel):
    name = "test"
    display_name = "Test"

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[IMOutboundMessage] = []
        self.deleted: list[tuple[IMConversationRef, list[str]]] = []

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def send(self, message: IMOutboundMessage) -> IMSendResult:
        self.sent.append(message)
        return IMSendResult(message_ids=[f"sent-{len(self.sent)}"])

    async def delete_messages(
        self,
        conversation: IMConversationRef,
        message_ids: list[str],
    ) -> int:
        self.deleted.append((conversation, list(message_ids)))
        return len(message_ids)


class _FakeRuntime(BaseIMRuntime):
    def __init__(self, route: IMRoute, *, active: bool, new_route: IMRoute | None = None) -> None:
        self.route = route
        self.new_route = new_route or route
        self.active = active
        self.resolve_route_calls: list[tuple[IMInboundMessage, str | None, str | None, str | None]] = []
        self.start_new_session_calls: list[tuple[IMConversationRef, str | None, str | None]] = []
        self.run_prompt_calls: list[tuple[IMRoute, IMInboundMessage]] = []
        self.enqueue_calls: list[tuple[IMRoute, IMInboundMessage]] = []
        self.cancel_session_calls: list[tuple[str, str]] = []
        self.reply_question_calls: list[tuple[str, list[list[str]], str]] = []
        self.reject_question_calls: list[tuple[str, str]] = []
        self.reply_permission_calls: list[tuple[str, str, str | None, str]] = []

    async def bind_conversation(self, conversation, *, project_dir: str, session_id: str | None = None, title: str | None = None) -> IMRoute:
        raise NotImplementedError

    async def start_new_session(self, conversation, *, project_dir: str | None = None, title: str | None = None) -> IMRoute:
        self.start_new_session_calls.append((conversation, project_dir, title))
        return self.new_route

    async def resolve_route(self, inbound, *, project_dir: str | None = None, session_id: str | None = None, title: str | None = None) -> IMRoute:
        self.resolve_route_calls.append((inbound, project_dir, session_id, title))
        return self.route

    async def run_prompt(self, route: IMRoute, inbound: IMInboundMessage) -> str | None:
        self.run_prompt_calls.append((route, inbound))
        return "done"

    async def enqueue_prompt(self, route: IMRoute, inbound: IMInboundMessage) -> None:
        self.enqueue_calls.append((route, inbound))

    async def is_session_active(self, *, project_dir: str, session_id: str) -> bool:
        return self.active

    async def cancel_session(self, *, project_dir: str, session_id: str) -> bool:
        self.cancel_session_calls.append((project_dir, session_id))
        was_active = self.active
        self.active = False
        return was_active

    async def reply_question(self, request_id: str, answers: list[list[str]], project_dir: str) -> None:
        self.reply_question_calls.append((request_id, answers, project_dir))

    async def reject_question(self, request_id: str, project_dir: str) -> None:
        self.reject_question_calls.append((request_id, project_dir))

    async def reply_permission(self, request_id: str, reply: str, note: str | None, project_dir: str) -> None:
        self.reply_permission_calls.append((request_id, reply, note, project_dir))


def _route(project_dir: str) -> IMRoute:
    return _route_with_session(project_dir, "session-1")


def _route_with_session(project_dir: str, session_id: str) -> IMRoute:
    binding = IMConversationBinding(
        conversation_key="telegram:100",
        platform="telegram",
        chat_id="100",
        thread_id=None,
        project_dir=os.path.abspath(project_dir),
        session_id=session_id,
        created_at=0.0,
        updated_at=0.0,
    )
    return IMRoute(binding=binding)


def _group_route_with_session(project_dir: str, session_id: str) -> IMRoute:
    binding = IMConversationBinding(
        conversation_key="telegram:-100",
        platform="telegram",
        chat_id="-100",
        thread_id=None,
        project_dir=os.path.abspath(project_dir),
        session_id=session_id,
        created_at=0.0,
        updated_at=0.0,
    )
    return IMRoute(binding=binding)


def _message(
    text: str = "hello",
    *,
    sender_id: str = "42",
    sender_name: str = "Neko",
    metadata: dict | None = None,
    chat_id: str = "100",
) -> IMInboundMessage:
    return IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id=chat_id),
        sender_id=sender_id,
        sender_name=sender_name,
        text=text,
        message_id="tg-1",
        metadata=metadata or {},
    )


async def _publish_question(project_dir: str) -> None:
    payload = QuestionAskedPayload(
        id="question-1",
        session_id="session-1",
        questions=[
            QuestionInfo(
                header="Mode",
                question="Continue?",
                options=[
                    QuestionOption(label="Yes", description="Continue"),
                    QuestionOption(label="No", description="Stop"),
                ],
            )
        ],
    )
    await Instance.provide(project_dir, lambda: Bus.publish(BusEvents.QuestionAsked, payload))


async def _publish_permission(project_dir: str) -> None:
    payload = PermissionAskedPayload(
        id="permission-1",
        session_id="session-1",
        permission="cron",
        patterns=["CronCreate"],
    )
    await Instance.provide(project_dir, lambda: Bus.publish(BusEvents.PermissionAsked, payload))


async def _publish_completed_assistant(project_dir: str, message: AssistantMessage) -> None:
    payload = MessageUpdatedPayload(info=message)
    await Instance.provide(project_dir, lambda: Bus.publish(BusEvents.MessageUpdated, payload))


@pytest.mark.asyncio
async def test_service_enqueues_busy_session_and_dispatches_question_prompt(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message())

        assert result.route == route
        assert runtime.enqueue_calls
        assert runtime.run_prompt_calls == []

        await _publish_question(route.project_dir)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert len(channel.sent) == 1
        assert channel.sent[0].actions[-1].value == "__reject__"

        await service.handle_inbound(channel, _message("cancel"))

        assert runtime.reject_question_calls == [("question-1", route.project_dir)]
        assert channel.deleted == [(IMConversationRef(platform="telegram", chat_id="100"), ["sent-1"])]
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_service_routes_permission_reply_after_bus_dispatch(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        await service.handle_inbound(channel, _message())
        await _publish_permission(route.project_dir)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        await service.handle_inbound(channel, _message("once proceed"))

        assert runtime.reply_permission_calls == [("permission-1", "once", "proceed", route.project_dir)]
        assert channel.deleted == [(IMConversationRef(platform="telegram", chat_id="100"), ["sent-1"])]
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_service_deletes_accumulated_question_prompts_after_valid_reply(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        await service.handle_inbound(channel, _message())
        await _publish_question(route.project_dir)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        result = await service.handle_inbound(channel, _message(""))

        assert result.mode == "invalid_reply"
        assert len(channel.sent) == 2

        await service.handle_inbound(channel, _message("1"))

        assert runtime.reply_question_calls == [("question-1", [["Yes"]], route.project_dir)]
        assert channel.deleted == [
            (
                IMConversationRef(platform="telegram", chat_id="100"),
                ["sent-1", "sent-2"],
            )
        ]
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_service_extracts_file_path_reply_into_attachment(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    image_path = tmp_path / "selfie-placeholder.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nmock")

    async def _run_prompt(route: IMRoute, inbound: IMInboundMessage) -> str | None:  # noqa: ARG001
        return f"here you go\n{image_path.as_posix()}"

    runtime.run_prompt = _run_prompt  # type: ignore[method-assign]

    try:
        result = await service.handle_inbound(channel, _message())

        assert result.response_text == "here you go"
        assert len(channel.sent) == 1
        assert channel.sent[0].text == "here you go"
        assert len(channel.sent[0].attachments) == 1
        assert channel.sent[0].attachments[0].kind == "image"
        assert channel.sent[0].attachments[0].path == image_path.as_posix()
    finally:
        await service.stop_all()


def test_collect_current_chat_tool_delivery_detects_group_send_to_same_chat() -> None:
    inbound = _message(
        "hello",
        chat_id="-100",
        metadata={"telegram_chat_type": "supergroup"},
    )
    messages = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id="session-1",
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5"),
            ),
            parts=[],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id="session-1",
                parent_id="user-1",
                model_id="gpt-5",
                provider_id="openai",
                agent="alma",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=0, completed=1),
                finish="stop",
            ),
            parts=[
                ToolPart(
                    id="part-1",
                    message_id="assistant-1",
                    session_id="session-1",
                    call_id="call-1",
                    tool="Bash",
                    state=ToolStateCompleted(
                        input={"command": 'alma group send -100 "已经发过去了"'},
                        output="ok",
                        title="alma group send",
                        metadata={},
                        time=TimeRangeCompacted(start=0, end=1),
                    ),
                )
            ],
        ),
    ]

    delivery = CurrentChatToolDeliveryInspector.collect(messages, inbound)

    assert delivery.suppress_direct_reply is True
    assert delivery.group_log_text == "已经发过去了"


def test_collect_current_chat_tool_delivery_detects_group_sticker_to_same_chat() -> None:
    inbound = _message(
        "hello",
        chat_id="-100",
        metadata={"telegram_chat_type": "supergroup"},
    )
    messages = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id="session-1",
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5"),
            ),
            parts=[],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id="session-1",
                parent_id="user-1",
                model_id="gpt-5",
                provider_id="openai",
                agent="alma",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=0, completed=1),
                finish="stop",
            ),
            parts=[
                ToolPart(
                    id="part-1",
                    message_id="assistant-1",
                    session_id="session-1",
                    call_id="call-1",
                    tool="Bash",
                    state=ToolStateCompleted(
                        input={"command": "alma msg sticker -100 sticker-1"},
                        output="ok",
                        title="alma msg sticker",
                        metadata={},
                        time=TimeRangeCompacted(start=0, end=1),
                    ),
                )
            ],
        ),
    ]

    delivery = CurrentChatToolDeliveryInspector.collect(messages, inbound)

    assert delivery.suppress_direct_reply is True
    assert delivery.group_log_text == "[sticker]"


def test_collect_current_chat_tool_delivery_detects_private_dm_to_same_chat() -> None:
    inbound = _message("hello", sender_id="42", chat_id="42")
    messages = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id="session-1",
                time=TimeCreated(created=0),
                agent="alma",
                model=MessageModel(provider_id="openai", model_id="gpt-5"),
            ),
            parts=[],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id="session-1",
                parent_id="user-1",
                model_id="gpt-5",
                provider_id="openai",
                agent="alma",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                time=TimeCreatedCompleted(created=0, completed=1),
                finish="stop",
            ),
            parts=[
                ToolPart(
                    id="part-1",
                    message_id="assistant-1",
                    session_id="session-1",
                    call_id="call-1",
                    tool="Bash",
                    state=ToolStateCompleted(
                        input={"command": 'alma dm 42 "收到"'},
                        output="ok",
                        title="alma dm",
                        metadata={},
                        time=TimeRangeCompacted(start=0, end=1),
                    ),
                )
            ],
        ),
    ]

    delivery = CurrentChatToolDeliveryInspector.collect(messages, inbound)

    assert delivery.suppress_direct_reply is True
    assert delivery.group_log_text is None


@pytest.mark.asyncio
async def test_group_pending_only_allows_original_requester(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(
        runtime=runtime,
        routing=IMRoutingConfig(restrict_group_interactions_to_requester=True),
    )
    channel = _CollectingChannel()
    service.register(channel)

    try:
        await service.handle_inbound(channel, _message(
            "@NekoBot help",
            sender_id="42",
            sender_name="Alice",
            metadata={"telegram_chat_type": "supergroup"},
        ))
        await _publish_question(route.project_dir)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        await service.handle_inbound(channel, _message(
            "Yes",
            sender_id="77",
            sender_name="Bob",
            metadata={"telegram_chat_type": "supergroup"},
        ))

        assert runtime.reply_question_calls == []
        assert "only be answered by Alice" in channel.sent[-1].text
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_group_messages_are_persisted_to_group_log_storage(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = _group_route_with_session(str(tmp_path), "session-group")
    runtime = _FakeRuntime(route, active=False)
    channel = _CollectingChannel()
    service = IMService(runtime=runtime)
    service.register(channel)

    captured: dict[str, list[str]] = {"inbound": [], "outbound": []}

    async def _record_inbound(message: IMInboundMessage) -> None:
        captured["inbound"].append(message.text)

    async def _record_outbound(conversation: IMConversationRef, text: str) -> None:
        captured["outbound"].append(f"{conversation.chat_id}:{text}")

    monkeypatch.setattr("we0_agent.core.im.service.GroupLogStorage.record_inbound", _record_inbound)
    monkeypatch.setattr("we0_agent.core.im.service.GroupLogStorage.record_outbound", _record_outbound)

    async def _run_prompt(route: IMRoute, inbound: IMInboundMessage) -> str | None:  # noqa: ARG001
        return "done"

    runtime.run_prompt = _run_prompt  # type: ignore[method-assign]

    inbound = IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="-100"),
        sender_id="42",
        sender_name="Alice",
        text="@NekoBot help",
        message_id="tg-group-1",
        metadata={"telegram_chat_type": "supergroup"},
    )

    try:
        await service.handle_inbound(channel, inbound)

        assert captured["inbound"] == ["@NekoBot help"]
        assert captured["outbound"] == ["-100:done"]
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_pending_permission_times_out_and_stale_callback_is_ignored(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(
        runtime=runtime,
        routing=IMRoutingConfig(pending_timeout_seconds=0.1),
    )
    channel = _CollectingChannel()
    service.register(channel)

    try:
        await service.handle_inbound(channel, _message("hello"))
        await _publish_permission(route.project_dir)
        await asyncio.sleep(0.2)

        assert runtime.reply_permission_calls == [("permission-1", "reject", None, route.project_dir)]
        assert "timed out and was rejected" in channel.sent[-1].text

        prior_enqueues = len(runtime.enqueue_calls)
        prior_runs = len(runtime.run_prompt_calls)
        result = await service.handle_inbound(channel, _message(
            "once",
            metadata={"telegram_update_type": "callback_query"},
        ))

        assert result.mode == "invalid_reply"
        assert len(runtime.enqueue_calls) == prior_enqueues
        assert len(runtime.run_prompt_calls) == prior_runs
        assert "no longer active" in channel.sent[-1].text
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_service_spawn_logs_background_task_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    service = IMService()
    seen: list[str] = []
    seen_exceptions: list[BaseException | None] = []

    class _Logger:
        def opt(self, *, exception=None, **kwargs):
            seen_exceptions.append(exception)
            return self

        @staticmethod
        def error(message: str, *args) -> None:
            seen.append(message.format(*args))

    async def _boom() -> None:
        raise RuntimeError("service failed")

    monkeypatch.setattr("we0_agent.core.im.background_tasks.logger", _Logger())

    task = service._spawn(_boom())
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert task.done()
    assert seen
    assert seen_exceptions
    assert isinstance(seen_exceptions[0], RuntimeError)
    assert "IM service background task failed (task=" in seen[0]


@pytest.mark.asyncio
async def test_service_forwards_completed_cron_reply_to_im(tmp_path, monkeypatch) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    parent_id = "message-cron-parent"
    assistant_id = "message-cron-assistant"

    async def _fake_parts(message_id: str):
        if message_id == parent_id:
            return [
                TextPart(
                    id="part-parent",
                    session_id="session-1",
                    message_id=parent_id,
                    text="say hello",
                    synthetic=True,
                    metadata={"source": "cron", "task_id": "job-1"},
                )
            ]
        if message_id == assistant_id:
            return [
                TextPart(
                    id="part-assistant",
                    session_id="session-1",
                    message_id=assistant_id,
                    text="hello from cron",
                )
            ]
        return []

    monkeypatch.setattr("we0_agent.core.im.service.Session.parts", _fake_parts)

    assistant = AssistantMessage(
        id=assistant_id,
        session_id="session-1",
        time=TimeCreatedCompleted(created=1.0, completed=2.0),
        parent_id=parent_id,
        model_id="gpt-test",
        provider_id="openai",
        agent="build",
        path=MessagePath(cwd=str(tmp_path), root=str(tmp_path)),
        finish="stop",
    )

    try:
        await service.handle_inbound(channel, _message("hello"))
        await _publish_completed_assistant(route.project_dir, assistant)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert len(channel.sent) == 1
        assert channel.sent[0].text == "hello from cron"

        await _publish_completed_assistant(route.project_dir, assistant)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert len(channel.sent) == 1
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_help_command_returns_without_running_agent_loop(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message(
            "/help",
            metadata={
                "telegram_command_name": "help",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text is not None
        assert "Available Telegram commands" in result.response_text
        assert runtime.run_prompt_calls == []
        assert len(channel.sent) == 1
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_stop_command_cancels_active_private_session(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message(
            "/stop",
            metadata={
                "telegram_command_name": "stop",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text == "Stopped the current generation."
        assert runtime.cancel_session_calls == [(route.project_dir, route.session_id)]
        assert runtime.run_prompt_calls == []
        assert channel.sent[-1].text == "Stopped the current generation."
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_stop_command_reports_when_nothing_is_running(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message(
            "/stop",
            metadata={
                "telegram_command_name": "stop",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text == "Nothing is currently running in this chat."
        assert runtime.cancel_session_calls == [(route.project_dir, route.session_id)]
        assert runtime.run_prompt_calls == []
        assert channel.sent[-1].text == "Nothing is currently running in this chat."
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_stop_command_in_group_requires_original_requester_or_admin(tmp_path) -> None:
    route = _group_route_with_session(str(tmp_path), "session-1")
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        await service.handle_inbound(channel, IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="-100"),
            sender_id="42",
            sender_name="Alice",
            text="alma help",
            message_id="tg-group-0",
            metadata={"telegram_chat_type": "supergroup"},
        ))

        result = await service.handle_inbound(channel, IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="-100"),
            sender_id="77",
            sender_name="Bob",
            text="/stop",
            message_id="tg-group-1",
            metadata={
                "telegram_chat_type": "supergroup",
                "telegram_command_name": "stop",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text is not None
        assert "Only the person who started this group interaction" in result.response_text
        assert runtime.cancel_session_calls == []
        assert runtime.enqueue_calls
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_new_command_starts_new_session_and_rebinds_target_for_regular_private_chat(tmp_path) -> None:
    route = _route_with_session(str(tmp_path), "session-1")
    new_route = _route_with_session(str(tmp_path), "session-2")
    runtime = _FakeRuntime(route, active=False, new_route=new_route)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message(
            "/new telegram title",
            metadata={
                "telegram_command_name": "new",
                "telegram_command_args": "telegram title",
                "telegram_command_targeted": True,
            },
        ))

        assert result.route == new_route
        assert runtime.start_new_session_calls == [
            (IMConversationRef(platform="telegram", chat_id="100"), route.project_dir, "telegram title")
        ]
        assert service._session_targets[(route.project_dir, "session-2")].session_id == "session-2"
        assert runtime.run_prompt_calls == []
        assert "Started a new session." in channel.sent[-1].text
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_new_command_is_rejected_for_regular_group_user(tmp_path) -> None:
    route = _group_route_with_session(str(tmp_path), "session-1")
    new_route = _group_route_with_session(str(tmp_path), "session-2")
    runtime = _FakeRuntime(route, active=False, new_route=new_route)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, IMInboundMessage(
            conversation=IMConversationRef(platform="telegram", chat_id="-100"),
            sender_id="42",
            sender_name="Neko",
            text="/new",
            message_id="tg-group-1",
            metadata={
                "telegram_chat_type": "supergroup",
                "telegram_command_name": "new",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text is not None
        assert "reserved for my owner/admin" in result.response_text
        assert runtime.start_new_session_calls == []
        assert runtime.run_prompt_calls == []
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_model_command_updates_current_session_model(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    async def _is_admin(channel, message) -> bool:
        return True

    monkeypatch.setattr(service.telegram_commands, "_is_admin_request", _is_admin)
    monkeypatch.setattr(
        "we0_agent.core.im.telegram_commands.model_card_manager",
        SimpleNamespace(
            resolve_model_ids=lambda selector, kind="chat", project_root=None: ("deepseek", "deepseek-reasoner"),
        ),
    )

    try:
        result = await service.handle_inbound(channel, _message(
            "/model deepseek/deepseek-reasoner",
            metadata={
                "telegram_command_name": "model",
                "telegram_command_args": "deepseek/deepseek-reasoner",
                "telegram_command_targeted": True,
            },
        ))

        assert result.route == route
        assert "Updated current project model." in channel.sent[-1].text
        assert route.session_id in channel.sent[-1].text
        assert runtime.run_prompt_calls == []
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_model_command_without_args_returns_picker_actions(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    async def _is_admin(channel, message) -> bool:
        return True

    monkeypatch.setattr(service.telegram_commands, "_is_admin_request", _is_admin)
    monkeypatch.setattr(
        "we0_agent.core.im.telegram_commands.model_card_manager",
        SimpleNamespace(
            default_provider_for_project=lambda _project_root: "openai",
            default_model_for_project=lambda _project_root: "gpt-5-mini",
            get_all_models=lambda kind="chat": [
                SimpleNamespace(provider_id="openai", id="gpt-5-mini"),
                SimpleNamespace(provider_id="anthropic", id="claude-sonnet"),
            ],
        ),
    )

    try:
        result = await service.handle_inbound(channel, _message(
            "/model",
            metadata={
                "telegram_command_name": "model",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.route == route
        assert "Current project model" in channel.sent[-1].text
        assert channel.sent[-1].actions
        assert channel.sent[-1].actions[0].value.startswith("/model ")
        assert runtime.run_prompt_calls == []
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_tasks_command_returns_task_snapshot_without_running_agent_loop(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    async def _is_admin(channel, message) -> bool:
        return True

    monkeypatch.setattr(service.telegram_commands, "_is_admin_request", _is_admin)

    try:
        result = await service.handle_inbound(channel, _message(
            "/tasks",
            metadata={
                "telegram_command_name": "tasks",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text is not None
        assert result.response_text == "No background tasks."
        assert runtime.run_prompt_calls == []
        assert channel.sent[-1].text == "No background tasks."
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_admin_command_is_rejected_for_regular_user(tmp_path) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    service.register(channel)

    try:
        result = await service.handle_inbound(channel, _message(
            "/model",
            metadata={
                "telegram_command_name": "model",
                "telegram_command_args": "",
                "telegram_command_targeted": True,
            },
        ))

        assert result.response_text == (
            "That command is reserved for my owner/admin. "
            "For normal chats, just talk to me naturally."
        )
        assert runtime.run_prompt_calls == []
        assert channel.sent[-1].text == result.response_text
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_group_message_wires_heartbeat_group_status_callbacks(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _group_route_with_session(str(tmp_path), "session-group")
    runtime = _FakeRuntime(route, active=True)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    channel.name = "telegram"
    service.register(channel)

    class _HeartbeatStub:
        def __init__(self) -> None:
            self.get_group_status = None
            self.clear_group_skipped = None
            self.send_to_telegram = None

        def set_get_group_status(self, cb) -> None:
            self.get_group_status = cb

        def set_clear_group_skipped(self, cb) -> None:
            self.clear_group_skipped = cb

        def set_send_to_telegram(self, cb) -> None:
            self.send_to_telegram = cb

    heartbeat = _HeartbeatStub()
    monkeypatch.setattr(
        "we0_agent.core.im.service.HeartbeatService.get_or_create",
        lambda **kwargs: heartbeat,
    )

    group_message = IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="-100"),
        sender_id="42",
        sender_name="Neko",
        text="hey alma",
        message_id="tg-group-1",
        metadata={"telegram_chat_type": "supergroup"},
    )

    try:
        await service.handle_inbound(channel, group_message)

        assert heartbeat.get_group_status is not None
        assert heartbeat.clear_group_skipped is not None
        assert heartbeat.send_to_telegram is not None

        status = heartbeat.get_group_status()
        assert status[0]["chatId"] == "-100"
        assert status[0]["skippedCount"] == 1
        assert status[0]["recentMessages"][-1]["text"] == "hey alma"

        heartbeat.clear_group_skipped("-100")
        cleared = heartbeat.get_group_status()
        assert cleared[0]["skippedCount"] == 0

        await heartbeat.send_to_telegram("999", "alert")
        assert channel.sent[-1].conversation.chat_id == "999"
        assert channel.sent[-1].text == "alert"
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_group_reply_resets_heartbeat_skipped_count(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _group_route_with_session(str(tmp_path), "session-group")
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    channel.name = "telegram"
    service.register(channel)

    class _HeartbeatStub:
        def __init__(self) -> None:
            self.get_group_status = None

        def set_get_group_status(self, cb) -> None:
            self.get_group_status = cb

        def set_clear_group_skipped(self, cb) -> None:
            pass

        def set_send_to_telegram(self, cb) -> None:
            pass

    heartbeat = _HeartbeatStub()
    monkeypatch.setattr(
        "we0_agent.core.im.service.HeartbeatService.get_or_create",
        lambda **kwargs: heartbeat,
    )

    group_message = IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="-100"),
        sender_id="42",
        sender_name="Neko",
        text="reply please",
        message_id="tg-group-2",
        metadata={"telegram_chat_type": "supergroup"},
    )

    try:
        await service.handle_inbound(channel, group_message)

        get_group_status = heartbeat.get_group_status
        assert get_group_status is not None
        status = get_group_status()
        assert status[0]["skippedCount"] == 0
        assert status[0]["recentMessages"][-1]["isBot"] is True
        assert status[0]["recentMessages"][-1]["text"] == "done"
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_group_reply_suppresses_direct_send_after_current_chat_tool_delivery(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    route = _group_route_with_session(str(tmp_path), "session-group")
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    channel.name = "telegram"
    service.register(channel)

    class _HeartbeatStub:
        def __init__(self) -> None:
            self.get_group_status = None

        def set_get_group_status(self, cb) -> None:
            self.get_group_status = cb

        def set_clear_group_skipped(self, cb) -> None:
            pass

        def set_send_to_telegram(self, cb) -> None:
            pass

    heartbeat = _HeartbeatStub()
    monkeypatch.setattr(
        "we0_agent.core.im.service.HeartbeatService.get_or_create",
        lambda **kwargs: heartbeat,
    )

    async def _detect_current_chat_tool_delivery(
        route: IMRoute,  # noqa: ARG001
        inbound: IMInboundMessage,  # noqa: ARG001
    ) -> CurrentChatToolDelivery:
        return CurrentChatToolDelivery(
            suppress_direct_reply=True,
            group_log_text="已经通过工具发到群里了",
        )

    runtime.detect_current_chat_tool_delivery = _detect_current_chat_tool_delivery  # type: ignore[method-assign]

    group_message = IMInboundMessage(
        conversation=IMConversationRef(platform="telegram", chat_id="-100"),
        sender_id="42",
        sender_name="Neko",
        text="reply please",
        message_id="tg-group-2",
        metadata={"telegram_chat_type": "supergroup"},
    )

    try:
        result = await service.handle_inbound(channel, group_message)

        assert result.response_text is None
        assert channel.sent == []
        get_group_status = heartbeat.get_group_status
        assert get_group_status is not None
        status = get_group_status()
        assert status[0]["skippedCount"] == 0
        assert status[0]["recentMessages"][-1]["isBot"] is True
        assert status[0]["recentMessages"][-1]["text"] == "已经通过工具发到群里了"
    finally:
        await service.stop_all()


@pytest.mark.asyncio
async def test_private_telegram_reply_includes_native_behavior_metadata(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    route = _route(str(tmp_path))
    runtime = _FakeRuntime(route, active=False)
    service = IMService(runtime=runtime)
    channel = _CollectingChannel()
    channel.name = "telegram"
    service.register(channel)

    async def _plan_reply(*, inbound, response_text: str) -> TelegramNativePlan:
        assert response_text == "done"
        return TelegramNativePlan(
            chat_action="typing",
            reaction_emoji="❤️",
            sticker_file_id="sticker-1",
        )

    monkeypatch.setattr(service._telegram_native, "plan_reply", _plan_reply)

    try:
        await service.handle_inbound(channel, _message("thanks"))

        assert channel.sent[-1].metadata["telegram_chat_action"] == "typing"
        assert channel.sent[-1].metadata["telegram_reaction"] == "❤️"
        assert channel.sent[-1].metadata["telegram_sticker_file_id"] == "sticker-1"
    finally:
        await service.stop_all()
