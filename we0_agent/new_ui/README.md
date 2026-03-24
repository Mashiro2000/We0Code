# we0_agent/new_ui

`we0_agent/new_ui` 是新的 TUI 重写目录。

这里不追求兼容旧实现，不复用旧布局树，也不在旧 `PromptSession` / `LiveView` 上继续打补丁。

目标只有一个：

1. 保持现在的 TUI 交互样式和视觉结果
2. 彻底换成可维护的盒子模型底座

硬约束：

1. `we0_agent/ui/` 只作为参考，不承载新的重构逻辑
2. 在明确 cutover 前，新的状态机、布局、renderer、window/policy、routing 都只写在 `we0_agent/new_ui/`

正式架构约束见：

1. `we0_agent/new_ui/ARCHITECTURE.md`

## 1. 设计目标

新 UI 必须满足这些约束：

1. 输入框永远属于页面根布局的一部分，而不是 renderer 默认树里的隐藏节点
2. `welcome / transcript / live content / panels / overlays / input / footer / modals` 都要在同一棵页面树里有显式位置
3. resize 只能走 layout invalidation + renderer diff，不能再靠“终端重打 transcript”修复
4. 高优先级窗口不能同屏乱叠，只能进统一 lane
5. 视觉风格不随重构改变

## 2. 根页面树

新 UI 的页面树固定为：

1. `Viewport`
2. `Body`
3. `PanelSlot`
4. `OverlayLane`
5. `InputDock`
6. `FooterDock`
7. `ModalLayer`

含义：

1. `Body`
   承载 welcome、transcript、live content、team notice、queued message 等正文
2. `PanelSlot`
   承载 prompt 内部面板，例如 `tasks`、`mcp`、expanded team panel、prompt permission
3. `OverlayLane`
   承载执行态高优先级交互，例如 `permission`、`question`、`btw`
4. `InputDock`
   永远是底部 dock，不再依附 renderer 默认输入节点
5. `FooterDock`
   状态栏、badge、thinking footer、completion list、compact team strip
6. `ModalLayer`
   独占型 selector，例如 `/model`、`/resume`、rewind、standalone `/btw`

## 3. Surface 模型

新 UI 只认三类 surface：

1. `PromptPage`
2. `LivePage`
3. `ModalPage`

它们共享同一套根页面树，只是 slot 的占用方式不同。

### 3.1 PromptPage

典型内容：

1. body 里放 welcome / transcript / hint / summary
2. `PanelSlot` 放 prompt permission、tasks、mcp、expanded team panel
3. `InputDock` 是主输入
4. `FooterDock` 是状态、badge、completions

### 3.2 LivePage

典型内容：

1. body 里放 streaming content / tool output / queued user input / team notice
2. `OverlayLane` 放高优先级交互
3. `PanelSlot` 只承担低一层的 team selection 这类输入邻近面板
4. `InputDock` 是 follow-up 输入
5. `FooterDock` 是 thinking footer / prompt badge / status

### 3.3 ModalPage

典型内容：

1. `ModalLayer` 独占焦点
2. body 只做背景承托
3. input/footer 默认不参与交互

## 4. Slot 规则

### 4.1 PanelSlot

`PanelSlot` 不是自由堆叠区，而是单实例独占位。

Prompt 下采用固定决策顺序：

1. `prompt_permission`
2. `tasks`
3. `mcp`
4. `team_panel`

其中：

1. `prompt_permission` 会折叠 input，但保留 footer
2. `tasks` / `mcp` 会替换输入区，并隐藏 footer
3. `team_panel` 只是插在 input 上方，不折叠 input

### 4.2 OverlayLane

`OverlayLane` 只允许一个 active overlay。

进入规则：

1. 当前没有 active，就直接成为 active
2. 当前有 active，就进入 FIFO queue
3. active 关闭后，再 promote 下一个

这条规则统一适用于：

1. `permission`
2. `question`
3. `btw`

### 4.3 ModalLayer

modal 不参与 overlay 或 panel 竞争。

它是新的最上层 surface：

1. 拿走焦点
2. 不复用 input dock
3. 结束后返回之前的 page

## 5. Resize 规则

新 UI 的 resize 规则很严格：

1. 外部终端尺寸变化时，只更新 viewport size
2. 重新计算 box layout
3. 让 renderer 做 diff render
4. 不重新打印 welcome
5. 不重新打印 transcript
6. 不清屏补绘历史内容

如果某个 renderer 做不到这一点，问题在 renderer adapter，而不是在页面状态。

