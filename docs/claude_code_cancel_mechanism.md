# Claude Code 取消机制分析

通过实际实验观察 Claude Code (CLI Agent) 在不同阶段被用户按 `Esc` 取消时的行为。

---

## 取消的两种阶段

Claude Code 区分两种取消阶段，返回不同的中断标记：

| 阶段 | 中断标记 | 说明 |
|------|---------|------|
| 模型推理 | `[Request interrupted by user]` | 文本流生成过程中取消 |
| 工具调用 | `[Request interrupted by user for tool use]` | 工具执行过程中取消 |

两种情况下，Agent 的对话上下文都**完整保留**，取消后能正常继续对话。

---

## 场景 1：模型推理中取消

**操作**：让 Claude Code 输出长文本（如 2000 字解释），在流式输出过程中按 Esc。

**观察**：
- 收到 `[Request interrupted by user]`
- 已输出的部分文本被截断丢弃
- 对话历史中保留的是中断标记，而非截断的半成品
- 后续对话正常，Agent 保留完整上下文

**机制推测**：
- 框架拦截了流式输出，中止模型 API 调用
- 用一条 `AIMessage("[Request interrupted by user]")` 替换模型的部分输出
- checkpoint 保存的是替换消息，保持状态干净

---

## 场景 2：单个工具调用中取消

**操作**：让 Claude Code 执行 `sleep 60`，在工具执行过程中按 Esc。

**观察**：
- 工具进程收到 `exit code 137` (128 + 9 = SIGKILL)
- 收到 `[Request interrupted by user for tool use]`
- Agent 收到这个 error 结果后正常继续对话

**机制推测**：
- 框架对工具子进程发送 SIGKILL 强制终止
- 返回一个 `status="error"` 的工具结果消息
- Agent 将其视为工具执行失败，可以决定下一步行动

---

## 场景 3：并发工具调用中取消（等长）

**操作**：让 Claude Code 同时发起 3 个并行 `sleep 60`，在执行过程中按 Esc。

**观察**：
```
工具1: Exit code 137 / [Request interrupted by user for tool use]
工具2: Exit code 137 / [Request interrupted by user for tool use]
工具3: Exit code 137 / [Request interrupted by user for tool use]
```

**结论**：
- **一次取消广播到所有正在执行的工具**
- 每个工具独立收到相同的中断标记和 SIGKILL
- 不存在部分取消的不一致状态
- 3 个 error 结果全部返回给 Agent

---

## 场景 4：并发工具调用中取消（长短混合）

**操作**：同时发起 `sleep 1`（短）和 `sleep 60`（长），在短工具完成后、长工具执行中按 Esc。

**观察**：
```
工具1 (sleep 1):  Tool ran without output or errors      ← 正常完成
工具2 (sleep 60): Exit code 137 / [Request interrupted]  ← 被取消
```

**结论**：
- **尽力取消语义**，而非全部回滚
- 已自然完成的工具保留正常结果
- 仅终止仍在运行的工具
- Agent 同时收到 1 个正常结果 + 1 个 error 结果

---

## 场景 5：子 Agent（Task）调用中取消

**操作**：通过 Task 工具启动子 Agent，子 Agent 内部执行 `sleep 60`，在执行过程中按 Esc。

**观察**：
```
[Request interrupted by user for tool use]
```

**结论**：
- 子 Agent 被**整体强制终止**，没有 graceful shutdown
- 从父 Agent 视角看，Task 工具就是一个普通工具，取消行为无差异
- 父 Agent 收不到子 Agent 的任何部分结果

---

## 场景 6：子 Agent 内部串行任务，中间取消

**操作**：子 Agent 按顺序执行 `echo "step1"` → `sleep 60` → `echo "step3"`，在 sleep 阶段取消。

**观察**：
```
[Request interrupted by user for tool use]
```

**关键发现**：
- 子 Agent 的 step1（echo）大概率已成功执行，但父 Agent **完全看不到**
- Task 工具是 "全有或全无" — 整体强杀，已完成步骤的消息结果也丢失
- 副作用（如文件写入）仍然保留在文件系统中，但 Agent 不知道

**与场景 4 的对比**：

| 维度 | 场景 4（父层面并发） | 场景 6（子 Agent 内串行） |
|------|---------------------|---------------------------|
| 短任务结果 | 保留（父 Agent 可见） | 丢失（被整体强杀） |
| 粒度 | 工具级别 | 子 Agent 级别（黑盒） |

---

## 场景 7：后台子 Agent 内部并发长短工具，外部 stop

**操作**：通过 Task 工具后台启动子 Agent（`run_in_background=true`），子 Agent 内部**并发**发出两个 Bash 调用：
1. `echo "SHORT TASK DONE" && date`（瞬间完成）
2. `echo "LONG TASK START" && sleep 120 && echo "LONG TASK DONE"`（120 秒）

短任务完成后、长任务 sleep 过程中，用户通过 `/tasks` → stop 终止后台任务。

**从 transcript 还原的完整时间线**：

| 时间 | 事件 |
|------|------|
| `16:09:54` | 子 Agent 并发发出两个 Bash tool_use |
| `16:09:55` | 短任务正常完成：`SHORT TASK DONE\nSat Feb 14 00:09:55 CST 2026`，`is_error: false` |
| `16:09:57`~`16:10:19` | 长任务 sleep 中，框架每秒产生 `bash_progress` 心跳（输出 `LONG TASK START`） |
| `16:10:20` | 用户 stop → 长任务被 SIGKILL：`Exit code 137`，`is_error: true` |
| `16:10:20` | 紧接着子 Agent 自身也收到 `[Request interrupted by user for tool use]`，整体终止 |

