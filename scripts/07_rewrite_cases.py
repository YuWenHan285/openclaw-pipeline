"""Run the rewriter over a sampled-cases jsonl.

Each input row (from scripts/05_sample_cases.py) becomes one rewriter
call; results are appended to the output jsonl as they arrive so a
crashed run can be resumed via --resume (we skip case_ids already in
the output). Concurrency is bounded by --workers.

Light/medium intensity is currently selected per case via:
- "medium" if the original query mentions clearly tunable parameters
  (a number, a port, a path-with-extension, a config keyword);
- "light" otherwise.
This keeps the "light + partial medium" balance from the project decisions.

Run:

    uv run python scripts/07_rewrite_cases.py \\
        --cases data/cases/sampled.jsonl \\
        --out   data/cases/rewritten.jsonl \\
        --workers 8
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.eval import ChatClient  # noqa: E402
from openclaw_pipeline.io import read_jsonl  # noqa: E402
from openclaw_pipeline.rewrite import RewriteRequest, rewrite_one  # noqa: E402

# Heuristic for choosing "medium" intensity: original mentions concrete
# parameters that can plausibly be perturbed without breaking the task.
_MEDIUM_HINTS = re.compile(
    r"(:\s*\d+\b|=\s*\d+\b|\bport\s+\d+|\b端口\s*\d+|\.(json|yaml|yml|toml|ini|env|cfg)\b"
    r"|--?\w+\s*=\s*\S+|threshold|超参|参数)",
    re.I,
)


def _intensity_for(query: str) -> str:
    return "medium" if _MEDIUM_HINTS.search(query) else "light"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rewriter-model", default="anthropic/claude-opus-4.7")
    ap.add_argument("--workers", type=int, default=6)
    # Rewriter outputs paraphrased text + JSON envelope (rename_log,
    # preserved_terms, …). Long inputs (1k+ chars) plus the JSON
    # envelope can blow past 2000 tokens and truncate the JSON,
    # causing parse failures. 8000 leaves comfortable headroom.
    ap.add_argument("--max-tokens", type=int, default=8000)
    ap.add_argument("--temperature", type=float, default=0.3)
    ap.add_argument("--limit", type=int, default=0, help="if >0, process only this many cases")
    args = ap.parse_args()

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    # Reasoning models (deepseek-v4-pro etc.) emit nothing during their internal
    # thinking phase; the default 60s read_timeout trips them. 180s holds even
    # the longest qxl (~3k char) inputs.
    client = ChatClient(read_timeout=300.0)

    cases = list(read_jsonl(args.cases))
    if args.limit:
        cases = cases[: args.limit]
    print(f"loaded {len(cases)} cases", file=sys.stderr)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Resume: only treat parse_ok=true rows as "done"; failures are re-tried.
    # A re-tried case_id may appear twice in the file — a downstream dedupe
    # keeps the latest success.
    seen: set[str] = set()
    if out_path.exists():
        for r in read_jsonl(out_path):
            if r.get("parse_ok"):
                seen.add(r["case_id"])
    todo = [c for c in cases if c["case_id"] not in seen]
    print(f"already done (ok): {len(seen)}; to do (incl. prior fails): {len(todo)}",
          file=sys.stderr)

    write_lock = threading.Lock()
    out_f = out_path.open("a", encoding="utf-8")
    n_ok = 0
    n_fail = 0
    t0 = time.perf_counter()

    def _do(case: dict) -> dict:
        intensity = _intensity_for(case["original_query"])
        req = RewriteRequest(
            text=case["original_query"], intensity=intensity, lang=case["lang"]
        )
        try:
            res = rewrite_one(
                req,
                client=client,
                rewriter_model=args.rewriter_model,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
            )
            return {
                "case_id": case["case_id"],
                "lang": case["lang"],
                "stratum": case["stratum"],
                "original_query": case["original_query"],
                "task_kind": case.get("task_kind", ""),
                "task_tags": case.get("task_tags", []),
                "task_route_reason": case.get("task_route_reason", ""),
                "sid": case.get("sid", ""),
                "time": case.get("time"),
                "n_real_user_turns": case.get("n_real_user_turns"),
                "n_messages": case.get("n_messages"),
                "n_tools_defined": case.get("n_tools_defined"),
                "rewritten_query": res.rewritten,
                "intensity": intensity,
                "rename_log": res.rename_log,
                "param_log": res.param_log,
                "preserved_terms": res.preserved_terms,
                "rewriter_notes": res.notes,
                "parse_ok": res.parse_ok,
                "error": "" if res.parse_ok else "rewrite_parse_failed",
            }
        except Exception as e:
            return {
                "case_id": case["case_id"],
                "lang": case["lang"],
                "stratum": case["stratum"],
                "original_query": case["original_query"],
                "task_kind": case.get("task_kind", ""),
                "task_tags": case.get("task_tags", []),
                "task_route_reason": case.get("task_route_reason", ""),
                "sid": case.get("sid", ""),
                "time": case.get("time"),
                "n_real_user_turns": case.get("n_real_user_turns"),
                "n_messages": case.get("n_messages"),
                "n_tools_defined": case.get("n_tools_defined"),
                "rewritten_query": "",
                "intensity": intensity,
                "parse_ok": False,
                "error": str(e)[:300],
            }

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = [ex.submit(_do, c) for c in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            result = fut.result()
            with write_lock:
                out_f.write(json.dumps(result, ensure_ascii=False) + "\n")
                out_f.flush()
            if result.get("parse_ok"):
                n_ok += 1
            else:
                n_fail += 1
            if i % 25 == 0 or i == len(todo):
                elapsed = time.perf_counter() - t0
                rate = i / elapsed if elapsed else 0
                eta = (len(todo) - i) / rate if rate else 0
                print(
                    f"  {i}/{len(todo)}  ok={n_ok} fail={n_fail}  "
                    f"{rate:.1f} /s  eta {eta/60:.1f} min",
                    file=sys.stderr,
                )

    out_f.close()
    print(f"done. ok={n_ok} fail={n_fail}", file=sys.stderr)


if __name__ == "__main__":
    main()
