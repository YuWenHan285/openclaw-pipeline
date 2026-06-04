# OpenClaw Pipeline: Complete Technical Documentation: Complete Technical Documentation
---

## Table of Contents

1. [End-to-End Overview](#1-end-to-end-overview)
2. [Stage 1: Raw Log Ingestion (N₀ᴬ = 450,766)](#2-stage-1-raw-log-ingestion)
3. [Stage 2: Session Folding (N₀ˢ = 110,170)](#3-stage-2-session-folding)
4. [Stage 3: Tool-Use Filtering (N₀ᵀ = 76,155)](#4-stage-3-tool-use-filtering)
5. [Stage 4: Framework Injection Removal (N₁ = 40,713)](#5-stage-4-framework-injection-removal)
6. [Stage 5: HQ Quality Filtering (N₂ = 6,995)](#6-stage-5-hq-quality-filtering)
7. [Stage 6: Task Classification](#7-stage-6-task-classification)
8. [Stage 7: Stratified Sampling](#8-stage-7-stratified-sampling)
9. [Stage 8: Quality Classification — ACCEPT/REJECT (N₃ = 5,260)](#9-stage-8-quality-classification)
10. [Stage 9: Request Rewriting](#10-stage-9-request-rewriting)
11. [Stage 10: Verifier Construction](#11-stage-10-verifier-construction)
12. [Stage 11: Deep Rewrite — Harden & Realign](#12-stage-11-deep-rewrite)
13. [Stage 12: Manual Review & Final Assembly (F = 281)](#13-stage-12-manual-review--final-assembly)
14. [Distribution Preservation Analysis](#14-distribution-preservation-analysis)

---

## 1. End-to-End Overview

**

The pipeline converts raw production OpenClaw usage logs into self-contained, reproducible, and automatically scored benchmark instances. The construction funnel:

| Stage | Symbol | Count | Drop % | Main Action |
|-------|--------|------:|-------:|-------------|
| Raw API calls | N₀ᴬ | 450,766 | — | Source data |
| Unique sessions | N₀ˢ | 110,170 | 75.6% | Session folding by 5-turn prefix hash |
| Tool-use sessions | N₀ᵀ | 76,155 | 30.9% | Keep sessions with ≥1 defined tool |
| Framework-cleaned | N₁ | 40,713 | 46.5% | Remove framework injections |
| HQ pool | N₂ | 6,995 | 82.8% | Length, intent, dedup, secret filters |
| Scorable | N₃ | 5,260 | 24.8% | Require verifiable final state |
| Candidates | C | 414 | 92.1% | Construct task/rubric/seed/verifier |
| Final | F | 281 | 32.1% | Manual review |

Each released benchmark instance has the form: **b = (x, E₀, V, m)** where:
- **x**: standalone instruction (rewritten, privacy-screened)
- **E₀**: sanitized initial workspace (seed files)
- **V**: deterministic verifier program
- **m**: stratification metadata

---

## 2. Stage 1: Raw Log Ingestion

**
**Code**: `openclaw_pipeline/extract/parse.py`, `openclaw_pipeline/extract/iter_logs.py`  
**Script**: `scripts/01_build_corpus.py`

### Input Format

Raw data files are stored as `*.raw.jsonl.gz` — gzipped JSON Lines, organized in monthly subdirectories. Each line is one API call record.

### Three-Layer JSON Unwrapping

OpenClaw logs have a nested structure that requires three parsing passes:

```
Layer 1 (outer): { "msg": "<json string>", "time": "...", "status": "0", "http_code": 200, ... }
Layer 2 (inner): JSON.parse(msg) → { "model_params": "<json string>", "real_model": "...", ... }
Layer 3 (nested): JSON.parse(model_params) → { "messages": [...], "tools": [...], ... }
```

The `parse_record()` function handles this:
1. Parse the outer JSON line
2. Extract and parse the `msg` field (which is a stringified JSON)
3. For each of 6 known nested fields (`model_params`, `params`, `original_params`, `messages`, `tools`, `prompt_template_params`), check if the value is a JSON string and parse it

This produces a flat dict with all fields accessible, plus an `_outer` namespace for traceability.

### Health Check

Only records with `status == "0"` and `http_code == 200` are kept. Failed API calls (timeouts, auth errors, rate limits) are discarded as they don't represent completed agent interactions.

### Design Rationale

The three-layer nesting exists because OpenClaw's logging infrastructure serializes at each gateway hop. Rather than fixing the logging, the pipeline normalizes at read time — this keeps the pipeline independent of upstream logging changes.

---

## 3. Stage 2: Session Folding

**
**Code**: `openclaw_pipeline/extract/sessions.py`  
**Script**: `scripts/01_build_corpus.py`

### Problem

Each OpenClaw API call carries the **full message history** up to that point. A 10-turn conversation generates 10 API calls, each containing progressively longer `messages` arrays. We need to collapse these into one representative record per conversation.

### Algorithm: Prefix-Hash Session Identity

```python
conversation_prefix_hash(messages, n=5):
    h = blake2b(digest_size=16)
    taken = 0
    for m in messages:
        if m.role not in (system, user, assistant): continue  # skip tool results
        text = strip_wrappers(m.content)
        text = normalize_whitespace(text)
        h.update(role + "\0" + text + "\1")
        taken += 1
        if taken >= n: break
    return h.hexdigest()
```

Key design choices:
- **n=5 turns**: Enough to disambiguate distinct sessions while remaining stable across successive calls within one conversation
- **Skip tool results**: Tool outputs vary call-to-call (e.g., file contents change) but don't define session identity
- **Strip wrappers before hashing**: Removes volatile timestamps/metadata that would fork identical sessions
- **BLAKE2b-128**: Fast, collision-resistant, 32-char hex output

### Representative Selection

For all API calls sharing the same prefix hash, we keep the one with the **longest `messages` array** — this is the richest snapshot of the conversation.

### Output

One JSONL row per unique session containing:
- `sid`: session hash (16-byte hex)
- `first_user_query`: the first real user turn (after wrapper stripping + framework filtering)
- `n_real_user_turns`: count of non-framework user turns
- `n_messages`: total message count in the representative record
- `n_tools_defined`: number of tools in the `tools` array
- `real_model`, `request_model`: normalized model names
- `time`: timestamp
- `lang`: detected language (zh/en/other)
- `qlen`: character length of first_user_query

---

## 4. Stage 3: Tool-Use Filtering

**
**Code**: Inline in `scripts/01_build_corpus.py` (gated on `n_tools_defined > 0`)

### Logic

```python
if row["n_tools_defined"] > 0:
    # keep: this session had tools available → agentic interaction
```

This single predicate reduces 110,170 sessions to 76,155 (30.9% drop). Sessions without any tool definitions are pure chat/QA interactions that don't exercise the agent runtime — they fall outside the benchmark's scope.

### Why This Matters

The benchmark targets OpenClaw **as an agent system**, not as a general LLM. The tool-use gate ensures the reference distribution only includes sessions where the agent had access to file operations, shell commands, search tools, etc.

---

## 5. Stage 4: Framework Injection Removal

**
**Code**: `openclaw_pipeline/extract/turns.py`  
**Script**: `scripts/02_filter_framework.py`

### Problem

OpenClaw injects substantial framework text as `role: user` turns that are **not** real user queries. These include:
- Session startup boilerplate
- Conversation compaction summaries
- Sub-agent dispatches
- Memory/cron/heartbeat injections
- IDE context dumps
- Internal system prompts sent as role=user to the underlying model

### Solution: Two-Phase Filtering

#### Phase 1: Wrapper Stripping (`strip_wrappers()`)

Iteratively removes metadata envelopes until the text stabilizes:

1. **Sender metadata block**: `Sender (untrusted metadata): ```json {...}``` `
2. **Conversation info block**: `Conversation info (untrusted metadata): ```json {...}``` `
3. **Escaped system-reminder residue**: `\n" </system-reminder>`
4. **System-reminder tags**: `<system-reminder>...</system-reminder>`
5. **IDE blocks**: `<ide_opened_file>...</ide_opened_file>`, `<environment_details>...</environment_details>`, `<ide_selection>...</ide_selection>`
6. **Leading timestamps**: `[Sat 2026-03-14 19:55 GMT+8]`
7. **iMessage relay prefix**: `[iMessage email@xxx +Ns ...]`
8. **Telegram audio prefix**: `[Audio] User text: [Telegram handle ...] <media:audio> Transcript:`
9. **Trailing message ID**: `[message_id: <uuid>]`

The function is **idempotent** — it loops until no pattern matches.

#### Phase 2: Framework Injection Detection (`is_framework_injection()`)

After stripping, the remaining text is checked against **232 prefix rules** and **16 substring rules**. Major categories:

| Category | Example Prefixes | Count |
|----------|-----------------|-------|
| Session lifecycle | "A new session was started...", "This session is being continued..." | ~8 |
| Sub-agent systems | "你是 OpenClaw 的", "[Subagent Context]", "你是一个「" | ~20 |
| Cron/scheduler | "System: [", "[cron:", "A scheduled reminder..." | ~6 |
| Memory/compaction | "Pre-compaction memory flush", "<relevant-memories>" | ~8 |
| IDE/harness | "<ide_opened_file>", "<workspace_context>" | ~5 |
| Security audits | "You are performing a security audit..." | ~5 |
| Internal roles (Chinese) | "你是一个对话历史筛选助手", "# 意图与关键词提取助手" | ~15 |
| Offline benchmarks | "任务主题：", "工作目录：", "/tmp/oc-bench" | ~20 |
| Multi-agent chatter | "Agent-to-agent announce step", "Status check" | ~10 |
| Summarization agents | "Please write a 5-10 word title...", "Summarize the following..." | ~10 |

### Design Rationale

- **Conservative approach**: Only drop turns that are clearly non-human. The patterns are derived from qualitative inspection of random samples.
- **Iterative refinement**: New patterns are added as they're discovered (the `_refilter_corpus_framework.py` script re-applies the latest filter without re-scanning raw logs).
- **Transparency**: Every dropped record is written to a separate audit file for review.

---

## 6. Stage 5: HQ Quality Filtering

**
**Code**: `openclaw_pipeline/filter/hq_predicate.py`, `openclaw_pipeline/filter/secret_detector.py`  
**Script**: `scripts/04_build_hq_pool.py`

### HQ Predicate (`hq_ok()`)

A cascade of rules that reject queries unsuitable for benchmarking:

| Rule | Threshold | Rationale |
|------|-----------|-----------|
| Too short | `qlen < 30` | Conversational fragments ("ok", "继续") aren't self-contained tasks |
| Too long | `qlen > 2000` | Usually framework dumps or bulk prompts that overwhelm rewriters |
| Continuation opener | `^(继续\|接着\|再来\|continue\|also\|btw...)` | References earlier turns we don't have |
| Anaphoric reference | `^(那个\|这个\|上面那\|刚才那...)` | Needs prior context |
| Pure meta command | `^(切换到\|换成\|use\|switch to)\s*X$` | Model switching, not a task |
| Greeting-only | `^(你好\|hi\|hello...)` with ≤5 trailing chars | No task content |
| No intent signal | Missing ALL of: question mark, path/file marker, intent verb | Can't determine what to verify |

### Intent Signal Detection

A query must have **at least one** of:
- A question mark (? or ？)
- A path/file pattern (`.py`, `/home/...`, `https://`, backtick code)
- An intent verb from a list of ~60 patterns in Chinese and English (帮/请/写/修/查/搜/安装/write/create/fix/search...)

### Secret Detection (`is_sampleworthy()`)

Credential patterns that disqualify a query:
- `api[_-]?key`, `access[_-]?token`, `secret[_-]?key`
- `bearer [token]`, `password`, `我的token`, `密钥`, `cookie`
- Discord token format: `[A-Za-z0-9_-]{20,}.[A-Za-z0-9_-]{6,}.[A-Za-z0-9_-]{20,}`

### Deduplication

Normalize queries (lowercase + merge whitespace) and deduplicate — identical queries from different sessions yield only one benchmark candidate.

### Low-Value Exact Matches

Hardcoded set: `{"你好", "你是谁", "hi", "hello", "继续", "好的", "ok", "1", "360智见"}`

---

## 7. Stage 6: Task Classification

**
**Code**: `openclaw_pipeline/classify/task_labels.py`  
**Script**: `scripts/03_classify_tasks.py`

### 12-Label Taxonomy

| Label | Description |
|-------|-------------|
| `code_write` | Write new code/script/function/component from scratch |
| `code_edit_debug` | Modify/refactor existing code, fix bugs, analyze tracebacks |
| `code_explain` | Understand/read/explain code/project structure/config |
| `data_file_analysis` | Read/analyze local files, CSV/Excel statistics, visualization |
| `shell_install_deploy` | Run commands, install, upgrade, deploy, git, docker, CI |
| `content_generation` | Generate PPT/webpage/report/document/poster/video |
| `translate_rewrite` | Translate/polish/rewrite/summarize |
| `web_browse_search` | Open browser, search, fetch web pages |
| `automation_integration` | Cron/automation, IM integration, API callbacks |
| `concept_qa` | Conceptual/knowledge QA (what is X, why, principles) |
| `chitchat_meta` | Chat, greetings, ask about capabilities, switch models |
| `other` | Catch-all |

### Classification Method

Uses **local Qwen2.5-7B-Instruct** served via vLLM (4 instances on ports 8000-8003) with **constrained decoding** (`guided_choice` parameter) — the model can ONLY output one of the 12 labels.

The prompt includes:
- A Chinese system prompt defining each label
- 11 few-shot examples covering each category
- The user query (truncated to 800 chars)

### Async Architecture

- Round-robin across 4 vLLM ports
- Semaphore-bounded concurrency (default: 80 concurrent requests)
- Resume-friendly: skips already-labeled case_ids

---

## 8. Stage 7: Stratified Sampling

**
**Code**: `openclaw_pipeline/classify/agentic.py` (for task routing)  
**Script**: `scripts/05_sample_cases.py`

### Agentic vs LLM-Only Routing

Before stratified sampling, each query is classified as `agentic` (requires OpenClaw runtime) or `llm_only` (pure knowledge/language task). The benchmark keeps only agentic tasks.

**Agentic signals** (regex-based):
- **Runtime tags**: file_or_workspace, tool_or_skill, browser_or_search, shell_or_runtime, automation_or_integration
- **Action verbs**: 帮我/请你/麻烦/查/搜索/安装/运行/fix/create/install...

**Decision logic**:
1. If starts with language-transform prefix (翻译/润色/translate/summarize) AND no runtime tags → `llm_only`
2. If conceptual QA pattern AND no action verb → `llm_only`
3. If has runtime tags AND (has action verb OR has tool_or_skill tag) → `agentic`
4. If has file/shell/automation tags AND not conceptual → `agentic`
5. Otherwise → `llm_only`

### 5-Dimensional Stratification

Each query is placed in a stratum defined by:
1. **task_kind**: agentic / llm_only
2. **lang**: zh / en / other
3. **turn_bin**: single (1) / short (2-3) / medium (4-10) / long (11+)
4. **qlen_bin**: qs (<50) / qm (50-199) / ql (200-999) / qxl (1000+)
5. **tools**: tools / notools

### Quota Allocation

```
quota_per_stratum = max(MIN_CELL_FLOOR, round(target_total × stratum_size / total_kept))
```

Where `MIN_CELL_FLOOR = 5` ensures every non-empty stratum is represented.

If total quotas exceed target, proportionally scale down. Within each stratum, sample uniformly without replacement using a fixed random seed for reproducibility.

---

## 9. Stage 8: Quality Classification

**
**Code**: `openclaw_pipeline/filter/quality_classifier.py`  
**Script**: `scripts/06_quality_classify.py`

### Anchor-Based Few-Shot Classification

Rather than writing a rubric by hand (the boundary is high-dimensional), the classifier uses **9 ACCEPT anchors** and **23 REJECT anchors** as the decision basis.

### ACCEPT Classes (5)

| Class | Criterion | Example |
|-------|-----------|---------|
| A.file_create | Creates a file at exact path with concrete spec | "Create scenes.py with 7 Manim Scene classes..." |
| B.code_fix | Self-contained bug with clearly described fix | "Fix the cast warning at line 42 in utils.swift" |
| C.data_query | Asks for a specific, verifiable answer | "How many .py files under /src/models/?" |
| D.cmd_exec | Executes a command with verifiable side effect | "npm install -g openclaw@latest" |
| E.project_build | Builds/modifies a project with diffable outcome | "Swap skill-A for skill-B in config.json" |

### REJECT Classes (7)

| Class | Criterion | Example |
|-------|-----------|---------|
| R1.subjective_artifact | No deterministic check on quality | "Make me a PPT about AI" |
| R2.qa_only | Asks for information, not a task to execute | "How do I install Node.js?" |
| R3.fragment | Bare path or word with no task | "/home/user/project" |
| R4.dumped_context | System dump with no user instruction | "[cron log] file changes: ..." |
| R5.open_scope | Multi-week project with no pass criterion | "Build a full Amazon clone" |
| R6.realtime_or_external | Depends on non-deterministic external data | "What's tomorrow's weather?" |
| R7.needs_history | References prior conversation state | "Recall what we discussed earlier" |

### Classification Prompt

The system prompt instructs the model to emit strict JSON:
```json
{"verdict": "ACCEPT"|"REJECT", "subclass": "<label>", "why": "<≤25 words>"}
```

All 32 anchors (with their queries truncated to 600 chars) are included in the user prompt as examples. The core rule: **ACCEPT only if the task is well-specified AND a verifier script can decide pass/fail.**

### LLM Used

DeepSeek-V4-Flash with `temperature=0.0` and `max_tokens=600`. The model choice balances cost and accuracy — flash models are sufficient for this binary classification with strong few-shot anchoring.

---

## 10. Stage 9: Request Rewriting

**
**Code**: `openclaw_pipeline/rewrite/prompts.py`, `openclaw_pipeline/rewrite/rewriter.py`  
**Script**: `scripts/07_rewrite_cases.py`

### Purpose

Rewriting serves two goals:
1. **Privacy**: Remove real user names, private file paths, proprietary project names
2. **Anti-contamination**: Make the benchmark text lexically different from the original queries (which may appear in training data)

### Two Intensity Levels

**Light** (default): Paraphrase wording + rename entities
- Rename: personal names → random names; private paths → similar paths; private projects → fictional names
- Preserve: library names (PyTorch, Linux), API names, error messages, code snippets, technical terms
- Forbidden: adding constraints, answering the question, changing the language

**Medium** (triggered by `_MEDIUM_HINTS` regex — when query contains port numbers, thresholds, config file extensions):
- Everything in Light, PLUS:
- Parameter perturbation: `port: 8080` → `port: 9090`, `top_k=5` → `top_k=8`
- Input data substitution: CSV column names, URL params, variable names
- Forbidden: changing semantically meaningful constants (HTTP 200, FP16, Pi)

### Output Format

The rewriter returns a JSON object:
```json
{
  "rewritten": "<rewritten task statement>",
  "rename_log": [["original1", "replacement1"], ...],
  "param_log": [["orig_param=val", "new_param=val"], ...],
  "preserved_terms": ["term1 kept verbatim", ...],
  "notes": "one-line strategy note"
}
```

### LLM Used

Claude Opus 4.7 with `temperature=0.3`, `max_tokens=8000`, `read_timeout=300s`. The high max_tokens accommodates long queries plus the JSON envelope. The generous timeout handles reasoning models' think time.

### Retry Logic

If the first response fails JSON parsing, a nudge is appended: "Your previous reply was not valid JSON. Output ONLY the ```json fenced object, no other text." Up to 2 retries.

---

## 11. Stage 10: Verifier Construction

**
**Code**: `openclaw_pipeline/verifiers/builder.py`, `openclaw_pipeline/verifiers/synth.py`  
**Script**: `scripts/08_build_verifiers.py`

### Three Tiers

| Tier | Description | Seed Strategy |
|------|-------------|---------------|
| T1 (empty workspace) | Task requires creating everything from scratch | Empty `seed/` directory |
| T2 (pastes inline) | Task references code blocks pasted in the query | Extract fenced code blocks → seed files |
| T3 (needs synth) | Task references files that must pre-exist | LLM synthesizes realistic seed files |

### T2 Seed Extraction Algorithm

For each ` ```language ... ``` ` fenced block in the task text:
1. Look at the 200 characters before the fence for a file path
2. If found, use the basename as the seed file name
3. Otherwise, map the fence language tag to an extension (`python→.py`, `javascript→.js`, etc.)
4. Handle duplicate names by appending `_2`, `_3`, etc.
5. Write each block's content to `seed/<relpath>`

### Verifier Generation

The LLM (DeepSeek-V4-Pro) receives:
- The rewritten task
- The seed file listing
- Instructions to produce a `verify.py` module

The generated verifier must:
- Import from `clawbench.verifiers` (Check, VerifierContext, VerifierResult)
- Use `ctx.workspace` (pathlib.Path) for all file access
- Check structural outcomes: file existence, schema validity, content matches
- Each check has a snake_case name
- Prefer `ast.parse`, `json.load`, `yaml.safe_load` over brittle regex

### Validation

After generation, the verifier is validated:
1. **Syntax check**: `ast.parse(source)` succeeds
2. **Has verify function**: AST contains a `def verify` definition
3. **Smoke-run**: Execute on the empty/seed workspace — must not crash (may return failures, that's fine)

Failed validations are still written to disk (with `validate_ok=false` in meta.json) for human inspection.

---

## 12. Stage 11: Deep Rewrite

**
**Code**: `scripts/09_deep_rewrite.py`

### Two Modes

**HARDEN** (cases where 5/5 top models passed):
- Add 1-2 stricter requirements to increase discriminative power
- Must remain solvable
- Task/rubric/verify must stay aligned

**REALIGN** (cases where 0/5 top models failed):
- Diagnose the failure: task ambiguous? verifier too strict? seed missing?
- Fix the misalignment using only evidence from the original session
- If truly unsalvageable: mark `<UNSALVAGEABLE: reason>`

### Cross-Cutting Hard Rules

1. **Task is fully self-contained**: every path, name, format that verify.py checks MUST be in task.md
2. **Seed contains every file referenced for edit**: if "edit foo.swift", foo.swift must exist in seed/
3. **Rubric mirrors task**: every must-pass item traces to an explicit task requirement (3-7 items)
4. **Verifier is semantic, not brittle**: prefer AST/JSON parsing over regex; accept equivalent implementations
5. **Solvable**: no external network, time-of-day, or unknowable trivia

### Output Format

Four fenced blocks: ` ```task `, ` ```rubric `, ` ```verify `, ` ```seed `

---

## 13. Stage 12: Manual Review & Final Assembly

**
**Code**: `scripts/10_build_final.py`

### Review Criteria

Each candidate case card is reviewed for:
- **Reconstructability**: Can the execution environment be reliably restored?
- **Rewrite preservation**: Does the rewritten query preserve the original intent?
- **Verifier validity**: Does the verifier check what the task asks for?
- **Probing stability**: Does running the case under the harness produce consistent results?

### Rejection Reasons

Cases are rejected if they have:
- Ambiguous wording that allows multiple valid interpretations
- Nondeterministic outcomes (race conditions, random outputs)
- Leaky instructions (hints that trivialize the task)
- Over-broad verifiers (pass on incorrect solutions)
- Environment-free shortcuts (task solvable without the workspace)
- Missing context (references files not in seed)

### Final Assembly

The `build_bench_v37_final.py` script:
1. Reads all v3.6 base cases (606)
2. For each case, checks if a v3.7 rewrite exists AND its outcome is "OK"
3. If yes: use the v3.7 version; if no: keep the v3.6 version
4. Copies `task.md`, `rubric.md`, `verify.py`, `seed/`, `meta.json` to the final directory
5. Writes `cases.jsonl` (master metadata) and `manifest.jsonl` (source provenance)

### Released Artifacts

Each final case contains:
```
data/bench_v3.7_final/cases/<case_id>/
├── task.md          # Standalone instruction sent to the evaluated model
├── rubric.md        # Human-readable checklist (必须 PASS / 加分 / 一票否决)
├── verify.py        # Deterministic Python verifier
├── seed/            # Initial workspace files
└── meta.json        # Tier, subclass, tags, model used, etc.
```

---

## 14. Distribution Preservation Analysis

**

### Methodology

The pipeline must filter aggressively (450K → 281) without drifting away from the source distribution. This is validated using **Jensen-Shannon Divergence** (JSD) in bits across four observable axes:

1. **Task type**: 12-label Qwen classification
2. **User turns**: binned as 1 / 2-3 / 4-10 / 11-30 / >30
3. **Tools defined**: binned as 0 / 1-5 / 6-20 / 21-50 / >50
4. **Tool calls in trajectory**: binned as 0 / 1-5 / 6-20 / 21-50 / >50

### JSD Computation

```python
def js_divergence(a: dict, b: dict) -> float:
    # Normalize both distributions
    pa = normalize(a)
    pb = normalize(b)
    # Compute midpoint
    m = {k: 0.5 * (pa[k] + pb[k]) for k in keys}
    # JSD = 0.5 * KL(pa||m) + 0.5 * KL(pb||m)
    return 0.5 * kl(pa, m) + 0.5 * kl(pb, m)
```

### Key Results

| Comparison | Task Type | Turns | Tools | Calls |
|-----------|-----------|-------|-------|-------|
| Final/N₀ᵀ | 0.0294 | 0.0232 | 0.0448 | 0.0233 |
| N₁/N₂ | 0.0010 | 0.0009 | 0.0143 | 0.0138 |
| N₃/C | 0.0155 | 0.0392 | 0.0326 | 0.0081 |
| C/F | 0.0008 | 0.0010 | 0.0012 | 0.0019 |

All values remain below **0.05 bits**, demonstrating that the pipeline preserves the observable shape of real OpenClaw usage despite reducing the dataset by 99.94%.

### Why This Matters

A benchmark that drifts away from real usage would measure agent performance on a synthetic distribution. By anchoring sampling **before** quality filtering and tracking JSD at every stage, OpenClaw Benchmark ensures its tasks reflect what users actually ask deployed agents to do.

---

## Appendix A: File Format Reference

### Corpus JSONL Row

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

### Sampled Case JSONL Row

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

### Final Case meta.json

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

## Appendix B: Reproducibility Notes

1. **Random seeds**: All sampling uses `random.Random(seed=0)` for reproducibility
2. **Hash stability**: Session IDs use BLAKE2b which is deterministic across platforms
3. **LLM temperature**: Classification uses `temperature=0.0`; rewriting uses `temperature=0.3`
4. **Resume-friendly**: All scripts skip already-processed case_ids, enabling crash recovery
5. **Audit trails**: Dropped records are written to separate files for inspection
6. **Version tracking**: Each benchmark release is frozen with a release identifier and construction metadata