**原始 transcript 关键片段**：
```json
// 短任务正常返回
{"type":"tool_result","content":"SHORT TASK DONE\nSat Feb 14 00:09:55 CST 2026","is_error":false,"tool_use_id":"toolu_013o..."}

// 长任务被 SIGKILL
{"type":"tool_result","content":"Exit code 137\n[Request interrupted by user for tool use]\nLONG TASK START","is_error":true,"tool_use_id":"toolu_01RG..."}

// 子 Agent 整体被终止
{"role":"user","content":[{"type":"text","text":"[Request interrupted by user for tool use]"}]}
```

**关键发现**：

1. **子 Agent 内部的并发工具有正常的长短区分**——短任务 `is_error: false` 正常完成，长任务 `Exit code 137` 被杀。这与场景 4（父层面并发）行为一致。
2. **但子 Agent 被整体强杀，父 Agent 看不到任何中间结果**——短任务的 `tool_result` 虽然已写入子 Agent 的 transcript，但子 Agent 没有机会汇报给父 Agent，父 Agent 只收到 `killed` 通知。
3. **后台任务（`run_in_background`）的 stop 与前台 Esc 行为一致**——都是 SIGKILL + `[Request interrupted by user for tool use]` 双重终止（先杀工具进程，再杀子 Agent 进程）。
4. **长任务的部分输出被保留在 error 消息中**——`LONG TASK START` 出现在 exit code 137 的 error content 里，说明 SIGKILL 前已经 echo 出的文本会被捕获。

**与场景 4、6 的对比**：

| 维度 | 场景 4（父层面并发） | 场景 6（子 Agent 内串行） | 场景 7（后台子 Agent 内并发） |
|------|---------------------|---------------------------|-------------------------------|
| 短任务结果 | 父 Agent 可见 | 丢失（整体强杀） | 子 Agent transcript 可见，父 Agent 不可见 |
| 内部工具区分 | N/A（父层面） | N/A（串行） | 有区分（短 ok / 长 killed） |
| 终止层次 | 工具级 | 子 Agent 级 | 工具级 + 子 Agent 级（双重） |
| 恢复可能 | Agent 继续对话 | 不可恢复 | 不可恢复，但 transcript 留档 |

---

## 场景 8：不同类型子 Agent 取消

**操作**：分别测试 general-purpose 和 Explore 类型子 Agent 的取消。

**观察**：行为完全一致，都是 `[Request interrupted by user for tool use]`。

**结论**：子 Agent 类型不影响取消行为，框架层面统一处理。

---

## 总结

### 核心特征

1. **取消不破坏上下文** — 所有场景下，取消后父 Agent 都能正常继续对话
2. **两种中断标记** — 模型推理 vs 工具调用，框架层面做了区分
3. **工具取消 = SIGKILL** — 直接杀进程，exit code 137
4. **并发取消是广播** — 一次取消同时终止所有正在运行的工具
5. **尽力取消语义** — 已完成的工具保留结果，只取消仍在运行的
6. **子 Agent 被整体强杀** — 没有穿透取消、没有 graceful shutdown、没有部分结果
7. **子 Agent 内部有区分，但对外不可见** — 子 Agent 内部的并发工具仍然遵循长短区分规则（短的完成、长的被杀），但整个子 Agent 被强杀后，父 Agent 看不到任何中间结果

### 架构推测

```
用户按 Esc / stop
    ↓
Claude Code 框架拦截
    ↓
    ├─ 模型推理中 → 中止 API 调用 → 替换为 AIMessage("[Request interrupted by user]")
    │
    └─ 工具执行中 → SIGKILL 子进程 → 替换为 ToolMessage("[...for tool use]", status="error")
        │
        ├─ 普通工具 → 直接终止
        ├─ 并发工具 → 广播终止所有，已完成的保留
        └─ 子 Agent (Task) → 双重终止
              │
              ├─ 第一层：SIGKILL 子 Agent 内正在运行的工具进程
              │    └─ 已完成的工具 → tool_result 写入 transcript (is_error: false)
              │    └─ 被杀的工具   → Exit code 137 写入 transcript (is_error: true)
              │
              └─ 第二层：终止子 Agent 进程本身
                   └─ [Request interrupted by user for tool use]
                   └─ 父 Agent 只收到 "killed" 通知，所有中间结果不可见
```

### 特殊情况

> **子 Agent 的 transcript 是唯一的"遗迹"**
>
> 场景 7 揭示了一个有趣的细节：虽然父 Agent 看不到子 Agent 的任何结果，但子 Agent 的 **output file（transcript）** 完整记录了所有已完成的工具结果。如果需要事后审计或恢复，可以从 transcript 文件中提取信息。
>
> 但这只是日志级别的保留，不是状态级别的——子 Agent 没有 checkpoint，无法从中断点 resume。

### 设计取舍

Claude Code 的取消机制选择了**简单粗暴但可靠**的方案：

- **优点**：实现简单，状态一致性有保障，不会出现半完成的混乱状态
- **缺点**：子 Agent 被强杀导致已完成的中间结果丢失，无法 graceful shutdown，不可 resume

如果需要更精细的取消控制（如子 Agent 优雅退出、保留部分结果、resume 恢复），需要自行在 Agent 框架层面实现取消信号的穿透和协调机制。
