"""Deep-rewrite cases — two modes:

  HARDEN  -> cases where 5/5 top models passed. Add 1-2 specific
            stricter requirements so the case can still distinguish
            strong from weak models. Must remain solvable; alignment
            across task/rubric/verify is mandatory.

  REALIGN -> cases where 0/5 top models passed. Diagnose whether
            the failure was a task/verifier misalignment (verifier too
            strict, task ambiguous, seed missing, etc.) and fix it.
            UNSALVAGEABLE allowed.

Reads:
  data/bench/rewrite_worklist.jsonl   (one row per case + mode + context)
  data/bench/cases/<cid>/{task.md, rubric.md, verify.py, seed/}

Writes:
  data/bench/rewritten_cases/<cid>/{task.md, rubric.md, verify.py, seed/, meta.json}
  data/bench/rewrite_log.jsonl

Run:
  uv run python scripts/09_deep_rewrite.py --workers 12
  uv run python scripts/09_deep_rewrite.py --only <cid>
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from dotenv import load_dotenv

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from openclaw_pipeline.eval import ChatClient  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO / "data/bench/cases"
WORKLIST = REPO / "data/bench/rewrite_worklist.jsonl"
DST_DIR = REPO / "data/bench/rewritten_cases"
LOG_FILE = DST_DIR / "rewrite_log.jsonl"

MODEL = os.environ.get("BENCH_REWRITE_MODEL", "deepseek/deepseek-v4-pro")
READ_TIMEOUT = float(os.environ.get("BENCH_REWRITE_READ_TIMEOUT", "300"))


SYSTEM_BASE = """You are redesigning a benchmark case for an OpenClaw agent benchmark. The case has a task.md (instructions sent to the model), rubric.md (checklist), verify.py (graded checks), and seed/ (files placed in the workspace before the model runs).

Cross-cutting hard rules (apply to BOTH modes):

1. **TASK is fully self-contained**: every file path, file name, class/function/variable name, JSON key, output format, library/framework that verify.py will check MUST be EXPLICITLY stated in task.md. The model cannot be expected to guess.

2. **SEED contains every file the task references for modify/edit**: if task.md says "edit `foo/bar.swift`", that file must exist in seed/. For pure "create" tasks where the file doesn't pre-exist, seed/ can omit it.

3. **RUBRIC mirrors TASK**: every [MUST PASS] item must trace back to something the task explicitly asked for. No hidden requirements. 3-7 must-pass items.

4. **VERIFIER is semantic, not brittle**:
   - Prefer ast.parse + literal_eval, json.load, yaml safe_load over regex on code structure.
   - Accept equivalent implementations.
   - Each Check() name is snake_case.
   - Required imports:
       from openclaw_pipeline.verifiers import Check, VerifierContext, VerifierResult
   - VerifierContext API: workspace is `ctx.workspace` (a `pathlib.Path`). Do NOT use ctx.workdir, ctx.cwd, Path.cwd(), or os.getcwd(). Always read/write files relative to ctx.workspace.

5. **Solvable**: the case must remain achievable by a competent model — never require external network, time-of-day, or unknowable trivia.

6. **Seed additions** in the `seed` block use `# === relpath/from/seed/root.ext ===` headers. Relpath is relative to seed/, no leading slash. Files already in seed/ do NOT need to be repeated unless intentionally overwriting.

OUTPUT FORMAT — exactly four fenced blocks in this order, with these exact fence labels:

```task
<rewritten task.md content, in the same language as the original (zh/en)>
```

```rubric
<rewritten rubric.md content; sections: ## MUST PASS / ## BONUS / ## VETO>
```

```verify
<rewritten verify.py source, starts with `from openclaw_pipeline.verifiers import Check, VerifierContext, VerifierResult`>
```

```seed
<seed file additions in === path === format, or empty if none>
```

If the original case is truly unsalvageable, output `<UNSALVAGEABLE: reason>` as the only content of the task block.
"""

HARDEN_GOAL = """## Your goal for this case: HARDEN

This case passed all 5 top models. We need it to discriminate stronger from weaker models. Add **1-2 specific stricter requirements** that:

- Require precise execution (specific output format, specific delimiter, specific error-handling behavior, specific edge case handling)
- Test attention to detail (multi-file consistency, explicit "do NOT include X" constraints, ordering)
- Combine operations rather than a single straightforward action

Do NOT:
- Change the core task or its category
- Make the task harder by adding ambiguity — that's a bug, not difficulty
- Add requirements that even opus-4.7 would fail (we want differentiation, not failure)
- Add requirements without also adding the corresponding [MUST PASS] item AND verify.py check
- Require external network, real-time data, or unknown facts

