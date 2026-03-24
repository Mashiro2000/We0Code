# Claude Code Compact (对话压缩) 实现分析

版本: `@anthropic-ai/claude-code@2.1.71`
路径: `~/.bun/bin/claude -> node_modules/@anthropic-ai/claude-code/cli.js`

---

## 1. Compact 系统概览

Claude Code 有 **三种** 不同的 compact 机制:

| 机制 | 触发方式 | 功能 |
|------|----------|------|
| **Manual Compact** (手动) | 用户执行 `/compact [instructions]` | 对全部对话进行摘要压缩 |
| **Autocompact** (自动) | token 超过阈值时自动触发 | 与手动 compact 逻辑相同, 但自动触发 |
| **Session Memory Compact** (SM Compact) | 启用 session memory 功能时优先使用 | 基于 session notes 文件而非 LLM 摘要 |

另外还有:
- **Partial Compact**: 用户选择某条消息后, 只对该消息之后的部分进行摘要, 保留之前的消息原文
- **Microcompact**: 查询阶段的一个计时标记, 实际上不是独立的压缩机制, 而是指 cached microcompact (带 prompt cache 的增量压缩边界处理)

---

## 2. Token 阈值与触发逻辑

### 2.1 核心常量

```javascript
fjY = 20000   // autocompact buffer (从有效窗口中预留的缓冲区)
xC8 = 13000   // 从 autocompact threshold 中额外减去的偏移量
TjY = 20000   // warning threshold offset
VjY = 20000   // error threshold offset  
uC8 = 3000    // blocking limit offset
```

### 2.2 有效上下文窗口计算

```javascript
function Hz6(A) {
    let q = Math.min(ec6(A), fjY);  // min(maxOutputTokens, 20000)
    return XM(A, kj()) - q;         // contextWindow - min(maxOutput, 20000)
}
```

即: `effectiveWindow = contextWindow(model) - min(maxOutputTokens(model), 20000)`

### 2.3 Autocompact 阈值

```javascript
function _l6(A) {
    let q = Hz6(A);           // 有效窗口
    let K = q - xC8;          // q - 13000
    // 支持 CLAUDE_AUTOCOMPACT_PCT_OVERRIDE 环境变量覆盖
    let Y = process.env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE;
    if (Y) {
        let z = parseFloat(Y);
        if (!isNaN(z) && z > 0 && z <= 100) {
            let w = Math.floor(q * (z / 100));
            return Math.min(w, K);
        }
    }
    return K;
}
```

即: `autoCompactThreshold = effectiveWindow - 13000`, 或者 `effectiveWindow * CLAUDE_AUTOCOMPACT_PCT_OVERRIDE%`

### 2.4 状态判断函数 `Aw6`

```javascript
function Aw6(tokenCount, model) {
    let threshold = _l6(model);               // autocompact threshold
    let effectiveMax = rS() ? threshold : Hz6(model);  // 若 autocompact 启用则用 threshold
    let percentLeft = Math.round((effectiveMax - tokenCount) / effectiveMax * 100);
    let warningAt = effectiveMax - 20000;      // warning threshold
    let errorAt = effectiveMax - 20000;        // error threshold
    let isAboveAutoCompact = rS() && tokenCount >= threshold;
    let blockingLimit = XM(model, kj()) - 3000;  // contextWindow - 3000
    let isAtBlockingLimit = tokenCount >= blockingLimit;
    return { percentLeft, isAboveWarningThreshold, isAboveErrorThreshold, 
             isAboveAutoCompactThreshold, isAtBlockingLimit };
}
```

### 2.5 Autocompact 启用条件 `rS()`

```javascript
function rS() {
    if (DISABLE_COMPACT) return false;
    if (DISABLE_AUTO_COMPACT) return false;
    return T1().autoCompactEnabled;  // 用户设置 settings.autoCompactEnabled
}
```

### 2.6 自动触发检查 `NjY`

```javascript
async function NjY(messages, model, querySource, snipFreed = 0) {
    if (querySource === "session_memory" || querySource === "compact") return false;
    if (!rS()) return false;
    let tokenCount = HG(messages) - snipFreed;  // 估算 token 数
    let threshold = _l6(model);
    let effectiveWindow = Hz6(model);
    // log: autocompact: tokens=X threshold=Y effectiveWindow=Z
    let { isAboveAutoCompactThreshold } = Aw6(tokenCount, model);
    return isAboveAutoCompactThreshold;
}
```

