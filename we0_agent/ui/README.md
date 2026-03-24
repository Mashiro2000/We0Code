# we0_agent UI 状态机说明

## 0. 当前定位

`we0_agent/ui` 现在是旧 UI 的行为参考，不应该继续承担新的结构演进。

新的 TUI 重写从 `we0_agent/new_ui/` 开始，目标是：

1. 保持当前视觉和交互不变
2. 用统一根布局替代 prompt/live/modal 三套半独立状态机
3. 用盒子模型管理 body / panel / overlay / input / footer / modal

这个文档的价值主要是：

1. 解释旧 UI 现在怎么工作
2. 记录旧 UI 的耦合点和特殊机制
3. 为 `new_ui` 提供迁移参照

## 1. 核心结论

`we0_agent/ui` 不是一个“带输入框的终端页面”，而是三类不同 UI 的组合：

1. 待命态状态机：`CustomPromptSession`
2. 执行态状态机：`LiveView`
3. 独立 modal selector：`slash.py` 里直接跑的选择器 / 面板

如果只看外观，它们都像同一套 TUI。
如果看交互和优先级，它们是三套不同模型。

## 2. UI 分类

### 2.1 Prompt panels

只存在于待命态 `CustomPromptSession`：

1. `TaskPanel`
   入口：`/tasks`
   文件：`we0_agent/ui/tasks_panel.py`
2. `McpPanel`
   入口：`/mcp`
   文件：`we0_agent/ui/mcp_panel.py`
3. `PromptPermissionPanel`
   入口：pending permission
   文件：`we0_agent/ui/prompt_permission_panel.py`

它们都发生在 prompt 循环里，不属于 `LiveView`。

### 2.2 Live overlays

只存在于执行态 `LiveView`：

1. `_PermissionPanel`
2. `QuestionSelectionUI`
3. `BtwPanel`
4. team panel selection
5. inline completer

这些层会盖在 live 输入之上，live 输入优先级最低。

### 2.3 Standalone modal selectors

这类界面不属于 prompt panel，也不属于 live overlay，而是 `slash.py` 直接用 `rich.Live + KeyboardListener` 跑出来的临时 modal：

1. `/model` -> `_ModelSelector`
2. `/resume` -> `_SessionSelector`
3. `Esc Esc` rewind -> `_RewindSelector` + `_RewindModeSelector`
4. standalone `/btw <question>` -> `_run_btw_panel(...)`

这类界面更像“设置页 / 选择页 / 向导页”。
它们是一次性 modal，完成后直接返回原上下文，不参与 prompt/live 的 overlay 竞争。

## 3. 两套主状态机

### 3.1 待命态：`CustomPromptSession`

职责：

1. 欢迎页和 transcript
2. 普通输入
3. shell / agent mode 切换
4. plan / accept-edits badge
5. `/tasks` `/mcp`
6. prompt 侧权限窗口
7. team compact bar / expanded panel
8. `@file` / slash completion / rewind 入口

关键文件：

1. `we0_agent/ui/prompt.py`
2. `we0_agent/ui/tasks_panel.py`
3. `we0_agent/ui/mcp_panel.py`
4. `we0_agent/ui/prompt_permission_panel.py`

### 3.2 执行态：`LiveView`

职责：

1. 流式渲染 assistant 内容和 tool output
2. 在 session busy 时继续接收 follow-up 输入
3. 展示 question / permission / btw
4. 展示 team notice / team response
5. 展示 processing banner / thinking footer

关键文件：

1. `we0_agent/ui/visualize.py`
2. `we0_agent/ui/question_ui.py`
3. `we0_agent/ui/btw_panel.py`

### 3.3 切换关系

主链路在 `we0_agent/ui/shell_app.py`：

1. `Shell.run()` 进入 prompt 循环
2. 用户提交 agent 命令
3. `Shell._run_prompt_flow()` 创建 `LiveView`
4. `SessionPrompt.prompt()` 和 `LiveView.run()` 并发执行
5. session 回到 idle 后退出 `LiveView`
6. 回到 prompt 循环

所以“从待命到执行”的边界，不在样式，而在 `Shell` 是否把前台控制权切给了 `LiveView`。

## 4. 优先级模型

### 4.1 待命态显示优先级

