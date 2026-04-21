from __future__ import annotations

import asyncio
import copy
import importlib
import inspect
from collections.abc import Mapping
from typing import Any, Callable, Dict, List, cast

from pydantic import BaseModel, ConfigDict

from we0_agent.core.bus.bus import Bus, BusMessage
from we0_agent.core.plugins.plugin_config_loader import (
    clear_plugin_config_loader_cache,
    get_plugin_config_loader,
)
from we0_agent.core.plugins.types import (
    EventHookInput,
    HookName,
    Plugin,
    PluginHookMap,
    PluginInstance,
    PluginContext,
    SUPPORTED_HOOK_NAMES,
)
from we0_agent.core.project.instance import Instance

_DEFAULT_SCOPE_KEY = "default"
_HOOK_METHOD_NAMES: dict[str, str] = {
    "chat.message": "chat_message",
    "chat.params": "chat_params",
    "chat.headers": "chat_headers",
    "command.execute.before": "command_execute_before",
    "tool.execute.before": "tool_execute_before",
    "tool.execute.after": "tool_execute_after",
    "shell.env": "shell_env",
    "tool.definition": "tool_definition",
    "experimental.chat.messages.transform": "experimental_chat_messages_transform",
    "experimental.chat.system.transform": "experimental_chat_system_transform",
    "experimental.session.compacting": "experimental_session_compacting",
    "experimental.text.complete": "experimental_text_complete",
}


