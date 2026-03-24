# Alma 记忆系统架构原理（深度分析）

## 概述

Alma 的记忆系统是一个**三层架构** + **双通道存取**的设计：

```
┌──────────────────────────────────────────────────────┐
│                    三层存储                            │
│                                                       │
│  Layer 1: 文件记忆 (MEMORY.md + 每日笔记)             │
│  Layer 2: 向量记忆 (SQLite + sqlite-vec)              │
│  Layer 3: 人物档案 (people/*.md)                      │
│                                                       │
├──────────────────────────────────────────────────────┤
│                   双通道存取                           │
│                                                       │
│  自动通道: 用户无感知，系统自动运作                      │
│  主动通道: LLM 通过工具主动调用                         │
└──────────────────────────────────────────────────────┘
```

---

## 一、存储层

### 1.1 memories 表 (SQLite)

```sql
CREATE TABLE memories (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,        -- 记忆内容 (纯文本)
    metadata TEXT NOT NULL,       -- JSON: {source, tags, importance, durability, accessCount, lastAccessedAt}
    thread_id TEXT,               -- 关联的会话 ID
    message_id TEXT,              -- 关联的消息 ID (用于去重标记)
    user_id TEXT,                 -- 多用户隔离 (telegram:123)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

### 1.2 memory_embeddings 虚拟表 (sqlite-vec)

```sql
CREATE VIRTUAL TABLE memory_embeddings USING vec0(
    memory_id TEXT PRIMARY KEY,
    embedding FLOAT[1536]        -- 维度由 embedding 模型决定
);
```

### 1.3 memory_metadata 表 (模型追踪)

```sql
CREATE TABLE memory_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- 存储 embedding_model 名称，用于检测模型变更
```

### 1.4 metadata 字段结构

每条记忆的 `metadata` JSON 包含：

```json
{
  "source": "auto|explicit|people",
  "tags": ["conversation-summary"],
  "importance": 0.5,
  "durability": "permanent|temporary",
  "accessCount": 3,
  "lastAccessedAt": "2026-03-16T12:00:00Z"
}
```

- `source`: auto=对话后自动提取, explicit=用户主动要求记住, people=人物档案
- `durability`: permanent=永久, temporary=临时(会被自动清理)
- `accessCount`: 每次被搜索命中就 +1，用于未来的记忆重要性排序

---

## 二、自动通道（用户无感知）

### 2.1 自动检索 (对话前)

**触发时机**: 每次用户发消息后、LLM 生成回复前

**流程**:

```
用户消息 "我叫什么名字？"
    │
    ▼
① Query Rewriting (小模型 LLM 调用)
   system: "You are a query optimizer for semantic memory search..."
   input: "我叫什么名字？"
   output: "User's name is"
    │
    ▼
② Embedding 生成
   litellm.aembedding(model="text-embedding-3-small", input=["User's name is"])
   → [0.012, -0.034, 0.056, ...]  (1536维向量)
    │
    ▼
③ 向量搜索 (sqlite-vec cosine similarity)
   SELECT memory_id, 1 - vec_distance_cosine(embedding, ?) as score
   FROM memory_embeddings
   WHERE score >= 0.1
   ORDER BY score DESC
   LIMIT 5
    │
    ▼
④ 格式化注入
   ## Relevant Memories
   1. User's name is John [conversation-summary]
   2. User prefers dark mode
    │
    ▼
⑤ Prepend 到最后一条 user message 的 content 前面
   (位于 Ye context reminder 之前，优先级最高)
```

**关键设计**: Alma 将记忆检索与 tool analysis、skill analysis **三路并行执行**：

```javascript
const [H, Y, J] = await Promise.all([
    toolAnalysis,      // 分析需要哪些工具
    memoryRetrieval,   // 检索相关记忆
    skillAnalysis,     // 自动选择技能
]);
```

### 2.2 自动提取 (对话后)

**触发时机**: 每次 AI 回复生成**完成后**，fire-and-forget

**前置检查** (任一失败则跳过):
- `settings.memory.enabled === true`
- `settings.memory.autoSummarize === true`
- `thread.isIncognito === false` (非隐身模式)
- 最后一条消息的 `metadata.memoryExtracted !== true` (未重复提取)
- 消息数 >= 2

**流程**:

```
对话结束
    │
    ▼
