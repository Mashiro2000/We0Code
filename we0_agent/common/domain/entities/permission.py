"""
PermissionNext namespace 的类型定义

PermissionNext.Action / Rule / Ruleset / Request / Reply
+ Bus event payloads: Asked / Replied
"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# 权限名称 — 所有合法的 permission 值
# ---------------------------------------------------------------------------

PermissionName = Literal[
    # --- 工具级权限 ---
    "read",  # Constants.PermissionNames.READ
    "write",  # Constants.PermissionNames.WRITE
    "edit",  # Constants.PermissionNames.EDIT
    "bash",  # Constants.PermissionNames.BASH
    "glob",  # Constants.PermissionNames.GLOB
    "grep",  # Constants.PermissionNames.GREP
    "lsp",  # Constants.PermissionNames.LSP
    "skill",  # Constants.PermissionNames.SKILL
    "agent",  # Constants.PermissionNames.AGENT
    "task",  # Constants.PermissionNames.TASK
    "task_output",  # Constants.PermissionNames.TASK_OUTPUT
    "task_stop",  # Constants.PermissionNames.TASK_STOP
    "todowrite",  # Constants.PermissionNames.TODO_WRITE
    "todoread",  # Constants.PermissionNames.TODO_READ
    "question",  # Constants.PermissionNames.QUESTION
    "cron",  # Constants.PermissionNames.CRON
    "web_fetch",  # Constants.PermissionNames.WEB_FETCH
    "web_search",  # Constants.PermissionNames.WEB_SEARCH
    "team",  # Constants.PermissionNames.TEAM
    "send_message",  # Constants.PermissionNames.SEND_MESSAGE
        # --- 行为级权限 ---
    "external_directory",  # Constants.PermissionNames.EXTERNAL_DIRECTORY
    "doom_loop",  # Constants.PermissionNames.DOOM_LOOP
    "plan_enter",  # Constants.PermissionNames.PLAN_ENTER
    "plan_exit",  # Constants.PermissionNames.PLAN_EXIT
    "worktree",  # Constants.PermissionNames.WORKTREE
    "tool_search",  # Constants.PermissionNames.TOOL_SEARCH
    "recall",  # Constants.PermissionNames.RECALL
    "operate_memory",  # Constants.PermissionNames.OPERATE_MEMORY
        # --- 通配符 ---
    "*",  # Constants.PermissionNames.ALL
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
