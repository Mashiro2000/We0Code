"""
LiveView 内嵌的轻量 inline 补全。

不依赖 prompt_toolkit，纯 Rich 渲染。
用户在假输入框里打 `/` 或 `@` 时激活，显示候选列表。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.console import Group, RenderableType
from rich.text import Text


@dataclass(slots=True)
class CompletionItem:
    text: str          # 补全后插入的文本（e.g. "/btw " 或 "@src/main.py "）
    display: str       # 显示名（e.g. "/btw" 或 "src/main.py"）
    description: str   # 描述（e.g. "Ask a quick side question..."）


class InlineCompleter:
    """
    管理候选列表状态：激活/过滤/选择/确认。

    调用方职责：
    - 每次 _input_buffer 变化时调用 update(buffer)
    - 渲染时调用 render() 获取候选列表 UI
    - 键盘事件时调用 handle_key() 处理方向键/Tab/Esc
    """

    MAX_VISIBLE = 8

    def __init__(
        self,
        *,
        slash_items: list[CompletionItem] | None = None,
        file_root: Path | None = None,
    ) -> None:
        self._slash_items = slash_items or []
        self._file_root = file_root
        self._candidates: list[CompletionItem] = []
        self._focus: int = 0
        self._active: bool = False
        self._trigger: str = ""      # "/" or "@"
        self._prefix: str = ""       # 用户在 trigger 后输入的文字

    @property
    def is_active(self) -> bool:
        return self._active and bool(self._candidates)

    def update(self, buffer: str) -> None:
        """根据当前输入 buffer 决定是否激活补全、过滤候选。"""
        # 找最后一个 token
        stripped = buffer.lstrip()

        if stripped.startswith("/") and " " not in stripped:
            # slash 补全
            self._trigger = "/"
            self._prefix = stripped[1:]
            self._candidates = self._filter_slash(self._prefix)
            self._active = True
            self._clamp_focus()
            return

        if "@" in stripped:
            at_pos = stripped.rfind("@")
            after_at = stripped[at_pos + 1:]
            if " " not in after_at:
                self._trigger = "@"
                self._prefix = after_at
                self._candidates = self._filter_files(self._prefix)
                self._active = bool(self._candidates)
                self._clamp_focus()
                return

        self._deactivate()

    def _filter_slash(self, prefix: str) -> list[CompletionItem]:
        if not prefix:
            return list(self._slash_items)
        lowered = prefix.lower()
        return [
            item for item in self._slash_items
            if lowered in item.display.lower()
        ]

    def _filter_files(self, prefix: str) -> list[CompletionItem]:
        if self._file_root is None:
            return []
        try:
            search_path = self._file_root / prefix if prefix else self._file_root
            if prefix and not search_path.exists():
                search_path = search_path.parent
            if not search_path.is_dir():
                search_path = search_path.parent
            if not search_path.is_dir():
                return []

            items: list[CompletionItem] = []
            lowered = prefix.lower()
            for entry in sorted(search_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
                if entry.name.startswith("."):
                    continue
                rel = str(entry.relative_to(self._file_root))
                if lowered and lowered not in rel.lower():
                    continue
                suffix = "/" if entry.is_dir() else ""
                items.append(CompletionItem(
                    text=f"@{rel}{suffix} ",
                    display=f"{rel}{suffix}",
                    description="dir" if entry.is_dir() else "",
                ))
                if len(items) >= 30:
                    break
            return items
        except (OSError, ValueError):
            return []

    def _deactivate(self) -> None:
        self._active = False
        self._candidates = []
        self._focus = 0
        self._trigger = ""
        self._prefix = ""

    def _clamp_focus(self) -> None:
        if not self._candidates:
            self._focus = 0
        else:
            self._focus = max(0, min(self._focus, len(self._candidates) - 1))

    # ── 键盘处理 ──────────────────────────────────────────────────────────

    def move_up(self) -> None:
        if self._candidates:
            self._focus = (self._focus - 1) % len(self._candidates)

    def move_down(self) -> None:
        if self._candidates:
            self._focus = (self._focus + 1) % len(self._candidates)

    def accept(self) -> str | None:
        """Tab/Enter 确认当前选中项。返回应替换到 buffer 的完整文本，None 表示无候选。"""
        if not self._candidates:
            return None
        item = self._candidates[self._focus]
        self._deactivate()
        return item.text

    def dismiss(self) -> None:
        """Esc 关闭补全列表。"""
        self._deactivate()

    # ── 渲染 ──────────────────────────────────────────────────────────────

    def render(self) -> RenderableType | None:
        """渲染候选列表。返回 None 表示无活跃补全。"""
        if not self.is_active:
            return None

        total = len(self._candidates)
        window = min(self.MAX_VISIBLE, total)
        start = max(0, min(self._focus - window // 2, total - window))
        end = min(total, start + window)

        lines: list[RenderableType] = []
        for idx in range(start, end):
            item = self._candidates[idx]
            focused = idx == self._focus
            line = Text()
            if focused:
                line.append(" ❯ ", style="bold cyan")
                line.append(item.display, style="bold cyan")
            else:
                line.append("   ", style="grey50")
                line.append(item.display, style="white")
            if item.description:
                line.append(f"  {item.description}", style="grey50")
            lines.append(line)

        if total > window:
            lines.append(Text(f"   … {total - window} more", style="grey50"))

        return Group(*lines)