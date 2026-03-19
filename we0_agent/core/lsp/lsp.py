"""
LSP 系统核心管理模块
"""
import asyncio
import os
from enum import Enum
from typing import Optional, Dict, List, Set, Any

from loguru import logger
from lsprotocol.types import Diagnostic, TEXT_DOCUMENT_HOVER, WORKSPACE_SYMBOL, TEXT_DOCUMENT_DEFINITION, \
    TEXT_DOCUMENT_DOCUMENT_SYMBOL, TEXT_DOCUMENT_REFERENCES, CALL_HIERARCHY_OUTGOING_CALLS, \
    TEXT_DOCUMENT_IMPLEMENTATION, TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY, CALL_HIERARCHY_INCOMING_CALLS
from pydantic import BaseModel, Field, ConfigDict

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.lsp.client import LSPClient, path_to_uri
from we0_agent.core.lsp.lsp_config_loader import get_lsp_config_loader, EnabledLSPServerConfig
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.server.bash import Bash
from we0_agent.core.lsp.server.dockerfile import Dockerfile
from we0_agent.core.lsp.server.eslint import ESLint
from we0_agent.core.lsp.server.gopls import Gopls
from we0_agent.core.lsp.server.jdtls import JDTLS
from we0_agent.core.lsp.server.oxlint import Oxlint
from we0_agent.core.lsp.server.pyright import Pyright
from we0_agent.core.lsp.server.ty import Ty
from we0_agent.core.lsp.server.typescript import Typescript
from we0_agent.core.lsp.server.vue import Vue
from we0_agent.core.project.instance import Instance


def _builtin_servers() -> Dict[str, LSPServerInfo]:
    return {
        "pyright": Pyright,
        "ty": Ty,
        "bash": Bash,
        "dockerfile": Dockerfile,
        "typescript": Typescript,
        "vue": Vue,
        "oxlint": Oxlint,
        "eslint": ESLint,
        "gopls": Gopls,
        "jdtls": JDTLS,
    }


class LSPState(BaseModel):
    clients: List[LSPClient] = Field(default_factory=list)
    servers: Dict[str, Any] = Field(default_factory=dict)
    broken: Set[str] = Field(default_factory=set)
    spawning: Dict[str, asyncio.Task] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class DynamicLSPServer:
    """
    动态创建的自定义 LSP 服务器
    """

    def __init__(self, server_id: str, config: EnabledLSPServerConfig, existing: Optional[LSPServerInfo] = None):
        self._id = server_id
        self._config = config
        self._existing = existing

    @property
    def id(self) -> str:
        return self._id

    @property
    def extensions(self) -> List[str]:
        # item.extensions ?? existing?.extensions ?? []
        if self._config.extensions:
            return self._config.extensions
        if self._existing and self._existing.extensions:
            return self._existing.extensions
        return []

    @property
    def is_global(self) -> Optional[bool]:
        return None

    @property
    def root(self):
        if self._existing and self._existing.root:
            return self._existing.root
        return Instance.directory()

    async def spawn(self, root: str) -> Optional[Handle]:
        if not self._config.command:
            return None

        binary = self._config.command[0]
        args = self._config.command[1:] if len(self._config.command) > 1 else []

        # {...process.env, ...item.env}
        env = {**os.environ}
        if self._config.env:
            env.update(self._config.env)

        process = await asyncio.create_subprocess_exec(
            binary, *args,
            cwd=root,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env
        )

        return Handle(
            process=process,
            initialization=self._config.initialization
        )