## 6. 实现边界

`new_ui` 先做主链结构：

1. 结构契约：`spec.py`
2. 状态机与队列：`overlay.py`
3. 页面解析：`page.py`
4. 交互层级栈：`interaction_stack.py`
5. typed 交互事件：`interaction_event.py`
6. 窗口运行时装配：`window_runtime.py`
7. 窗口级路由与 presenter 注入：`window_hub.py`
8. 会话级 scene 运行时：`scene_runtime.py`
9. 窗口渲染协调：`window_render.py`
10. 会话级窗口状态缓存：`window_session.py`

后续再做：

1. prompt_toolkit adapter
2. rich/live adapter
3. shared renderer facade

现在已经补上的接线层：

1. `contracts.py`
   定义 shell 真实依赖的 `PromptSessionSurface` / `LiveSurface`
2. `shell_adapter.py`
   把旧 `CustomPromptSession` / `LiveView` 包进 `new_ui` 的 shell-facing adapter
3. `legacy_surface_common.py`
   提供 legacy surface 的公共 runtime/context 提取逻辑
4. `bridge_snapshot.py`
   把 legacy prompt/live 对象抽成 typed bridge snapshot，builder 不再直接围着旧对象字段读状态
5. `bridge_surface_runtime.py`
   作为唯一的 bridge runtime 入口，把 bridge 输入接到 `SessionSceneRuntime`，生成 prompt/live surface snapshot
6. `legacy_prompt_builder.py`
   负责 prompt 侧的 state/widget/interaction/request 组装
7. `legacy_live_builder.py`
   负责 live 侧的 state/widget/interaction/request 组装
8. `legacy_bridge.py`
   把 legacy prompt/live 的内部状态访问收敛到单独边界层
9. `scene_presenter.py`
   提供统一 scene 组装入口，adapter 不再各自拼 composer/pipeline
10. `scene_runtime.py`
    提供统一窗口级 render 入口，adapter 现在走 `SessionWindowController + WindowRenderCoordinator`

这一步的意义是：

1. `shell_app` 不再直接依赖旧 UI 的内部字段组合
2. 新 UI 已经进入真实 shell 路径，而不是只停留在 debug renderer
3. legacy 状态提取和 scene 组装已经分层，后续替换 prompt_toolkit / rich renderer 时，优先改 bridge/runtime，不再回到
   `shell_app` 拆耦合
4. prompt/live 的 legacy 提取逻辑已经分文件，不再继续堆进一个巨型 builder
5. builder 现在优先消费 typed bridge snapshot，而不是直接绑定 legacy object 细节
6. builder 入口现在只接收 typed bridge snapshot，legacy bridge 只允许停在 adapter/runtime 外圈
7. `prompt_mirror.py` / `live_mirror.py` 这类重复包一层 runtime 的 facade 已删除，避免继续堆纯壳过渡层
8. `state_builder.py` 已删除，builder 的正式入口就是 `legacy_prompt_builder.py` / `legacy_live_builder.py`
9. `PromptSessionSurface` / `LiveSurface` 现在正式暴露 `snapshot()`，供后续 shell cutover 直接消费 surface snapshot
10. `PromptSessionSurface` / `LiveSurface` 都在补 typed `status()`，让 shell 侧读取 hint / notice / btw 状态时不再依赖零散方法
11. `surface_config.py`
    prompt/live 的构造参数已经收敛成 typed config，避免 `shell_app` 继续散着拼 adapter kwargs
12. `surface_factory.py`
    `shell_app` 通过 surface factory 创建 prompt/live surface，不再直接绑定具体 adapter 类
13. `surface_profile.py`
    interactive live / background live / prompt session 的行为模板收敛成固定 profile，保证同一种 UI 行为走同一套配置

过渡层裁剪原则：

1. 允许存在一个 bridge 输入边界，但不允许再在它外面套重复的 mirror/facade 壳
2. 允许存在按 prompt/live 拆开的 builder，但不保留额外的 flat re-export 文件
3. `new_ui` 包根不再导出 legacy bridge / mirror 这类过渡 API，避免它们看起来像正式主链

新增的编排层：

1. `interaction_event.py`
   把 permission / question / btw / panel / modal / input 这些交互请求提升成 typed event
2. `window_hub.py`
   负责把 event 通过 `owner_session_id / presenter_session_id / bubble_chain` 路由到正确窗口，并把结果注入
   `SessionWindowController`
3. `scene_runtime.py`
   负责把 `SessionSceneRenderRequest` 喂给 `SessionWindowController`，统一管理 viewport、window shell 和 render diff

