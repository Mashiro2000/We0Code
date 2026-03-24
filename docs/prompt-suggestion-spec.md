# Prompt Suggestion 机制需求文档

> 基于 Claude Code v2.1.76 二进制逆向分析，1:1 还原设计

---

## 1. 功能概述

每当 agent loop 完成一轮响应并等待用户输入时，在后台异步调用 LLM，预测用户下一条最可能输入的内容，以幽灵文字（ghost text）形式显示在输入框中。用户可按 Tab 或右箭头键一键接受。

---

## 2. 数据结构

### 2.1 AppState 中的字段

```python
@dataclass
class PromptSuggestionState:
    text: str | None = None              # 建议文本
    prompt_id: str | None = None         # promptId（用于埋点）
    shown_at: int = 0                    # 展示时间戳（ms），0 表示未展示
    accepted_at: int = 0                 # 接受时间戳（ms），0 表示未接受
    generation_request_id: str | None = None  # API 请求 ID（用于埋点）
```

### 2.2 全局单例

```python
_abort_controller: AbortController | None = None  # 当前进行中的 suggestion 请求
```

---

## 3. 开关控制（初始化时决定）

函数：`init_prompt_suggestion_enabled() -> bool`

按以下优先级顺序判断，命中即返回：

| 优先级 | 条件 | 结果 |
|--------|------|------|
| 1 | 环境变量 `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false` | 禁用 |
| 2 | 环境变量 `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=1` | 启用 |
| 3 | feature gate `tengu_chomp_inflection` 为 false | 禁用 |
| 4 | 非交互式模式（is_non_interactive） | 禁用 |
| 5 | swarm teammate 模式 | 禁用 |
| 6 | 用户设置 `userSettings.promptSuggestionEnabled` | 跟随设置（默认 `true`） |

结果存入 AppState.prompt_suggestion_enabled，后续可被用户在设置页面动态修改。

---

## 4. 触发时机

### 4.1 触发点

在 agent loop 主函数（`query_loop`）的每次迭代末尾：

```python
# agent loop 伪代码
async def query_loop(...):
    while True:
        # 1. 调用模型，streaming 获取 assistant 消息
        assistant_msg, tool_uses = await call_model(...)

        if not tool_uses:
            # 本次 turn 没有工具调用 —— loop 准备结束
            # 在此处触发 suggestion 生成
            if query_source == "repl_main_thread":
                asyncio.create_task(trigger_prompt_suggestion(context))
            return {"reason": "completed"}

        # 有工具调用 —— 执行工具，继续 loop
        tool_results = await execute_tools(tool_uses)
        # continue → 下一次 while 迭代（不触发 suggestion）
```

**关键**：只有 `tool_uses` 为空（Claude 直接输出纯文本，不调用工具）时才触发，即 agent loop 真正结束等待用户输入的时刻。

### 4.2 触发入口函数

```python
async def trigger_prompt_suggestion(context: AgentContext):
    """对应源码 tn7()"""

    # 只允许主交互线程触发
    if context.query_source != "repl_main_thread":
        return

    # 取消上一个未完成的请求
    global _abort_controller
    if _abort_controller:
        _abort_controller.abort()
    _abort_controller = AbortController()

    try:
        result = await fetch_suggestion(
            abort=_abort_controller,
            messages=context.messages,
            get_app_state=context.tool_use_context.get_app_state,
            cache_safe_params=build_cache_safe_params(context),
            source="cli",
        )
        if not result:
            return

        context.tool_use_context.set_app_state(lambda s: {
            **s,
            "prompt_suggestion": {
                "text": result.suggestion,
                "prompt_id": result.prompt_id,
                "shown_at": 0,
                "accepted_at": 0,
                "generation_request_id": result.generation_request_id,
            }
        })

        # 同时触发 speculation 预执行（见第 7 节）
        if is_speculation_enabled() and result.suggestion:
            asyncio.create_task(start_speculation(result.suggestion, context))

    except AbortError:
        pass
    finally:
        if _abort_controller == current_abort:
            _abort_controller = None
```

---

## 5. 前置过滤（不生成 suggestion 的条件）

函数：`fetch_suggestion(...) -> SuggestionResult | None`

按顺序检查，任意条件命中则跳过并返回 `None`（同时上报 suppressed 事件）：

### 第一层：请求级检查

| 条件 | 跳过原因标签 |
|------|-------------|
| abort_controller.signal.aborted | `aborted` |
| messages 中 assistant 消息数量 < 2 | `early_conversation` |
| 最后一条 assistant 消息是 API 错误 | `last_response_error` |
| cache 冷启动（见下方说明） | `cache_cold` |

