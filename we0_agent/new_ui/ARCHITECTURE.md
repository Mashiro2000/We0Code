# New UI Architecture

这份文档是 `we0_agent/new_ui/` 的正式重构约束。

目标不是修旧 UI，而是：

1. 完全重写底层结构
2. 保持现有 TUI 的 UI 样式一致
3. 保持现有交互语义一致
4. 保持现有用户体验一致
5. 让后续扩展不再依赖旧 UI 的隐式耦合

## 0. 原始需求与已确认方向

这次重构最初对齐的问题就是下面这六类：

1. 层次和布局怎么用盒子模型重画，要求易扩展、组合模式
2. 调度、后台 subagent、后台 shell、消息队列如何统一注入 session busy / idle
3. `config / mcp / model / tasks / resume / rewind / team / plan / permission / question / btw / input`
   这些能力如何分层、如何排优先级、哪些能抽共同基件
4. 特殊模式的快捷键如何统一
5. team 主从窗口如何复用，是否要抽基类或角色策略
6. tasks 如何做即时展示，而不是只停留在一个面板里

围绕这六类问题，已经确认过的方向是：

1. 不能继续按“一个 prompt + 几个补丁 panel”去长
2. 必须严格区分“事件来源”“显示载体”“交互优先级”
3. 根树固定，不允许业务自由插 root children
4. 页面层和组件层要解耦，不能让组件决定根布局
5. mode、window role、interaction routing 都要显式建模
6. 新 UI 必须先把架构对齐，再继续写 renderer 和接线

## 1. 项目共识

这次重构的前提非常明确：

1. 老 UI 只是参考，不再作为演进底座
2. 不考虑兼容式重构
3. 不继续在 `we0_agent/ui/*` 上补丁式演化
4. 新结构、新状态机、新 renderer、新 routing 只写在 `we0_agent/new_ui/*`
5. cutover 前允许对照旧 UI 行为，但不允许把新逻辑塞回旧目录

换句话说：

1. 旧 UI 提供“视觉和交互对照标准”
2. 新 UI 才是未来唯一真相

## 2. 为什么必须重写

老 UI 的问题不是“功能不够”，而是“结构不再适合扩展”。

它目前的核心问题有：

1. prompt、live、standalone selector 是三套不同的页面系统
2. 输入框、footer、panel、overlay 不是同一棵显式布局树
3. resize 依赖 repaint / 补绘 / scrollback 修复
4. 高优先级交互曾经分散在显示逻辑和键盘逻辑两边
5. team、subagent、permission、question、btw、tasks 这些能力不断叠加后，耦合已经过高

结论：

1. 老 UI 的“效果”值得保留
2. 老 UI 的“结构”不能继续沿用

## 3. 重构不变式

无论后续实现怎么演进，以下规则都不能破：

1. 输入框必须始终属于页面根布局的一部分
2. `body / panel / overlay / input / footer / modal` 必须属于同一套页面树
3. resize 只能通过 layout invalidation + renderer diff 修复
4. 高优先级窗口不能自由叠加，必须进入统一层级模型
5. 页面层负责“放哪里”，组件层负责“长什么样、怎么交互”
6. owner、scope、presenter、foreground 必须显式建模，不能混在 UI 分支判断里
7. 特殊模式不能靠 scattered `if/else` 维护，要进入统一 router / policy

## 4. 根盒子模型

根页面树固定为：

1. `Viewport`
2. `BodySlot`
3. `PanelSlot`
4. `OverlayLane`
5. `InputDock`
6. `FooterDock`
7. `ModalLayer`

各层职责：

1. `BodySlot`
   welcome、transcript、streaming content、tool output、team notice、queued message、task preview
2. `PanelSlot`
   tasks、mcp、team、config 这类可停留、可浏览、可返回的面板
3. `OverlayLane`
   permission、question、btw 这类短时阻断型交互
4. `InputDock`
   主输入框和它的 inline 行为
5. `FooterDock`
   badge、mode、thinking、compact team、status、task summary
6. `ModalLayer`
   model、resume、rewind、standalone btw 这种独占型页面

## 5. 表现层分类

新 UI 不再把所有东西都叫 panel。

必须分成四类：

1. `BodySurface`
2. `PanelSurface`
3. `OverlaySurface`
4. `ModalSurface`

输入和 footer 作为 dock surface 处理，不混进上面三类。

这意味着：

1. `tasks / mcp / team / config` 属于 panel
2. `permission / question / btw` 属于 overlay
3. `/model / /resume / rewind / standalone btw` 属于 modal
4. 输入框不是 panel，也不是 overlay

## 6. 组件层原则

不要做一个巨型 `BasePanel`。

组件层应维持小而稳的基元：

1. `TextInputWidget`
2. `ChoiceWidget`
3. `CommandBrowserWidget`
4. `StreamWidget`
5. `TaskPreviewWidget`

其中：