---

## 3. Compact 执行流程

### 3.1 主函数 `RT6` (手动/自动 compact)

核心流程:
1. **Pre-compact hooks**: 执行 `pre_compact` 钩子
2. **生成摘要请求**: 构建 summarization prompt
3. **调用 LLM 生成摘要**: 通过 `vZ4` 发送给模型
4. **解析摘要文本**: 提取 `<summary>` 标签内容
5. **收集附件**: 重新收集 readFileState、session start hooks、agent context 等
6. **创建 boundary marker**: 标记 compact 边界
7. **遥测**: 发送 `tengu_compact` 事件

```javascript
async function RT6(messages, context, cacheSafeParams, isFull, customInstructions, isAutoCompact, autoCompactMeta) {
    // 1. Pre-compact hooks
    let hooks = await CT6({ trigger: isAutoCompact ? "auto" : "manual", customInstructions });
    
    // 2. Build summary request
    let summaryPrompt = bz4(customInstructions);  // 全量 compact 用 y6Y 模板
    let summaryRequest = A8({ content: summaryPrompt });
    
    // 3. Call LLM
    let response = await vZ4({ messages, summaryRequest, appState, context, ... });
    
    // 4. Parse summary
    let summaryText = $T1(response);  // 提取文本内容
    
    // 5. Rebuild context
    let readFileAttachments = await kZ4(readFileState, context);
    let sessionHooks = await VW("compact", { model });
    
    // 6. Create boundary + summary messages
    let boundaryMarker = Al6(isAutoCompact ? "auto" : "manual", preTokenCount, lastUuid);
    let summaryMessages = [A8({ content: Up6(summaryText, isFull, transcriptPath), 
                                isCompactSummary: true, isVisibleInTranscriptOnly: true })];
    
    // 7. Telemetry
    c("tengu_compact", { preCompactTokenCount, postCompactTokenCount, ... });
    
    return { boundaryMarker, summaryMessages, attachments, hookResults, 
             preCompactTokenCount, postCompactTokenCount, compactionUsage };
}
```

### 3.2 Partial Compact `VZ4`

- 用户在 UI 中选择某条消息
- 该消息之前的内容保留原文 (`messagesToKeep`)
- 该消息之后的内容被摘要 (`messagesSummarized`)
- 使用 `R6Y` 模板 (只摘要"最近部分")
- 遥测事件: `tengu_partial_compact`

### 3.3 LLM 调用 `vZ4`

```javascript
async function vZ4({ messages, summaryRequest, appState, context, preCompactTokenCount, cacheSafeParams }) {
    // 支持 prompt cache sharing (feature flag: tengu_compact_cache_prefix)
    // 支持 streaming retry (feature flag: tengu_compact_streaming_retry)
    // 工具被禁用: canUseTool => deny ("Tool use is not allowed during compaction")
    // 只允许纯文本输出
}
```

---

## 4. 摘要 Prompt 模板

### 4.1 全量 Compact 模板 `y6Y`

9 个必须的 section:

1. **Primary Request and Intent**: 用户请求和意图
2. **Key Technical Concepts**: 关键技术概念
3. **Files and Code Sections**: 文件和代码片段 (包含完整代码)
4. **Errors and fixes**: 错误和修复方法
5. **Problem Solving**: 问题解决过程
6. **All user messages**: 所有非 tool_result 的用户消息
7. **Pending Tasks**: 待完成任务
8. **Current Work**: 当前工作 (包含代码片段)
9. **Optional Next Step**: 下一步 (包含直接引用)

### 4.2 Analysis 指令变体

有三种 analysis 指令 (通过 feature flag 选择):

| 变量 | 风格 |
|------|------|
| `k6Y` | 详细版: 逐条分析每条消息, 关注文件名/代码/函数签名/编辑 |
| `E6Y` | 简化版: 只分析最近消息 |
| `L6Y` | 精简版: analysis 仅做规划草稿, 不放详细内容 |

### 4.3 Partial Compact 模板 `R6Y`

- 与 `y6Y` 结构相同的 9 个 section
- 强调只摘要"最近部分", 之前的消息已保留

### 4.4 输出格式

```xml
<analysis>
[思考和规划过程]
</analysis>

<summary>
1. Primary Request and Intent: ...
2. Key Technical Concepts: ...
...
9. Optional Next Step: ...
</summary>
```

- `<analysis>` 标签在后处理中被移除
- `<summary>` 标签被解包为纯文本

