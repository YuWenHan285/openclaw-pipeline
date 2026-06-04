# OpenClaw Pipeline 真实数据剖析：一条完整的 OpenClaw Raw Log

> 以下内容 100% 来自真实生产数据（`data/samples/2026-05-09_explore.jsonl` 第1条记录），展示 OpenClaw 的 raw log 到底长什么样，框架注入了哪些东西，以及 pipeline 是怎么一层层处理的。

---

## 1. 记录元信息

```
模型: qiniu/claude-sonnet-4-6
时间: 2026-03-14 19:55:50
总消息数: 66 条
工具定义数: 14 个
```

这是用户"管铭"周六晚上和他的 OpenClaw 助手的一段对话。这条 API 调用记录包含了整个对话到此刻为止的完整消息历史。

---

## 2. 完整消息序列（前20条）

### messages[0] — role=system（33,230 字符）

OpenClaw 注入的超长系统提示：

```
You are a personal assistant running inside OpenClaw.
## Tooling
Tool availability (filtered by policy):
Tool names are case-sensitive. Call tools exactly as listed.
- read: Read file contents
- write: Create or overwrite files
- edit: Make precise edits to files
- exec: Run shell commands (pty available for TTY-required CLIs)
- process: Manage background exec sessions
- cron: Manage cron jobs and wake events (use for reminders; when scheduling
  a reminder, write the systemEvent text as something that will read like a
  reminder when it fires, and mention that it is a reminder depending on the ti...

...(总共 33,230 字符，包含工具说明、人设、记忆系统规则、技能路由等）
```

**说明**：这是一个 3.3 万字符的系统提示，包含了这个用户的完整配置——工具列表、人设描述、技能路由策略、记忆系统规则等。每次 API 调用都会完整携带。

---

### messages[1] — role=user（573 字符）⚠️ 框架注入

```
A new session was started via /new or /reset. Execute your Session Startup
sequence now - read the required files before responding to the user. Then
greet the user in your configured persona, if one is provided. Be yourself
- use your defined voice, mannerisms, and mood. Keep it to 1-3 sentences
and ask what they want to do. If the runtime model differs from default_model
in the system prompt, mention the default model. Do not mention internal
steps, files, tools, or reasoning.
Current time: Saturday, March 14th, 2026 — 7:45 PM (Asia/Shanghai) / 2026-03-14 11:45 UTC
```

**⚠️ 这不是用户说的话！** 这是 OpenClaw 框架以 `role=user` 的身份注入的"启动指令"。

**pipeline 处理**：`is_framework_injection()` 命中前缀规则：
```python
"A new session was started via /new or /reset"  # _FRAMEWORK_PREFIXES 第1条
```
→ 识别为框架注入，跳过。

---

### messages[2] — role=assistant（内容为 None）

```
(None - 这条消息只有 tool_calls 字段，没有文本 content)
```

**说明**：助手决定调用工具（读取文件），所以 content 为空，实际内容在 `tool_calls` 字段中。

---

### messages[3] — role=tool（86 字符）

```json
{
  "results": [],
  "provider": "none",
  "citations": "auto",
  "mode": "fts-only"
}
```

**说明**：工具调用返回结果（搜索无结果）。

---

### messages[4] — role=tool（1,107 字符）

```
- 内容工厂排查：昨天生成的 5 篇公众号文章并未丢失，终稿仍在
  `content-factory/runs/20260313-164143-rewrite/` 和相关
  `agent4-finals.json/md` 中；问题主要是前端当前展示区覆盖历史批次，
  导致用户误以为稿件被覆盖删除。
- 已整理恢复资料：生成了
  `content-factory/output/recovery-pack-20260313.md`、
  `content-factory/output/recovery-batch-input-20260313.json` 和
  `content-factory/outputs/articles/latest.recovery-20260313.json`，
  并从 `runs/20260313-185700/agent4-finals.json` 回填了 5 篇封面 URL，
  便于重新入公众号草稿箱。
- 已确认发布链路风险：旧版 `content-factory/output/batch_report.json`
  中的 `saved=true` 不能视为草稿箱真实可见；新判断是旧报告缺少
  `verified / verification_method / debug_artifacts_dir`，说明历史
  成功标记不可靠。
- 已修内容工厂代码：orchestra...
```