1. `PermissionWidget` 和 `QuestionWidget` 可以共用 `ChoiceWidget` 语义
2. `tasks / mcp / config / team` 可以共用 `CommandBrowserWidget`
3. 输入框不能和权限窗口共基类

原则是：

1. 输入组件是一类
2. 选择类组件是一类
3. 浏览器类组件是一类
4. 流式内容类组件是一类

## 7. 运行时状态模型

运行时不要把所有概念压成一个枚举。

至少拆成三层：

1. `SourceKind`
   user / assistant / tool / background_shell / background_agent / team / system
2. `SurfaceKind`
   body_item / panel / overlay / modal / footer_badge / toast
3. `ActivityState`
   idle / busy / paused / blocked

然后通过统一的 session runtime state 注入 UI：

1. `busy_reason`
2. `active_turn_id`
3. `background_jobs`
4. `pending_overlays`
5. `queued_user_inputs`
6. `foreground_owner`
7. `input_block_reason`

当前已经显式落地的 runtime 字段包括：

1. `active_turn_id`
2. `background_jobs`
3. `queued_events`
4. `input_blockers`
5. `foreground_session_id`
6. `foreground_owner_session_id`
7. `presenter_session_id`

这些状态只能驱动 UI，不能由 UI 反向拼装业务状态。

## 8. 交互层级与优先级

交互优先级固定为：

1. `ModalLayer`
2. `OverlayLane`
3. `PanelSlot`
4. `InlineWidget`
5. `InputDock`

补充规则：

1. overlay 只允许一个 active，其他进入 FIFO queue
2. 高优先级窗口先来先服务
3. modal 不参与 overlay / panel 竞争
4. 某些 panel 可以不阻断输入，例如 team panel
5. 某些 panel 会替换输入，例如 tasks / mcp

`Esc` 的退栈顺序固定为：

1. 先关 modal
2. 再关 active overlay
3. 再关 panel
4. 再关 inline widget
5. 再清空 input
6. 再进入 interrupt / exit

这部分现在由 `interaction_stack.py` 建模，后续所有快捷键都要依赖这层，而不是各自维护状态。

## 9. 交互事件与窗口编排

`interaction_stack.py` 解决的是“层级”，还不解决“请求从哪来、该注入哪个窗口”。

因此新 UI 现在显式补一层：

1. `interaction_event.py`
   定义 panel / overlay / modal / input / inline widget 的 typed event
2. `window_hub.py`
   负责按 `owner / presenter / foreground / bubble_chain` 解析路由，并把事件注入 `SessionWindowController`
3. `scene_runtime.py`
   负责把上层 adapter 或未来 shell runtime 的 render request 收束到统一窗口主链，而不是自己直接拼 scene

这层必须承担三个职责：

1. 不让 permission / question / btw 继续直接改 prompt/live 内部字段
2. 不让 owner 和 presenter 的判断散落在 renderer 或 shell adapter 里
3. 让 overlay 的 ticket 队列和可见 widget 队列一起受管，而不是一边有 queue、一边靠临时变量找内容

结论：

1. `interaction_stack.py` 是窗口内层级状态
2. `window_hub.py` 是窗口之间的交互编排入口
3. `scene_runtime.py` 是窗口 render 主链对外暴露的接入入口

补充一个实现约束：

1. legacy prompt/live 的提取逻辑不能继续堆进一个大文件
2. prompt 与 live 的 builder 必须拆开
3. 不再保留 `state_builder.py` 这类 flat re-export 壳层，直接从 prompt/live builder 模块导入
4. 不再保留 `prompt_mirror.py` / `live_mirror.py` 这类重复包 runtime 的 facade，直接使用 `bridge_surface_runtime.py`
5. 旧 prompt/live 对象进入 builder 前，先转换成 typed bridge snapshot
6. builder 只消费 typed bridge snapshot，不直接依赖 legacy object 明细

## 10. 快捷键路由

快捷键必须统一走 `KeyRouter`，不能再散在 prompt/live 的分支里。

标准分层：

1. `Reserved`
2. `Modal`
3. `Overlay`
4. `Panel`
5. `Widget`
6. `Input`
7. `Fallback`

几个关键要求：

1. `Esc` 要走统一退栈策略

## 11. Bridge 输入边界

虽然新 UI 的布局、窗口、交互主链已经重写，但在真正 cutover 前，
prompt/live 的输入侧仍然可能来自旧对象。

这个阶段的约束是：

1. 旧对象只能停留在 bridge 边界
2. bridge 边界必须先产出 typed snapshot
3. builder / runtime / hub / renderer 不直接读取旧对象字段
4. 真正替换输入侧 runtime 时，只删除或替换 bridge snapshot 提取层

当前对应实现：

1. `legacy_bridge.py`
   负责旧对象边界访问
2. `bridge_snapshot.py`
   负责把旧对象投影成 typed bridge snapshot 和通用 widget snapshot
3. `bridge_surface_runtime.py`
   作为唯一的 bridge runtime 入口，负责把 bridge 输入接到 `SessionSceneRuntime`