① 取最后 4 条消息，格式化为对话文本
   "user: 我叫张三\nassistant: 你好张三！\nuser: 记住我喜欢Python\nassistant: 好的..."
    │
    ▼
② LLM 提取 (小模型调用)
   system: 超长的记忆提取 system prompt (质量优先原则)
   user: "Extract memories from this conversation:\n\n{conversation}"
   → JSON: [{"operation":"add","content":"User's name is 张三","durability":"permanent"}]
    │
    ▼
③ 解析结果 → 三种操作
    │
    ├─ ADD 操作:
    │   ③a. 预生成 embedding (只生成一次！)
    │   ③b. 用同一个 embedding 做去重检查 (searchMemories → LLM 判断)
    │   ③c. 如果不重复，用同一个 embedding 存入 (addMemory)
    │   ③d. tags 固定为 ["conversation-summary"]
    │
    ├─ DELETE 操作:
    │   ③a. 搜索候选记忆 (limit=10, threshold=0)
    │   ③b. LLM 判断具体删哪几条 (返回 [1, 3, 5] 编号)
    │   ③c. 精准删除
    │
    └─ PERSON 操作 (群聊):
        ③a. 匹配 PERSON:<name>: <fact> 格式
        ③b. 路由到人物档案系统 (alma people append)
    │
    ▼
④ 标记 memoryExtracted=true 到最后一条助手消息的 metadata
   (防止重复提取)
    │
    ▼
⑤ 清理过期的临时记忆 (cleanupTemporaryMemories)
   ⑤a. 用最后一条用户消息做语义搜索 (limit=20, threshold=0.3)
   ⑤b. 筛选 durability=temporary 的
   ⑤c. LLM 判断哪些过期 → 删除
```

### 2.3 Embedding 复用策略

Alma 的关键性能优化——**同一内容只生成一次 embedding**:

```
新记忆 "User's name is John"
    │
    ▼
generateEmbedding("User's name is John")
    │
    ▼
embedding = [0.012, -0.034, ...]  ← 生成一次
    │
    ├─→ searchMemories(embedding, {limit:5, threshold:0.3})  ← 复用
    │       → 检查是否重复
    │
    └─→ addMemory("User's name is John", embedding, options) ← 复用
            → 直接存入，不再生成 embedding
```

---

## 三、主动通道（LLM 调用工具）

### 3.1 Recall 工具

LLM 在对话中判断需要回忆时，主动调用：

```
用户: "我们之前讨论的 API 设计方案是什么？"
LLM:  (判断需要搜索历史) → tool_call: Recall(query="API design discussion")
系统: → searchMemories → 返回相关记忆列表
LLM:  "根据我的记忆，我们之前讨论了..."
```

**特点**:
- 被分类为"只读"工具 (`$r` set)，自动获批不需要用户确认
- Tool Selection Prompt 中有 few-shot 示例指导 LLM 何时使用

### 3.2 OperateMemory 工具

用户**显式**要求记住/遗忘时，LLM 主动调用：

```
用户: "记住我喜欢深色模式"
LLM:  → tool_call: OperateMemory(operation="add", content="User prefers dark mode")

用户: "忘掉我的旧邮箱"
LLM:  → tool_call: OperateMemory(operation="delete", content="User's email")
```

---

## 四、上下文注入架构

### 4.1 注入位置

```
messages 数组:
┌──────────────────────────────────────────┐
│ system: ze (system prompt)                │  ← 人格 + 渠道规则 + 技能
├──────────────────────────────────────────┤
│ user: [历史消息...]                       │
│ assistant: [历史消息...]                  │
│ ...                                       │
├──────────────────────────────────────────┤
│ user: [最后一条用户消息]                   │
│   ┌──────────────────────────────────┐   │
│   │ se (semantic memory)   ← prepend │   │  ← 向量记忆检索结果
│   │ Ye (context reminder)  ← prepend │   │  ← 日期+情绪+疲劳+任务+文件记忆
│   │ 原始用户消息内容                  │   │
│   └──────────────────────────────────┘   │
└──────────────────────────────────────────┘
```

**注入顺序**:
1. se (semantic memory) 先 prepend
2. Ye (context reminder) 后 prepend
3. 最终顺序: `[Context: Ye]\n\nse\n\n原始内容`

### 4.2 TUI vs IM 隔离

```
              TUI 模式                    IM 模式
              ─────────                   ─────────