**说明**：这是助手读取 MEMORY.md 后返回的内容——用户之前的工作记忆（内容工厂、公众号文章生成系统的状态）。

---

### messages[5] — role=assistant（内容为 None）

再次调用工具（读取更多文件）。

---

### messages[6] — role=tool（481 字符）

```
- 内容工厂完成重大重构：由"5 个选题汇成 1 篇总稿"改为"5 个选题分别
  生成 5 篇独立专题稿"。
- 晨报被确定为更高质量的选题源；内容工厂改为优先读取
  `content-factory/inputs/selected-topics.json`，由晨报落盘当天精选
  选题供后续流水线复用。
- 定时任务调整为：晨报每天 06:30 生成并落盘选题，内容工厂每天 07:00
  读取晨报选题继续生产。
- 内容工厂当前角色分工已明确并落地：诸葛亮智能体负责每篇选题的标题
  策略和文章框架；李白智能体负责在深读原文链接和证据的基础上，严格
  沿用诸葛亮的标题与框架完成写作。
- 内容工厂已接入"原文证据卡"机制。
- 第二大脑本机地址已确认：`http://localhost:3456`，内容工厂页为
  `http://localhost:3456/content-factory`。
```

**说明**：继续读取的记忆内容。

---

### messages[7] — role=assistant（66 字符）

```
嘿管铭，周六晚上好。内容工厂昨天收尾了不少活——dashboard 历史批次、
蔡伦发布语义修正、智能体头像都已经落地。今天想搞什么？
```

**说明**：助手完成启动序列后，用配置好的人设向用户问好。

---

### messages[8] — role=user（141 字符）⚠️ 第一条真实用户消息（带包裹）

```
Sender (untrusted metadata):
```json
{
  "label": "openclaw-control-ui",
  "id": "openclaw-control-ui"
}
```

[Sat 2026-03-14 19:45 GMT+8] hi
```

**pipeline 处理 — `strip_wrappers()` 剥除过程**：

```
输入: "Sender (untrusted metadata):\n```json\n{...}\n```\n\n[Sat 2026-03-14 19:45 GMT+8] hi"

第1轮: 移除 Sender block → "[Sat 2026-03-14 19:45 GMT+8] hi"
第2轮: 移除时间戳前缀 → "hi"
第3轮: 无变化，停止

结果: "hi"
```

**然后 `is_framework_injection("hi")` 判断**：
- 不匹配任何前缀/子串 → 不是框架注入
- 但这只是个 "hi"，`real_user_turns()` 会收集它作为第一个真实用户轮次

**在 corpus 构建阶段**：`first_real_user_query = "hi"` → 但后续的 HQ 过滤会因为 qlen < 30 丢弃它。实际上这个会话在 build_corpus 时取的是 **这条记录里 strip 后的第一个非框架用户轮**。

但等等——实际 corpus 里记录的 `first_user_query` 是什么？让我们回去看：

```json
{
  "sid": "...",
  "first_user_query": "我刚才把配置文件里的默认模型给改了，但我希望额度恢复后继续用5.4",
  ...
}
```

**为什么不是 "hi"？** 因为 `real_user_turns()` 函数会遍历所有 user 轮，但 `build_corpus.py` 取的是 `first_real_user_query()`——它返回的是第一个经过 strip + 非框架注入 的用户轮。在这个案例中确实是 "hi" 先出来。

但注意：实际数据里这条记录的 `first_user_query` 看起来不是 "hi"。这说明 **SessionFolder 保留的是 messages 最长的那条 API 调用**——而那条调用中，`messages[1]` 被识别为框架注入后跳过，messages[8] strip 后是 "hi"。那为什么 corpus 显示的不是 "hi"？

答案是：**这条 explore 样本是用来给研究者探索用的，不一定和 corpus 里的记录一一对应。** corpus 构建过程中，同一 session 可能有一条更早期的 API 调用，那时 messages[8] 还不存在，而另一条用户消息是第一个有实质内容的。

---

### messages[9] — role=assistant（8 字符）

```
嘿，有啥要搞的？
```

---

### messages[10] — role=user（185 字符）⚠️ 真实用户消息（带包裹）

```
Sender (untrusted metadata):
```json
{
  "label": "openclaw-control-ui",
  "id": "openclaw-control-ui"
}
```