`CustomPromptSession` 里建议按这个顺序理解：

1. `PromptPermissionPanel`
2. `TaskPanel`
3. `McpPanel`
4. team panel expanded selection
5. 普通 prompt 输入

其中权限窗口是最高优先级。
现在如果 prompt 侧出现 pending permission，会主动关闭 `/tasks` 和 `/mcp`，同时收起 team selection，避免权限窗口被后台面板压住。

### 4.2 执行态高优先级 overlay

`LiveView` 现在不再把多个高优先级窗口同时挂出来。

它走的是一条统一的 active + FIFO queue：

1. `permission`
2. `question`
3. `btw`

严格来说，这三类不是靠“固定绝对优先级”同屏竞争，而是：

1. 当前 active 的 overlay 拿显示和键盘
2. 后来的 overlay 进入队列
3. 当前 overlay 关闭后，按先来先到 promote 下一个

这样做的原因是：

1. 避免多个高优先级窗口同屏叠加
2. 避免显示顺序和键盘顺序分裂
3. 让输入框稳定保持在最低优先级

### 4.3 执行态剩余键盘顺序

当没有 active overlay 时，执行态再按这个顺序处理：

1. team panel selection
2. inline completer
3. 普通 live 输入

### 4.4 输入框的真实地位

输入框不是中心，它只是最低优先级的默认层。

常见状态有四种：

1. 可见且可编辑
2. 可见但只读
3. 可见但被 overlay 抢键
4. 直接被更高层面板替掉

典型例子：

1. prompt 初始化阻塞：输入框可见但只读
2. live question / permission / btw：输入框不先拿键
3. prompt permission：输入框高度直接塌成 0
4. `/tasks` `/mcp`：整个 prompt message 和 footer 都让位

## 5. “设置界面”应该怎么理解

你提到的“类似设置界面”不要混到 overlay 里。

`/model`、`/resume`、rewind chooser 这类界面，本质是：

1. 独立 modal
2. 独占键盘
3. 不依赖 prompt 输入框
4. 也不依赖 live 输入框
5. 完成后把结果写回 session / shell，再退出

它们和 `/tasks` `/mcp` 最大区别是：

1. `/tasks` `/mcp` 是 prompt 内部面板
2. `/model` `/resume` / rewind 是 standalone modal selector

所以后续如果继续做“设置类 UI”，建议直接走 selector 模式，不要塞进 prompt/live overlay 栈里。

## 6. 会话路由和 owner 规则

这是 team / subagent 下最容易混乱的部分。

### 6.1 谁拥有请求

原始 owner 可能是：

1. 普通 session 自己
2. subagent 的 parent session
3. teammate 的 lead session

### 6.2 谁负责展示

展示不是简单看原始 `session_id`，而是看 permission/question 的 scope session：

1. prompt 侧：`PermissionScopeResolver.resolve_scope_session_id(...)`
2. live 侧：`PermissionScopeResolver.sync_scope_session_id(...)`

最终会得到一个“应该归哪条会话处理”的 scope。

### 6.3 谁的窗口弹出来

真正能弹交互的前提还要过 `foreground_session_store.allows_interaction(...)`。

这意味着：

1. lead 拥有的权限，不一定非要在 lead 自己窗口里弹
2. 如果当前激活的是同 scope 的 teammate 窗口，也可以在那里展示
3. subagent 不会自己弹权限 UI，它会冒泡到 parent / lead scope

可以把它理解成：

1. owner 决定“这是谁的事”
2. foreground routing 决定“现在在哪个窗口处理这件事”

## 7. 现在各类 UI 的判断方法

### 7.1 当前是否在 prompt 状态机

看 `Shell` 是否还在等 `CustomPromptSession.prompt()`。

如果是，再按这个顺序判断：

1. `PromptPermissionPanel is not None`
2. `TaskPanel.is_open`
3. `McpPanel.is_open`
4. `team_panel_selection_active`
5. `external_input_blocked`
6. 否则就是普通 prompt 输入

### 7.2 当前是否在 live 状态机

看 `Shell._run_prompt_flow()` 是否已经起了 `LiveView.run()`。

如果是，再按这个顺序判断键盘目标：