ze            核心提示词                   核心提示词 + 人格 + 渠道
Ye            无 (或仅日期)               日期+情绪+疲劳+任务+文件记忆
se            无                          向量记忆检索
自动提取       不触发                      触发 (fire-and-forget)
自动清理       不触发                      触发 (跟在提取后面)
Recall        可用                        可用
OperateMemory 可用                        可用
```

---

## 五、配置层

### 5.1 settings.json

```json
{
  "model": {
    "embedding": {
      "provider_id": "openai",
      "model_id": "text-embedding-3-small",
      "dimensions": 1536,
      "api_key": "sk-xxx",
      "api_base": ""
    },
    "memory": {
      "enabled": true,
      "auto_summarize": true,
      "auto_retrieve": true,
      "query_rewriting": true
    }
  }
}
```

### 5.2 开关粒度

| 开关 | 控制 |
|------|------|
| `memory.enabled` | 总开关：关闭后所有记忆功能停用 |
| `memory.auto_summarize` | 对话后自动提取开关 |
| `memory.auto_retrieve` | 对话前自动检索开关 |
| `memory.query_rewriting` | 检索时 query rewriting 开关 |
| `session.is_incognito` | 会话级隐身：关闭该会话的所有记忆读写 |

---

## 六、数据流全景

```
┌─────────────────────── 对话开始 ───────────────────────┐
│                                                         │
│  用户消息 ──┬──→ Tool Analysis (LLM)  ──┐              │
│             ├──→ Memory Retrieval    ──┤  三路并行      │
│             └──→ Skill Analysis (LLM) ──┘              │
│                        │                                │
│                        ▼                                │
│              Retrieval 结果 (se)                        │
│                        │                                │
│                        ▼                                │
│     se prepend 到 last user message                    │
│     Ye prepend 到 last user message                    │
│     工具列表注入到 messages                             │
│     技能上下文注入到 ze                                 │
│                        │                                │
│                        ▼                                │
│              LLM 生成回复                               │
│              (可能调用 Recall / OperateMemory 工具)      │
│                        │                                │
│                        ▼                                │
│              回复完成                                    │
│                        │                                │
│         ┌──────────────┼──────────────┐                 │
│         ▼              ▼              ▼                 │
│   标记 extracted   提取记忆      计算 token              │
│                    (fire-and-forget)                    │
│                        │                                │
│                        ▼                                │
│              清理过期临时记忆                             │
│                                                         │
└─────────────────────── 对话结束 ───────────────────────┘
```


---

## 七、Prompt 设计哲学

### 7.1 记忆提取 Prompt — "Quality Over Quantity"

核心原则：**默认是 NO_MEMORY**。绝大多数对话不产生值得记住的信息。

```
## Core Principle: Quality Over Quantity

Ask yourself before adding any memory:
- Will this information be useful in FUTURE conversations?
- Is this a STABLE fact, not a fleeting detail?
- Would a personal assistant find this worth remembering LONG-TERM?