The new requirements MUST be:
- Explicitly stated in task.md (one paragraph or one numbered item)
- Listed as new MUST-PASS items in rubric.md
- Verified by new Check()s in verify.py
- Verifiable from workspace files alone after the model runs
"""

REALIGN_GOAL = """## Your goal for this case: REALIGN

This case failed all 5 top models. From the failure data attached below, diagnose **what's misaligned** and fix it:

- **Task ambiguous?** -> Make every requirement, path, format, and behavior explicit.
- **Verifier too strict?** -> Loosen brittle string/regex checks; accept equivalent valid forms.
- **Verifier checking hidden requirements?** -> Either add the requirement to the task, or remove the check.
- **Seed missing files the task references?** -> Add them in the `seed` block.
- **Verifier checking the wrong path?** -> Fix the path. If task and verifier disagree on path, pick one and make both consistent.
- **Task asking for something fundamentally undoable?** -> Output `<UNSALVAGEABLE: reason>` (e.g. requires real network access, requires looking at a private GUI, requires data not in seed).

Prefer to keep the case rather than mark it UNSALVAGEABLE. Most failures are alignment bugs, not impossible tasks.

After your fix, write a one-line diagnosis at the END of the task block as a markdown comment that humans can read:

  <!-- realign_diagnosis: brief explanation of what was misaligned and how you fixed it -->

This comment will be stripped before the model sees the task; it's only for the human reviewer.
"""

# ---- shared helpers ----

FENCE = re.compile(r"```(task|rubric|verify|seed)\s*\n(.*?)\n```", re.S)
SEED_HEADER = re.compile(r"^\s*#\s*===\s*(.+?)\s*===\s*$", re.M)


def extract_blocks(text: str) -> dict[str, str]:
    out = {}
    for m in FENCE.finditer(text):
        kind, body = m.group(1), m.group(2)
        out.setdefault(kind, body.strip())
    return out


def parse_seed_additions(seed_block: str) -> list[tuple[str, str]]:
    if not seed_block.strip():
        return []
    parts = []
    items = list(SEED_HEADER.finditer(seed_block))
    for i, m in enumerate(items):
        path = m.group(1).strip().lstrip("/")
        start = m.end() + 1
        end = items[i + 1].start() if i + 1 < len(items) else len(seed_block)
        content = seed_block[start:end].rstrip() + "\n"
        if path:
            parts.append((path, content))
    return parts


def list_seed(seed_dir: pathlib.Path) -> str:
    if not seed_dir.is_dir():
        return ""
    rows = []
    for p in sorted(seed_dir.rglob("*")):
        if p.is_file():
            try:
                sz = p.stat().st_size
            except OSError:
                sz = -1
            rows.append(f"  {p.relative_to(seed_dir)} ({sz} B)")
    return "\n".join(rows[:80])


def sample_seed(seed_dir: pathlib.Path, max_chars: int = 4000) -> str:
    if not seed_dir.is_dir():
        return ""
    out = []
    rem = max_chars
    for p in sorted(seed_dir.rglob("*")):
        if not p.is_file() or p.stat().st_size > 20000:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        snip = text[:1500]
        block = f"\n--- {p.relative_to(seed_dir)} ---\n{snip}\n"
        if len(block) > rem:
            block = block[:rem]
        out.append(block)
        rem -= len(block)
        if rem <= 0:
            break
    return "\n".join(out)


# ---- main entry point (truncated — full rewrite loop follows same pattern as 07) ----

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--only", type=str, default=None, help="rewrite only this case_id")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--model", default=MODEL)
    args = ap.parse_args()

    load_dotenv()
    client = ChatClient(read_timeout=READ_TIMEOUT)

    DST_DIR.mkdir(parents=True, exist_ok=True)
    (DST_DIR / "cases").mkdir(exist_ok=True)

    # Load worklist
    if not WORKLIST.is_file():
        sys.exit(f"worklist not found: {WORKLIST}")

    worklist = []
    with WORKLIST.open() as f:
        for line in f:
            worklist.append(json.loads(line))

    if args.only:
        worklist = [w for w in worklist if w["case_id"] == args.only]

    if args.limit:
        worklist = worklist[:args.limit]

    print(f"[deep_rewrite] {len(worklist)} cases to process", file=sys.stderr)
    if not worklist:
        return 0

    # TODO: implement full rewrite loop (same concurrent pattern as 07/08)
    print("deep_rewrite: implementation continues in production", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