**cache 冷启动判定**：
```python
def is_cache_cold(last_assistant_msg) -> bool:
    usage = last_assistant_msg.usage
    total = (usage.input_tokens or 0) + (usage.cache_read_tokens or 0) + (usage.cache_creation_tokens or 0)
    if total == 0:
        return False
    # 超过 50% 的 token 是新建缓存 → 认为是冷启动
    return (usage.cache_creation_tokens or 0) / total > 0.5
```

### 第二层：应用状态检查（`check_suggestion_state()`）

| 条件 | 跳过原因标签 |
|------|-------------|
| `app_state.prompt_suggestion_enabled == False` | `disabled` |
| 有 pending worker/sandbox 权限弹窗 | `pending_permission` |
| elicitation 队列非空（Claude 等待用户回答） | `elicitation_active` |
| 当前处于 plan mode | `plan_mode` |
| API rate limit（`rate_limit_state.status != "allowed"`） | `rate_limit` |

---

## 6. Suggestion 生成

### 6.1 API 调用

```python
async def call_suggestion_api(abort, cache_safe_params) -> dict:
    """对应源码 Egq()"""
    prompt = SUGGESTION_SYSTEM_PROMPT  # 见 6.2

    result = await call_model(
        prompt_messages=[user_message(content=prompt)],
        cache_safe_params=cache_safe_params,
        can_use_tool=lambda _: {"behavior": "deny"},  # 不允许工具调用
        query_source="prompt_suggestion",
        fork_label="prompt_suggestion",
        abort_controller=abort,
        skip_transcript=True,   # 不写入对话记录
        skip_cache_write=True,  # 不写入 prompt cache
    )

    for msg in result.messages:
        if msg.type == "assistant":
            for block in msg.message.content:
                if block.type == "text" and block.text.strip():
                    return {
                        "suggestion": block.text.strip(),
                        "generation_request_id": msg.request_id,
                    }
    return {"suggestion": None, "generation_request_id": None}
```

### 6.2 System Prompt（`SUGGESTION_SYSTEM_PROMPT`）

```
[SUGGESTION MODE: Suggest what the user might naturally type next into Claude Code.]

FIRST: Look at the user's recent messages and original request.

Your job is to predict what THEY would type - not what you think they should do.

THE TEST: Would they think "I was just about to type that"?

EXAMPLES:
User asked "fix the bug and run tests", bug is fixed → "run the tests"
After code written → "try it out"
Claude offers options → suggest the one the user would likely pick, based on conversation
Claude asks to continue → "yes" or "go ahead"
Task complete, obvious follow-up → "commit this" or "push it"
After error or misunderstanding → silence (let them assess/correct)

Be specific: "run the tests" beats "continue".

NEVER SUGGEST:
- Evaluative ("looks good", "thanks")
- Questions ("what about...?")
- Claude-voice ("Let me...", "I'll...", "Here's...")
- New ideas they didn't ask about
- Multiple sentences

Stay silent if the next step isn't obvious from what the user said.

Format: 2-12 words, match the user's style. Or nothing.

Reply with ONLY the suggestion, no quotes or explanation.
```

---

## 7. 内容过滤（生成后验证）

函数：`is_suggestion_invalid(text: str) -> tuple[bool, str]`

模型返回文本后，按以下规则过滤，任意命中则丢弃（返回 `True, reason`）：

| 规则名 | 判断逻辑 |
|--------|---------|
| `empty` | text 为空 |
| `done` | text.lower() == "done" |
| `meta_text` | text 是 "nothing found" / "nothing to suggest" / "no suggestion" 开头，或含 "silence is" / "stays silent" 等 |
| `meta_wrapped` | 匹配 `^\(.*\)$` 或 `^\[.*\]$`（被括号包裹） |
| `error_message` | 以 "api error:" / "prompt is too long" / "request timed out" / "invalid api key" / "image was too large" 开头 |
| `prefixed_label` | 匹配 `^\w+:\s`（带标签前缀，如 "Suggestion: xxx"） |
| `too_few_words` | 单词数 < 2，且不是斜杠命令（`/` 开头），且不在高频单词白名单中 |
| `too_many_words` | 单词数 > **12** |
| `too_long` | 字符数 >= **100** |
| `multiple_sentences` | 匹配 `/[.!?]\s+[A-Z]/`（多个句子） |
| `has_formatting` | 含换行符 `\n`、`*` 或 `**`（带 markdown 格式） |
| `evaluative` | 含 thanks / thank you / looks good / sounds good / that works / that worked / that's all / nice / great / perfect / makes sense / awesome / excellent |
| `claude_voice` | 以 let me / i'll / i've / i'm / i can / i would / i think / i notice / here's / here is / here are / that's / this is / this will / you can / you should / you could / sure, / of course / certainly 开头（大小写不敏感） |

**高频单词白名单**（`too_few_words` 豁免）：
```
yes, yeah, yep, yea, yup, sure, ok, okay, push, commit, deploy,
stop, continue, check, exit, quit, no
```

---

## 8. UI 显示

