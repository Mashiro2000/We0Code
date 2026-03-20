from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Literal, overload

from pydantic import BaseModel, ConfigDict

from we0_agent.core.plugins.plugin_config_loader import (
    clear_plugin_config_loader_cache,
    get_plugin_config_loader,
)
from we0_agent.core.plugins.types import (
    HookName,
    LLMHeadersHookInput,
    LLMHeadersHookOutput,
    LLMParamsHookInput,
    LLMParamsHookOutput,
    LLMResponseHookInput,
    LLMResponseHookOutput,
    Plugin,
    PluginInstance,
    PluginContext,
    SUPPORTED_HOOK_NAMES,
    SupportsLLMHeadersHook,
    SupportsLLMParamsHook,
    SupportsLLMResponseHook,
    SupportsToolExecuteAfterHook,
    SupportsToolExecuteBeforeHook,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
)
from we0_agent.core.project.instance import Instance

_DEFAULT_SCOPE_KEY = "default"


class RegisteredPlugin(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str
    factory: Plugin


class PluginManager:
    _definitions: List[RegisteredPlugin] = []
    _plugins_by_scope: Dict[str, List[PluginInstance]] = {}
    _lock: asyncio.Lock = asyncio.Lock()
    _config_loaded: bool = False

    @staticmethod
    def register(plugin: Plugin, *, name: str) -> None:
        PluginManager._definitions = [item for item in PluginManager._definitions if item.name != name]
        PluginManager._definitions.append(RegisteredPlugin(name=name, factory=plugin))
        PluginManager._plugins_by_scope.clear()

    @staticmethod
    def reset() -> None:
        PluginManager._definitions.clear()
        PluginManager._plugins_by_scope.clear()
        PluginManager._config_loaded = False
        clear_plugin_config_loader_cache()

    @staticmethod
    async def init() -> None:
        PluginManager._ensure_config_loaded()
        await PluginManager._plugins_for_scope()

    @staticmethod
    @overload
    async def trigger(
            name: Literal["llm.params"],
            _input: LLMParamsHookInput,
            output: LLMParamsHookOutput,
    ) -> LLMParamsHookOutput:
        ...

    @staticmethod
    @overload
    async def trigger(
            name: Literal["llm.headers"],
            _input: LLMHeadersHookInput,
            output: LLMHeadersHookOutput,
    ) -> LLMHeadersHookOutput:
        ...

    @staticmethod
    @overload
    async def trigger(
            name: Literal["llm.response"],
            _input: LLMResponseHookInput,
            output: LLMResponseHookOutput,
    ) -> LLMResponseHookOutput:
        ...

    @staticmethod
    @overload
    async def trigger(
            name: Literal["tool.execute.before"],
            _input: ToolExecuteBeforeHookInput,
            output: ToolExecuteBeforeHookOutput,
    ) -> ToolExecuteBeforeHookOutput:
        ...

    @staticmethod
    @overload
    async def trigger(
            name: Literal["tool.execute.after"],
            _input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
    ) -> ToolExecuteAfterHookOutput:
        ...

    @staticmethod
    async def trigger(name: HookName, _input: Any, output: Any) -> Any:
        PluginManager._ensure_config_loaded()
        plugins = await PluginManager._plugins_for_scope()
        match name:
            case "llm.params":
                for plugin in plugins:
                    if isinstance(plugin, SupportsLLMParamsHook):
                        await PluginManager._run_hook(plugin.llm_params(_input, output))
            case "llm.headers":
                for plugin in plugins:
                    if isinstance(plugin, SupportsLLMHeadersHook):
                        await PluginManager._run_hook(plugin.llm_headers(_input, output))
            case "llm.response":
                for plugin in plugins:
                    if isinstance(plugin, SupportsLLMResponseHook):
                        await PluginManager._run_hook(plugin.llm_response(_input, output))
            case "tool.execute.before":
                for plugin in plugins:
                    if isinstance(plugin, SupportsToolExecuteBeforeHook):
                        await PluginManager._run_hook(plugin.tool_execute_before(_input, output))
            case "tool.execute.after":
                for plugin in plugins:
                    if isinstance(plugin, SupportsToolExecuteAfterHook):
                        await PluginManager._run_hook(plugin.tool_execute_after(_input, output))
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
        PluginManager._config_loaded = True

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
        if (
                isinstance(plugin, SupportsLLMParamsHook)
                or isinstance(plugin, SupportsLLMHeadersHook)
                or isinstance(plugin, SupportsLLMResponseHook)
                or isinstance(plugin, SupportsToolExecuteBeforeHook)
                or isinstance(plugin, SupportsToolExecuteAfterHook)
        ):
            return plugin
        supported = ", ".join(sorted(SUPPORTED_HOOK_NAMES))
        raise ValueError(f"Plugin {name} must implement at least one supported hook: {supported}")