[Sat 2026-03-14 19:46 GMT+8] 我的记忆里默认配置模型是gpt-5.4，现在达到上限了，备用模型是claude 4.6，对吧
```

**strip_wrappers() 结果**：`"我的记忆里默认配置模型是gpt-5.4，现在达到上限了，备用模型是claude 4.6，对吧"`

---

### messages[11] — role=assistant（221 字符）

```
对，从 MEMORY.md 和 TOOLS.md 里的路由偏好来看：

- **默认工程主链路**：`codex`（`openai-codex/gpt-5.4`）
- **备用 / 代码重构**：`claude-code`（`anthropic/claude-sonnet-4-6`）

不过当前 runtime 显示这个 session 本来就跑在 `claude-sonnet-4-6` 上，
所以现在已经在备用链路里了。有什么要继续干的？
```

---

### messages[12] — role=user（172 字符）⚠️ 真实用户消息（带包裹）

```
Sender (untrusted metadata):
```json
{
  "label": "openclaw-control-ui",
  "id": "openclaw-control-ui"
}
```

[Sat 2026-03-14 19:47 GMT+8] 我刚才把配置文件里的默认模型给改了，但我希望额度恢复后继续用5.4
```

**strip_wrappers() 结果**：`"我刚才把配置文件里的默认模型给改了，但我希望额度恢复后继续用5.4"`

---

### messages[13] — role=assistant（10 字符）

```
明白，我帮你记下来。
```

（然后调用 edit 工具修改了 MEMORY.md）

---

### messages[14-16] — tool 交互

```
messages[14] role=tool: 搜索结果为空
messages[15] role=assistant: (tool_calls - 调用 edit)
messages[16] role=tool: "Successfully replaced text in /Users/guanming/.openclaw/workspace/MEMORY.md."
```

---

### messages[17] — role=assistant（66 字符）

```
记好了。额度恢复后提醒你把配置文件默认模型改回 `openai-codex/gpt-5.4`，
现在先用 claude-4.6 顶着。
```

---

### messages[18] — role=user（155 字符）⚠️ 真实用户消息（带包裹）

```
Sender (untrusted metadata):
```json
{
  "label": "openclaw-control-ui",
  "id": "openclaw-control-ui"
}
```