### 8.1 组件逻辑（对应 `By9` 组件）

```python
def render_suggestion(input_value: str, is_assistant_responding: bool):
    state = app_state.prompt_suggestion

    # 显示条件：Claude 未在响应 且 输入框为空 且 有 suggestion
    visible_suggestion = (
        None if (is_assistant_responding or len(input_value) > 0)
        else state.text
    )

    is_shown = bool(state.text and state.shown_at > 0)

    # 用户开始打字后记录 time_to_first_keystroke
    ...

    return visible_suggestion  # 以 ghost text 样式渲染在输入框右侧
```

**显示条件总结**：
- Claude 正在响应中 → 不显示
- 输入框有任何内容 → 不显示
- `shown_at == 0` → 已有文本但还未标记展示（首次渲染时调用 `mark_shown()`）

### 8.2 接受交互

| 按键 | 条件 | 行为 |
|------|------|------|
| `→`（右箭头） | 输入框为空 + `shown_at > 0` + 有 suggestion | 将 suggestion 填入输入框，取消 ghost text |
| `Tab` | 无其他自动补全候选 + 输入框为空 + `shown_at > 0` | 同上 |
| `Enter`（提交） | 提交内容与 suggestion 完全相同 | 视为 accepted（acceptMethod=enter） |

接受时：
1. 将 suggestion 文本写入输入框
2. 将光标移至末尾
3. 更新 `accepted_at = Date.now()`
4. 清空 ghost text 显示

### 8.3 清除时机

- 用户开始输入任何字符 → ghost text 立即消失（但 state 保留，用于 Enter 接受判断）
- 用户提交消息（无论是否接受） → 重置整个 `PromptSuggestionState`
- 新的 suggestion 到来 → 覆盖旧的

---

## 9. Speculation 预执行（可选高级功能）

当 suggestion 生成后，同时启动一次"预执行"：用 suggestion 文本作为下一条用户输入，提前开始跑 Claude，结果暂存在 overlay 目录。

若用户真的接受了 suggestion，直接复用预执行结果，节省等待时间。

```python
async def start_speculation(suggestion: str, context: AgentContext):
    """对应源码 Cgq()"""
    if not is_speculation_enabled():
        return

    speculation_id = uuid4().hex[:8]
    overlay_dir = get_speculation_overlay_dir(speculation_id)

    # 以 suggestion 作为用户输入，预跑 agent loop
    # 结果写入 overlay_dir，不影响真实对话状态
    ...
```

若用户接受 suggestion（`handleSpeculationAccept`）：
1. 从 overlay 读取预执行的消息
2. 注入真实对话（节省时间）
3. 若 speculation 未完成，标记 boundary，拼接已完成部分

若用户未接受（自己输入了别的内容）：
- 中止 speculation，丢弃 overlay

---

## 10. 埋点事件

### `tengu_prompt_suggestion_init`
初始化时上报：
```json
{"enabled": true/false, "source": "env|growthbook|non_interactive|swarm_teammate|setting"}
```

### `tengu_prompt_suggestion`（每次 suggestion 生命周期结束时上报）

**suppressed（被过滤，不展示）**：
```json
{
  "outcome": "suppressed",
  "reason": "early_conversation|cache_cold|disabled|rate_limit|...",
  "prompt_id": "...",
  "source": "cli|sdk"
}
```

**accepted / ignored（展示后用户接受或忽略）**：
```json
{
  "outcome": "accepted|ignored",
  "source": "cli",
  "prompt_id": "...",
  "generation_request_id": "...",
  "accept_method": "tab|enter",          // 仅 accepted
  "time_to_accept_ms": 1234,             // 仅 accepted
  "time_to_ignore_ms": 5678,             // 仅 ignored
  "time_to_first_keystroke_ms": 500,     // 可选，用户开始打字的时间
  "was_focused_when_shown": true,
  "similarity": 0.85                     // 用户实际提交内容与 suggestion 的相似度
}
```

---

## 11. 实现检查清单

- [ ] `PromptSuggestionState` 数据结构
- [ ] `init_prompt_suggestion_enabled()` 开关初始化
- [ ] agent loop 末尾触发点（`tool_uses` 为空时）
- [ ] `trigger_prompt_suggestion()` 入口，含 abort 逻辑
- [ ] `fetch_suggestion()` 前置过滤（7 个条件）
- [ ] `call_suggestion_api()` API 调用（`skip_transcript=True`, `skip_cache_write=True`）
- [ ] `is_suggestion_invalid()` 内容过滤（13 条规则）
- [ ] UI ghost text 渲染（输入框空 + 未响应时显示）
- [ ] Tab / 右箭头接受交互
- [ ] `mark_shown()` / `mark_accepted()` 状态更新
- [ ] 提交时 `log_outcome_at_submission()` 清除 + 埋点
- [ ] Speculation 预执行（可选）