class RegisteredPlugin(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str
    factory: Plugin


class PluginManager:
    _definitions: List[RegisteredPlugin] = []
    _plugins_by_scope: Dict[str, List[PluginInstance]] = {}
    _lock: asyncio.Lock = asyncio.Lock()
    _config_loaded: bool = False
    _bus_unsubscribe: Callable[[], None] | None = None

    @staticmethod
    def register(plugin: Plugin, *, name: str) -> None:
        PluginManager._definitions = [item for item in PluginManager._definitions if item.name != name]
        PluginManager._definitions.append(RegisteredPlugin(name=name, factory=plugin))
        PluginManager._plugins_by_scope.clear()

    @staticmethod
    def reset() -> None:
        if PluginManager._bus_unsubscribe is not None:
            PluginManager._bus_unsubscribe()
            PluginManager._bus_unsubscribe = None
        PluginManager._close_cached_plugins()
        PluginManager._definitions.clear()
        PluginManager._plugins_by_scope.clear()
        PluginManager._config_loaded = False
        clear_plugin_config_loader_cache()

    @staticmethod
    async def init() -> None:
        PluginManager._ensure_config_loaded()
        PluginManager._ensure_bus_subscription()
        await PluginManager._plugins_for_scope()

    @staticmethod
    async def trigger(name: HookName, _input: Any, output: Any) -> Any:
        PluginManager._ensure_config_loaded()
        plugins = await PluginManager._plugins_for_scope()
        for plugin in plugins:
            await PluginManager._invoke_hook(plugin, name, _input, output)
        return output

    @staticmethod
    def registered() -> List[str]:
        return [item.name for item in PluginManager._definitions]

    @staticmethod
    def _ensure_config_loaded() -> None:
        if PluginManager._config_loaded:
            return
        config = get_plugin_config_loader()
        for name, entry in config.get_enabled_plugins().items():
            PluginManager.register(entry.load(), name=name)
        # Built-in plugins that are always active (not user-configurable)
        PluginManager._register_builtin_plugins()
        PluginManager._config_loaded = True

    # ------------------------------------------------------------------
    # Built-in must table — system-critical plugins, not user-configurable.
    # Only active for TUI/ACP modes (IM has its own memory pipeline).
    # ------------------------------------------------------------------

    _BUILTIN_MUST_TABLE: List[tuple[str, str]] = [
        # (name, import_path)
    ]

    @staticmethod
    def _register_builtin_plugins() -> None:
        """Register system-critical plugins from the must table.

        These are always active regardless of user settings. They are loaded
        after user-configured plugins so user plugins can layer on top.
        """
        registered_names = {item.name for item in PluginManager._definitions}
        for name, import_path in PluginManager._BUILTIN_MUST_TABLE:
            if name in registered_names:
                continue
            module_path, _, attr_name = import_path.rpartition(":")
            try:
                module = importlib.import_module(module_path)
                factory = getattr(module, attr_name)
                PluginManager.register(factory, name=name)
            except Exception as exc:
                from loguru import logger
                logger.warning("[PluginManager] failed to load builtin {}: {}", name, exc)

    @staticmethod
    def _ensure_bus_subscription() -> None:
        if PluginManager._bus_unsubscribe is not None:
            return
        try:
            PluginManager._bus_unsubscribe = Bus.subscribe_all(PluginManager._dispatch_bus_event)
        except LookupError:
            PluginManager._bus_unsubscribe = None

    @staticmethod
    def _current_scope_key() -> str:
        try:
            return Instance.directory()
        except LookupError:
            return _DEFAULT_SCOPE_KEY

    @staticmethod
    def _current_context() -> PluginContext:
        try:
            return PluginContext(
                directory=Instance.directory(),
                worktree=Instance.worktree(),
                project=Instance.project(),
            )
        except LookupError:
            return PluginContext()

    @staticmethod
    async def _run_hook(result: Any) -> None:
        if inspect.isawaitable(result):
            await result

    @staticmethod
    def _plugin_hook_map(plugin: object) -> PluginHookMap | None:
        if not isinstance(plugin, Mapping):
            return None
        return cast(PluginHookMap, plugin)

    @staticmethod
    async def _invoke_hook(plugin: PluginInstance, name: HookName, _input: Any, output: Any) -> None:
        hook_map = PluginManager._plugin_hook_map(plugin)
        if hook_map is not None:
            mapped = hook_map.get(name)
            if callable(mapped):
                await PluginManager._run_hook(mapped(_input, output))
            return

        method_name = _HOOK_METHOD_NAMES.get(name)
        if method_name is None:
            return
        method = getattr(plugin, method_name, None)
        if callable(method):
            await PluginManager._run_hook(method(_input, output))

    @staticmethod
    async def _dispatch_bus_event(message: BusMessage[Any]) -> None:
        PluginManager._ensure_config_loaded()
        event_payload = PluginManager._serialize_bus_event(message)
        plugins = await PluginManager._plugins_for_scope()
        for plugin in plugins:
            await PluginManager._invoke_event_hook(plugin, event_payload)

    @staticmethod
    async def _invoke_event_hook(plugin: PluginInstance, event_payload: dict[str, Any]) -> None:
        hook_map = PluginManager._plugin_hook_map(plugin)
        if hook_map is not None:
            generic = hook_map.get("event")
            if callable(generic):
                await PluginManager._run_hook(generic(EventHookInput(event=copy.deepcopy(event_payload))))
            return

        event_method = getattr(plugin, "event", None)
        if callable(event_method):
            await PluginManager._run_hook(event_method(EventHookInput(event=copy.deepcopy(event_payload))))

    @staticmethod
    async def _plugins_for_scope() -> List[PluginInstance]:
        scope_key = PluginManager._current_scope_key()
        cached = PluginManager._plugins_by_scope.get(scope_key)
        if cached is not None:
            return cached

        async with PluginManager._lock:
            cached = PluginManager._plugins_by_scope.get(scope_key)
            if cached is not None:
                return cached

            context = PluginManager._current_context()
            plugins: List[PluginInstance] = []
            for registered in PluginManager._definitions:
                resolved = registered.factory(context)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
                plugins.append(PluginManager._validate_plugin(registered.name, resolved))
            PluginManager._plugins_by_scope[scope_key] = plugins
            return plugins

    @staticmethod
    def _validate_plugin(name: str, plugin: object) -> PluginInstance:
        hook_map = PluginManager._plugin_hook_map(plugin)
        if hook_map is not None:
            if len(hook_map) == 0:
                return cast(PluginInstance, hook_map)
            for hook_name in SUPPORTED_HOOK_NAMES:
                if callable(hook_map.get(hook_name)):
                    return cast(PluginInstance, hook_map)
            if callable(hook_map.get("event")):
                return cast(PluginInstance, hook_map)
        else:
            for method_name in _HOOK_METHOD_NAMES.values():
                if callable(getattr(plugin, method_name, None)):
                    return cast(PluginInstance, plugin)
            if callable(getattr(plugin, "event", None)):
                return cast(PluginInstance, plugin)
        supported = ", ".join(sorted(SUPPORTED_HOOK_NAMES))
        raise ValueError(f"Plugin {name} must implement at least one supported hook: {supported}, event")

    @staticmethod
    def _close_cached_plugins() -> None:
        for plugins in PluginManager._plugins_by_scope.values():
            for plugin in plugins:
                PluginManager._close_plugin(plugin)

    @staticmethod
    def _close_plugin(plugin: PluginInstance) -> None:
        close = getattr(plugin, "close", None)
        if callable(close):
            result = close()
            if not inspect.isawaitable(result):
                return

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(result)
                return
            loop.create_task(result)
            return

        close_nowait = getattr(plugin, "close_nowait", None)
        if callable(close_nowait):
            close_nowait()

    @staticmethod
    def _serialize_bus_event(message: BusMessage[Any]) -> dict[str, Any]:
        return {
            "type": message.type,
            "properties": PluginManager._camelize_keys(PluginManager._dump_jsonable(message.payload)),
        }

    @staticmethod
    def _dump_jsonable(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        return value

    @staticmethod
    def _camelize_keys(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                PluginManager._camelize_key(str(key)): PluginManager._camelize_keys(val)
                for key, val in value.items()
            }
        if isinstance(value, list):
            return [PluginManager._camelize_keys(item) for item in value]
        return value

    @staticmethod
    def _camelize_key(key: str) -> str:
        if "_" not in key:
            return key
        parts = [part for part in key.split("_") if part]
        if not parts:
            return key

        def _segment(part: str, *, first: bool) -> str:
            lowered = part.lower()
            if lowered == "id":
                return "id" if first else "ID"
            if lowered == "ids":
                return "ids" if first else "IDs"
            if lowered == "url":
                return "url" if first else "URL"
            if lowered == "urls":
                return "urls" if first else "URLs"
            if first:
                return lowered
            return lowered[:1].upper() + lowered[1:]

        return "".join(_segment(part, first=index == 0) for index, part in enumerate(parts))
