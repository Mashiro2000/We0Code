工具：
[patch-claude-kairos-cron.py](./patch-claude-kairos-cron.py)（CLI 版，Python 3.10+）

最新版 Claude Code 内置了 `/loop` 定时任务功能（Kairos Cron），可以让 Claude 按固定间隔自动执行 prompt。但该功能被 `tengu_kairos_cron` feature flag 灰度控制——Anthropic 通过 Statsig 服务端按账户逐步放量，**绝大多数用户目前拿不到这个 flag**，功能被静默禁用，没有任何提示。

## /loop 有什么用？

`/loop` 是 `CronCreate` / `CronDelete` / `CronList` 三个内置工具的语法糖，让你可以设置定时重复执行的任务：

```
/loop 5m check deploys        # 每 5 分钟检查一次部署状态
/loop 2h /babysit-prs          # 每 2 小时跑一次 PR 巡检
/loop 30m run tests            # 每 30 分钟跑一次测试
```

直接影响：

- **后台轮询** —— 部署监控、CI 状态检查、PR review 等重复性工作可以自动化
- **定时触发** —— 支持分钟/小时/天级别的 cron 调度，带 jitter 防止并发
- **3 天自动过期** —— 防止遗忘的任务一直跑，也可以手动 `CronDelete` 取消
- **idle 时才触发** —— 只在 REPL 空闲时执行，不打断你正在进行的对话

## 什么是 Statsig feature gate？

[Statsig](https://statsig.com/) 是一个第三方 feature flag / A/B 测试平台。Claude Code 用它来做功能灰度发布——服务端维护一张"开关表"，每个用户启动 CLI 时拉取自己的开关状态，决定哪些功能可用。

具体到 `/loop`：Anthropic 在 Statsig 后台创建了一个名为 `tengu_kairos_cron` 的 gate，只对部分账户开放。CLI 启动时从 Statsig API 拉取你的 gate 列表，缓存在 `~/.claude/statsig/` 目录下。如果你的账户不在放量名单中，这个 gate 根本不会出现在返回数据里，CLI 就 fallback 到代码中的默认值 `false`——功能关闭，无声无息。

## 补丁原理

Claude Code 通过 Statsig feature gate 控制功能开关。`isKairosCronEnabled` 函数的核心逻辑：

```javascript
// 原始逻辑（混淆后）
function CS() { return td("tengu_kairos_cron", !1, o8A) }
//                                              ↑ 默认值 false
```

`td()` 的执行流程：
1. 查本地 override → 没有（始终 null）
2. 查 Statsig 服务端 gate → 你的账户没有这个 flag
3. 返回默认值 `!1`（false）→ 功能禁用

补丁做的事很简单——**等长 2 字节替换**，把默认值从 false 改为 true：

```
原始: tengu_kairos_cron",!1
替换: tengu_kairos_cron",!0
```

- `!1` 即 `false`，`!0` 即 `true`
- 只改 1 个字符（`1` → `0`），长度完全不变
- 文件大小不变，不破坏二进制结构
- 如果 Statsig 服务端下发了 gate（比如将来灰度到你），服务端值优先，补丁不会有副作用

**为什么必须等长？** bun 编译的二进制把 JS 源码原样嵌入可执行文件。长度变化会破坏内部偏移量映射，导致程序崩溃。

## 脚本流程

```
扫描安装 → 读取二进制 → 正则匹配 tengu_kairos_cron",!1
  ├─ 匹配成功 → 备份原文件(.kairos-bak) → 替换 !1→!0 → 写回 → macOS 重签名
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
   python3 patch-claude-kairos-cron.py          # 交互式
   python3 patch-claude-kairos-cron.py --auto   # 自动补丁
   ```
3. 新开终端启动 Claude Code，输入 `/loop 5m hello`，能正常创建定时任务即补丁成功
4. 恢复原始版本：
   ```bash
   python3 patch-claude-kairos-cron.py --restore --auto
   ```
5. **升级 Claude Code 后需重新执行**（新版本会覆盖二进制）