工具：
[patch-claude-btw.py](./patch-claude-btw.py)（CLI 版，Python 3.10+）

最新版 Claude Code 内置了 `/btw` 侧边提问功能（Marble Whisper2），可以在不打断主对话的情况下，向一个独立的轻量 agent 发起一次性的旁路提问。但该功能被 `tengu_marble_whisper2` feature flag 灰度控制——Anthropic 通过 Statsig 服务端按账户逐步放量，**绝大多数用户目前拿不到这个 flag**，功能被静默禁用，没有任何提示。

> **注意：** 使用 API Key 登录的用户（`ANTHROPIC_API_KEY` 环境变量方式）完全无法获得此功能——Statsig gate 只对 Claude.ai OAuth 账户生效，API Key 用户不在放量体系内，补丁是唯一解法。

## /btw 有什么用？

`/btw` 让你可以在 Claude 正在执行任务的过程中，插入一个快速的旁路问题，而不会打断主流程：

```
/btw 这个函数的时间复杂度是多少？
/btw git rebase 和 merge 的区别？
/btw 刚才那个报错是什么意思？
```

直接影响：

- **不中断主任务** —— 主 agent 继续在后台独立运行，`/btw` 由一个完全独立的实例处理
- **共享当前上下文** —— fork 发生在你输入 `/btw` 那一刻，新 agent 能看到此刻为止的完整对话历史
- **严格单轮回答** —— `maxTurns: 1`，且代码层面禁止调用任何工具（`canUseTool` 强制返回 `deny`），只能基于已有上下文直接给出答案
- **不污染主对话** —— `skipCacheWrite: true`，这次请求不会写回主对话的缓存，也不会出现在后续的 message history 里
- **复用提示词缓存** —— `/btw` 使用与主线程完全相同的模型，并传入相同的 `cacheSafeParams`（包含完整对话历史）。这样 `/btw` 的请求可以命中主线程已经建立的 prompt cache，**无需重新计算整个上下文的 prefill**，大幅降低延迟和费用。如果换用更小的模型或截断上下文，cache 就会 miss，反而更贵更慢。

## 什么是 Statsig feature gate？

[Statsig](https://statsig.com/) 是一个第三方 feature flag / A/B 测试平台。Claude Code 用它来做功能灰度发布——服务端维护一张「开关表」，每个用户启动 CLI 时拉取自己的开关状态，决定哪些功能可用。

具体到 `/btw`：Anthropic 在 Statsig 后台创建了一个名为 `tengu_marble_whisper2` 的 gate，只对部分账户开放。CLI 启动时从 Statsig API 拉取你的 gate 列表，缓存在 `~/.claude/statsig/` 目录下。如果你的账户不在放量名单中，这个 gate 根本不会出现在返回数据里，CLI 就 fallback 到代码中的默认值 `false`——功能关闭，无声无息。

## 补丁原理

Claude Code 通过 Statsig feature gate 控制功能开关。`isTenguMarbleWhisper2Enabled` 函数的核心逻辑：

```javascript
// 原始逻辑（混淆后）
function XS() { return td("tengu_marble_whisper2", !1, o8A) }
//                                                  ↑ 默认值 false
```

`td()` 的执行流程：
1. 查本地 override → 没有（始终 null）
2. 查 Statsig 服务端 gate → 你的账户没有这个 flag
3. 返回默认值 `!1`（false）→ 功能禁用

补丁做的事很简单——**等长 2 字节替换**，把默认值从 false 改为 true：

```
原始: tengu_marble_whisper2",!1
替换: tengu_marble_whisper2",!0
```

- `!1` 即 `false`，`!0` 即 `true`
- 只改 1 个字符（`1` → `0`），长度完全不变
- 文件大小不变，不破坏二进制结构
- 如果 Statsig 服务端下发了 gate（比如将来灰度到你），服务端值优先，补丁不会有副作用

**为什么必须等长？** bun 编译的二进制把 JS 源码原样嵌入可执行文件。长度变化会破坏内部偏移量映射，导致程序崩溃。

## 脚本流程

```
扫描安装 → 读取二进制 → 正则匹配 tengu_marble_whisper2",!1
  ├─ 匹配成功 → 备份原文件(.whisper2-bak) → 替换 !1→!0 → 写回 → macOS 重签名
  ├─ 已补丁   → 跳过
  └─ 未匹配   → 版本不兼容，不操作
```

- 支持 Windows / macOS / Linux，支持 bun / npm / pnpm 三种安装方式
- 自动备份，可一键恢复（`--restore`）
- macOS 自动 ad-hoc 重签名（修改二进制后必须重签，否则系统拒绝执行）

## 使用方式

1. 退出所有 Claude Code 进程
2. 运行补丁脚本：
   ```bash
   python3 patch-claude-btw.py          # 交互式
   python3 patch-claude-btw.py --auto   # 自动补丁
   ```
3. 新开终端启动 Claude Code，输入 `/btw 随便一个问题`，能正常得到回答即补丁成功
4. 恢复原始版本：
   ```bash
   python3 patch-claude-btw.py --restore --auto
   ```
5. **升级 Claude Code 后需重新执行**（新版本会覆盖二进制）