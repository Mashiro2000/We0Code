"""
LSP 客户端实现
"""
import asyncio
import json
import os
from pathlib import Path
from typing import Optional, Dict, List, Callable, Any, Self

import aiofiles
from loguru import logger
from lsprotocol import types, converters
from lsprotocol.types import WINDOW_WORK_DONE_PROGRESS_CREATE, WORKSPACE_CONFIGURATION, CLIENT_REGISTER_CAPABILITY, \
    CLIENT_UNREGISTER_CAPABILITY, WORKSPACE_WORKSPACE_FOLDERS, TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS, \
    WORKSPACE_DID_CHANGE_CONFIGURATION, WORKSPACE_DID_CHANGE_WATCHED_FILES, TEXT_DOCUMENT_DID_CHANGE, \
    TEXT_DOCUMENT_DID_OPEN

from we0_agent.core.lsp.language import LANGUAGE_EXTENSIONS
from we0_agent.core.lsp.protocol import Handle
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem

# 常量定义
DIAGNOSTICS_DEBOUNCE_MS = 0.15  # 150ms


class InitializeError(Exception):
    """LSP 初始化错误"""

    def __init__(self, server_id: str, cause: Optional[Exception] = None):
        self.server_id = server_id
        self.cause = cause
        super().__init__(f"LSP Initialize Error for server: {server_id}")


def path_to_uri(file_path: str) -> str:
    return Path(os.path.abspath(file_path)).as_uri()


def uri_to_path(uri: str) -> str:
    from urllib.parse import urlparse, unquote

    parsed = urlparse(uri)
    if parsed.scheme == "file":
        path = unquote(parsed.path)
        if os.name == "nt" and path.startswith("/"):
            path = path[1:]
        return path
    return uri


