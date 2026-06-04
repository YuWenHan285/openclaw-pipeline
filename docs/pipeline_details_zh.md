# OpenClaw Pipeline 数据清洗流水线：完整技术文档
---

## 目录

1. [端到端概览](#1-端到端概览)
2. [阶段一：原始日志摄入（N₀ᴬ = 450,766）](#2-阶段一原始日志摄入)
3. [阶段二：会话折叠（N₀ˢ = 110,170）](#3-阶段二会话折叠)
4. [阶段三：工具使用过滤（N₀ᵀ = 76,155）](#4-阶段三工具使用过滤)
5. [阶段四：框架注入清除（N₁ = 40,713）](#5-阶段四框架注入清除)
6. [阶段五：高质量筛选（N₂ = 6,995）](#6-阶段五高质量筛选)
7. [阶段六：任务分类](#7-阶段六任务分类)
8. [阶段七：分层采样](#8-阶段七分层采样)
9. [阶段八：质量分类——ACCEPT/REJECT（N₃ = 5,260）](#9-阶段八质量分类)
10. [阶段九：请求改写](#10-阶段九请求改写)
11. [阶段十：验证器构建](#11-阶段十验证器构建)
12. [阶段十一：深度改写——加固与对齐](#12-阶段十一深度改写)
13. [阶段十二：人工审核与最终组装（F = 281）](#13-阶段十二人工审核与最终组装)
14. [分布保真度分析](#14-分布保真度分析)

---

## 1. 端到端概览

**

该流水线将生产环境中的 OpenClaw 使用日志转化为自包含的、可复现的、可自动评分的基准测试实例。构建漏斗如下：

| 阶段 | 符号 | 数量 | 丢弃率 | 主要操作 |
|------|------|-----:|-------:|----------|
| 原始 API 调用 | N₀ᴬ | 450,766 | — | 源数据 |
| 唯一会话 | N₀ˢ | 110,170 | 75.6% | 按5轮前缀哈希折叠会话 |
| 工具使用会话 | N₀ᵀ | 76,155 | 30.9% | 保留定义了≥1个工具的会话 |
| 框架清洗后 | N₁ | 40,713 | 46.5% | 移除框架注入 |
| 高质量池 | N₂ | 6,995 | 82.8% | 长度、意图、去重、密钥过滤 |
| 可评分 | N₃ | 5,260 | 24.8% | 要求有可验证的最终状态 |
| 候选案例 | C | 414 | 92.1% | 构建 task/rubric/seed/verifier |
| 最终集 | F | 281 | 32.1% | 人工审核 |

每个发布的基准实例形式为：**b = (x, E₀, V, m)**，其中：
- **x**：独立指令（改写后、隐私脱敏后）
- **E₀**：脱敏的初始工作区（种子文件）
- **V**：确定性验证器程序
- **m**：分层元数据

---

## 2. 阶段一：原始日志摄入

**
**代码**: `openclaw_pipeline/extract/parse.py`、`openclaw_pipeline/extract/iter_logs.py`  
**脚本**: `scripts/01_build_corpus.py`

### 输入格式

原始数据以 `*.raw.jsonl.gz` 格式存储——gzip 压缩的 JSON Lines 文件，按月份组织在子目录中。每一行是一次 API 调用记录。

### 三层 JSON 解包

OpenClaw 的日志有嵌套结构，需要三次解析：

```
第1层（外层）: { "msg": "<json字符串>", "time": "...", "status": "0", "http_code": 200, ... }
第2层（内层）: JSON.parse(msg) → { "model_params": "<json字符串>", "real_model": "...", ... }
第3层（嵌套）: JSON.parse(model_params) → { "messages": [...], "tools": [...], ... }
```

`parse_record()` 函数处理流程：
1. 解析外层 JSON 行
2. 提取并解析 `msg` 字段（它本身是一个 JSON 字符串）
3. 对已知的6个嵌套字段（`model_params`、`params`、`original_params`、`messages`、`tools`、`prompt_template_params`），检查其值是否为 JSON 字符串并解析

最终产出一个扁平化的字典，所有字段可直接访问，另附 `_outer` 命名空间用于溯源。

### 健康检查

仅保留 `status == "0"` 且 `http_code == 200` 的记录。失败的 API 调用（超时、认证错误、限流等）直接丢弃，因为它们不代表完整的 Agent 交互。

### 设计原理

三层嵌套的存在是因为 OpenClaw 的日志基础设施在每个网关跳跃时都进行了序列化。流水线选择在读取时统一规范化，而非修改上游日志系统——这使流水线独立于上游日志格式的变化。

---

## 3. 阶段二：会话折叠

**
**代码**: `openclaw_pipeline/extract/sessions.py`  
**脚本**: `scripts/01_build_corpus.py`

### 问题描述

每次 OpenClaw API 调用都携带**完整的消息历史**。一个10轮对话会产生10次 API 调用，每次都包含逐渐增长的 `messages` 数组。我们需要将这些折叠为每个对话一条代表记录。

### 算法：前缀哈希会话标识

```python
conversation_prefix_hash(messages, n=5):
    h = blake2b(digest_size=16)
    taken = 0
    for m in messages:
        if m.role not in (system, user, assistant): continue  # 跳过 tool results
        text = strip_wrappers(m.content)
        text = normalize_whitespace(text)
        h.update(role + "\0" + text + "\1")
        taken += 1
        if taken >= n: break
    return h.hexdigest()
```

关键设计决策：
- **n=5 轮**：足以区分不同会话，同时在同一对话的连续调用间保持稳定
- **跳过 tool results**：工具输出在同一会话的不同调用间会变化（如文件内容变更），但不定义会话身份
- **哈希前剥除 wrappers**：移除不稳定的时间戳/元数据，避免将相同会话分叉
- **BLAKE2b-128**：快速、抗碰撞、32字符十六进制输出

### 代表记录选择

对于共享相同前缀哈希的所有 API 调用，保留 **`messages` 数组最长** 的那条——这是对话最丰富的快照。

### 输出格式

每个唯一会话一行 JSONL 记录：
- `sid`：会话哈希（16字节十六进制）
- `first_user_query`：第一个真实用户轮次（经 wrapper 剥除 + 框架过滤后）
- `n_real_user_turns`：非框架用户轮次计数
- `n_messages`：代表记录中总消息数
- `n_tools_defined`：`tools` 数组中的工具数量
- `real_model`、`request_model`：规范化的模型名称
- `time`：时间戳
- `lang`：检测到的语言（zh/en/other）
- `qlen`：first_user_query 的字符长度

---

## 4. 阶段三：工具使用过滤

**
**代码**: 内联在 `scripts/01_build_corpus.py` 中（基于 `n_tools_defined > 0` 门控）

### 逻辑

```python
if row["n_tools_defined"] > 0:
    # 保留：该会话有工具可用 → 是 Agent 交互
```

这个简单的判断将 110,170 个会话减少到 76,155 个（丢弃 30.9%）。没有任何工具定义的会话是纯聊天/问答交互，不涉及 Agent 运行时——超出了基准测试的范围。

### 为什么这很重要

基准测试的目标是评估 OpenClaw **作为 Agent 系统**的能力，而不仅仅是作为 LLM 回答问题。工具使用门控确保参考分布仅包含 Agent 有权访问文件操作、Shell 命令、搜索工具等的会话。

---

## 5. 阶段四：框架注入清除

**
**代码**: `openclaw_pipeline/extract/turns.py`  
**脚本**: `scripts/02_filter_framework.py`

### 问题描述

OpenClaw 以 `role: user` 的身份注入大量框架文本，这些**不是**真正的用户查询。包括：
- 会话启动样板文本
- 对话压缩摘要
- 子 Agent 分发消息
- 记忆/定时任务/心跳注入
- IDE 上下文转储
- 以 role=user 发送给底层模型的内部系统提示

### 解决方案：两阶段过滤

#### 阶段1：Wrapper 剥除（`strip_wrappers()`）

迭代移除元数据包裹层直到文本稳定：

1. **Sender 元数据块**: `Sender (untrusted metadata): ```json {...}``` `
2. **对话信息块**: `Conversation info (untrusted metadata): ```json {...}``` `
3. **转义 system-reminder 残留**: `\n" </system-reminder>`
4. **System-reminder 标签**: `<system-reminder>...</system-reminder>`
5. **IDE 块**: `<ide_opened_file>...</ide_opened_file>`、`<environment_details>...</environment_details>`、`<ide_selection>...</ide_selection>`
6. **前导时间戳**: `[Sat 2026-03-14 19:55 GMT+8]`
7. **iMessage 中继前缀**: `[iMessage email@xxx +Ns ...]`
8. **Telegram 音频前缀**: `[Audio] User text: [Telegram handle ...] <media:audio> Transcript:`
9. **尾部 message ID**: `[message_id: <uuid>]`

该函数是**幂等的**——循环执行直到没有模式匹配。

#### 阶段2：框架注入检测（`is_framework_injection()`）

剥除后的剩余文本会与 **232 条前缀规则** 和 **16 条子串规则** 进行匹配。主要类别：

| 类别 | 示例前缀 | 约数量 |
|------|----------|--------|
| 会话生命周期 | "A new session was started..."、"This session is being continued..." | ~8 |
| 子 Agent 系统 | "你是 OpenClaw 的"、"[Subagent Context]"、"你是一个「" | ~20 |
| 定时/调度器 | "System: ["、"[cron:"、"A scheduled reminder..." | ~6 |
| 记忆/压缩 | "Pre-compaction memory flush"、"<relevant-memories>" | ~8 |
| IDE/harness | "<ide_opened_file>"、"<workspace_context>" | ~5 |
| 安全审计 | "You are performing a security audit..." | ~5 |
| 内部角色（中文） | "你是一个对话历史筛选助手"、"# 意图与关键词提取助手" | ~15 |
| 离线基准测试 | "任务主题："、"工作目录："、"/tmp/oc-bench" | ~20 |
| 多 Agent 通信 | "Agent-to-agent announce step"、"Status check" | ~10 |
| 摘要 Agent | "Please write a 5-10 word title..."、"Summarize the following..." | ~10 |

### 设计原理

- **保守策略**：只丢弃明显非人类的轮次。所有模式都来自对随机样本的定性检查。
- **迭代改进**：发现新模式时就添加新规则（`_refilter_corpus_framework.py` 脚本可在现有语料上重新应用最新过滤器，无需重扫原始日志）。
- **透明性**：所有被丢弃的记录都写入单独的审计文件以供审查。

---

## 6. 阶段五：高质量筛选

**
**代码**: `openclaw_pipeline/filter/hq_predicate.py`、`openclaw_pipeline/filter/secret_detector.py`  
**脚本**: `scripts/04_build_hq_pool.py`

### HQ 谓词（`hq_ok()`）

一系列级联规则，拒绝不适合基准测试的查询：

| 规则 | 阈值 | 原理 |
|------|------|------|
| 过短 | `qlen < 30` | 对话片段（"ok"、"继续"）不是自包含的任务 |
| 过长 | `qlen > 2000` | 通常是框架转储或批量提示，会淹没改写器 |
| 续写开头 | `^(继续\|接着\|再来\|continue\|also\|btw...)` | 引用了我们没有的前序轮次 |
| 指代无先行词 | `^(那个\|这个\|上面那\|刚才那...)` | 需要前序上下文 |
| 纯元命令 | `^(切换到\|换成\|use\|switch to)\s*X$` | 模型切换，不是任务 |
| 纯问候 | `^(你好\|hi\|hello...)` 且尾部≤5字符 | 无任务内容 |
| 无意图信号 | 缺少全部：问号、路径/文件标记、意图动词 | 无法确定验证目标 |

### 意图信号检测

查询必须至少命中以下**其中一个**：
- 问号（? 或 ？）
- 路径/文件模式（`.py`、`/home/...`、`https://`、反引号代码）
- 意图动词：来自约60个中英文模式的列表（帮/请/写/修/查/搜/安装/write/create/fix/search...）

### 密钥检测（`is_sampleworthy()`）

使查询失格的凭证模式：
- `api[_-]?key`、`access[_-]?token`、`secret[_-]?key`
- `bearer [token]`、`password`、`我的token`、`密钥`、`cookie`
- Discord token 格式：`[A-Za-z0-9_-]{20,}.[A-Za-z0-9_-]{6,}.[A-Za-z0-9_-]{20,}`

### 去重

对查询进行规范化（小写 + 合并空白）后去重——来自不同会话的相同查询只保留一条候选。

### 低价值精确匹配

硬编码集合：`{"你好", "你是谁", "hi", "hello", "继续", "好的", "ok", "1", "360智见"}`

---

## 7. 阶段六：任务分类

**
**代码**: `openclaw_pipeline/classify/task_labels.py`  
**脚本**: `scripts/03_classify_tasks.py`

### 12标签分类体系

| 标签 | 描述 |
|------|------|
| `code_write` | 从零开始编写新代码/脚本/函数/组件 |
| `code_edit_debug` | 修改/重构现有代码、修bug、分析traceback |
| `code_explain` | 理解/阅读/解释代码/项目结构/配置 |
| `data_file_analysis` | 读取/分析本地文件、CSV/Excel统计、可视化 |
| `shell_install_deploy` | 执行命令、安装、升级、部署、git、docker、CI |
| `content_generation` | 生成PPT/网页/报告/文档/海报/视频 |
| `translate_rewrite` | 翻译/润色/改写/总结 |
| `web_browse_search` | 打开浏览器、搜索、抓取网页 |
| `automation_integration` | 定时任务/自动化、IM集成、API回调 |
| `concept_qa` | 概念性/知识性问答（什么是X/为什么/原理） |
| `chitchat_meta` | 闲聊、打招呼、问能力/技能列表、切换模型 |
| `other` | 兜底 |

### 分类方法

使用**本地 Qwen2.5-7B-Instruct** 通过 vLLM 服务（4个实例，端口 8000-8003），配合**约束解码**（`guided_choice` 参数）——模型只能输出12个标签之一。

提示词包含：
- 中文系统提示，定义每个标签
- 11个少样本示例，覆盖每个类别
- 用户查询（截断到800字符）

### 异步架构

- 在4个 vLLM 端口间轮询
- 信号量限制并发（默认：80个并发请求）
- 支持断点续传：跳过已标注的 case_id

---

## 8. 阶段七：分层采样

**
**代码**: `openclaw_pipeline/classify/agentic.py`（任务路由）  
**脚本**: `scripts/05_sample_cases.py`

### Agentic vs LLM-Only 路由

在分层采样之前，每个查询被分类为 `agentic`（需要 OpenClaw 运行时）或 `llm_only`（纯知识/语言任务）。基准测试仅保留 agentic 任务。

**Agentic 信号**（基于正则表达式）：
- **运行时标签**：file_or_workspace、tool_or_skill、browser_or_search、shell_or_runtime、automation_or_integration
- **动作动词**：帮我/请你/麻烦/查/搜索/安装/运行/fix/create/install...

**决策逻辑**：
1. 如果以语言转换前缀开头（翻译/润色/translate/summarize）且无运行时标签 → `llm_only`
2. 如果是概念问答模式且无动作动词 → `llm_only`
3. 如果有运行时标签且（有动作动词或有 tool_or_skill 标签）→ `agentic`
4. 如果有文件/shell/自动化标签且非概念问答 → `agentic`
5. 否则 → `llm_only`

### 五维分层

每个查询被放入由以下维度定义的层中：
1. **task_kind**：agentic / llm_only
2. **lang**：zh / en / other
3. **turn_bin**：single (1) / short (2-3) / medium (4-10) / long (11+)
4. **qlen_bin**：qs (<50) / qm (50-199) / ql (200-999) / qxl (1000+)
5. **tools**：tools / notools

### 配额分配

```
每层配额 = max(MIN_CELL_FLOOR, round(目标总数 × 层大小 / 总保留数))
```

其中 `MIN_CELL_FLOOR = 5` 确保每个非空层都有代表。

如果总配额超过目标，则按比例缩减。在每层内，使用固定随机种子进行无放回均匀采样以确保可复现性。

---

## 9. 阶段八：质量分类

**
**代码**: `openclaw_pipeline/filter/quality_classifier.py`  
**脚本**: `scripts/06_quality_classify.py`

### 基于锚点的少样本分类

与其手写判定规则（边界是高维的），分类器使用 **9个 ACCEPT 锚点** 和 **23个 REJECT 锚点** 作为决策依据。

### ACCEPT 类别（5个）

| 类别 | 判据 | 示例 |
|------|------|------|
| A.file_create | 在精确路径创建文件，有具体规格 | "创建 scenes.py，包含7个 Manim Scene 类..." |
| B.code_fix | 自包含的bug，有明确描述的修复 | "修复 utils.swift 第42行的类型转换警告" |
| C.data_query | 询问可验证的具体答案 | "/src/models/ 下有多少个 .py 文件？" |
| D.cmd_exec | 执行命令并有可验证的副作用 | "npm install -g openclaw@latest" |
| E.project_build | 构建/修改项目并有可 diff 的结果 | "在 config.json 中将 skill-A 替换为 skill-B" |

### REJECT 类别（7个）

| 类别 | 判据 | 示例 |
|------|------|------|
| R1.subjective_artifact | 无法确定性检查质量 | "帮我做一个关于AI的PPT" |
| R2.qa_only | 只是询问信息，不是要执行的任务 | "怎么安装 Node.js？" |
| R3.fragment | 裸路径或单词，没有任务 | "/home/user/project" |
| R4.dumped_context | 系统转储，没有用户指令 | "[cron log] 文件变更: ..." |
| R5.open_scope | 数周级项目，没有通过标准 | "构建一个完整的 Amazon 克隆" |
| R6.realtime_or_external | 依赖非确定性外部数据 | "明天天气怎么样？" |
| R7.needs_history | 引用先前对话状态 | "回忆一下我们之前讨论的内容" |

### 分类提示

系统提示要求模型输出严格的 JSON：
```json
{"verdict": "ACCEPT"|"REJECT", "subclass": "<标签之一>", "why": "<≤25字>"}
```

所有32个锚点（查询截断到600字符）都作为示例包含在用户提示中。核心规则：**仅当任务定义明确且可用 verifier 脚本判定 pass/fail 时才 ACCEPT。**

### 使用的 LLM

DeepSeek-V4-Flash，`temperature=0.0`，`max_tokens=600`。模型选择平衡了成本和准确性——flash 模型对于有强锚点支撑的二分类足够了。

---

## 10. 阶段九：请求改写

**
**代码**: `openclaw_pipeline/rewrite/prompts.py`、`openclaw_pipeline/rewrite/rewriter.py`  
**脚本**: `scripts/07_rewrite_cases.py`

### 目的

改写服务于两个目标：
1. **隐私保护**：移除真实用户名、私有文件路径、专有项目名
2. **抗污染**：使基准文本在词面上与原始查询显著不同（原始查询可能出现在训练数据中）

### 两种改写强度

**轻度（light，默认）**：改写措辞 + 重命名实体
- 重命名：人名→随机名；私有路径→类似路径；私有项目→虚构名
- 保留：库名（PyTorch、Linux）、API名、错误信息、代码片段、技术术语
- 禁止：增加约束、回答问题、改变语言

**中度（medium，当查询包含端口号、阈值、配置文件扩展名时触发）**：
- 包含轻度的所有操作，加上：
- 参数扰动：`port: 8080` → `port: 9090`，`top_k=5` → `top_k=8`
- 输入数据替换：CSV列名、URL参数、变量名
- 禁止：改变语义性常量（HTTP 200、FP16、Pi）

### 输出格式

改写器返回 JSON 对象：
```json
{
  "rewritten": "<改写后的任务描述>",
  "rename_log": [["原词1", "替换词1"], ...],
  "param_log": [["原参数=原值", "新参数=新值"], ...],
  "preserved_terms": ["保留不动的术语1", ...],
  "notes": "一句话说明改写策略"
}
```

### 使用的 LLM

Claude Opus 4.7，`temperature=0.3`，`max_tokens=8000`，`read_timeout=300s`。高 max_tokens 用于容纳长查询加上 JSON 包裹。宽裕的超时处理推理模型的思考时间。

### 重试逻辑

如果第一次响应 JSON 解析失败，追加提示："上一次回复不是合法的 JSON。请只输出 ```json 围起来的对象，不要任何额外文字。" 最多重试2次。

---

## 11. 阶段十：验证器构建

**
**代码**: `openclaw_pipeline/verifiers/builder.py`、`openclaw_pipeline/verifiers/synth.py`  
**脚本**: `scripts/08_build_verifiers.py`

### 三个层级

| 层级 | 描述 | 种子策略 |
|------|------|----------|
| T1（空工作区） | 任务要求从零创建所有内容 | 空的 `seed/` 目录 |
| T2（内联粘贴） | 任务引用了查询中粘贴的代码块 | 提取 fenced 代码块→种子文件 |
| T3（需要合成） | 任务引用了必须预先存在的文件 | LLM 合成逼真的种子文件 |

### T2 种子提取算法

对任务文本中的每个 ` ```language ... ``` ` fenced 代码块：
1. 查看代码块前200个字符中是否有文件路径
2. 如果找到，使用路径的基础文件名作为种子文件名
3. 否则，将 fence 语言标签映射到扩展名（`python→.py`、`javascript→.js` 等）
4. 处理重名情况：追加 `_2`、`_3` 等后缀
5. 将每个代码块的内容写入 `seed/<相对路径>`

### 验证器生成

LLM（DeepSeek-V4-Pro）接收：
- 改写后的任务
- 种子文件清单
- 生成 `verify.py` 模块的指令

生成的验证器必须：
- 从 `openclaw_pipeline.verifiers` 导入（Check、VerifierContext、VerifierResult）
- 使用 `ctx.workspace`（pathlib.Path）进行所有文件访问
- 检查结构性结果：文件存在性、schema 有效性、内容匹配
- 每个检查项使用 snake_case 命名
- 优先使用 `ast.parse`、`json.load`、`yaml.safe_load`，而非脆弱的正则表达式

### 验证步骤

生成后，验证器会经过验证：
1. **语法检查**：`ast.parse(source)` 成功
2. **有 verify 函数**：AST 中包含 `def verify` 定义
3. **冒烟运行**：在空/种子工作区上执行——不能崩溃（可以返回失败结果，那没关系）

验证失败的情况仍然写入磁盘（在 meta.json 中 `validate_ok=false`）以供人工检查。

---

## 12. 阶段十一：深度改写

**
**代码**: `scripts/09_deep_rewrite.py`

### 两种模式

**HARDEN（加固）**——5/5 顶级模型全部通过的案例：
- 增加1-2个更严格的要求以提升区分度
- 必须保持可解性
- Task/rubric/verify 必须保持对齐

**REALIGN（对齐）**——0/5 顶级模型全部失败的案例：
- 诊断失败原因：任务模糊？验证器过严？种子缺失？
- 使用原始会话证据修复错位
- 如果确实无法挽救：标记 `<UNSALVAGEABLE: reason>`

### 跨模式通用硬性规则

1. **任务完全自包含**：verify.py 检查的每个路径、文件名、类/函数/变量名、JSON key、输出格式、库/框架，都必须在 task.md 中明确说明
2. **Seed 包含所有被编辑引用的文件**：如果 task.md 说"编辑 foo.swift"，则 seed/ 中必须存在该文件
3. **Rubric 映射 Task**：每个 [必须 PASS] 项都可追溯到任务中明确要求的内容（3-7项）
4. **验证器语义化，不脆弱**：优先使用 AST/JSON 解析而非正则；接受等价实现
5. **可解决**：不依赖外部网络、时间、或不可知的冷知识

### 输出格式

四个 fenced 代码块：` ```task `、` ```rubric `、` ```verify `、` ```seed `

---

## 13. 阶段十二：人工审核与最终组装

**
**代码**: `scripts/10_build_final.py`

### 审核标准

每个候选案例卡片需要接受以下审核：
- **可重构性**：执行环境能否可靠恢复？
- **改写保真度**：改写后的查询是否保留了原始意图？
- **验证器有效性**：验证器是否检查了任务要求的内容？
- **探测稳定性**：在 harness 下运行案例是否产生一致结果？

### 拒绝原因

以下情况的案例会被拒绝：
- 措辞模糊，允许多种合理解读
- 非确定性结果（竞态条件、随机输出）
- 泄漏指令（提示使任务变得简单化）
- 过宽验证器（对错误方案也通过）
- 无环境捷径（不需要工作区就能完成任务）
- 缺失上下文（引用了 seed 中没有的文件）

### 最终组装

`build_bench_v37_final.py` 脚本：
1. 读取所有 v3.6 基础案例（606个）
2. 对每个案例检查是否存在 v3.7 改写且其结果为 "OK"
3. 如果是：使用 v3.7 版本；如果否：保留 v3.6 版本
4. 将 `task.md`、`rubric.md`、`verify.py`、`seed/`、`meta.json` 复制到最终目录
5. 写入 `cases.jsonl`（主元数据）和 `manifest.jsonl`（来源溯源）

### 发布产物

每个最终案例包含：
```
data/bench_v3.7_final/cases/<case_id>/
├── task.md          # 发送给被评测模型的独立指令
├── rubric.md        # 人类可读的检查清单（必须 PASS / 加分 / 一票否决）
├── verify.py        # 确定性 Python 验证器
├── seed/            # 初始工作区文件
└── meta.json        # 层级、子类别、标签、使用的模型等
```

---

## 14. 分布保真度分析

**

### 方法论

流水线必须激进过滤（450K → 281）且不偏离源分布。通过计算四个可观测轴上的 **Jensen-Shannon 散度**（JSD，单位：bits）来验证：

1. **任务类型**：12标签 Qwen 分类
2. **用户轮次**：分箱为 1 / 2-3 / 4-10 / 11-30 / >30
3. **定义的工具数**：分箱为 0 / 1-5 / 6-20 / 21-50 / >50
4. **轨迹中工具调用数**：分箱为 0 / 1-5 / 6-20 / 21-50 / >50

### JSD 计算

```python
def js_divergence(a: dict, b: dict) -> float:
    # 两个分布归一化
    pa = normalize(a)
    pb = normalize(b)
    # 计算中点
    m = {k: 0.5 * (pa[k] + pb[k]) for k in keys}
    # JSD = 0.5 * KL(pa||m) + 0.5 * KL(pb||m)
    return 0.5 * kl(pa, m) + 0.5 * kl(pb, m)
```

### 关键结果

| 比较 | 任务类型 | 轮次 | 工具数 | 调用数 |
|------|---------|------|--------|--------|
| Final/N₀ᵀ | 0.0294 | 0.0232 | 0.0448 | 0.0233 |
| N₁/N₂ | 0.0010 | 0.0009 | 0.0143 | 0.0138 |
| N₃/C | 0.0155 | 0.0392 | 0.0326 | 0.0081 |
| C/F | 0.0008 | 0.0010 | 0.0012 | 0.0019 |

所有值均保持在 **0.05 bits** 以下，证明尽管数据集缩减了 99.94%，流水线仍保留了真实 OpenClaw 使用的可观测分布形状。

### 为什么这很重要

偏离真实使用分布的基准测试会在合成分布上衡量 Agent 性能。通过在质量过滤**之前**锚定采样，并在每个阶段跟踪 JSD，OpenClaw Benchmark 确保其任务反映了用户实际让已部署 Agent 做的事情。

---

## 附录 A：文件格式参考

### 语料库 JSONL 行

```json
{
  "sid": "a1b2c3d4e5f6g7h8",
  "first_user_query": "帮我把 src/utils.py 里的同步调用改成异步",
  "n_real_user_turns": 3,
  "n_messages": 15,
  "n_tools_defined": 6,
  "real_model": "claude-sonnet-4-6",
  "request_model": "claude-sonnet-4-6",
  "time": "2026-04-15T10:23:45Z",
  "lang": "zh",
  "qlen": 28
}
```

### 采样案例 JSONL 行

```json
{
  "case_id": "5bcd30cf237c89f4",
  "lang": "zh",
  "stratum": "agentic/zh/short/qm/tools",
  "original_query": "帮我修复 src/parser.py 第 42 行的类型转换 bug",
  "task_kind": "agentic",
  "task_tags": ["file_or_workspace", "shell_or_runtime"],
  "n_real_user_turns": 2,
  "n_tools_defined": 8,
  "sid": "..."
}
```

### 最终案例 meta.json

```json
{
  "case_id": "5bcd30cf237c89f4",
  "subclass": "B.code_fix",
  "tier": "tier2_pastes_inline",
  "task_tags": ["file_or_workspace"],
  "lang": "zh",
  "source": "rewrite_v3.7_harden",
  "benchmark": "claw-bench-v3.7"
}
```

---

## 附录 B：可复现性说明

1. **随机种子**：所有采样使用 `random.Random(seed=0)` 确保可复现
2. **哈希稳定性**：会话 ID 使用 BLAKE2b，跨平台确定性
3. **LLM 温度**：分类使用 `temperature=0.0`；改写使用 `temperature=0.3`
4. **断点续传**：所有脚本跳过已处理的 case_id，支持崩溃恢复
5. **审计轨迹**：被丢弃的记录写入单独文件供审查
6. **版本追踪**：每个基准发布都用发布标识符冻结，并附带构建元数据
