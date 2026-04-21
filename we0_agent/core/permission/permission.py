"""
权限控制实现：
- PermissionNext.ask / reply / list_pending
- PermissionNext.evaluate / merge / from_config / disabled
- Wildcard 模式匹配
- Bus 事件: permission.asked / permission.replied

架构：
  Instance.state() 隔离 pending dict + Future 阻塞 + Bus 事件 + ask/reply 对称 API
"""
import asyncio
import os
from typing import Callable, Dict, List, Optional, Set, TypedDict, Any, cast

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import (
    PermissionAskedPayload,
    PermissionName,
    PermissionRepliedPayload,
    PermissionRequest,
    PermissionRule,
    PermissionToolRef,
    Reply,
    Ruleset,
)
from we0_agent.common.exceptions.exceptions import (
    PermissionCorrectedError,
    PermissionDeniedError,
    PermissionRejectedError,
)
from we0_agent.core.bus.bus import BusEvents, Bus
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.permission.wildcard import match as wildcard_match
from we0_agent.core.session.processor import ascending_id


# ---------------------------------------------------------------------------
# 内部类型
# ---------------------------------------------------------------------------

class PendingPermission(TypedDict):
    """待处理权限请求的内部状态"""
    info: PermissionRequest
    future: asyncio.Future[Optional[str]]
    ruleset: Ruleset


class PermissionState(TypedDict):
    """权限状态管理"""
    pending: Dict[str, PendingPermission]
    approved: Ruleset


# ---------------------------------------------------------------------------
# Instance.state() 工厂 — 模块级
# 放在类外避免 Pyright 将 Callable 误识别为未绑定方法
# 用 list[1] 作可变容器，避免 global 语句
# ---------------------------------------------------------------------------

_state_getter_box: List[Optional[Callable[[], PermissionState]]] = [None]


def get_permission_state() -> PermissionState:
    """
    获取权限状态。
    Python 使用 Instance.state() 实现实例级隔离（非全局共享）。
    `approved` 仅保存进程内的临时批准；项目级持久化规则存放在 settings.json。
    """
    if _state_getter_box[0] is None:
        from we0_agent.core.project.instance import Instance

        def _init() -> PermissionState:
            return PermissionState(pending={}, approved=[])

        async def _dispose(s: PermissionState) -> None:
            """级联 reject 所有 pending"""
            for pending in list(s["pending"].values()):
                try:
                    if not pending["future"].done():
                        pending["future"].set_exception(PermissionRejectedError())
                except Exception:
                    pass
            s["pending"].clear()

        _state_getter_box[0] = Instance.state(_init, _dispose)

    return _state_getter_box[0]()


# ---------------------------------------------------------------------------
# PermissionNext — 权限控制
# ---------------------------------------------------------------------------

