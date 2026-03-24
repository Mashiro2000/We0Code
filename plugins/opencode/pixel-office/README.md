**Pixel Office Plugin**

这版目录结构刻意收成更像 `peon-ping` 的插件形态：

- [bridge.ts](/Users/fenghuanglin/Codes/agent-loop/plugins/opencode/pixel-office/bridge.ts)
  runtime bridge 入口，负责消费 hooks / events 并写状态文件
- [viewer/index.html](/Users/fenghuanglin/Codes/agent-loop/plugins/opencode/pixel-office/viewer/index.html)
  viewer 页面骨架
- [viewer/app.css](/Users/fenghuanglin/Codes/agent-loop/plugins/opencode/pixel-office/viewer/app.css)
  viewer 样式
- [viewer/app.js](/Users/fenghuanglin/Codes/agent-loop/plugins/opencode/pixel-office/viewer/app.js)
  viewer 前端逻辑

兼容入口仍然保留在：

- [../pixel-office-bridge.ts](/Users/fenghuanglin/Codes/agent-loop/plugins/opencode/pixel-office-bridge.ts)

这样你现有 `runtime.json` 不用立刻改，后面再切到新路径也行。