1. active overlay（`permission / question / btw` 只会有一个）
2. `_team_panel_selection_active`
3. `_completer.is_active`
4. 普通 live 输入

### 7.3 当前是否在 standalone selector

如果你看到的是一个临时的 `Panel + ↑/↓ + Enter/Esc` 界面，并且它不是 prompt/live 里的 footer 区块，大概率就是 `slash.py` 直接跑起来的 selector。

最典型的是：

1. `/model`
2. `/resume`
3. rewind chooser

## 8. 旧 UI 的结构性耦合

下面这些点是 `new_ui` 必须主动规避的：

### 8.1 `CustomPromptSession` 没有真正的根布局

它本质上依赖 `PromptSession(...)` 默认生成的 layout，然后做二次热插拔：

1. 通过 `message` 渲染输入框上方的整块内容
2. 通过 `bottom_toolbar` 渲染输入框下方的整块内容
3. 再把 `/tasks` 和 `/mcp` 的 `ConditionalContainer` 插进默认 root.children
4. 再扫描默认 layout，把真正的 buffer window 抓出来改高度

这意味着 prompt UI 的“页面结构”并不显式存在。

### 8.2 输入框不是根布局的一等节点

真实输入 buffer 深埋在 prompt_toolkit 默认树内部。

所以旧实现只能靠：

1. 遍历 `find_all_windows()`
2. 找到绑定 default buffer 的 `BufferControl`
3. 动态改 `window.height`
4. 用 `dont_extend_height` 把输入框压回内容高度

这就是 resize 和贴底问题容易失控的根因之一。

### 8.3 welcome / transcript 不在 prompt 页面里

欢迎页和 transcript 是先打印到终端 scrollback，再进入 prompt/live。

因此：

1. prompt 页面自己并不拥有 transcript body
2. prompt resize 无法只靠自身 layout 修正历史内容
3. 才会出现后来的 resize repaint 链路

### 8.4 prompt resize 依赖“终端重打”

`CustomPromptSession` 目前会在 resize 后调用：

1. `render_session_transcript(...)`
2. `print_repainted_session_view(...)`
3. `run_in_terminal(...)`

这不是稳定布局系统，而是“输出面修复”。

### 8.5 `LiveView` 是另一套独立 renderer

执行态根本不走 prompt_toolkit layout，而是：

1. `rich.Live(...)`
2. 自己算 sticky footer
3. 自己维护 overlay queue
4. 自己维护 keyboard routing

也就是说，待命态和执行态外观看起来像一套 UI，底层其实不是一套渲染模型。

### 8.6 slash selector 是第三套 modal 机制

`/model`、`/resume`、rewind、standalone `/btw` 都不是 prompt/live 内部 slot。

它们是 `slash.py` 里独立跑起来的临时 modal。

这说明旧 UI 其实至少有三套 surface：

1. prompt page
2. live page
3. standalone modal

### 8.7 权限 / 问题 / teammate 路由还混着 scope 和 foreground

旧 UI 交互是否弹出来，不只看 owner session，还要看：

1. `PermissionScopeResolver`
2. `foreground_session_store`
3. 当前窗口是否允许交互

所以“谁拥有请求”和“当前在哪个窗口展示请求”是两回事。

这部分必须在 `new_ui` 里被显式建模，而不能继续散在 panel / view 代码里。

## 8. 关键代码入口

想理解整个 UI，不要从单个 widget 开始，按这个顺序看：

1. `we0_agent/ui/shell_app.py`
   看 prompt/live 切换和 session 路由。
2. `we0_agent/ui/prompt.py`
   看待命态状态机。
3. `we0_agent/ui/visualize.py`
   看执行态状态机和 overlay 优先级。
4. `we0_agent/ui/slash.py`
   看 standalone modal selector。
5. `we0_agent/ui/question_ui.py`
   看 question 交互细节。
6. `we0_agent/ui/team_panel.py`
   看 team compact / expanded 两种表现。

## 9. 后续演进建议

如果继续做 UI，建议坚持这三条边界：

1. prompt panel 只放待命态内部面板
2. live overlay 只放执行中必须抢键的覆盖层
3. 设置类 / 选择类 / 向导类界面全部走 standalone modal selector

这样可以避免三类交互继续混成一团。
