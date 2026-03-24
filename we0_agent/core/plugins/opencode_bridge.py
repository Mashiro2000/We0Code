from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Literal, TypeVar, cast, get_args

from pydantic import BaseModel, TypeAdapter

from we0_agent.core.plugins.types import Plugin, PluginContext, RuntimeHookName

_RUNTIME_HOOK_NAMES: frozenset[str] = frozenset(get_args(RuntimeHookName))
_TS_PLUGIN_SUFFIXES = {".ts", ".mts", ".cts", ".tsx"}
_BRIDGE_SCRIPT = Path(__file__).with_name("opencode_bridge.mjs")
_JS_RUNTIME = Literal["auto", "node", "bun"]
_BUN_API_PATTERN = re.compile(r"\bBun\s*\.")
_T = TypeVar("_T", bound=BaseModel)


def load_opencode_plugin(
        entry: str | Path,
        *,
        export_name: str | None = None,
        runtime: _JS_RUNTIME = "auto",
) -> Plugin:
    entry_path = Path(entry).expanduser()

    async def _factory(context: PluginContext) -> "_OpenCodeBridgePlugin":
        plugin = _OpenCodeBridgePlugin(
            entry_path=entry_path,
            export_name=export_name,
            runtime=runtime,
            context=context,
        )
        await plugin.init()
        return plugin

    return _factory