Default to NO_MEMORY — most conversations don't contain memorable information.
A typical conversation should yield 0-2 memories at most.
```

**为什么这样设计？**

向量数据库的"垃圾进垃圾出"问题。每次 retrieval 只取 top-5，如果库中充斥着
"用户在生成猫的图片"这种垃圾记忆，真正有价值的"用户是后端开发者"就被挤出 top-5。
保守偏差确保记忆库始终高信噪比。

### 7.2 Permanent vs Temporary 的区分标准

| 类型 | 定义 | 例子 | 生命周期 |
|------|------|------|----------|
| **Permanent** | 关于用户身份的稳定事实 | 名字、职业、偏好、技能栈 | 永远不会被自动清理 |
| **Temporary** | 时间锁定的上下文 | 项目 deadline、面试准备、临时出差 | 语义清理可能删除 |

判断标准：**半年后这条信息还有用吗？**
- 有 → permanent
- 不确定 → temporary
- 肯定没用 → NO_MEMORY

### 7.3 Query Rewriting — 反向工程 Embedding 空间

```
You are a query optimizer for semantic memory search.
Transform the user's message into English search terms.

## Key Rules
1. ALWAYS output in English, regardless of input language
2. Think: what stored facts would answer this question?
3. Memories are stored like: "User's name is John", "User works as engineer"
4. For broad queries, list multiple specific attributes

## Examples
"我叫什么" → "User's name is"
"介绍一下我" → "User's name is, User works as, User likes, User lives in"
```

**为什么翻译成英文？** Embedding 模型的语义空间在英文上最强。中英混搜的
cosine similarity 远不如同语言匹配。

**为什么要 "match the storage format"？** 记忆以 "User's name is X" 陈述句存储，
查询 "what's my name?"（疑问句）跟陈述句的 embedding 距离较大。
转换为 "User's name is" 后完美对齐存储格式，提高 recall。

### 7.4 Cleanup Prompt — 保守策略

```
Be conservative - when in doubt, keep the memory.
Only delete memories that are clearly outdated or irrelevant.
```

删除条件：时间已过期（"明天面试"但明天已过）、被更新信息取代、用户已转移话题。
保留条件：仍在未来、项目仍在进行、没有明确证据表明过期。

---

## 八、记忆注入的位置策略

### 8.1 se（语义记忆）不在 system prompt 中

关键设计：**se 紧贴在最后一条 user message 前面**，不在 ze（system prompt）中。

```
messages 数组:
┌──────────────────────────────┐
│ system: ze                    │  ← 人格、行为、渠道规则 (距离远)
├──────────────────────────────┤
│ user/assistant 历史...        │
├──────────────────────────────┤
│ user: 最后一条                │  ← LLM 注意力最集中的位置
│   ┌──────────────────────┐   │
│   │ se (semantic memory)  │   │  ← 紧贴用户消息 (距离近!)
│   │ 原始用户消息           │   │
│   └──────────────────────┘   │
└──────────────────────────────┘
```

**为什么这样设计？**

1. 模型注意力窗口中，记忆跟用户问题距离最近，关注度最高
2. 不会被超长 system prompt 的其他内容稀释
3. 记忆作为用户消息的前缀上下文，而非系统指令

### 8.2 Ye（context reminder）在 se 之后

```
user message content = [Context: {Ye}]\n\n{se}\n\n{original}
```

Ye 包含日期、情绪、疲劳、任务、文件记忆等易变状态，
se 是语义记忆检索结果。两者都 prepend 到 user message，
但 se 在更前面（更靠近开头），Ye 包裹在 `[Context: ...]` tag 中。

---

## 九、双轨人物记忆系统

群聊中有**两条并行的人物记忆轨道**：

### Track 1: PEOPLE OBSERVATION（主动、实时）

```
PEOPLE OBSERVATION — You are a real person in this group.
When you notice something noteworthy, UPDATE their profile silently
using `alma people append <name> "<fact>"`.

