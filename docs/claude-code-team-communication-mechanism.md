# Claude Code 团队协作通信机制深度解析

> 基于 Claude Code CLI 团队功能的实验验证，完整记录通信机制的工作原理。

---

## 目录

- [1. 架构基础：ReAct Agent](#1-架构基础react-agent)
- [2. 核心概念：回合（Turn）与空闲（Idle）](#2-核心概念回合turn与空闲idle)
- [3. 通信机制概览](#3-通信机制概览)
- [4. 主动消息（SendMessage）](#4-主动消息sendmessage)
- [5. 被动通知（Idle Notification）](#5-被动通知idle-notification)
- [6. 同伴私信可见性机制](#6-同伴私信可见性机制)
- [7. 团队成员发现机制](#7-团队成员发现机制)
- [8. 完整消息流示例](#8-完整消息流示例)
- [9. 设计哲学总结](#9-设计哲学总结)

---

## 1. 架构基础：ReAct Agent

### 什么是 ReAct？

**ReAct = Reasoning（推理）+ Acting（行动）**

Claude Code 的每个 Agent（包括 Team Lead 和所有 Worker）都是基于 ReAct 架构运行的。
核心流程是交替进行"思考"和"行动"：

```
Loop:
  1. Thought (推理): "我需要做什么？"
  2. Action (行动): 调用工具执行操作
  3. Observation (观察): 查看工具返回的结果
  4. Thought (推理): "基于结果，下一步做什么？"
  5. Action (行动): 继续执行
  ...
  N. Final Answer: 完成任务，输出结果
```

### Claude API 中的 ReAct 实现

Claude API 的消息格式天然支持 ReAct：

```json
// User → Claude
{ "role": "user", "content": "帮我创建一个文件" }

// Claude → Tools (Reasoning + Acting)
{
  "role": "assistant",
  "content": [
    { "type": "text", "text": "我需要使用 Write 工具创建文件" },
    { "type": "tool_use", "name": "Write", "input": {...} }
  ],
  "stop_reason": "tool_use"
}

// Tool Result → Claude (Observation)
{
  "role": "user",
  "content": [
    { "type": "tool_result", "tool_use_id": "...", "content": "文件创建成功" }
  ]
}

// Claude → User (Final Answer)
{ "role": "assistant", "content": "文件已创建完成", "stop_reason": "end_turn" }
```

### ConversationLoop 核心代码逻辑

```typescript
// ConversationLoop (src/core/loop.ts) 简化版
while (true) {
  // 1. Reasoning: Claude 思考应该做什么
  const response = await claudeClient.sendMessage(messages);

  // 2. Acting: Claude 决定调用哪些工具
  if (response.stop_reason === "tool_use") {
    const toolResults = [];
    for (const toolCall of response.content) {
      if (toolCall.type === "tool_use") {
        // 3. Execute action
        const result = await toolRegistry.execute(toolCall);
        toolResults.push(result);
      }
    }
    // 4. Observation: 把工具结果反馈给 Claude
    messages.push({ role: "user", content: toolResults });
    // 5. Loop back: Claude 基于结果继续推理
    continue;
  }

  // Final Answer: Claude 不再需要工具，输出最终回答
  if (response.stop_reason === "end_turn") {
    break;  // 回合结束 → 进入空闲
  }
}
```

---

## 2. 核心概念：回合（Turn）与空闲（Idle）

### 2.1 回合（Turn）的定义

**一个回合 = Agent 的一次完整 ReAct 循环**

关键点：**一个回合可以包含多次工具调用**。

```
一个回合（Turn）:
┌─────────────────────────────────────┐
│ Thought: "我要执行 5 个命令"          │
│                                     │
│ Action 1: Bash(sleep 1) → OK        │
│ Action 2: Bash(sleep 1) → OK        │
│ Action 3: Bash(sleep 1) → OK        │
│ Action 4: Bash(sleep 1) → OK        │
│ Action 5: Bash(sleep 1) → OK        │
│                                     │
│ Final Answer: "全部完成"             │
└─────────────────────────────────────┘
           ↓
    回合结束 → 空闲（只有 1 次空闲通知）
```

### 2.2 空闲（Idle）的定义

**空闲 = Agent 的回合结束，等待新的输入**

空闲**不等于**"完成了所有工作"，只是"当前回合结束了"。

#### 什么时候回合结束？

由 Agent 自己决定，而不是由工具调用次数决定：

```typescript
function shouldEndTurn() {
  if (任务完成了) return true;
  if (需要等待外部输入) return true;  // 如等待审批
  if (达到系统限制) return true;       // 如 token 数、工具调用上限
  return false;  // 继续当前回合
}
```

### 2.3 空闲的特征

- **空闲队友可以接收消息**：给空闲队友发消息会唤醒他们
- **空闲通知是自动的**：系统在队友回合结束时自动发送
- **空闲不是错误**：发完消息后立刻进入空闲是正常流程

### 2.4 实验验证

> **实验：让 Worker 执行 5 次 `sleep 1`**
>
> **结果：** Worker 在一个回合内串行执行了 5 次 Bash 调用，
> 全部执行完毕后才进入空闲，Team Lead 只收到 **1 次**空闲通知。
>
> **结论：** 一个回合可以包含多次工具调用，空闲通知只在回合结束时发送一次。

---

## 3. 通信机制概览

Claude Code 团队协作有两种通信机制：

| 机制 | 触发方式 | 发起者 | 用途 |
|------|---------|-------|------|
| **主动消息（SendMessage）** | Worker 主动调用 | Worker | 正式沟通、汇报、协作 |
| **被动通知（Idle Notification）** | 系统自动发送 | 系统 | 状态通知、协作监控 |

---

## 4. 主动消息（SendMessage）

### 4.1 SendMessage 工具参数

```typescript
SendMessage({
  type: "message",          // 必填：消息类型
  recipient: "team-lead",   // 必填：接收者名称
  summary: "简短摘要",       // 必填：5-10 字摘要
  content: "完整消息内容"    // 必填：消息正文
})
```

**重要：`summary` 是必填参数。** 每条消息都必须提供一个 5-10 字的摘要。

### 4.2 消息类型

| type | 说明 | 用途 |
|------|------|------|
| `message` | 私信（点对点） | 发给特定队友 |
| `broadcast` | 广播（一对多） | 发给所有队友（慎用，开销大） |
| `shutdown_request` | 关闭请求 | 请求队友关闭 |
| `shutdown_response` | 关闭响应 | 确认/拒绝关闭 |
| `plan_approval_response` | 计划审批响应 | 批准/拒绝计划 |

### 4.3 Worker → Team Lead 的主动消息

**发送端（Worker）：**
```typescript
SendMessage({
  type: "message",
  recipient: "team-lead",
  summary: "Alice 开始工作",
  content: "我是 Alice，准备开始工作了"
})
```

**接收端（Team Lead）收到：**
```xml
<teammate-message teammate_id="alice" color="blue" summary="Alice 开始工作">
我是 Alice，准备开始工作了
</teammate-message>
```

**特点：** Team Lead 收到 summary + content（完整内容）。

### 4.4 Worker → Worker 的主动消息

**发送端（Alice）：**
```typescript
SendMessage({
  type: "message",
  recipient: "bob",
  summary: "协作：Alice 负责前端",
  content: "嗨 Bob，我们一起协作吧，我负责前端部分"
})
```

**接收端（Bob）收到：**
```xml
<teammate-message teammate_id="alice" color="blue" summary="协作：Alice 负责前端">
嗨 Bob，我们一起协作吧，我负责前端部分
</teammate-message>
```

**特点：** Bob 收到 summary + content（完整内容）。Team Lead **不会立即**收到这条消息。

---

## 5. 被动通知（Idle Notification）

### 5.1 触发条件

Agent 的回合结束时，系统自动向 Team Lead 发送空闲通知。

### 5.2 空闲通知的三种形态

#### 形态 A：无私信活动

Agent 回合中没有给其他队友发私信。

```json
{
  "type": "idle_notification",
  "from": "alice",
  "timestamp": "2026-02-10T09:45:38.907Z",
  "idleReason": "available"
}
```

**特点：** 没有 `summary` 字段。纯状态通知。

#### 形态 B：有私信活动（含摘要）

Agent 回合中给其他队友发了私信。

```json
{
  "type": "idle_notification",
  "from": "alice",
  "timestamp": "2026-02-10T09:45:33.062Z",
  "idleReason": "available",
  "summary": "[to bob] 协作：Alice 负责前端"
}
```

**特点：**
- 包含 `summary` 字段
- 格式为 `[to 接收者] 发送者提供的 summary`
- Team Lead 看不到完整内容（content），只看到摘要

#### 形态 C：给 Team Lead 发过消息（无私信摘要）

Agent 回合中只给 Team Lead 发了消息，没有给其他队友发私信。

```json
{
  "type": "idle_notification",
  "from": "alice",
  "timestamp": "...",
  "idleReason": "available"
}
```

**特点：** Team Lead 已经通过主动消息收到了完整内容，空闲通知不会重复显示。

### 5.3 多条私信时的 summary 规则

> **实验验证：** 如果 Agent 在一个回合内给队友发了多条私信，
> 空闲通知中**只保留最后一条**消息的 summary。

```
Agent 的一个回合内：
├─ SendMessage(→ bob, summary: "第一条消息的摘要")
├─ SendMessage(→ bob, summary: "第二条消息的摘要")
└─ SendMessage(→ bob, summary: "第三条消息的摘要")  ← 最后一条

空闲通知：
summary = "[to bob] 第三条消息的摘要"  ← 只保留最后一条
```

### 5.4 summary 的生成机制

> **实验验证：** summary 不是由 AI 模型生成的，而是直接复用发送者在
> SendMessage 时提供的 `summary` 参数。

**完整流程：**

1. Worker 调用 SendMessage 时提供 summary（必填参数）
2. 消息发送给接收方（完整内容）
3. 回合结束时，系统取最后一条私信的 summary
4. 拼接格式：`[to ${recipient}] ${originalSummary}`
5. 作为空闲通知的 summary 字段发送给 Team Lead

**没有任何 AI 推理参与，是纯数据转发 + 字符串拼接。**

---

## 6. 同伴私信可见性机制

### 6.1 三种角色的可见性对比

| 角色 | summary | content（完整消息） |
|------|---------|-------------------|
| **发送者** | 可见（自己写的） | 可见（自己写的） |
| **接收者** | 可见 | 可见 |
| **Team Lead** | 可见（通过空闲通知） | **不可见** |

### 6.2 消息流图

```
Alice → Bob 发送消息：
┌─────────────────────────────────────┐
│ summary: "协作：Alice 负责前端"       │
│ content: "嗨 Bob，我们一起协作吧..."  │
└─────────────────────────────────────┘
            │
            ├──────────────────┐
            ↓                  ↓
    Bob 收到:              Team Lead 收到:
    ┌──────────────┐       ┌────────────────────────┐
    │ summary  ✅  │       │ 空闲通知：              │
    │ content  ✅  │       │ "[to bob]               │
    └──────────────┘       │  协作：Alice 负责前端"   │
                           │ ❌ 无 content            │
                           └────────────────────────┘
```

### 6.3 完整消息类型对比

| 消息场景 | Team Lead 收到什么 | 何时收到 |
|---------|-------------------|---------|
| Worker → Team Lead | 主动消息（summary + content） | 立即 |
| Worker → Worker | 空闲通知（`[to 接收者] summary`） | 回合结束时 |
| Worker 无消息活动 | 空闲通知（无 summary） | 回合结束时 |

---

## 7. 团队成员发现机制

### 7.1 核心发现

> **实验验证：** 队友在创建时**不会自动知道**团队中有哪些其他成员。
> 需要**主动读取**团队配置文件才能发现其他队友。

### 7.2 团队配置文件

**路径：** `~/.claude/teams/{team-name}/config.json`

**内容结构：**
```json
{
  "teamName": "my-team",
  "description": "团队描述",
  "createdAt": 1770716540195,
  "lead": "team-lead@my-team",
  "members": [
    {
      "name": "team-lead",
      "agentId": "team-lead@my-team",
      "agentType": "team-lead",
      "model": "claude-opus-4-6",
      "color": "...",
      "joinedAt": 1770716540195
    },
    {
      "name": "researcher",
      "agentId": "researcher@my-team",
      "agentType": "general-purpose",
      "model": "claude-opus-4-6",
      "color": "blue",
      "joinedAt": 1770716552161
    }
  ]
}
```

### 7.3 最佳实践

在创建队友时，在 prompt 中明确告知配置文件路径：

```typescript
Task({
  name: "researcher",
  prompt: `
    你是 researcher。

    【重要】首先读取团队配置文件：
    ~/.claude/teams/my-team/config.json
    了解团队成员信息后，开始执行任务...
  `
})
```

### 7.4 发现规则

- 始终用队友的 **name**（如 "researcher"、"tester"）来称呼和发消息
- **agentId** 仅供参考，不用于通信
- 新成员加入时，配置文件自动更新

---

## 8. 完整消息流示例

### 场景：Alice 和 Bob 协作开发

#### Team Lead 视角收到的所有消息（按时间顺序）

```
时间线：

1. 【空闲通知 - 无 summary】Bob 空闲
   {"type":"idle_notification","from":"bob","idleReason":"available"}
   → Bob 刚启动，等待消息

2. 【主动消息】Alice → Team Lead
   summary: "Alice 开始工作"
   content: "我是 Alice，准备开始工作了"
   → 完整内容，立即收到

3. 【主动消息】Bob → Team Lead
   summary: "Alice-Bob 协作开始"
   content: "Alice 和我已经开始协作了"
   → 完整内容，立即收到

4. 【空闲通知 - 有 summary】Alice 空闲
   summary: "[to bob] 协作：Alice 负责前端"
   → 知道 Alice 给 Bob 发了私信，但看不到完整内容

5. 【空闲通知 - 有 summary】Bob 空闲
   summary: "[to alice] 协作：Bob 负责后端"
   → 知道 Bob 给 Alice 回复了，但看不到完整内容

6. 【空闲通知 - 无 summary】Alice 空闲
   {"type":"idle_notification","from":"alice","idleReason":"available"}
   → Alice 收到 Bob 的消息后进入空闲，没有发新私信
```

#### 完整流程图

```
Alice 的操作流程：
├─ SendMessage(→ team-lead, "我是 Alice，准备开始工作了")
│  └─→ Team Lead 立即收到完整消息 ✅
│
├─ SendMessage(→ bob, "嗨 Bob，我们一起协作吧...")
│  ├─→ Bob 立即收到完整消息 ✅
│  └─→ Team Lead 暂时不知道
│
├─ Bash("echo Alice 正在工作中")
│
└─ 回合结束
   └─→ Team Lead 收到空闲通知: "[to bob] 协作：Alice 负责前端" ✅

Bob 的操作流程：
├─ 收到 Alice 的私信（完整内容 ✅）
│
├─ SendMessage(→ alice, "收到！我负责后端部分")
│  ├─→ Alice 立即收到完整消息 ✅
│  └─→ Team Lead 暂时不知道
│
├─ SendMessage(→ team-lead, "Alice 和我已经开始协作了")
│  └─→ Team Lead 立即收到完整消息 ✅
│
└─ 回合结束
   └─→ Team Lead 收到空闲通知: "[to alice] 协作：Bob 负责后端" ✅
```

---

## 9. 设计哲学总结

### 9.1 通信设计原则

| 设计原则 | 说明 |
|---------|------|
| **按需获取** | 不是所有任务都需要知道团队成员，不自动推送 |
| **避免重复** | Team Lead 已收到的完整消息，空闲通知不会重复 |
| **强制高质量** | SendMessage 的 summary 是必填参数，强制发送者概括要点 |
| **零成本转发** | 空闲通知的 summary 是字符串拼接，不涉及 AI 推理 |
| **隐私与透明平衡** | 队友间私聊完整内容不暴露，但主题可见 |

### 9.2 类比现实团队

| 机制 | 现实类比 |
|------|---------|
| 主动消息 → Team Lead | 向领导汇报工作 |
| 主动消息 → 队友 | 同事间私聊协作 |
| 空闲通知（有 summary） | 领导看到两个同事在会议室讨论，知道主题但不知道细节 |
| 空闲通知（无 summary） | 员工在工位上空闲，等待分配任务 |
| 团队配置文件 | 公司通讯录 |

### 9.3 回合与空闲

| 概念 | 定义 |
|------|------|
| **回合（Turn）** | Agent 的一次完整 ReAct 循环，可包含多次工具调用 |
| **空闲（Idle）** | 回合结束后的等待状态，不等于"工作完成" |
| **空闲通知** | 系统在回合结束时自动发送给 Team Lead |

### 9.4 核心要点速查

1. **summary 来源**：发送者手写（SendMessage 必填参数），不是 AI 生成
2. **多条消息时**：空闲通知只保留最后一条私信的 summary
3. **可见性**：接收者看完整内容，Team Lead 通过空闲通知只看摘要
4. **格式**：Team Lead 收到的 summary 会加 `[to 接收者]` 前缀
5. **空闲定义**：回合结束 = 空闲，一个回合可以包含多次工具调用
6. **团队发现**：队友需要主动读取配置文件，不会自动知道团队成员
7. **避免重复**：给 Team Lead 发的消息不会在空闲通知中重复出现

---

> 本文档基于 Claude Code CLI 团队功能的实际实验验证。
> 所有结论均通过创建真实团队、观察消息流转来确认。