class Lsp:
    lsp_state = LSPState()

    @classmethod
    def filter_experimental_servers(cls, servers: Dict[str, Any]):

        if SettingsStore.current().lsp_experimental_ty:
            if "pyright" in servers:
                logger.info("LSP server pyright is disabled because LSP_EXPERIMENTAL_TY is enabled")
                del servers["pyright"]
        else:
            if "ty" in servers:
                del servers["ty"]

    class SymbolKind(int, Enum):
        File = 1
        Module = 2
        Namespace = 3
        Package = 4
        Class = 5
        Method = 6
        Property = 7
        Field = 8
        Constructor = 9
        Enum = 10
        Interface = 11
        Function = 12
        Variable = 13
        Constant = 14
        String = 15
        Number = 16
        Boolean = 17
        Array = 18
        Object = 19
        Key = 20
        Null = 21
        EnumMember = 22
        Struct = 23
        Event = 24
        Operator = 25
        TypeParameter = 26

    KINDS = [
        SymbolKind.Class,
        SymbolKind.Function,
        SymbolKind.Method,
        SymbolKind.Interface,
        SymbolKind.Variable,
        SymbolKind.Constant,
        SymbolKind.Struct,
        SymbolKind.Enum,
    ]

    @classmethod
    async def init(cls) -> LSPState:
        config = await get_lsp_config_loader()
        builtin_servers = _builtin_servers()

        # 情况1: 配置文件存在 + 禁用 -> 不启动任何服务器
        if config.is_disabled():
            logger.info("all LSPs are disabled")
            return cls.lsp_state

        # 判断配置文件是否有内容
        lsp_config = config.lsp if isinstance(config.lsp, dict) else {}
        has_config_content = len(lsp_config) > 0

        if has_config_content:
            # 情况3: 配置文件存在 + 有内容 -> 严格按照配置启动服务器
            logger.info("LSP config has content, using strict mode (only configured servers will be started)")

            for name, item in lsp_config.items():
                # 获取对应的内置服务器（如果存在）
                existing = builtin_servers.get(name)

                if config.is_server_disabled(name):
                    logger.info(f"LSP server {name} is disabled")
                    continue

                if isinstance(item, EnabledLSPServerConfig):
                    # 创建动态服务器，可能基于内置服务器
                    cls.lsp_state.servers[name] = DynamicLSPServer(name, item, existing)
        else:
            # 情况2/4: 配置文件不存在 或 内容为空 -> 启动所有内置服务器
            logger.info("LSP config is empty or not exists, starting all builtin servers")

            for server_id, server_info in builtin_servers.items():
                cls.lsp_state.servers[server_id] = server_info

        # 过滤实验性服务器
        cls.filter_experimental_servers(cls.lsp_state.servers)

        server_ids = ", ".join(cls.lsp_state.servers.keys())
        logger.info(f"enabled LSP servers: {server_ids}")

        return cls.lsp_state

    @classmethod
    async def status(cls) -> List[Dict[str, str]]:

        result: List[Dict[str, str]] = []

        for client in cls.lsp_state.clients:
            result.append({
                "id": client.server_id,
                "name": cls.lsp_state.servers[client.server_id].id,
                "root": os.path.relpath(client.root, Instance.directory()),
                "status": "connected"
            })

        return result

    @classmethod
    async def get_clients(cls, file: str) -> List[LSPClient]:

        extension = os.path.splitext(file)[1] or file
        result: List[LSPClient] = []

        async def schedule(inner_server: LSPServerInfo, inner_root: str, inner_key: str) -> Optional[LSPClient]:

            try:
                handle = await inner_server.spawn(inner_root)
                if not handle:
                    cls.lsp_state.broken.add(inner_key)
                    return None
            except Exception as inner_err:
                cls.lsp_state.broken.add(inner_key)
                logger.error(f"Failed to spawn LSP server {inner_server.id}, {type(inner_err).__name__}: {inner_err}")
                return None

            if not handle:
                return None

            logger.info(f"spawned lsp server: {inner_server.id}")

            try:
                inner_client = LSPClient(
                    server_id=inner_server.id,
                    server=handle,
                    root=inner_root
                )
                await inner_client.start()
            except Exception as inner_err:
                cls.lsp_state.broken.add(inner_key)
                handle.process.kill()
                logger.error(
                    f"Failed to initialize LSP client {inner_server.id}, {type(inner_err).__name__}: {inner_err}")
                return None

            if not inner_client:
                handle.process.kill()
                return None

            existing = next(
                (x for x in cls.lsp_state.clients if x.root == inner_root and x.server_id == inner_server.id),
                None
            )

            if existing:
                handle.process.kill()
                return existing

            cls.lsp_state.clients.append(inner_client)
            return inner_client

        for server in cls.lsp_state.servers.values():

            if server.extensions and extension not in server.extensions:
                continue

            root = await server.root(file)

            if not root:
                continue

            key = root + server.id

            if key in cls.lsp_state.broken:
                continue

            match = next(
                (x for x in cls.lsp_state.clients if x.root == root and x.server_id == server.id),
                None
            )

            if match:
                result.append(match)
                continue

            inflight = cls.lsp_state.spawning.get(key)

            if inflight:

                client = await inflight

                if not client:
                    continue

                result.append(client)

                continue

            task = asyncio.create_task(schedule(server, root, key))

            cls.lsp_state.spawning[key] = task

            def cleanup(_key=key, _task=task):
                if cls.lsp_state.spawning.get(_key) is _task:
                    cls.lsp_state.spawning.pop(_key, None)

            task.add_done_callback(lambda _: cleanup())

            try:
                client = await task
            except Exception as err:
                logger.warning(f"Failed to spawn LSP server {server.id}: {err}")
                client = None

            if not client:
                continue

            result.append(client)

        return result

    @classmethod
    async def has_clients(cls, file: str) -> bool:

        extension = os.path.splitext(file)[1] or file

        for server in cls.lsp_state.servers.values():
            if server.extensions and extension not in server.extensions:
                continue

            root = await server.root(file)

            if not root:
                continue

            if (root + server.id) in cls.lsp_state.broken:
                continue

            return True

        return False

    @classmethod
    async def touch_file(cls, input_path: str, wait_for_diagnostics: bool = False):

        logger.info(f"touching file: {input_path}")

        clients = await cls.get_clients(input_path)

        async def touch_client(client: LSPClient):

            wait = client.wait_for_diagnostics(input_path) if wait_for_diagnostics else None

            await client.notify_open(input_path)

            if wait:
                await wait

        try:
            await asyncio.gather(*[touch_client(client) for client in clients])
        except Exception as err:
            logger.error(f"failed to touch file {input_path}: {err}")

    @classmethod
    async def run_all(cls, input_func) -> List:

        clients = cls.lsp_state.clients

        tasks = [input_func(x) for x in clients]

        return await asyncio.gather(*tasks)

    @classmethod
    async def run(cls, file: str, input_func) -> List:

        clients = await cls.get_clients(file)

        tasks = [input_func(x) for x in clients]

        return await asyncio.gather(*tasks)

    @classmethod
    async def diagnostics(cls) -> Dict[str, List[Diagnostic]]:
        results: Dict[str, List] = {}

        # 直接遍历客户端收集 diagnostics,因为 client.diagnostics 是同步属性,不需要 await
        for client in cls.lsp_state.clients:
            for path, diagnostics in client.diagnostics.items():
                arr = results.get(path, [])

                arr.extend(diagnostics)

                results[path] = arr

        return results

    @classmethod
    async def hover(cls, input_data: Dict[str, Any]) -> List:
        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def hover_func(client: LSPClient):
            try:
                return await client.send_request(TEXT_DOCUMENT_HOVER, {
                    "textDocument": {
                        "uri": path_to_uri(file),
                    },
                    "position": {
                        "line": line,
                        "character": character,
                    },
                })
            except Exception as err:
                logger.error(f"failed to hover {file}: {type(err).__name__}: {err}")
                return None

        return await cls.run(file, hover_func)

    @classmethod
    async def workspace_symbol(cls, query: str) -> List:

        async def symbol_func(client: LSPClient):
            try:
                result = await client.send_request(WORKSPACE_SYMBOL, {"query": query})
                if result:
                    filtered = [x for x in result if x.get("kind") in cls.KINDS]
                    return filtered[:10]
                return []
            except Exception as err:
                logger.error(f"failed to workspace_symbol: {type(err).__name__}: {err}")
                return []

        results = await cls.run_all(symbol_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return flat_results

    @classmethod
    async def document_symbol(cls, uri: str) -> List:

        from urllib.parse import urlparse
        file = urlparse(uri).path

        async def symbol_func(client: LSPClient):
            try:
                return await client.send_request(TEXT_DOCUMENT_DOCUMENT_SYMBOL, {"textDocument": {"uri": uri}})
            except Exception as err:
                logger.error(f"failed to document_symbol {uri}: {type(err).__name__}: {err}")
                return []

        results = await cls.run(file, symbol_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def definition(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def definition_func(client: LSPClient):
            try:
                return await client.send_request(
                    TEXT_DOCUMENT_DEFINITION,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character}
                    }
                )
            except Exception as err:
                logger.error(f"failed to definition {file}: {type(err).__name__}: {err}")
                return None

        results = await cls.run(file, definition_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            elif r is not None:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def references(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def references_func(client: LSPClient):
            try:
                return await client.send_request(
                    TEXT_DOCUMENT_REFERENCES,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character},
                        "context": {"includeDeclaration": True}
                    }
                )
            except Exception as err:
                logger.error(f"failed to references {file}: {type(err).__name__}: {err}")
                return []

        results = await cls.run(file, references_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def implementation(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def implementation_func(client: LSPClient):
            try:
                return await client.send_request(
                    TEXT_DOCUMENT_IMPLEMENTATION,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character}
                    }
                )
            except Exception as err:
                logger.error(f"failed to implementation {file}: {type(err).__name__}: {err}")
                return None

        results = await cls.run(file, implementation_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            elif r is not None:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def prepare_call_hierarchy(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def prepare_func(client: LSPClient):
            try:
                return await client.send_request(
                    TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character}
                    }
                )
            except Exception as err:
                logger.error(f"failed to prepare_call_hierarchy {file}: {type(err).__name__}: {err}")
                return []

        results = await cls.run(file, prepare_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def incoming_calls(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def incoming_func(client: LSPClient):
            try:
                items = await client.send_request(
                    TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character}
                    }
                )
            except Exception as err:
                logger.error(f"failed to prepare_call_hierarchy for incoming_calls {file}: {type(err).__name__}: {err}")
                items = []

            if not items:
                return []

            try:
                return await client.send_request(CALL_HIERARCHY_INCOMING_CALLS, {"item": items[0]})
            except Exception as err:
                logger.error(f"failed to incoming_calls {file}: {type(err).__name__}: {err}")
                return []

        results = await cls.run(file, incoming_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @classmethod
    async def outgoing_calls(cls, input_data: Dict[str, Any]) -> List:

        file = input_data["file"]
        line = input_data["line"]
        character = input_data["character"]

        async def outgoing_func(client: LSPClient):
            try:
                items = await client.send_request(
                    TEXT_DOCUMENT_PREPARE_CALL_HIERARCHY,
                    {
                        "textDocument": {"uri": path_to_uri(file)},
                        "position": {"line": line, "character": character}
                    }
                )
            except Exception as err:
                logger.error(f"failed to prepare_call_hierarchy for outgoing_calls {file}: {type(err).__name__}: {err}")
                items = []

            if not items:
                return []

            try:
                return await client.send_request(CALL_HIERARCHY_OUTGOING_CALLS, {"item": items[0]})
            except Exception as err:
                logger.error(f"failed to outgoing_calls {file}: {type(err).__name__}: {err}")
                return []

        results = await cls.run(file, outgoing_func)
        flat_results = []
        for r in results:
            if isinstance(r, list):
                flat_results.extend(r)
            else:
                flat_results.append(r)
        return [x for x in flat_results if x]

    @staticmethod
    def pretty_diagnostic(diagnostic: Diagnostic) -> str:

        severity_map = {
            1: "ERROR",
            2: "WARN",
            3: "INFO",
            4: "HINT",
        }

        # Diagnostic 是 lsprotocol.types.Diagnostic 对象,使用属性访问而不是字典访问
        severity = severity_map.get(diagnostic.severity or 1, "ERROR")
        # Keep 0-based coordinates (LSP standard) - conversion happens in builtins layer
        line = diagnostic.range.start.line + 1
        col = diagnostic.range.start.character + 1
        message = diagnostic.message
        return f"{severity} [{line}:{col}] {message}"