这一步的意义是：

1. 交互请求不再直接改 prompt/live 内部状态
2. overlay queue 的 widget 与 ticket 终于有统一入口
3. owner 和 presenter 分离后，不必在 renderer 或 shell 层临时判断“该弹到哪个窗口”
4. shell adapter 已经开始脱离手写 `CompositionContext + SceneWidgetSet` 拼装，逐步改为走窗口主链

当前可以直接试跑的独立入口：

```bash
LOGURU_LEVEL=ERROR PYTHONPATH=. python -m we0_agent.new_ui.app
```

这个入口走 `new_ui` 自己的 `window_render / interaction_stack / runtime_state / key_router`，
不是 `we0_agent.ui.shell_app.main`。

现在它还额外挂上了 `AppSessionRuntimeHost`：

1. 后台轮询真实 session transcript / tasks / model label
2. 输入提交会直接走真实 `SessionPrompt.prompt/loop`
3. `new_ui.app` 自己仍然只负责 window/surface/layout/interaction，不把 session 细节塞回页面树

已经开始落的模式：

1. Composite：`surface.py`
2. Strategy：`window.py` 里的 role policy、`key_router.py` 里的 shortcut profile
3. State：`runtime_state.py`
4. Binder：`window_runtime.py`
5. Hub / Router：`window_hub.py`
6. Coordinator：`window_render.py`
7. Chain of Responsibility：`key_router.py`
8. State Cache：`window_session.py`
9. Factory：`widget.py`、`window.py`
10. Contribution：`composer.py`
11. Theme / Skin：`theme.py` + `chrome.py`

新增的底层能力：

1. `geometry.py`
   负责不可变矩形和尺寸运算
2. `layout_engine.py`
   负责 dock / panel / overlay / modal 的几何布局
3. `canvas_renderer.py`
   提供无依赖的调试 renderer，用来验证 surface tree 和 layout plan
4. `composer.py`
   负责让任务预览、输入框、modal browser 这类功能按 contribution 组装到页面
5. `theme.py` / `chrome.py`
   负责把视觉 token 和框体皮肤从 renderer 里剥离
6. `pipeline.py`
   把 resolve layout -> compose -> assemble -> layout -> render 收成统一流水线
7. `driver.py`
   负责 viewport、最小提交帧和 render target 边界
8. `window_runtime.py`
   负责把 `SessionRuntimeSnapshot + InteractionStackSnapshot + WindowRolePolicy` 装配成统一窗口视图状态
9. `interaction_event.py`
   负责声明窗口交互的 typed event，不再让 permission / modal / panel 用裸参数散落传递
10. `runtime_state.py`
    已经显式拆出 `SourceKind / SurfaceKind / ActivityState`，避免把来源、显示位置、忙闲状态压成一个枚举
11. `window_hub.py`
    负责把交互事件按 owner / presenter 路由到正确 session，并维护 overlay widget 的 FIFO 提升
12. `scene_runtime.py`
    负责把 adapter / 上层接入收束到统一 `SessionSceneRenderRequest`
13. `window_render.py`
    负责把 `WindowViewState -> ContributionRegistry -> RenderDriver` 串成统一窗口级渲染主链
14. `window_session.py`
    负责在窗口壳子复用时保留每个 session 的 `surface_mode / interaction / widgets`，避免 lead 和 teammate 的状态串在一起

新增的 typed 交互输入状态：

1. `interaction_stack.py` 里的 `InputState`
   负责承载 draft text / prompt / placeholder / draft_id
2. 这让 input 不再只是“有没有文本”的布尔值，而是真正的窗口输入状态

新增的 runtime 注入能力：

1. `RuntimeTaskPreviewContribution`
   让 background jobs 进入 `BodySlot`
2. `RuntimeQueuedEventContribution`
   让 queued user input / follow-up 进入 `BodySlot`
3. `RuntimeFooterContribution`
   让 `mode / activity` 进入 `FooterDock`

这一步的意义是：

1. 输入框贴底不再靠“重打终端”
2. overlay 不再挤压 body
3. modal 不再临时接管一套独立坐标逻辑
4. 新 UI 可以先在抽象层自证，再接 `rich` / `prompt_toolkit`

## 7. 老 UI 参考

老 UI 的耦合和特殊机制单独记录在：

1. `we0_agent/ui/README.md`
2. `we0_agent/new_ui/legacy_ui_audit.md`

看旧代码时，重点不是“怎么复用”，而是“哪些结构不能再沿用”。
