# OpenClaw Pipeline

A multi-stage data cleaning pipeline that converts raw OpenClaw API logs into high-quality, reproducible agent benchmark tasks with deterministic verifiers.

## Overview

```
Raw API Calls
    ↓  Session folding (5-turn prefix hash)
Unique Sessions
    ↓  Tool-use filtering (n_tools > 0)
Tool-Use Sessions
    ↓  Framework injection removal (230+ rules)
Cleaned Sessions
    ↓  HQ quality filtering (length, intent, dedup, secrets)
High-Quality Pool
    ↓  Scorability check (verifiable final state)
Scorable Sessions
    ↓  Case construction (sample → classify → rewrite → verify)
Candidate Cases
    ↓  Review (ambiguous/unstable/unreproducible removed)
Final Evaluation Cases
```

## Installation

```bash
pip install -e .

# For analysis scripts (pandas, matplotlib)
pip install -e ".[analysis]"

# For development
pip install -e ".[dev]"
```

## Configuration

Copy `.env.example` to `.env` and fill in your API credentials:

```bash
cp .env.example .env
```

The pipeline uses LLM APIs for:
- Task classification (local Qwen via vLLM, or remote API)
- Quality filtering (DeepSeek-V4-Flash)
- Request rewriting (Claude Opus 4.7)
- Verifier generation (DeepSeek-V4-Pro)

## Pipeline Scripts

Scripts are numbered by execution order:

| Script | Description |
|--------|-------------|
| `01_build_corpus.py` | Raw logs → unique sessions with real user queries |
| `02_filter_framework.py` | Remove framework injections and system boilerplate |
| `03_classify_tasks.py` | 12-label task classification via Qwen |
| `04_build_hq_pool.py` | Apply HQ predicates + dedup + secret detection |
| `05_sample_cases.py` | Stratified proportional sampling |
| `06_quality_classify.py` | Few-shot ACCEPT/REJECT classification |
| `07_rewrite_cases.py` | Privacy-preserving request rewriting |
| `08_build_verifiers.py` | Construct deterministic verifiers per case |
| `09_deep_rewrite.py` | Harden easy / realign hard cases |
| `10_build_final.py` | Assemble final benchmark release |

Run any script with `--help` for usage:

```bash
python scripts/01_build_corpus.py --help
```

## Package Structure

```
openclaw_pipeline/
├── extract/        # Raw log parsing, session folding, turn extraction
├── classify/       # Agentic routing, 12-label task taxonomy
├── filter/         # HQ predicates, quality classification, secret detection
├── rewrite/        # Privacy-preserving request rewriting
├── verifiers/      # Deterministic verifier construction
├── eval/           # Shared LLM client utilities
└── io.py           # I/O helpers (read_jsonl, etc.)
```

## Documentation

- [Pipeline Details (English)](docs/pipeline_details.md) — Full technical walkthrough of every stage
- [Pipeline Details (中文)](docs/pipeline_details_zh.md) — 完整技术文档
- [Real Data Walkthrough (中文)](docs/real_data_walkthrough_zh.md) — 真实数据剖析

## License

MIT