class _OpenCodeBridgePlugin(Mapping[str, Callable[..., Any]]):
    def __init__(
            self,
            *,
            entry_path: Path,
            export_name: str | None,
            runtime: _JS_RUNTIME,
            context: PluginContext,
    ) -> None:
        self._entry_path = entry_path
        self._export_name = export_name
        self._runtime = runtime
        self._context = context
        self._hooks: dict[str, Callable[..., Any]] = {}
        self._lock = asyncio.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: list[str] = []
        self._stderr_lock = threading.Lock()

    def __getitem__(self, key: str) -> Callable[..., Any]:
        return self._hooks[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._hooks)

    def __len__(self) -> int:
        return len(self._hooks)

    async def init(self) -> None:
        if self._hooks:
            return
        response = await self._request(
            {
                "type": "init",
                "entry": str(self._entry_path.resolve()),
                "export": self._export_name,
                "context": self._serialize_context(),
            }
        )
        hooks = response.get("hooks")
        if not isinstance(hooks, list):
            raise RuntimeError("Invalid opencode bridge init response: missing hook list")
        self._hooks = {
            hook_name: (
                self._build_runtime_hook_handler(hook_name)
                if hook_name in _RUNTIME_HOOK_NAMES
                else self._build_event_hook_handler(hook_name)
            )
            for hook_name in hooks
            if isinstance(hook_name, str)
        }

    async def close(self) -> None:
        process = self._process
        stderr_thread = self._stderr_thread
        self._process = None
        self._stderr_thread = None
        if process is not None:
            await asyncio.to_thread(self._terminate_process, process)
        if stderr_thread is not None:
            await asyncio.to_thread(stderr_thread.join, 0.5)

    def close_nowait(self) -> None:
        process = self._process
        self._process = None
        stderr_thread = self._stderr_thread
        self._stderr_thread = None
        if process is not None:
            self._terminate_process(process)
        if stderr_thread is not None:
            stderr_thread.join(timeout=0.2)

    def _serialize_context(self) -> dict[str, Any]:
        project = self._context.project.model_dump(mode="json") if self._context.project is not None else None
        directory = self._context.directory or self._context.worktree
        worktree = self._context.worktree or directory
        if directory is None and project is not None:
            directory = project.get("worktree")
        if worktree is None and project is not None:
            worktree = project.get("worktree")
        return {
            "directory": directory,
            "worktree": worktree,
            "project": project,
        }

    def _build_runtime_hook_handler(self, hook_name: str) -> Callable[[Any, Any], Any]:
        async def _invoke(_input: Any, output: Any) -> None:
            response = await self._request(
                {
                    "type": "invoke",
                    "hook": hook_name,
                    "input": _dump_jsonable(_input),
                    "output": _dump_jsonable(output),
                }
            )
            payload = response.get("output")
            if not isinstance(payload, dict):
                raise RuntimeError(f"Invalid opencode bridge invoke response for {hook_name}: missing output")
            validated = _coerce_output_model(hook_name, output, payload)
            for field_name in validated.__class__.model_fields:
                setattr(output, field_name, getattr(validated, field_name))

        return _invoke

    def _build_event_hook_handler(self, hook_name: str) -> Callable[[Any], Any]:
        async def _invoke(_input: Any) -> None:
            await self._request(
                {
                    "type": "event",
                    "hook": hook_name,
                    "input": _dump_jsonable(_input),
                }
            )

        return _invoke

    async def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            await self._ensure_process()
            process = self._process
            if process is None or process.stdin is None or process.stdout is None:
                raise RuntimeError("Failed to start opencode bridge process")

            raw = json.dumps(payload, ensure_ascii=False) + "\n"
            try:
                line = await asyncio.to_thread(self._request_sync, process, raw)
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                raise RuntimeError(self._bridge_failure_message("bridge I/O closed unexpectedly")) from exc
            if not line:
                raise RuntimeError(self._bridge_failure_message("bridge stdout closed unexpectedly"))

            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                raw_line = line.rstrip()
                raise RuntimeError(
                    self._bridge_failure_message(f"bridge returned non-JSON output: {raw_line}")
                ) from exc

            if response.get("ok") is True:
                return cast(dict[str, Any], response)

            error = response.get("error")
            message = "opencode bridge request failed"
            if isinstance(error, dict):
                bridge_message = error.get("message")
                if isinstance(bridge_message, str) and bridge_message.strip():
                    message = bridge_message.strip()
            raise RuntimeError(self._bridge_failure_message(message))

    async def _ensure_process(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        if not self._entry_path.exists():
            raise FileNotFoundError(f"opencode plugin entry does not exist: {self._entry_path}")

        runtime_name, runtime_binary = _resolve_js_runtime(self._entry_path, preferred=self._runtime)
        args = _build_bridge_command(runtime_name, runtime_binary, self._entry_path)
        self._process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=os.environ.copy(),
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        with self._stderr_lock:
            self._stderr_tail.clear()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self._process,),
            daemon=True,
        )
        self._stderr_thread.start()

    def _drain_stderr(self, process: subprocess.Popen[str]) -> None:
        stderr = process.stderr
        if stderr is None:
            return
        try:
            for line in stderr:
                decoded = line.rstrip()
                if not decoded:
                    continue
                with self._stderr_lock:
                    self._stderr_tail.append(decoded)
                    if len(self._stderr_tail) > 40:
                        self._stderr_tail = self._stderr_tail[-40:]
        except ValueError:
            return

    def _bridge_failure_message(self, message: str) -> str:
        with self._stderr_lock:
            stderr = "\n".join(self._stderr_tail[-10:]).strip()
        if not stderr:
            return f"opencode bridge error: {message}"
        return f"opencode bridge error: {message}\nBridge stderr:\n{stderr}"

    @staticmethod
    def _request_sync(process: subprocess.Popen[str], payload: str) -> str:
        stdin = process.stdin
        stdout = process.stdout
        if stdin is None or stdout is None:
            raise RuntimeError("bridge stdio is unavailable")
        stdin.write(payload)
        stdin.flush()
        return stdout.readline()

    @staticmethod
    def _terminate_process(process: subprocess.Popen[str]) -> None:
        stdin = process.stdin
        stdout = process.stdout
        stderr = process.stderr
        if stdin is not None and not stdin.closed:
            try:
                stdin.close()
            except OSError:
                pass
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        if stdout is not None and not stdout.closed:
            try:
                stdout.close()
            except OSError:
                pass
        if stderr is not None and not stderr.closed:
            try:
                stderr.close()
            except OSError:
                pass