class LSPClient:

    def __init__(self, server_id: str, server: Handle, root: str):
        """
        初始化 LSP 客户端

        Args:
            server_id: 服务器 ID
            server: 服务器进程句柄
            root: 项目根目录
        """
        self.server_id = server_id
        self.root = root
        self._server = server
        self._log = logger.bind(service="lsp.client", server_id=server_id)

        self._diagnostics: Dict[str, List[types.Diagnostic]] = {}

        self._files: Dict[str, int] = {}

        # 事件回调
        self._diagnostics_callbacks: List[Callable[[str, str], None]] = []

        # 连接状态
        self._running = False
        self._read_task: Optional[asyncio.Task] = None
        self._request_id = 0
        self._pending_requests: Dict[int, asyncio.Future] = {}

        # LSP 类型转换器，处理 camelCase <-> snake_case 转换
        self._converter = converters.get_converter()

    async def start(self) -> Self:
        """
        启动 LSP 客户端

        """
        self._log.info("starting client")
        self._running = True

        self._read_task = asyncio.create_task(self._read_from_server())

        # 发送 initialize 请求
        self._log.info("sending initialize")
        try:
            await self._send_request("initialize", {
                "rootUri": path_to_uri(self.root),
                "processId": self._server.process.pid,
                "workspaceFolders": [
                    {"name": "workspace", "uri": path_to_uri(self.root)}
                ],
                "initializationOptions": {
                    **(self._server.initialization or {}),
                },
                "capabilities": {
                    "window": {"workDoneProgress": True},
                    "workspace": {
                        "configuration": True,
                        "didChangeWatchedFiles": {"dynamicRegistration": True},
                    },
                    "textDocument": {
                        "synchronization": {"didOpen": True, "didChange": True},
                        "publishDiagnostics": {"versionSupport": True},
                    },
                },
            }, timeout=45.0)
        except Exception as err:
            self._log.error("initialize error", error=str(err))
            raise InitializeError(self.server_id, cause=err)

        # 发送 initialized 通知
        await self._send_notification("initialized", {})

        # 发送配置变更通知
        if self._server.initialization:
            await self._send_notification(
                WORKSPACE_DID_CHANGE_CONFIGURATION,
                {"we0_settings": self._server.initialization},
            )

        self._log.info("initialized")
        return self

    async def notify_open(self, path: str):
        """
        打开文件

        """
        # 转换为绝对路径
        if not os.path.isabs(path):
            path = os.path.join(Instance.directory(), path)

        # 读取文件内容
        async with aiofiles.open(path, "r") as f:
            text = await f.read()

        extension = os.path.splitext(path)[1]
        language_id = LANGUAGE_EXTENSIONS.get(extension, "plaintext")

        # 检查文件是否已打开
        version = self._files.get(path)

        if version is not None:
            # 文件已存在，发送 didChange
            self._log.info(WORKSPACE_DID_CHANGE_WATCHED_FILES, path=path)
            await self._send_notification(
                WORKSPACE_DID_CHANGE_WATCHED_FILES,
                {"changes": [{"uri": path_to_uri(path), "type": 2}]},  # Changed
            )

            next_version = version + 1
            self._files[path] = next_version

            self._log.info(TEXT_DOCUMENT_DID_CHANGE, path=path, version=next_version)
            await self._send_notification(
                TEXT_DOCUMENT_DID_CHANGE,
                {
                    "textDocument": {"uri": path_to_uri(path), "version": next_version},
                    "contentChanges": [{"text": text}],
                },
            )
            return

        # 文件首次打开
        self._log.info(WORKSPACE_DID_CHANGE_WATCHED_FILES, path=path)
        await self._send_notification(
            WORKSPACE_DID_CHANGE_WATCHED_FILES,
            {"changes": [{"uri": path_to_uri(path), "type": 1}]},  # Created
        )

        self._log.info(TEXT_DOCUMENT_DID_OPEN, path=path)
        self._diagnostics.pop(path, None)  # 清除旧诊断

        await self._send_notification(
            TEXT_DOCUMENT_DID_OPEN,
            {
                "textDocument": {
                    "uri": path_to_uri(path),
                    "languageId": language_id,
                    "version": 0,
                    "text": text,
                }
            },
        )

        self._files[path] = 0

    async def wait_for_diagnostics(self, path: str, timeout: float = 3.0):
        """
        等待诊断信息

        """
        normalized_path = Filesystem.normalize_path(
            path if os.path.isabs(path) else os.path.join(Instance.directory(), path)
        )

        self._log.info("waiting for diagnostics", path=normalized_path)

        event = asyncio.Event()
        debounce_task: Optional[asyncio.Task] = None

        def on_diagnostics(diag_path: str, srv_id: str):
            nonlocal debounce_task

            if diag_path == normalized_path and srv_id == self.server_id:
                # 去抖动：延迟 150ms
                if debounce_task:
                    debounce_task.cancel()

                async def set_event_after_debounce():
                    await asyncio.sleep(DIAGNOSTICS_DEBOUNCE_MS)
                    self._log.info("got diagnostics", path=normalized_path)
                    event.set()

                debounce_task = asyncio.create_task(set_event_after_debounce())

        # 注册回调
        self._diagnostics_callbacks.append(on_diagnostics)

        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            if debounce_task:
                debounce_task.cancel()
            if on_diagnostics in self._diagnostics_callbacks:
                self._diagnostics_callbacks.remove(on_diagnostics)

    async def shutdown(self):
        """
        关闭客户端
        """
        self._log.info("shutting down")
        self._running = False

        # 取消读取任务
        if self._read_task:
            self._read_task.cancel()
            try:
                await self._read_task
            except asyncio.CancelledError:
                pass

        for future in self._pending_requests.values():
            if not future.done():
                future.cancel()
        self._pending_requests.clear()

        self._diagnostics_callbacks.clear()

        # 终止服务器进程
        if self._server.process.returncode is None:
            self._server.process.kill()
            try:
                await asyncio.wait_for(self._server.process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

        self._log.info("shutdown")

    def get_diagnostics(self, path: str) -> List[types.Diagnostic]:
        """获取文件的诊断信息"""
        normalized_path = Filesystem.normalize_path(os.path.abspath(path))
        return self._diagnostics.get(normalized_path, [])

    @property
    def diagnostics(self) -> Dict[str, List[types.Diagnostic]]:
        return self._diagnostics

    @property
    def files(self) -> Dict[str, int]:
        """文件版本信息"""
        return self._files

    async def send_request(self, method: str, params: dict, timeout: float = 45.0) -> Any:
        """发送 LSP 请求 (公共接口)"""
        return await self._send_request(method, params, timeout)

    # ==================== 内部方法 ====================

    async def _send_message(self, message: dict):
        """发送消息到服务器"""
        if not self._server.process.stdin:
            raise RuntimeError("Server stdin is not available")

        content = json.dumps(message)
        content_bytes = content.encode("utf-8")
        header = f"Content-Length: {len(content_bytes)}\r\n\r\n".encode("utf-8")

        self._server.process.stdin.write(header + content_bytes)
        await self._server.process.stdin.drain()

    async def _send_notification(self, method: str, params: dict):
        """发送通知"""
        await self._send_message({
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
        })

    async def _send_request(self, method: str, params: dict, timeout: float = 45.0) -> Any:
        """发送请求并等待响应"""
        self._request_id += 1
        msg_id = self._request_id
        future = asyncio.Future()
        self._pending_requests[msg_id] = future

        await self._send_message({
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": method,
            "params": params,
        })

        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            _ = self._pending_requests.pop(msg_id, None)
            raise

    async def _send_response(self, msg_id: int, result: Any):
        """发送响应"""
        await self._send_message({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": result,
        })

    async def _handle_notification(self, message: dict):
        method = message.get("method")
        params = message.get("params", {})

        if method == TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS:
            uri = params.get("uri")
            diag_list = params.get("diagnostics", [])

            file_path = Filesystem.normalize_path(uri_to_path(uri))
            self._log.info(TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS, path=file_path, count=len(diag_list))

            # 使用 lsprotocol converter 转换，自动处理 camelCase -> snake_case
            diagnostics_typed = [
                self._converter.structure(diag, types.Diagnostic)
                for diag in diag_list
            ]

            exists = file_path in self._diagnostics
            self._diagnostics[file_path] = diagnostics_typed

            if not exists and self.server_id == "typescript":
                return

            # 触发回调
            for callback in self._diagnostics_callbacks:
                callback(file_path, self.server_id)

    async def _handle_request(self, message: dict):
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params", {})

        if msg_id is None:
            return

        if method == WINDOW_WORK_DONE_PROGRESS_CREATE:
            self._log.info(WINDOW_WORK_DONE_PROGRESS_CREATE, params=params)
            result = None
        elif method == WORKSPACE_CONFIGURATION:
            result = [self._server.initialization or {}]
        elif method == CLIENT_REGISTER_CAPABILITY:
            result = None
        elif method == CLIENT_UNREGISTER_CAPABILITY:
            result = None
        elif method == WORKSPACE_WORKSPACE_FOLDERS:
            result = [{"name": "workspace", "uri": path_to_uri(self.root)}]
        else:
            # 未知请求方法
            self._log.warning("unknown request method", method=method, params=params)
            result = None

        await self._send_response(msg_id, result)

    async def _handle_response(self, message: dict):
        """处理响应"""
        msg_id = message.get("id")
        if not isinstance(msg_id, int):
            return

        future = self._pending_requests.pop(msg_id, None)

        if future and not future.done():
            if "error" in message:
                future.set_exception(Exception(message["error"]))
            else:
                future.set_result(message.get("result"))

    async def _handle_message(self, content: str):
        """处理接收的消息"""
        try:
            message = json.loads(content)

            # 验证 JSON-RPC 2.0 格式
            if "jsonrpc" not in message:
                self._log.warning("missing jsonrpc field", message=message)
                return

            if message["jsonrpc"] != "2.0":
                self._log.warning("invalid jsonrpc version", version=message["jsonrpc"])
                return

            # 路由消息
            if "method" in message and "id" not in message:
                await self._handle_notification(message)
            elif "method" in message and "id" in message:
                await self._handle_request(message)
            elif "result" in message or "error" in message:
                await self._handle_response(message)
            else:
                self._log.warning("unknown message type", message=message)

        except json.JSONDecodeError as e:
            self._log.error("invalid JSON", error=str(e), content=content[:200])
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            self._log.error(f"error handling message: {e}\n{tb}")

    async def _read_from_server(self):
        if not self._server.process.stdout:
            return

        while self._running:
            try:
                # 读取所有头部（支持多个头部字段）
                headers: Dict[str, str] = {}
                while True:
                    line = await self._server.process.stdout.readline()
                    if not line:
                        return  # 连接断开

                    # 空行表示头部结束
                    if line == b'\r\n' or line == b'\n':
                        break

                    # 解析头部 "Key: Value"
                    if b':' in line:
                        key, value = line.split(b':', 1)
                        headers[key.strip().decode('utf-8').lower()] = value.strip().decode('utf-8')

                # 验证必需的 Content-Length 头
                if 'content-length' not in headers:
                    self._log.warning("missing Content-Length header", headers=headers)
                    continue

                # 读取消息体
                try:
                    length = int(headers['content-length'])
                except ValueError:
                    self._log.error("invalid Content-Length value", value=headers['content-length'])
                    continue

                content = await self._server.process.stdout.readexactly(length)
                await self._handle_message(content.decode("utf-8"))

            except Exception as e:
                if self._running:
                    self._log.error("error reading from server", error=str(e))
                break
