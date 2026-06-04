"""Step 3 — build per-case verifiers for the tiered benchmark set.

For each case in --tiered-cases:
  T1: empty workspace seed
  T2: extract pasted blocks
  T3: LLM-synthesize a small seed workspace
Then in all tiers, ask an LLM to write `verify.py`, validate it doesn't
crash on empty context, write the artifact tree:

    data/verifiers/<case_id>/
        seed/<relpath>...
        verify.py
        meta.json

Resume-friendly: skip cases that already have a `meta.json`. Re-run
specific cases by deleting their directory.

Usage:

    uv run python scripts/08_build_verifiers.py \\
        --tiered-cases data/agent_cases/2026-05-14_tiered_cases.jsonl \\
        --out-root     data/verifiers \\
        --workers 4 --limit 30

Cost: 1 LLM call per T1/T2 case, 2 LLM calls per T3 case (synth + verify).
At deepseek-v4-pro ~0.15/s: 1155 → ~2.5h with 4 workers, T3 doubles its share.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openclaw_pipeline.eval import ChatClient  # noqa: E402
from openclaw_pipeline.io import read_jsonl  # noqa: E402
from openclaw_pipeline.verifiers.builder import (  # noqa: E402
    SeedPlan,
    extract_t2_seed,
    generate_verifier,
    validate_verifier,
)
from openclaw_pipeline.verifiers.synth import synth_t3_seed  # noqa: E402

DEFAULT_LLM = "deepseek/deepseek-v4-pro"


def _write_seed(seed: SeedPlan, dst: Path) -> list[str]:
    dst.mkdir(parents=True, exist_ok=True)
    written = []
    for f in seed.files:
        # Defensive: refuse anything that tries to escape the seed dir.
        target = (dst / f.relpath).resolve()
        try:
            target.relative_to(dst.resolve())
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f.content, encoding="utf-8")
        written.append(f.relpath)
    return written


def _build_one(
    case: dict,
    *,
    client: ChatClient,
    model_id: str,
    out_root: Path,
) -> dict:
    cid = case["case_id"]
    case_dir = out_root / cid
    seed_dir = case_dir / "seed"
    verify_path = case_dir / "verify.py"
    meta_path = case_dir / "meta.json"

    t0 = time.perf_counter()
    seed_plan: SeedPlan
    synth_error = ""
    tier = case.get("tier")
    try:
        if tier == "tier1_empty_workspace":
            seed_plan = SeedPlan(notes="t1_empty")
        elif tier == "tier2_pastes_inline":
            seed_plan = extract_t2_seed(case.get("task") or "")
        elif tier == "tier3_needs_synth":
            seed_plan = synth_t3_seed(case, client=client, model_id=model_id)
        else:
            seed_plan = SeedPlan(notes=f"unknown_tier:{tier}")
    except Exception as e:
        seed_plan = SeedPlan(notes=f"seed_error:{e}")
        synth_error = str(e)[:300]

    case_dir.mkdir(parents=True, exist_ok=True)
    written_files = _write_seed(seed_plan, seed_dir)

    # Verifier generation
    verify_error = ""
    try:
        src, raw = generate_verifier(case, seed_plan,
                                     client=client, model_id=model_id)
    except Exception as e:
        src = ""
        raw = ""
        verify_error = str(e)[:300]

    # Even if src is empty, write what we got
    verify_path.write_text(src or "# (no verifier generated)\n", encoding="utf-8")

    # Validate (only if we got code)
    if src:
        report = validate_verifier(src, case_dir)
    else:
        from openclaw_pipeline.verifiers.builder import ValidationReport
        report = ValidationReport(ok=False, diagnostics=["no_verifier_generated"])

    elapsed = round(time.perf_counter() - t0, 2)
    meta = {
        "case_id": cid,
        "subclass": case.get("subclass"),
        "tier": tier,
        "task_tags": case.get("task_tags"),
        "stratum": case.get("stratum"),
        "model": model_id,
        "elapsed_s": elapsed,
        "seed": {
            "n_files": len(seed_plan.files),
            "files": written_files,
            "notes": seed_plan.notes,
            "synth_error": synth_error,
        },
        "verifier": {
            "validate_ok": report.ok,
            "syntax_ok": report.syntax_ok,
            "has_verify": report.has_verify,
            "smoke_no_crash": report.smoke_no_crash,
            "diagnostics": report.diagnostics,
            "generate_error": verify_error,
        },
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiered-cases", required=True, type=Path)
    ap.add_argument("--out-root", required=True, type=Path)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--llm-model", default=DEFAULT_LLM)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only-tier", default=None,
                    choices=("tier1_empty_workspace", "tier2_pastes_inline",
                             "tier3_needs_synth"))
    ap.add_argument("--progress-every", type=int, default=10)
    ap.add_argument("--read-timeout", type=float, default=180.0)
    args = ap.parse_args()

    load_dotenv()
    client = ChatClient(read_timeout=args.read_timeout)

    cases = list(read_jsonl(args.tiered_cases))
    if args.only_tier:
        cases = [c for c in cases if c.get("tier") == args.only_tier]

    args.out_root.mkdir(parents=True, exist_ok=True)
    # Skip cases that already have a meta.json
    pending = []
    skipped = 0
    for c in cases:
        meta = args.out_root / c["case_id"] / "meta.json"
        if meta.exists():
            skipped += 1
            continue
        pending.append(c)
        if args.limit and len(pending) >= args.limit:
            break

    print(f"[build_verifiers] pending={len(pending)}  already_done={skipped}",
          file=sys.stderr)
    if not pending:
        return 0

    t0 = time.time()
    done = ok = bad = 0

    def work(c):
        try:
            m = _build_one(c, client=client, model_id=args.llm_model,
                           out_root=args.out_root)
            return m, None
        except Exception:
            return None, traceback.format_exc(limit=4)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(work, c): c for c in pending}
        for fut in as_completed(futs):
            m, err = fut.result()
            done += 1
            if m is None:
                bad += 1
                cid = futs[fut]["case_id"]
                print(f"  [{cid[:10]}] worker_exc:\n{err}", file=sys.stderr)
            else:
                if m["verifier"]["validate_ok"]:
                    ok += 1
                else:
                    bad += 1
            if done % args.progress_every == 0 or done == len(pending):
                el = time.time() - t0
                rate = done / el if el else 0
                eta = (len(pending) - done) / rate if rate else 0
                print(f"  {done}/{len(pending)}  ok={ok}  bad={bad}  "
                      f"{rate:.2f}/s  eta={eta/60:.1f}min", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