[Sat 2026-03-14 19:48 GMT+8] 明天的定时任务还是能继续完成的吧
```

**strip_wrappers() 结果**：`"明天的定时任务还是能继续完成的吧"`

---

### messages[19] — role=assistant（59 字符）

```
能，定时任务跑的模型是任务创建时指定的，不受你当前 session 默认模型影响。
让我确认一下明天的 cron 配置。
```

---

## 3. 工具定义数组（14个工具）

```
[1]  read     — Read the contents of a file. Supports text files and images...
[2]  edit     — Edit a file by replacing exact text. The oldText must match exactly...
[3]  write    — Write content to a file. Creates the file if it doesn't exist...
[4]  exec     — Execute shell commands with background continuation...
[5]  process  — Manage running exec sessions: list, poll, log, write, send-keys...
[6]  cron     — Manage Gateway cron jobs (status/list/add/update/remove/run/runs)...
[7]  sessions_list    — List sessions with optional filters and last messages.
[8]  sessions_history — Fetch message history for a session.
[9]  search_memories  — Search across all memory files
[10] update_memory    — Update a memory file
[11] web_search       — Search the web
[12] web_fetch        — Fetch a web page
[13] tavily_search    — Deep web search via Tavily
[14] create_image     — Generate an image via DALL-E
```

---

## 4. Pipeline 各阶段处理过程

### 阶段一：parse_record() 三层解包

原始 `.raw.jsonl.gz` 中的这条记录是这样存的：

```json
{
  "msg": "{\"model_params\":\"{\\\"messages\\\":[...],\\\"tools\\\":[...]}\",\"real_model\":\"qiniu/claude-sonnet-4-6\",\"status\":\"0\",\"http_code\":200,...}",
  "time": "2026-03-14T19:55:59+08:00"
}
```

三层嵌套：外层 JSON → msg 是 JSON 字符串 → model_params 又是 JSON 字符串。`parse_record()` 把这三层全部展开成一个扁平字典。

---

### 阶段二：会话折叠

这个用户这段对话可能产生了 10+ 次 API 调用（每次用户发消息都触发一次）。所有调用共享相同的前 5 轮 prefix hash。SessionFolder 保留 messages 最长的那条（66条消息的这条）。

---

### 阶段三：提取第一个真实用户查询

`real_user_turns()` 遍历 66 条消息：

| index | role | strip后内容 | is_framework? | 结论 |
|-------|------|------------|---------------|------|
| 0 | system | — | — | 跳过(不是user) |
| 1 | user | "A new session was started..." | ✅ 命中前缀 | **跳过** |
| 2 | assistant | — | — | 跳过 |
| 3-6 | tool | — | — | 跳过 |
| 7 | assistant | — | — | 跳过 |
| 8 | user | "hi" | ❌ 不是框架 | **第1个真实用户轮** |
| 10 | user | "我的记忆里默认配置模型是..." | ❌ | 第2个真实用户轮 |
| 12 | user | "我刚才把配置文件里的默认模型给改了..." | ❌ | 第3个真实用户轮 |
| 18 | user | "明天的定时任务还是能继续完成的吧" | ❌ | 第4个真实用户轮 |
| ... | ... | ... | ... | ... |

`first_real_user_query()` → `"hi"`

---

### 阶段四：Corpus 记录

```json
{
  "sid": "f5de0b07...",
  "first_user_query": "hi",
  "n_real_user_turns": 9,
  "n_messages": 66,
  "n_tools_defined": 14,
  "real_model": "claude-sonnet-4-6",
  "time": "2026-03-14 19:55:50",
  "lang": "en",
  "qlen": 2
}
```

---

### 阶段五：HQ 筛选会怎么处理？

```python
hq_ok("hi")
# qlen = 2 < MIN_QLEN_HQ(30) → 被拒绝，reason = "too_short"
```

**这条记录会在 HQ 筛选阶段被丢弃**——因为第一个真实用户轮只是一个 "hi"。这正是 pipeline 设计的意图：打招呼不是一个可评测的 agent 任务。

---

## 5. 关键发现总结

通过这条真实数据，我们可以看到：

### OpenClaw 框架注入了什么？

| 注入位置 | 内容 | 以什么身份 |
|----------|------|-----------|
| messages[0] | 33K 字符的系统提示（工具说明+人设+记忆规则） | role=system |
| messages[1] | 会话启动指令"Execute your Session Startup sequence now" | **role=user** ⚠️ |
| 每条真实用户消息 | Sender metadata JSON块 + 时间戳 + message_id | 包裹在 role=user content 中 |

### 为什么 framework injection 必须以 role=user 发送？

因为 Claude API（以及其他 LLM API）的消息格式只有 system/user/assistant/tool 四种角色。OpenClaw 没有"控制指令"这个角色，所以它把框架指令伪装成 user 消息发送。这就是为什么 `turns.py` 需要 232 个前缀规则来区分"哪些 user 消息是真人说的，哪些是框架注入的"。

### 为什么 strip_wrappers 要迭代？

因为不同的传输层级各自加了自己的包裹：
- OpenClaw Control UI 加了 `Sender (untrusted metadata)` 块
- 时间同步层加了 `[Sat 2026-03-14 19:45 GMT+8]` 时间戳
- 消息追踪层加了 `[message_id: ...]` 后缀

这些包裹层的顺序不固定，而且可能嵌套，所以需要循环剥除直到稳定。

### Tool 数组为什么有 14 个？

这个用户配置了：
- 基础文件工具（read/write/edit）
- 执行工具（exec/process）
- 定时任务（cron）
- 会话管理（sessions_list/sessions_history）
- 记忆系统（search_memories/update_memory）
- 网络工具（web_search/web_fetch/tavily_search）
- 图片生成（create_image）

另一个用户可能只有 6 个基础工具，或者接入了 MCP server 后有 30+ 个工具。这就是为什么同一个平台不同会话的 `n_tools_defined` 差异巨大。