4. `legacy_prompt_builder.py` / `legacy_live_builder.py`
   只消费 typed bridge snapshot，不再接收 bridge 对象本身
5. `contracts.py`
   `PromptSessionSurface` / `LiveSurface` 正式暴露 `snapshot()`，作为 shell-facing 的 surface snapshot 边界
6. `surface_status.py`
   为 prompt/live surface 提供 typed shell-facing status，替代 hint/notice/btw 这类零散读取接口
7. `surface_config.py`
   为 prompt/live surface 提供 typed shell-facing 构造参数边界
8. `surface_factory.py`
   `shell_app` 通过 factory 请求 prompt/live surface，adapter 选择收敛到工厂层
9. `surface_profile.py`
   为 prompt session / interactive live / background live 提供稳定的行为 profile，避免 shell 层重复拼配置字段
10. `app_runtime.py`
    为 `new_ui.app` 提供真实 session runtime host，把 transcript/tasks/model/status 投影成 app 侧 typed snapshot
11. `app.py`
    独立新入口通过 `AppSessionRuntimeHost + SessionSceneRuntime + WindowHub` 运行，不再只是合成 demo 状态
2. `Ctrl+C` 必须保留全局中断语义
3. panel 是否阻断 input 必须是 typed state，不是硬编码
4. 特殊模式是 profile / policy，而不是复制一套 handler

## 12. Team / 主从窗口模型

不要走 `LeadWindow` / `TeammateWindow` 深继承树。

正确方向是：

1. `SessionWindow`
2. `WindowRolePolicy`
3. `InteractionRoutingPolicy`
4. `SurfaceAssembler`
5. `RuntimeStateBinder`

也就是：

1. 窗口壳子只有一个
2. lead / teammate / solo 只是 policy 不同
3. session 切换优先复用窗口壳子
4. owner 和 presenter 必须分离

明确语义：

1. `owner`
   谁对交互结果负责
2. `presenter`
   在哪个前台窗口展示
3. `foreground`
   当前真正激活的是谁
4. `scope`
   权限或交互应归属到哪个 session

对 subagent 和 teammate：

1. subagent 默认向 parent 冒泡
2. teammate 默认向 lead 冒泡
3. 但 presenter 可以落到当前 foreground 窗口

## 13. Tasks 的双层展示

`tasks` 不能只存在于 `/tasks` 面板。

应该天然分成两层：

1. `TaskPreviewBlock`
   注入 `BodySlot`，负责即时感知
2. `TaskManagerPanel`
   注入 `PanelSlot`，负责列表和管理

对应能力：

1. 用户不打开 `/tasks`，也能看到任务正在跑
2. 用户打开 `/tasks`，才进入操作和筛选

## 14. 推荐的模块分层

当前和后续的正式方向应为：

1. `runtime_state.py`
   session busy/idle、background jobs、queued inputs、input blockers
2. `interaction_stack.py`
   modal / overlay / panel / widget / input 的层级与退栈
3. `surface.py`
   body / panel / overlay / dock / modal 的结构模型
4. `widget.py`
   input / choice / browser / stream / task preview
5. `page.py`
   prompt/live/modal 的页面解析
6. `interaction_event.py`
   typed 交互请求契约
7. `key_router.py`
   上下文快捷键分发
8. `window.py`
   solo / lead / teammate 的 policy 与窗口复用
9. `window_runtime.py`
   把 runtime、interaction stack、window role、route、page state 装配成统一 `WindowViewState`
10. `window_hub.py`
    把交互请求按 owner / presenter 路由进对应 session 的窗口状态
11. `scene_runtime.py`
    统一 adapter / shell / 上层调用者进入窗口 render 主链的入口
12. `window_render.py`
    把 `WindowViewState` 转成默认 contributions，并驱动统一的 render driver
13. `window_session.py`
    在窗口壳子复用时，为每个 session 保留自己的 `surface_mode / interaction / widgets`
14. `layout_engine.py`
    盒子几何布局
15. `pipeline.py`
    统一渲染流水线
16. `driver.py`
    viewport、render target、最小提交帧

## 15. cutover 原则

在正式切换到新 renderer 前，遵守以下规则：

1. 旧 UI 继续作为现网行为参考
2. 新能力优先在 `new_ui` 自证
3. 先把结构、状态机、路由、policy 做完整
4. 再做 renderer 接入
5. 最后做 shell cutover

这个顺序不能反：

1. 先结构
2. 再渲染
3. 最后接线

## 16. 成功标准

重构完成的标准不是“代码换地方了”，而是：

1. 终端 resize 时输入框始终稳定贴底
2. modal / overlay / panel 不会互相乱叠
3. team / subagent / permission / question / btw 的交互优先级稳定
4. 同样的 UI 效果不再依赖 prompt_toolkit/rich 的隐式树
5. 后续新增 config、mcp、team、tasks、更多 selector 时，不再需要改一堆旧分支

如果某个实现方案破坏了上面这些标准，就说明它偏离了这次重构的目标。
