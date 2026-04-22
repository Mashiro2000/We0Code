"""
Agent Output Writer

负责把子 agent 执行过程中的消息/part 以 JSONL 格式流式写入 output 文件。
前台和后台均复用此模块。

JSONL 格式（每行一个 JSON）：
  {"type": "message", "data": <UserMessage|AssistantMessage>}
  {"type": "part",    "data": <TextPart|ToolPart|StepFinishPart|...>}

写入触发点：
  - BusEvents.MessageUpdated   → 写 message 行
  - BusEvents.MessagePartUpdated → 写 part 行（保留 tool running/completed/error，跳过 pending）
"""
import asyncio
from pathlib import Path
from typing import Callable, Literal, Optional, Union

import aiofiles
from loguru import logger
from pydantic import BaseModel

from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.session.message import (
    Message, Part,
    StepFinishPart, Tokens, ToolPart, ToolStateCompleted, ToolStateError, ToolStateRunning,
)
from we0_agent.core.session.message_access import TokenUsageReader


class MessageEntry(BaseModel):
    type: Literal["message"] = "message"
    data: Message


class PartEntry(BaseModel):
    type: Literal["part"] = "part"
    data: Part


OutputEntry = Union[MessageEntry, PartEntry]


def _token_total(tokens: Tokens | None) -> int:
    return TokenUsageReader.score(tokens)


def _progress_token_components(tokens: Tokens | None) -> tuple[int, int, int]:
    if tokens is None:
        return 0, 0, 0

    input_tokens = (
        int(tokens.input or 0)
        + int(tokens.cache.read or 0)
        + int(tokens.cache.write or 0)
    )
    output_tokens = int(tokens.output or 0) + int(tokens.reasoning or 0)
    return input_tokens, output_tokens, _token_total(tokens)


class AgentOutputWriter:
    """
    订阅指定 session 的 Bus 事件，把消息/part 写入 JSONL output 文件。
    同时累计实时 tool_use_count 和 progress_tokens（供 TaskOutput / tasks panel 展示）。

    用法：
        writer = AgentOutputWriter(session_id, output_file)
        writer.start()
        ...执行 agent...
        await writer.flush()
        writer.stop()
    """

    def __init__(
            self,
            session_id: str,
            output_file: str,
            on_progress: Callable[[int, int], None] | None = None,
    ):
        self.session_id = session_id
        self.output_file = output_file
        self.tool_use_count: int = 0
        self.total_tokens: int = 0
        self._latest_input_tokens: int = 0
        self._cumulative_output_tokens: int = 0
        self._on_progress = on_progress
        self._un_subs: list[Callable[[], None]] = []
        self._queue: asyncio.Queue[OutputEntry] = asyncio.Queue()
        self._writer_task: Optional[asyncio.Task] = None
        self._counted_tool_ids: set[str] = set()
        # 确保目录存在
        Path(output_file).parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 启动 / 停止
    # ------------------------------------------------------------------

    def start(self) -> None:
        """开始订阅 Bus 事件，启动后台写入 task。"""
        self._writer_task = asyncio.create_task(self._write_loop())

        self._un_subs.append(
            Bus.subscribe(BusEvents.MessageUpdated, self._on_message_updated)
        )
        self._un_subs.append(
            Bus.subscribe(BusEvents.MessagePartUpdated, self._on_part_updated)
        )

    def stop(self) -> None:
        """取消 Bus 订阅（不等待写入队列排干）。"""
        for unsub in self._un_subs:
            unsub()
        self._un_subs.clear()

    async def flush(self) -> None:
        """等待队列中所有待写入项完成，然后停止 writer task。"""
        await self._queue.join()
        if self._writer_task and not self._writer_task.done():
            self._writer_task.cancel()
            try:
                await self._writer_task
            except asyncio.CancelledError:
                pass

    # ------------------------------------------------------------------
    # Bus 回调
    # ------------------------------------------------------------------

    def _on_message_updated(self, msg) -> None:
        info: Message = msg.payload.info
        if info.session_id != self.session_id:
            return
        self._queue.put_nowait(MessageEntry(data=info))

    def _on_part_updated(self, msg) -> None:
        part: Part = msg.payload.part
        if part.session_id != self.session_id:
            return

        # ToolPart：保留 running/completed/error，供 tasks panel 实时展示当前工具状态。
        # 过滤掉 "Tool execution aborted" — 这是后台 bash 工具的正常中间态，不是真正失败
        if isinstance(part, ToolPart):
            if isinstance(part.state, ToolStateRunning):
                self._count_tool_use(part)
            elif isinstance(part.state, ToolStateCompleted):
                self._count_tool_use(part)
            elif isinstance(part.state, ToolStateError):
                if "aborted" in part.state.error.lower():
                    return
                self._count_tool_use(part)
            else:
                return

        # StepFinishPart：累加 tokens
        if isinstance(part, StepFinishPart):
            tokens = part.tokens
            input_tokens, output_tokens, fallback_total = _progress_token_components(tokens)
            if input_tokens > 0 or output_tokens > 0:
                if input_tokens > 0:
                    self._latest_input_tokens = input_tokens
                self._cumulative_output_tokens += output_tokens
                self.total_tokens = self._latest_input_tokens + self._cumulative_output_tokens
            else:
                self.total_tokens = max(self.total_tokens, fallback_total)
            self._emit_progress()

        self._queue.put_nowait(PartEntry(data=part))

    def _emit_progress(self) -> None:
        if self._on_progress is None:
            return
        self._on_progress(self.tool_use_count, self.total_tokens)

    def _count_tool_use(self, part: ToolPart) -> None:
        tool_id = part.id or part.call_id
        if not tool_id or tool_id in self._counted_tool_ids:
            return
        self._counted_tool_ids.add(tool_id)
        self.tool_use_count += 1
        self._emit_progress()

    # ------------------------------------------------------------------
    # 后台写入 loop
    # ------------------------------------------------------------------

    async def _write_loop(self) -> None:
        """从队列取项，追加写入 JSONL 文件。"""
        try:
            async with aiofiles.open(self.output_file, "w", encoding="utf-8") as f:
                while True:
                    entry = await self._queue.get()
                    try:
                        line = entry.model_dump_json()
                        await f.write(line + "\n")
                        await f.flush()
                    except Exception as e:
                        logger.error(f"[AgentOutput] write error: {e}")
                    finally:
                        self._queue.task_done()
        except asyncio.CancelledError:
            # 取消时排干剩余队列
            while not self._queue.empty():
                entry = self._queue.get_nowait()
                try:
                    async with aiofiles.open(self.output_file, "a", encoding="utf-8") as f:
                        line = entry.model_dump_json()
                        await f.write(line + "\n")
                except Exception as e:
                    logger.error(f"{type(e).__name__}: {e}")
                finally:
                    self._queue.task_done()
