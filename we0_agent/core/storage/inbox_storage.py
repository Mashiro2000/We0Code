"""Inbox storage — 基于文件的 teammate mailbox 存储层

路径规范通过 ``Constants.PathConstants`` 统一定义：
  teams/{team_name}/inboxes/{agent_name}.json

文件内容为 JSON 数组，每条消息是一个 InboxMessage 对象。
写操作使用文件锁保证并发安全。
"""
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiofiles
from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import TeamMessageSentPayload
from we0_agent.core.bus.runtime_events import RuntimeEventPublisher
from we0_agent.core.utils.lock import Lock


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class InboxMessage(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    from_agent: str  # 发送者名称（"from" 是 Python 关键字）
    text: str  # 消息正文
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    color: Optional[str] = None  # 发送者颜色（用于 TUI 渲染）
    summary: Optional[str] = None  # 摘要（idle_notification 用）
    read: bool = False

    def to_file_dict(self) -> dict:
        d = self.model_dump()
        d["from"] = d.pop("from_agent")  # 文件存储用 "from" key，与官方对齐
        return d

    @classmethod
    def from_file_dict(cls, d: dict) -> "InboxMessage":
        d = dict(d)
        d["from_agent"] = d.pop("from", "")
        return cls.model_validate(d)


# ---------------------------------------------------------------------------
# 存储层
# ---------------------------------------------------------------------------

class InboxStorage:
    """
    Teammate mailbox 文件存储。

    路径：`Constants.PathConstants.team_inbox_path(team_name, agent_name)`
    每个文件是一个 JSON 数组（追加写、标记已读、清理已读）。
    """

    @staticmethod
    def _inbox_path(agent_name: str, team_name: str) -> Path:
        base = Constants.PathConstants.team_inboxes_dir(team_name)
        base.mkdir(parents=True, exist_ok=True)
        return Constants.PathConstants.team_inbox_path(team_name, agent_name)

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    @staticmethod
    async def read_all(agent_name: str, team_name: str) -> list[InboxMessage]:
        """读取 inbox 中所有消息（含已读）。"""
        path = InboxStorage._inbox_path(agent_name, team_name)
        if not path.exists():
            return []
        try:
            async with await Lock.read(str(path)):
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    raw = await f.read()
            return [InboxMessage.from_file_dict(d) for d in json.loads(raw)]
        except Exception as e:
            logger.error(f"[InboxStorage] read_all failed agent={agent_name}: {e}")
            return []

    @staticmethod
    async def read_unread(agent_name: str, team_name: str) -> list[InboxMessage]:
        """读取未读消息。"""
        all_msgs = await InboxStorage.read_all(agent_name, team_name)
        return [m for m in all_msgs if not m.read]

    # ------------------------------------------------------------------
    # 写
    # ------------------------------------------------------------------

    @staticmethod
    async def append(agent_name: str, team_name: str, message: InboxMessage) -> None:
        """追加一条消息到 inbox（加写锁）。"""
        path = InboxStorage._inbox_path(agent_name, team_name)
        async with await Lock.write(str(path)):
            # 读现有内容
            existing: list[dict] = []
            if path.exists():
                try:
                    async with aiofiles.open(path, "r", encoding="utf-8") as f:
                        existing = json.loads(await f.read())
                except Exception:
                    existing = []
            existing.append(message.to_file_dict())
            async with aiofiles.open(path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(existing, ensure_ascii=False, indent=2))
        inspection = RuntimeEventPublisher.inspect_team_message(message.text)
        await RuntimeEventPublisher.publish_team_message_sent(
            TeamMessageSentPayload(
                message_id=message.id,
                team_name=team_name,
                recipient_agent=agent_name,
                from_agent=message.from_agent,
                summary=message.summary,
                structured=inspection.structured,
                message_type=inspection.message_type,
            )
        )
        logger.debug(f"[InboxStorage] appended msg id={message.id} → {agent_name}@{team_name}")

    # ------------------------------------------------------------------
    # 标记已读
    # ------------------------------------------------------------------

    @staticmethod
    async def mark_read(agent_name: str, team_name: str, message_ids: set[str]) -> None:
        """将指定 id 的消息标记为已读（加写锁）。"""
        if not message_ids:
            return
        path = InboxStorage._inbox_path(agent_name, team_name)
        if not path.exists():
            return
        async with await Lock.write(str(path)):
            try:
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    messages: list[dict] = json.loads(await f.read())
                for m in messages:
                    if m.get("id") in message_ids:
                        m["read"] = True
                async with aiofiles.open(path, "w", encoding="utf-8") as f:
                    await f.write(json.dumps(messages, ensure_ascii=False, indent=2))
            except Exception as e:
                logger.error(f"[InboxStorage] mark_read failed: {e}")

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------

    @staticmethod
    async def clear_read(agent_name: str, team_name: str) -> int:
        """删除已读消息，返回剩余未读数量。"""
        path = InboxStorage._inbox_path(agent_name, team_name)
        if not path.exists():
            return 0
        async with await Lock.write(str(path)):
            try:
                async with aiofiles.open(path, "r", encoding="utf-8") as f:
                    messages: list[dict] = json.loads(await f.read())
                unread = [m for m in messages if not m.get("read", False)]
                async with aiofiles.open(path, "w", encoding="utf-8") as f:
                    await f.write(json.dumps(unread, ensure_ascii=False, indent=2))
                return len(unread)
            except Exception as e:
                logger.error(f"[InboxStorage] clear_read failed: {e}")
                return 0

    @staticmethod
    def delete_inbox(agent_name: str, team_name: str) -> None:
        """删除整个 inbox 文件（TeamDelete 时调用）。"""
        path = InboxStorage._inbox_path(agent_name, team_name)
        if path.exists():
            path.unlink()
            logger.debug(f"[InboxStorage] deleted inbox {agent_name}@{team_name}")