### 4.5 摘要注入格式 `Up6`

```javascript
function Up6(summaryText, isAutoResume, transcriptPath, hasPreservedMessages) {
    let content = `This session is being continued from a previous conversation that ran out of context. 
The summary below covers the earlier portion of the conversation.

${cleanedSummary}`;

    if (transcriptPath) 
        content += `\nIf you need specific details from before compaction, 
read the full transcript at: ${transcriptPath}`;

    if (hasPreservedMessages) 
        content += `\nRecent messages are preserved verbatim.`;

    if (isAutoResume) 
        content += `\nContinue the conversation from where it left off without asking the user any further questions. 
Resume directly — do not acknowledge the summary...`;

    return content;
}
```

---

## 5. Session Memory Compact (SM Compact)

### 5.1 概述

当 `tengu_session_memory` 和 `tengu_sm_compact` feature flag 都启用时, SM Compact 优先于传统 LLM 摘要 compact.

### 5.2 启用条件

```javascript
function PT1() {
    if (ENABLE_CLAUDE_CODE_SM_COMPACT) return true;
    if (DISABLE_CLAUDE_CODE_SM_COMPACT) return false;
    return featureFlag("tengu_session_memory") && featureFlag("tengu_sm_compact");
}
```

### 5.3 Session Notes 模板

```markdown
# Session Title
_A short and distinctive 5-10 word descriptive title for the session_

# Current State
_What is actively being worked on right now?_

# Task specification
_What did the user ask to build?_

# Files and Functions
_What are the important files?_

# Workflow
_What bash commands are usually run and in what order?_

# Errors & Corrections
_Errors encountered and how they were fixed_

# Codebase and System Documentation
_Important system components_

# Learnings
_What has worked well? What has not?_

# Key results
_If the user asked a specific output, repeat the exact result here_

# Worklog
_Step by step, what was attempted, done?_
```

### 5.4 SM Compact 配置

```javascript
XT1 = {
    minTokens: 10000,           // 最少需要 10000 tokens 的消息才值得保留
    minTextBlockMessages: 5,     // 最少需要 5 条包含文本的消息
    maxTokens: 40000            // 最多保留 40000 tokens 的近期消息
};
```

可通过 feature flag `tengu_sm_compact_config` 远程覆盖.

### 5.5 SM Compact 流程 `WT1`

1. 检查 `PT1()` 是否启用
2. 读取 session notes 文件 (`jT1()`)
3. 如果 notes 为空模板, 返回 null
4. 计算保留消息的切分点 (`OjY`): 从最后一条已摘要消息向前扫描, 直到满足 `minTokens + minTextBlockMessages` 或达到 `maxTokens`
5. 对切分点进行 tool_use/tool_result 完整性校正 (`kC8`)
6. 用 session notes 内容 (而非 LLM 生成) 作为摘要, 加上保留的近期消息
7. 如果压缩后 token 数仍超过 autocompact 阈值, 放弃并返回 null

### 5.6 Session Notes 更新

由独立 agent 在每轮对话后更新 session notes 文件:

```
Based on the user conversation above, update the session notes file.
The file {{notesPath}} has already been read for you.
Your ONLY task is to use the Edit tool to update the notes file, then stop.
```

- 每个 section 有 token 上限: `JT1 = 2000` tokens
- 总文件上限: `dZ4 = 12000` tokens
- 超长 section 会被截断并标注 `[... section truncated for length ...]`

---

## 6. Microcompact

Microcompact 并不是独立的压缩机制. 在查询流水线的性能追踪中:

```javascript
{ name: "Microcompact", start: "query_microcompact_start", end: "query_microcompact_end" }
```

它实际是指在查询前处理 cached compact boundary 的阶段, 与 prompt cache 优化相关. 当启用 `tengu_compact_cache_prefix` 时, compact 会尝试通过 cache sharing 来复用之前的 compact 结果:

```javascript
// In vZ4:
if (promptCacheSharingEnabled) {
    let result = await DC({
        promptMessages: [summaryRequest],
        cacheSafeParams,
        querySource: "compact",
        forkLabel: "compact",
        maxTurns: 1,
        skipCacheWrite: true
    });
    // If cache hit, use cached summary
}
```

---

## 7. Autocompact 触发点 `kG4`

