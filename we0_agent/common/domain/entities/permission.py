"""
PermissionNext namespace 的类型定义

PermissionNext.Action / Rule / Ruleset / Request / Reply
+ Bus event payloads: Asked / Replied
"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants

# ---------------------------------------------------------------------------
# 权限名称 — 所有合法的 permission 值
# ---------------------------------------------------------------------------

PermissionName = Literal[
    # --- 工具级权限 ---
    Constants.PermissionNames.READ,               # 读取文件
    Constants.PermissionNames.WRITE,              # 写入文件（Write）
    Constants.PermissionNames.EDIT,               # 编辑文件（Edit）
    Constants.PermissionNames.BASH,               # 执行 shell 命令
    Constants.PermissionNames.GLOB,               # 文件模式匹配
    Constants.PermissionNames.GREP,               # 搜索文件内容
    Constants.PermissionNames.LSP,                # 语言服务协议
    Constants.PermissionNames.SKILL,              # 技能工具
    Constants.PermissionNames.AGENT,              # 子 agent 工具
    Constants.PermissionNames.TASK,               # 任务管理工具 (TaskCreate/TaskGet/TaskUpdate/TaskList)
    Constants.PermissionNames.TASK_OUTPUT,        # 查询后台任务输出 (TaskOutput)
    Constants.PermissionNames.TASK_STOP,          # 停止后台任务 (TaskStop)
    Constants.PermissionNames.TODO_WRITE,         # 写入 todo
    Constants.PermissionNames.TODO_READ,          # 读取 todo
    Constants.PermissionNames.QUESTION,           # 提问工具
    Constants.PermissionNames.CRON,               # 定时任务工具
    Constants.PermissionNames.WEB_FETCH,          # 网页获取
    Constants.PermissionNames.WEB_SEARCH,         # 网页搜索
    # --- 行为级权限 ---
    Constants.PermissionNames.EXTERNAL_DIRECTORY,  # 访问工作目录外的文件
    Constants.PermissionNames.DOOM_LOOP,           # 死循环检测
    Constants.PermissionNames.PLAN_ENTER,          # 进入 plan 模式
    Constants.PermissionNames.PLAN_EXIT,           # 退出 plan 模式
    Constants.PermissionNames.WORKTREE,            # 进入 worktree
    Constants.PermissionNames.TOOL_SEARCH,         # 工具搜索
    # --- 通配符 ---
    Constants.PermissionNames.ALL,                 # 匹配所有权限
]


# ---------------------------------------------------------------------------
# 规则系统
# ---------------------------------------------------------------------------

Action = Literal["allow", "deny", "ask"]


class PermissionRule(BaseModel):
    permission: PermissionName = Field(description="Permission type (e.g., 'edit', 'bash')")
    pattern: str = Field(description="Wildcard pattern (e.g., 'src/*', '*')")
    action: Action = Field(description="Rule action")


Ruleset = List[PermissionRule]


# ---------------------------------------------------------------------------
# 权限请求
# ---------------------------------------------------------------------------

class PermissionToolRef(BaseModel):
    message_id: str = Field(description="Message ID")
    call_id: str = Field(description="Tool call ID")


class PermissionRequest(BaseModel):
    id: str = Field(description="Permission request ID")
    session_id: str = Field(description="Session ID")
    permission: PermissionName = Field(description="Permission type")
    patterns: List[str] = Field(description="Patterns to check")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Extra metadata")
    message: Optional[str] = Field(default=None, description="Optional UI message")
    always: List[str] = Field(default_factory=list, description="Patterns to save on 'always'")
    tool: Optional[PermissionToolRef] = Field(default=None, description="Tool reference")


# ---------------------------------------------------------------------------
# 回复
# ---------------------------------------------------------------------------

Reply = Literal["once", "always", "reject"]


# ---------------------------------------------------------------------------
# Bus event payloads
# ---------------------------------------------------------------------------

class PermissionAskedPayload(BaseModel):
    id: str
    session_id: str
    permission: PermissionName
    patterns: List[str]
    metadata: Dict[str, Any] = Field(default_factory=dict)
    message: Optional[str] = None
    always: List[str] = Field(default_factory=list)
    tool: Optional[PermissionToolRef] = None


class PermissionRepliedPayload(BaseModel):
    session_id: str
    request_id: str
    reply: Reply
