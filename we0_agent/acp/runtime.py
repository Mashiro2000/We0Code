from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import acp
from acp.schema import ModelInfo, PlanEntry, SessionModeState, SessionModelState

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.common.domain.entities.bus_message import SessionInfo
from we0_agent.common.domain.entities.permission import PermissionRule, Ruleset
from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.common.domain.entities.todos import TodoInfo
from we0_agent.core.permission.permission import PermissionNext, get_permission_state
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.task import TaskSession
from we0_agent.core.session.todo import TodoSession
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.task_storage import TaskStorageState
from we0_agent.core.storage.todo_storage import TodoStorageState
from . import modes as session_modes
from .bridge import ACPStreamBridge
from .config_options import PermissionMode
from .models import DemoSession, PromptBlock, PromptTurnRuntimeResult
from .plan_updates import build_plan_entries, build_todo_plan_entries


async def run_in_project(
        cwd: str,
        fn: Callable[[], Awaitable[Any]],
        *,
        bootstrap: Callable[[], Awaitable[None]],
) -> Any:
    return await Instance.provide(cwd, fn, init=bootstrap)


async def bootstrap_project_runtime() -> None:
    await instance_bootstrap()
    await storage_db.init()
    state = get_permission_state()
    if not state["approved"]:
        state["approved"].extend(PermissionNext.from_config({
            Constants.PermissionNames.ALL: "allow",
            Constants.PermissionNames.WRITE: "ask",
            Constants.PermissionNames.EDIT: "ask",
        }))


async def create_runtime_session() -> str:
    row = await Session.create()
    return row.id


async def create_runtime_session_info() -> SessionInfo:
    row = await Session.create()
    return Session.from_row(row)


def _coerce_permission_rules(value: Any) -> Ruleset | None:
    if not isinstance(value, list):
        return None

    rules: Ruleset = []
    for item in value:
        try:
            rule = item if isinstance(item, PermissionRule) else PermissionRule.model_validate(item)
        except Exception:
            return None
        rules.append(rule)
    return rules


async def create_runtime_fork_session_info(parent_info: SessionInfo) -> SessionInfo:
    inherited_permission = _coerce_permission_rules(parent_info.permission)
    fork_title = f"Fork of {parent_info.title}" if parent_info.title else None
    row = await Session.create(
        parent_id=parent_info.id,
        title=fork_title,
        permission=inherited_permission,
    )
    return Session.from_row(row)


async def session_exists(session_id: str) -> bool:
    return await Session.get(session_id) is not None


async def get_runtime_session_info(session_id: str) -> SessionInfo | None:
    row = await Session.get(session_id)
    if row is None:
        return None
    return Session.from_row(row)


async def list_runtime_sessions(*, directory: str | None = None) -> list[SessionInfo]:
    return await Session.list(directory=directory)


async def delete_runtime_session(session_id: str) -> None:
    await Session.delete(session_id)


async def stream_runtime_session_messages(session_id: str) -> list[MessageWithParts]:
    return await Session.stream_messages(session_id)


def cancel_runtime_session(session_id: str) -> None:
    SessionPrompt.cancel(session_id)


def default_message_model() -> MessageModel:
    manager = model_card_manager
    model_card = manager.find_model(manager.default_model, manager.default_provider)
    return MessageModel(
        provider_id=model_card.provider_id or "",
        model_id=model_card.id,
    )


def acp_model_id(model: MessageModel) -> str:
    provider_id = model.provider_id.strip()
    if not provider_id:
        return model.model_id
    return f"{provider_id}:{model.model_id}"


def _model_info_from_message_model(model: MessageModel) -> ModelInfo:
    try:
        card = model_card_manager.find_model(model.model_id, model.provider_id, kind="chat")
    except KeyError:
        return ModelInfo(
            model_id=acp_model_id(model),
            name=acp_model_id(model),
        )

    provider_suffix = f" ({card.provider_id})" if card.provider_id else ""
    return ModelInfo(
        model_id=acp_model_id(model),
        name=f"{card.name}{provider_suffix}",
        description=card.description or None,
    )


def session_model_state(current_model: MessageModel) -> SessionModelState:
    available_models: list[ModelInfo] = []
    seen_ids: set[str] = set()

    for model in model_card_manager.get_all_models(kind="chat"):
        provider_id = model.provider_id or ""
        model_ref = MessageModel(provider_id=provider_id, model_id=model.id)
        info = _model_info_from_message_model(model_ref)
        if info.model_id in seen_ids:
            continue
        seen_ids.add(info.model_id)
        available_models.append(info)

    current_model_id = acp_model_id(current_model)
    if current_model_id not in seen_ids:
        available_models.insert(0, _model_info_from_message_model(current_model))

    return SessionModelState(
        available_models=available_models,
        current_model_id=current_model_id,
    )


def resolve_message_model(selector: str) -> MessageModel:
    card = model_card_manager.resolve_model_selector(selector, kind="chat")
    return MessageModel(
        provider_id=card.provider_id or "",
        model_id=card.id,
    )


async def get_runtime_session_model(session_id: str) -> MessageModel | None:
    try:
        return await Session.get_last_model(session_id)
    except RuntimeError:
        return None


async def session_plan_entries(session_id: str) -> list[PlanEntry]:
    todo_base_dir = await TodoStorageState.get_base_dir()
    if todo_base_dir.joinpath(session_id).with_suffix(".json").exists():
        todos = await TodoSession.get(session_id)
        if todos:
            return build_todo_plan_entries(todos)
    task_base_dir = await TaskStorageState.get_base_dir()
    if not task_base_dir.joinpath(session_id).exists():
        return []
    return build_plan_entries(await TaskSession.list_all(session_id))