Things worth recording:
- Job, skills, expertise
- Personality traits
- Preferences and interests
- Communication style
- Relationships
```

这是 LLM **在对话中实时主动触发**的，通过 Bash 调用 `alma people append`。

### Track 2: PERSON 记忆提取路由（被动、后处理）

在对话结束后的记忆提取中，群聊 prompt 追加：

```
PERSON:<name>: <fact> 格式的条目会被路由到 people profile 系统
```

代码解析 `PERSON:Boey: works as a designer` → 调用 `alma people append "Boey" "works as a designer"`。

**两条轨道汇聚到同一个存储**：`~/.config/alma/people/<name>.md`

---

## 十、CROSS-CONTEXT RECALL — 原始聊天记录回溯

```
CROSS-CONTEXT RECALL — You do NOT have automatic access to group chat history.
But you CAN look them up! Use these commands PROACTIVELY:
- `alma group history <chatId> [limit]` — read recent messages
- `alma group search <keyword>` — search across all group logs
- `alma memory grep <keyword>` — search conversation archives
```

| 维度 | Recall 工具 | CROSS-CONTEXT RECALL |
|------|------------|---------------------|
| 搜索范围 | 向量数据库（精炼后的记忆） | 文件系统（原始聊天记录） |
| 搜索方式 | 语义 embedding 相似度 | 关键词 grep |
| 回答问题 | "你记得我喜欢什么吗？" | "昨天群里谁说了什么？" |
| 实现方式 | 专用 tool | Bash 命令 (alma CLI) |

---

## 十一、三层自我进化体系

```
┌─────────────────────────────────────────┐
│  Layer 3: 人格进化 (SOUL.md Evolved Traits)  │
│  "我最近对摄影越来越感兴趣了"              │
│  每天最多 1 条，保持 ≤ 15 条              │
├─────────────────────────────────────────┤
│  Layer 2: 知识进化 (Memory System)          │
│  "User's name is John"                    │
│  "User prefers dark mode"                 │
│  向量记忆 + 文件记忆 + 人物档案            │
├─────────────────────────────────────────┤
│  Layer 1: 能力进化 (Skill System)           │
│  遇到不会的 → skill search → install      │
│  重复做的 → 自动创建 SKILL.md              │
└─────────────────────────────────────────┘
```

记忆系统是**知识底座**：
- 知道用户是开发者 → 优先选代码工具 (反哺 Layer 1)
- 跟某人聊多了 → 自然发展出共同话题 (反哺 Layer 3)

---

## 十二、Incognito 模式交互细节

```
┌──────────────────┬─────────┬──────────────────────┐
│ 操作             │ 正常模式 │ Incognito 模式        │
├──────────────────┼─────────┼──────────────────────┤
│ 自动检索 (se)    │ ✅       │ ❌ 被阻止             │
│ 自动提取         │ ✅       │ ❌ 被阻止             │
│ 自动清理         │ ✅       │ ❌ (嵌套在提取中)     │
│ Recall 工具      │ ✅       │ ✅ 仍可用             │
│ OperateMemory    │ ✅       │ ✅ 仍可用             │
│ 文件记忆注入     │ ✅       │ ✅ (走 Ye，不受控)    │
└──────────────────┴─────────┴──────────────────────┘
```

设计理念：incognito = "不要自动追踪这个对话"，但用户**主动说**"记住我的名字"
仍然会被执行。这是对**用户意图**的尊重。

---

## 十三、完整 LLM 调用链（一次对话的 API 开销）

```
一次完整的 IM 对话 (含记忆功能) 的 LLM 调用链:

对话前:
  ① Query Rewriting        → tool model × 1 次
  
对话中:
  ② 主模型生成回复         → main model × N 次 (含工具循环)
  ③ Recall 工具 (如果触发) → embedding × 1 次 (搜索用)
  
对话后 (fire-and-forget):
  ④ Extraction             → tool model × 1 次
  ⑤ Per-ADD:
     embedding             → embedding model × 1 次 (复用于 dedup + add)
     Dedup check           → tool model × 1 次
  ⑥ Per-DELETE:
     embedding             → embedding model × 1 次
     Smart delete           → tool model × 1 次
  ⑦ Cleanup:
     embedding             → embedding model × 1 次
     LLM judgment           → tool model × 1 次

典型开销 (1 条新记忆 + 0 删除 + 0 清理):
  tool model: 3 次 (rewrite + extract + dedup)
  embedding:  3 次 (retrieval + add + cleanup)
  main model: N 次

最坏情况 (5 条新记忆 + 2 删除 + 3 清理):
  tool model: 3 + 5 + 2 = 10 次
  embedding:  1 + 5 + 2 + 1 = 9 次
  main model: N 次
```