def _build_bridge_command(runtime_name: Literal["node", "bun"], runtime_binary: str, entry_path: Path) -> list[str]:
    if runtime_name == "bun":
        return [runtime_binary, str(_BRIDGE_SCRIPT)]

    args = [runtime_binary]
    if entry_path.suffix.lower() in _TS_PLUGIN_SUFFIXES:
        args.append("--experimental-transform-types")
    args.append(str(_BRIDGE_SCRIPT))
    return args


def _resolve_js_runtime(
        entry_path: Path,
        *,
        preferred: _JS_RUNTIME = "auto",
) -> tuple[Literal["node", "bun"], str]:
    if preferred == "node":
        return "node", _resolve_node_binary()
    if preferred == "bun":
        return "bun", _resolve_bun_binary()

    if _entry_uses_bun_api(entry_path):
        bun_binary = _find_bun_binary()
        if bun_binary:
            return "bun", bun_binary
        raise RuntimeError(
            "bun is required to run this opencode-compatible plugin because it references Bun APIs"
        )

    node_binary = _find_node_binary()
    if node_binary:
        return "node", node_binary

    bun_binary = _find_bun_binary()
    if bun_binary:
        return "bun", bun_binary

    raise RuntimeError("node or bun is required to run opencode-compatible plugins")


def _entry_uses_bun_api(entry_path: Path) -> bool:
    try:
        source = entry_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return bool(_BUN_API_PATTERN.search(source))


def _find_node_binary() -> str | None:
    configured = os.environ.get("WE0_PLUGIN_NODE_BIN")
    if configured:
        return configured
    return shutil.which("node")


def _resolve_node_binary() -> str:
    binary = _find_node_binary()
    if binary:
        return binary
    raise RuntimeError("node is required to run opencode-compatible plugins")


def _find_bun_binary() -> str | None:
    configured = os.environ.get("WE0_PLUGIN_BUN_BIN")
    if configured:
        return configured
    bun_install = os.environ.get("BUN_INSTALL")
    if bun_install:
        candidate = Path(bun_install).expanduser() / "bin" / "bun"
        if candidate.is_file():
            return str(candidate)

    binary = shutil.which("bun")
    if binary:
        return binary

    default_candidate = Path.home() / ".bun" / "bin" / "bun"
    if default_candidate.is_file():
        return str(default_candidate)
    return None


def _resolve_bun_binary() -> str:
    binary = _find_bun_binary()
    if binary:
        return binary
    raise RuntimeError("bun is required to run opencode-compatible plugins")


def _dump_jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _coerce_output_model(hook_name: str, current: _T, payload: dict[str, Any]) -> _T:
    normalized = dict(payload)

    if hook_name in {"chat.message", "command.execute.before"}:
        parts = normalized.get("parts")
        if parts is not None:
            normalized["parts"] = _part_list_adapter().validate_python(parts)

    if hook_name == "tool.execute.after":
        attachments = normalized.get("attachments")
        if attachments is not None:
            normalized["attachments"] = _file_part_list_adapter().validate_python(attachments)

    if hook_name == "experimental.chat.messages.transform":
        messages = normalized.get("messages")
        if messages is not None:
            normalized["messages"] = _message_with_parts_list_adapter().validate_python(messages)

    return type(current).model_validate(normalized)


@lru_cache(maxsize=1)
def _part_list_adapter() -> TypeAdapter[Any]:
    from we0_agent.core.session.message import Part

    return TypeAdapter(list[Part])


@lru_cache(maxsize=1)
def _file_part_list_adapter() -> TypeAdapter[Any]:
    from we0_agent.core.session.message import FilePart

    return TypeAdapter(list[FilePart])


@lru_cache(maxsize=1)
def _message_with_parts_list_adapter() -> TypeAdapter[Any]:
    from we0_agent.core.session.session import MessageWithParts

    return TypeAdapter(list[MessageWithParts])