```javascript
async function kG4(messages, context, cacheSafeParams, querySource, compactTracking, snipFreed) {
    if (DISABLE_COMPACT) return { wasCompacted: false };
    
    // 1. 检查是否超过阈值
    if (!await NjY(messages, model, querySource, snipFreed)) 
        return { wasCompacted: false };
    
    // 2. 优先尝试 SM Compact
    let smResult = await WT1(messages, agentId, autoCompactThreshold);
    if (smResult) {
        resetState();
        return { wasCompacted: true, compactionResult: smResult };
    }
    
    // 3. 回退到传统 LLM 摘要 compact
    let result = await RT6(messages, context, cacheSafeParams, true, undefined, true, meta);
    resetState();
    return { wasCompacted: true, compactionResult: result };
}
```

---

## 8. Compact 后的消息结构

Compact 完成后, 对话消息被替换为:

```
[boundaryMarker]     ← compact_boundary 附件, 含 trigger/preCompactTokenCount/uuid
[summaryMessage]     ← 包含摘要文本, isCompactSummary=true
[attachments...]     ← readFileState, agent identity, MCP tools, session hooks 等
[hookResults...]     ← compact hooks 的结果
```

### Boundary Marker 函数 `Al6`

```javascript
function Al6(trigger, preTokenCount, lastUuid, userContext, messagesSummarized) {
    return {
        type: "system",
        subtype: "compact_boundary",
        trigger,           // "auto" | "manual"
        preCompactTokenCount,
        lastMessageUuid,
        userContext,        // partial compact 的用户说明
        messagesSummarized  // partial compact 时被摘要的消息数
    };
}
```

---

## 9. 环境变量

| 变量 | 功能 |
|------|------|
| `DISABLE_COMPACT` | 完全禁用 compact |
| `DISABLE_AUTO_COMPACT` | 禁用自动 compact (保留手动) |
| `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` | 覆盖 autocompact 阈值百分比 (1-100) |
| `ENABLE_CLAUDE_CODE_SM_COMPACT` | 强制启用 Session Memory Compact |
| `DISABLE_CLAUDE_CODE_SM_COMPACT` | 强制禁用 Session Memory Compact |
| `CLAUDE_CODE_BLOCKING_LIMIT_OVERRIDE` | 覆盖 blocking limit |

---

## 10. 遥测事件

| 事件 | 描述 |
|------|------|
| `tengu_compact` | 全量 compact 完成 |
| `tengu_partial_compact` | Partial compact 完成 |
| `tengu_compact_failed` | Compact 失败 |
| `tengu_partial_compact_failed` | Partial compact 失败 |
| `tengu_auto_compact_succeeded` | 自动 compact 成功 (推断, 在 tengu_compact 的 isAutoCompact=true 中体现) |
| `tengu_compact_cache_sharing_success` | Compact cache sharing 命中 |
| `tengu_compact_cache_sharing_fallback` | Compact cache sharing 回退 |
| `tengu_sm_compact_no_session_memory` | SM compact 无 session memory |
| `tengu_sm_compact_empty_template` | SM compact notes 为空模板 |
| `tengu_sm_compact_threshold_exceeded` | SM compact 后仍超阈值 |
| `tengu_sm_compact_error` | SM compact 出错 |
| `tengu_sm_compact_resumed_session` | SM compact 恢复 session |

---

## 11. 设置项

- `autoCompactEnabled`: 是否启用自动 compact (默认由 settings 控制)
- `autoCompactThreshold`: 在 `/context` 命令的状态面板中显示为 "Autocompact buffer"

---

## 12. 关键函数名索引

```
Al6              - 创建 compact boundary marker
Aw6              - 计算 token 使用率和各种阈值状态
bz4              - 构建全量 compact 的 summarization prompt
CT6              - 执行 pre_compact hooks
Hz6              - 计算有效上下文窗口
HjY              - SM compact 构建结果消息
Iz4/R6Y          - partial compact prompt
kG4              - autocompact 入口 (触发检查 + 执行)
NjY              - 检查是否需要 autocompact
OjY              - SM compact 计算消息切分点
PT1              - 检查 SM compact 是否启用
RT6              - 主 compact 函数 (手动/自动)
rS               - 检查 autocompact 是否启用
S6Y              - 清理摘要文本 (移除 analysis 标签)
Up6              - 构建摘要注入消息
VZ4              - partial compact 主函数
vZ4              - LLM compact 调用
WT1              - SM compact 主函数
y6Y              - 全量 compact prompt 模板
_l6              - 计算 autocompact 阈值
```
