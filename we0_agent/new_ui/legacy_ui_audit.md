# Legacy UI Audit

这个文件记录旧 UI 的关键结构问题，供 `new_ui` 设计时对照使用。

## 1. 旧 UI 不是一套布局系统

当前 TUI 由三套 surface 拼出来：

1. `CustomPromptSession`
2. `LiveView`
3. `slash.py` 里的 standalone modal selector

外观看起来像同一套 UI，底层却是三种不同的布局与键盘模型。

## 2. Prompt 的结构性问题

关键文件：`we0_agent/ui/prompt.py`

主要问题：

1. 页面上半部分被塞进 `message=...`
2. 页面下半部分被塞进 `bottom_toolbar=...`
3. `/tasks` 和 `/mcp` 再通过 `_install_*_container()` 热插到默认 root.children
4. 输入 buffer 不是显式节点，而是通过 `_capture_input_windows()` 逆向扫描出来

结果：

1. 根布局不可见
2. 插槽边界不清晰
3. input 是否可见需要靠动态改 window.height
4. resize 很难稳定

## 3. Transcript / Welcome 不属于 prompt 页面

关键文件：

1. `we0_agent/ui/transcript.py`
2. `we0_agent/ui/welcome.py`
3. `we0_agent/ui/shell_app.py`

问题：

1. transcript 和 welcome 先打印到 scrollback
2. prompt 页面本身并不拥有 body
3. prompt resize 时没法只靠页面重排修复

这直接催生了后面的 repaint fallback。

## 4. Resize 是“输出面修补”，不是布局能力

关键文件：`we0_agent/ui/prompt.py`

相关链路：

1. `_schedule_resize_repaint(...)`
2. `_repaint_prompt_surface_for_resize(...)`
3. `print_repainted_session_view(...)`
4. `run_in_terminal(...)`

这套逻辑说明旧 prompt 没有稳定的 viewport/body/input 关系。

## 5. LiveView 是另一套独立页面

关键文件：`we0_agent/ui/visualize.py`

特点：

1. 自己维护 streaming blocks
2. 自己维护 sticky footer
3. 自己维护 overlay queue
4. 自己维护 keyboard routing

这和 prompt 完全不是同一套 renderer 抽象。

## 6. 高优先级交互曾经分裂成显示顺序和键盘顺序

后来已经修成统一 active + FIFO queue，但这个事实本身说明：

1. overlay 一开始不是独立 lane
2. 高优先级 surface 的层级规则曾经散在 compose 和 keyboard handler 两边

`new_ui` 必须把这个 lane 显式建模。

## 7. Standalone selector 是第三套 modal

关键文件：`we0_agent/ui/slash.py`

这类页面包括：

1. `/model`
2. `/resume`
3. rewind selector
4. standalone `/btw`

它们不属于 prompt panel，也不属于 live overlay。

新架构里应统一归类到 `ModalLayer`。

## 8. Scope routing 和 foreground routing 混在 UI 交互路径上

关键文件：

1. `we0_agent/core/permission/permission_scope.py`
2. `we0_agent/core/session/foreground_session.py`
3. `we0_agent/ui/prompt.py`
4. `we0_agent/ui/visualize.py`

旧 UI 的一个核心事实是：

1. owner session 不等于展示窗口
2. scope session 不等于当前激活窗口
3. teammate / subagent 的请求能冒泡，但最终还要过 foreground 判断

新 UI 需要把这两层概念显式拆开：

1. ownership
2. foreground presentation