def _task_sort_key(task: TaskV2) -> tuple[int, str]:
    try:
        return (0, f"{int(task.id):09d}")
    except ValueError:
        return (1, task.id)


def format_session_tasks(tasks: list[TaskV2]) -> str:
    if not tasks:
        return "No tracked tasks for this session."

    sorted_tasks = sorted(tasks, key=_task_sort_key)
    completed_ids = {task.id for task in sorted_tasks if task.status == "completed"}
    lines = ["Tracked tasks:"]

    for task in sorted_tasks:
        line = f"- #{task.id} [{task.status}] {task.subject}"
        active_blockers = [blocked_id for blocked_id in task.blocked_by if blocked_id not in completed_ids]
        if active_blockers:
            line += f" (blocked by: {', '.join(f'#{item}' for item in active_blockers)})"
        if task.owner:
            line += f" [owner: {task.owner}]"
        lines.append(line)

    pending = sum(1 for task in sorted_tasks if task.status == "pending")
    in_progress = sum(1 for task in sorted_tasks if task.status == "in_progress")
    completed = sum(1 for task in sorted_tasks if task.status == "completed")
    lines.append("")
    lines.append(
        f"Summary: {pending} pending, {in_progress} in_progress, {completed} completed"
    )
    return "\n".join(lines)


async def session_task_summary(session_id: str) -> str:
    task_base_dir = await TaskStorageState.get_base_dir()
    if not task_base_dir.joinpath(session_id).exists():
        return "No tracked tasks for this session."
    return format_session_tasks(await TaskSession.list_all(session_id))


def _todo_sort_key(todo: TodoInfo) -> tuple[int, str]:
    try:
        return (0, f"{int(todo.id):09d}")
    except ValueError:
        return (1, todo.id)


def format_session_todos(todos: list[TodoInfo]) -> str:
    if not todos:
        return "No todos for this session."

    sorted_todos = sorted(todos, key=_todo_sort_key)
    lines = ["Todo list:"]
    for todo in sorted_todos:
        lines.append(f"- #{todo.id} [{todo.status}] [{todo.priority}] {todo.content}")

    pending = sum(1 for todo in sorted_todos if todo.status == "pending")
    in_progress = sum(1 for todo in sorted_todos if todo.status == "in_progress")
    completed = sum(1 for todo in sorted_todos if todo.status == "completed")
    cancelled = sum(1 for todo in sorted_todos if todo.status == "cancelled")
    lines.append("")
    lines.append(
        "Summary: "
        f"{pending} pending, {in_progress} in_progress, {completed} completed, {cancelled} cancelled"
    )
    return "\n".join(lines)


async def session_todo_summary(session_id: str) -> str:
    todo_base_dir = await TodoStorageState.get_base_dir()
    if not todo_base_dir.joinpath(session_id).with_suffix(".json").exists():
        return "No todos for this session."
    return format_session_todos(await TodoSession.get(session_id))


async def default_session_mode_id() -> str:
    return await session_modes.default_session_mode_id()


async def get_runtime_session_mode_id(session_id: str) -> str:
    return await session_modes.resolve_runtime_session_mode_id(session_id)


async def is_session_mode_id(mode_id: str) -> bool:
    return await session_modes.is_session_mode_id(mode_id)


async def session_mode_state(current_mode_id: str) -> SessionModeState:
    available_modes = await session_modes.list_session_modes()
    return session_modes.session_mode_state(
        available_modes=available_modes,
        current_mode_id=current_mode_id,
    )


async def run_runtime_prompt(
        session: DemoSession,
        prompt: list[PromptBlock],
        *,
        model: MessageModel,
        prompt_parts_loader: Callable[[list[PromptBlock]], Awaitable[list[Any]]],
        agent_override: str | None = None,
) -> MessageWithParts | None:
    prompt_input = PromptInput(
        session_id=session.session_id,
        model=model,
        parts=await prompt_parts_loader(prompt),
        agent=agent_override or session.mode_id,
        mode=AgentMode.TUI,
        source=ChannelSource.ACP,
    )
    return await SessionPrompt.prompt(prompt_input)


async def run_runtime_prompt_parts(
        session: DemoSession,
        parts: list[Any],
        *,
        model: MessageModel,
        agent_override: str | None = None,
) -> MessageWithParts | None:
    prompt_input = PromptInput(
        session_id=session.session_id,
        model=model,
        parts=parts,
        agent=agent_override or session.mode_id,
        mode=AgentMode.TUI,
        source=ChannelSource.ACP,
    )
    return await SessionPrompt.prompt(prompt_input)


async def run_runtime_prompt_turn(
        *,
        client: acp.Client,
        session: DemoSession,
        run_prompt: Callable[[], Awaitable[MessageWithParts | None]],
        on_mode_change: Callable[[str], Awaitable[None]] | None = None,
        on_permission_mode_change: Callable[[PermissionMode], Awaitable[None]] | None = None,
) -> PromptTurnRuntimeResult:
    bridge = ACPStreamBridge(
        client=client,
        session_id=session.session_id,
        base_cost=session.accumulated_cost,
        config=session.config,
        plan_loader=lambda: session_plan_entries(session.session_id),
        on_mode_change=on_mode_change,
        on_permission_mode_change=on_permission_mode_change,
    )
    bridge.subscribe()
    try:
        result = await run_prompt()
    finally:
        await bridge.aclose()

    return PromptTurnRuntimeResult(
        result=result,
        visible_output_emitted=bridge.visible_output_emitted,
    )
