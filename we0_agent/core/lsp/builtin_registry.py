from __future__ import annotations

from typing import ClassVar

from we0_agent.core.lsp.protocol import LSPServerInfo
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


class BuiltinLSPRegistry:
    _SERVERS: ClassVar[dict[str, LSPServerInfo]] = {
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

    @staticmethod
    def servers() -> dict[str, LSPServerInfo]:
        return dict(BuiltinLSPRegistry._SERVERS)

    @staticmethod
    def ids() -> set[str]:
        return set(BuiltinLSPRegistry._SERVERS)

    @staticmethod
    def default_entries() -> dict[str, dict[str, bool]]:
        return {
            server_id: {"enabled": False}
            for server_id in BuiltinLSPRegistry._SERVERS
        }
