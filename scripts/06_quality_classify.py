"""Few-shot benchmark-quality classifier.

Reads the labeled cases jsonl, loads the 32 seed anchors, and emits an
ACCEPT/REJECT verdict for every case_id. Resume-friendly.

Usage:

    uv run python scripts/06_quality_classify.py \\
        --cases    data/cases/2026-05-12_agentic_rewritten.jsonl \\
        --out      data/cases/2026-05-12_quality.jsonl \\
        --workers  3

Then `scripts/_quality_summary.py` for an analysis.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.eval import ChatClient  # noqa: E402
from openclaw_pipeline.filter.quality_classifier import (  # noqa: E402
    ACCEPT_ANCHORS,
    REJECT_ANCHORS,
    build_anchor_block,
    classify_one,
)

DEFAULT_LLM = "deepseek/deepseek-v4-flash"


def _iter_jsonl(path: Path):
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def _seen(out_path: Path) -> set[str]:
    if not out_path.exists():
        return set()
    seen: set[str] = set()
    for r in _iter_jsonl(out_path):
        if r.get("parse_ok") is False:
            continue
        cid = r.get("case_id")
        if cid:
            seen.add(cid)
    return seen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--llm-model", default=DEFAULT_LLM)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--progress-every", type=int, default=20)
    # By default we classify the rewritten query (matches the anchor set).
    # For the pre-rewrite agentic pool (data/cases/*_agentic_pool.jsonl) use
    # --query-field first_user_query.
    ap.add_argument("--query-field", default="rewritten_query",
                    choices=("rewritten_query", "first_user_query"))
    # Anchors are loaded from a separate file by default (the 542 set). The
    # quality_filter module needs access to the anchor *queries*, which only
    # exist in the rewritten jsonl.
    ap.add_argument("--anchor-cases",
                    default="data/cases/2026-05-12_agentic_rewritten.jsonl",
                    type=Path,
                    help="jsonl file that contains the anchor case_ids "
                         "(needs rewritten_query field)")
    args = ap.parse_args()

    load_dotenv()
    client = ChatClient(read_timeout=90.0)

    # Load anchor cases (must have rewritten_query) for prompt construction.
    anchor_cases: dict[str, dict] = {}
    for r in _iter_jsonl(args.anchor_cases):
        if r.get("parse_ok") and "rewritten_query" in r:
            anchor_cases[r["case_id"]] = r

    missing = [cid for cid, *_ in (ACCEPT_ANCHORS + REJECT_ANCHORS)
               if cid not in anchor_cases]
    if missing:
        print(f"FATAL: {len(missing)} anchor ids missing from {args.anchor_cases}: "
              f"{missing}", file=sys.stderr)
        return 1

    # Load classification target cases. These can come from either the
    # rewritten file (542) or the raw agentic pool (6,284). The query field
    # comes from --query-field.
    cases: dict[str, dict] = {}
    for r in _iter_jsonl(args.cases):
        # rewritten file gates on parse_ok; pool file has no parse_ok.
        if "parse_ok" in r and not r["parse_ok"]:
            continue
        if args.query_field not in r:
            continue
        cases[r["case_id"]] = r

    anchor_block = build_anchor_block(anchor_cases)
    n_anchor_chars = len(anchor_block)
    print(f"loaded {len(cases)} cases, anchor block = {n_anchor_chars} chars",
          file=sys.stderr)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    seen = _seen(args.out)

    pending = [r for r in cases.values() if r["case_id"] not in seen]
    if args.limit:
        pending = pending[: args.limit]

    print(f"to classify: {len(pending)}  (already done: {len(seen)})", file=sys.stderr)
    if not pending:
        return 0

    f_out = args.out.open("a")
    t0 = time.time()
    done = 0
    accept = reject = errs = 0

    def worker(row: dict):
        return classify_one(
            case_id=row["case_id"],
            query=row[args.query_field],
            anchor_block=anchor_block,
            client=client,
            model_id=args.llm_model,
        ), row

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(worker, r): r for r in pending}
        for fut in as_completed(futures):
            try:
                v, src = fut.result()
            except Exception as e:
                src = futures[fut]
                f_out.write(json.dumps({
                    "case_id": src["case_id"],
                    "parse_ok": False,
                    "error": f"worker_exc: {e}",
                }, ensure_ascii=False) + "\n")
                f_out.flush()
                errs += 1
                done += 1
                continue

            out_row = {
                "case_id": v.case_id,
                "lang": src.get("lang"),
                "stratum": src.get("stratum"),
                "task_tags": src.get("task_tags"),
                "n_real_user_turns": src.get("n_real_user_turns"),
                # Preserve whichever query field we classified on
                args.query_field: src.get(args.query_field),
                "verdict": v.verdict,
                "subclass": v.subclass,
                "why": v.why,
                "parse_ok": v.parse_ok,
                "error": v.error,
            }
            f_out.write(json.dumps(out_row, ensure_ascii=False) + "\n")
            f_out.flush()
            done += 1
            if not v.parse_ok:
                errs += 1
            elif v.verdict == "ACCEPT":
                accept += 1
            else:
                reject += 1

            if done % args.progress_every == 0 or done == len(pending):
                elapsed = time.time() - t0
                rate = done / elapsed if elapsed else 0
                eta = (len(pending) - done) / rate if rate else 0
                print(
                    f"  {done}/{len(pending)}  "
                    f"accept={accept}  reject={reject}  err={errs}  "
                    f"rate={rate:.2f}/s  eta={eta/60:.1f} min",
                    file=sys.stderr,
                )

    f_out.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
