**Pixel Office Bridge**

这个 bridge 是一个 opencode-style `TS` 插件。

它做的事情很简单：

- 监听 `session.created`
- 优先监听 `agent.runtime.spawned`
- 监听 `session.status`
- 监听 `permission.asked / permission.replied`
- 监听 `tool.execute.after` 里的 `Agent` 结果做兜底补全
- 输出一份接近 `pixel-agents` message protocol 的 `events.jsonl`

**默认输出目录**

默认会写到：

```text
~/.we0claw/pixel-office/<project-key>/
```

目录里会有：

- `events.jsonl`
- `state.json`
- `manifest.json`

**插件目录结构**

现在 `pixel office` 已经收成一个更像独立插件包的目录：

- `plugins/opencode/pixel-office/bridge.ts`
- `plugins/opencode/pixel-office/viewer/index.html`
- `plugins/opencode/pixel-office/viewer/app.css`
- `plugins/opencode/pixel-office/viewer/app.js`

兼容入口还保留在：

- `plugins/opencode/pixel-office-bridge.ts`

这样现有 `runtime.json` 不需要立刻调整。

如果你想自己指定位置，可以设置环境变量：

```bash
export WE0_PIXEL_OFFICE_DIR=/absolute/path/to/pixel-office
```

**本地 Viewer**

仓库里现在带了一个零依赖 viewer：

```bash
python scripts/pixel_office_viewer.py --open
```

如果你想显式指定 bridge 输出目录：

```bash
python scripts/pixel_office_viewer.py --dir ~/.we0claw/pixel-office/<project-key> --open
```

viewer 会轮询：

- `state.json`
- `manifest.json`
- `events.jsonl`

当前会展示：

- 房间里的 subagent / teammate worker
- runtime status: `active / idle`
- permission waiting 状态
- 当前 mode
- team message sent / received 计数
- 最近一条 team message 摘要
- 最近事件流

**启用方式**

在 `runtime.json` 里加一个插件项：

```json
{
  "plugins": {
    "pixel-office-bridge": {
      "enabled": true,
      "entry": "/absolute/path/to/agent-loop/plugins/opencode/pixel-office-bridge.ts",
      "export": "PixelOfficeBridge",
      "runtime": "node"
    }
  }
}
```

**当前桥接的事件**

- `agent.runtime.spawned` -> `agentCreated`，附带明确的 agent 元信息
- `agent.runtime.closed` -> `agentClosed`
- `session.created` -> `agentCreated`
- `session.status busy/retry` -> `agentStatus(active)`
- `session.status idle`
  - 临时 subagent: `agentClosed`
  - persistent teammate: `agentStatus(idle)`
- `permission.asked` -> `agentToolPermission`
- `permission.replied` -> `agentToolPermissionClear`
- `tool.execute.after(Agent)` -> 对 `sessionId / model / teammate / agent_type` 做兜底补全

**当前已实现的 runtime / team 事件**

- `agent.runtime.spawned`
- `agent.runtime.closed`
- `agent.runtime.mode_changed`
- `team.message.sent`
- `team.message.received`

**当前约束**

- 这版 viewer 是本地轻量版，不是直接复用 `pixel-agents` 原始 UI
- viewer 静态资源已经拆到 `plugins/opencode/pixel-office/viewer/`
- 事件协议已经尽量贴近 `pixel-agents`，后面接 viewer 会更顺
- 现在优先走显式 `agent.runtime.spawned`，`session.created` 和 `tool.execute.after` 都只是兜底
