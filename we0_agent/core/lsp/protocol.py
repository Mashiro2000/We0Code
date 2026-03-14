"""
LSP 相关的协议和类型定义

这个文件定义了 LSP 系统中使用的所有协议和数据结构。
"""
import asyncio
from typing import Protocol, Optional, Callable, Awaitable, Any, Dict, List

from pydantic import BaseModel, Field, ConfigDict

# ============================================================================
# 类型别名
# ============================================================================

# 根目录查找函数类型
# 接收一个文件路径，返回该文件对应的项目根目录
RootFunction = Callable[[str], Awaitable[Optional[str]]]


# ============================================================================
# Pydantic 模型
# ============================================================================

class Handle(BaseModel):
    """
    LSP 服务器进程句柄
    """

    process: asyncio.subprocess.Process = Field(
        ...,
        description="LSP 服务器进程对象（支持同步和异步进程）"
    )
    initialization: Optional[Dict[str, Any]] = Field(
        default=None,
        description="LSP 服务器初始化配置"
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


# ============================================================================
# 协议定义
# ============================================================================

class LSPServerInfo(Protocol):
    """
    LSP 服务器信息协议

    任何实现了这些属性和方法的类都可以作为 LSP 服务器。
    """

    @property
    def id(self) -> str:
        """
        LSP 服务器的唯一标识符
        例如: "pyright", "typescript", "rust-analyzer"
        """
        ...

    @property
    def extensions(self) -> List[str]:
        """
        该 LSP 服务器支持的文件扩展名列表
        例如: [".py", ".pyi"] 或 [".ts", ".tsx"]
        """
        ...

    @property
    def is_global(self) -> Optional[bool]:
        """
        是否为全局 LSP 服务器
        """
        ...

    @property
    def root(self) -> RootFunction:
        """
        根目录查找函数
        给定一个文件路径，返回该文件所属项目的根目录
        """
        ...

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 LSP 服务器进程

        Args:
            root: 项目根目录路径

        Returns:
            如果成功启动，返回 Handle；如果失败或不支持，返回 None
        """
        ...