class PermissionNext:
    """权限控制核心"""

    @staticmethod
    def _event_metadata(session_id: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
        payload_metadata = dict(metadata or {})
        try:
            from we0_agent.core.team.teammate_manager import teammate_manager

            teammate = teammate_manager.get_teammate(session_id)
            if teammate is not None:
                payload_metadata.setdefault("team_name", teammate.team_name)
                payload_metadata.setdefault("requesting_agent_name", teammate.agent_name)
                if teammate.color:
                    payload_metadata.setdefault("requesting_agent_color", teammate.color)
        except Exception:
            logger.exception("failed to enrich permission metadata for {}", session_id)
        return payload_metadata

    @staticmethod
    def _allow_rules_for_request(info: PermissionRequest) -> Ruleset:
        return [
            PermissionRule(
                permission=info.permission,
                pattern=pattern,
                action="allow",
            )
            for pattern in info.always
        ]

    # ------------------------------------------------------------------
    # 路径展开 (公共方法)
    # ------------------------------------------------------------------

    @staticmethod
    def expand(pattern: str) -> str:
        """展开 ~/$HOME 路径"""
        home = os.path.expanduser("~")
        if pattern.startswith("~/"):
            return home + pattern[1:]
        if pattern == "~":
            return home
        if pattern.startswith("$HOME/"):
            return home + pattern[5:]
        if pattern.startswith("$HOME"):
            return home + pattern[5:]
        return pattern

    # ------------------------------------------------------------------
    # 配置规则 (fromConfig / merge)
    # ------------------------------------------------------------------

    @staticmethod
    def from_config(permission: Dict[str, Any]) -> Ruleset:
        """
        将配置字典转换为 Ruleset。

        permission 格式:
          {"edit": "allow"}                       → 全局规则
          {"bash": {"ls *": "allow", "rm *": "deny"}}  → 细粒度规则
        """
        ruleset: Ruleset = []
        for key, value in permission.items():
            perm_key = Constants.ToolPermissionMap.canonical_permission_name(str(key))
            if perm_key not in Constants.ToolPermissionMap.PERMISSION_VALUES:
                continue
            perm_name = cast(PermissionName, perm_key)
            if isinstance(value, str):
                ruleset.append(PermissionRule(
                    permission=perm_name,
                    action=value,
                    pattern="*",
                ))
            elif isinstance(value, dict):
                for pattern, action in value.items():
                    ruleset.append(PermissionRule(
                        permission=perm_name,
                        pattern=PermissionNext.expand(pattern),
                        action=action,
                    ))
        return ruleset

    @staticmethod
    def merge(*rulesets: Ruleset) -> Ruleset:
        """合并多个规则集"""
        result: Ruleset = []
        for rs in rulesets:
            result.extend(rs)
        return result

    # ------------------------------------------------------------------
    # 规则评估
    # ------------------------------------------------------------------

    @staticmethod
    def evaluate(permission: PermissionName, pattern: str, *rulesets: Ruleset) -> PermissionRule:
        """
        last-match-wins 规则评估。

        遍历所有规则（合并后），找最后一个同时匹配 permission 和 pattern 的规则。
        未找到默认返回 action="ask"。
        """
        merged = PermissionNext.merge(*rulesets)
        result: Optional[PermissionRule] = None
        for rule in merged:
            if wildcard_match(permission, rule.permission) and wildcard_match(pattern, rule.pattern):
                result = rule
        if result is None:
            return PermissionRule(action="ask", permission=permission, pattern="*")
        return result

    # ------------------------------------------------------------------
    # 工具禁用检查
    # ------------------------------------------------------------------

    @staticmethod
    def disabled(tools: List[str], ruleset: Ruleset) -> Set[str]:
        """返回被配置规则全局 deny 的工具集合"""
        result: Set[str] = set()
        for tool in tools:
            permission = Constants.ToolPermissionMap.permission_for_tool_name(tool)
            # findLast: 最后匹配的规则
            matched: Optional[PermissionRule] = None
            for r in ruleset:
                if wildcard_match(permission, r.permission):
                    matched = r
            if matched and matched.pattern == "*" and matched.action == "deny":
                result.add(tool)
        return result

    # ------------------------------------------------------------------
    # 核心方法: ask
    # ------------------------------------------------------------------

    @staticmethod
    async def ask(
            session_id: str,
            permission: PermissionName,
            patterns: List[str],
            metadata: Optional[Dict[str, Any]] = None,
            message: Optional[str] = None,
            always: Optional[List[str]] = None,
            tool: Optional[PermissionToolRef] = None,
            ruleset: Optional[Ruleset] = None,
            request_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        权限请求流程：
        1. 对每个 pattern 评估规则
        2. deny → 抛 DeniedError
        3. allow → 跳过
        4. ask → 创建 pending + Bus 发布 + 阻塞等待 reply
        """
        s = get_permission_state()
        _ruleset = ruleset or []
        _metadata = dict(metadata or {})
        _always = always or []
        resolved_scope = None

        for pattern in (patterns or []):
            rule = PermissionNext.evaluate(
                permission, pattern, _ruleset, s["approved"]
            )
            logger.info(
                "permission.evaluate permission={} pattern={} action={}",
                permission, pattern, rule.action,
            )

            if rule.action == "deny":
                matching = [
                    r for r in _ruleset
                    if wildcard_match(permission, r.permission)
                ]
                raise PermissionDeniedError(matching)

            if rule.action == "ask":
                if resolved_scope is None:
                    resolved_scope = await PermissionScopeResolver.resolve(session_id)
                    _metadata = PermissionScopeResolver.inject_metadata(_metadata, resolved_scope)
                _metadata = PermissionNext._event_metadata(session_id, _metadata)

                pid = request_id or ascending_id("permission")

                loop = asyncio.get_running_loop()
                future: asyncio.Future[Optional[str]] = loop.create_future()

                info = PermissionRequest(
                    id=pid,
                    session_id=session_id,
                    permission=permission,
                    patterns=patterns or [],
                    metadata=_metadata,
                    message=message,
                    always=_always,
                    tool=tool,
                )
                s["pending"][pid] = PendingPermission(
                    info=info,
                    future=future,
                    ruleset=list(_ruleset),
                )

                # Bus 发布
                await Bus.publish(BusEvents.PermissionAsked, PermissionAskedPayload(
                    id=info.id,
                    session_id=resolved_scope.scope_session_id,
                    permission=info.permission,
                    patterns=info.patterns,
                    metadata=info.metadata,
                    message=info.message,
                    always=info.always,
                    tool=info.tool,
                ))

                return await future

            # action == "allow" → continue to next pattern

        # 所有 patterns 都 allow → 直接放行
        return None

    # ------------------------------------------------------------------
    # 核心方法: reply
    # ------------------------------------------------------------------

    @staticmethod
    async def reply(
            request_id: str,
            reply: Reply,
            message: Optional[str] = None,
    ) -> None:
        """
        权限回复处理：
        - "reject" → reject 本请求 + 级联 reject 同 session 所有 pending
        - "once"   → resolve 本请求
        - "always"  → runtime session 优先写回 session rules，否则持久化项目规则
        """
        s = get_permission_state()
        existing = s["pending"].pop(request_id, None)
        if existing is None:
            logger.warning("PermissionNext.reply for unknown request id={}", request_id)
            return

        logger.info("PermissionNext.reply id={} reply={}", request_id, reply)

        # Bus 发布
        await Bus.publish(BusEvents.PermissionReplied, PermissionRepliedPayload(
            session_id=existing["info"].session_id,
            request_id=existing["info"].id,
            reply=reply,
        ))

        if reply == "reject":
            # reject 本请求
            error = PermissionCorrectedError(message) if message else PermissionRejectedError()
            existing["future"].set_exception(error)

            # 级联 reject 同 session 的所有 pending
            session_id = existing["info"].session_id
            to_reject = [
                (pid, p) for pid, p in s["pending"].items()
                if p["info"].session_id == session_id
            ]
            for pid, p in to_reject:
                del s["pending"][pid]
                await Bus.publish(BusEvents.PermissionReplied, PermissionRepliedPayload(
                    session_id=p["info"].session_id,
                    request_id=p["info"].id,
                    reply="reject",
                ))
                p["future"].set_exception(PermissionRejectedError())
            return

        if reply == "once":
            existing["future"].set_result(message.strip() if message and message.strip() else None)
            return

        if reply == "always":
            existing["future"].set_result(message.strip() if message and message.strip() else None)
            allow_rules = PermissionNext._allow_rules_for_request(existing["info"])
            session_id = existing["info"].session_id

            from we0_agent.core.session.session import Session
            try:
                runtime_rules = Session.runtime_permission_rules(session_id)
            except Exception:
                runtime_rules = None

            if runtime_rules is not None:
                try:
                    await Session.set_runtime_permission(
                        session_id,
                        PermissionNext.merge(runtime_rules, allow_rules),
                    )
                except Exception:
                    logger.exception("failed to persist session runtime permission approval")
            else:
                for rule in allow_rules:
                    s["approved"].append(rule.model_copy(deep=True))

            to_resolve: List[tuple[str, PendingPermission]] = []
            project_id = None
            row = None
            if runtime_rules is None:
                try:
                    row = await Session.get(session_id)
                    project_id = row.project_id if row is not None else None
                except Exception:
                    project_id = None

            for pid, p in list(s["pending"].items()):
                if runtime_rules is not None:
                    if p["info"].session_id != session_id:
                        continue
                    approval_rules = allow_rules
                else:
                    if project_id is not None:
                        try:
                            pending_row = await Session.get(p["info"].session_id)
                        except Exception:
                            pending_row = None
                        if pending_row is None or pending_row.project_id != project_id:
                            continue
                    elif p["info"].session_id != session_id:
                        continue
                    approval_rules = s["approved"]

                ok = all(
                    PermissionNext.evaluate(
                        p["info"].permission,
                        pat,
                        p["ruleset"],
                        approval_rules,
                    ).action == "allow"
                    for pat in p["info"].patterns
                )
                if ok:
                    to_resolve.append((pid, p))

            for pid, p in to_resolve:
                del s["pending"][pid]
                await Bus.publish(BusEvents.PermissionReplied, PermissionRepliedPayload(
                    session_id=p["info"].session_id,
                    request_id=p["info"].id,
                    reply="always",
                ))
                p["future"].set_result(None)

            if runtime_rules is None:
                try:
                    if row is None:
                        row = await Session.get(session_id)
                    if row is None:
                        return
                    current_rules = Session.project_permission_rules(row.directory)
                    approved_rules = PermissionNext.merge(current_rules, allow_rules)
                    await Session.set_permission(session_id, approved_rules)
                except Exception:
                    logger.exception("failed to persist project permission approval")
            return

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    @staticmethod
    def list_pending() -> List[PermissionRequest]:
        """获取待处理的权限请求"""
        s = get_permission_state()
        return [p["info"] for p in s["pending"].values()]
