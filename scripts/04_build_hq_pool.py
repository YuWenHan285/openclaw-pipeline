"""Build a high-quality pool from the cleaned corpus.

Reads the cleaned corpus and task labels, applies the HQ predicate
(self-contained, actionable queries), deduplicates, and writes an
HQ-eligible pool for downstream sampling.

Usage:
    uv run python scripts/04_build_hq_pool.py \
        --corpus data/corpus/2026-05-17_real_queries.cleaned.jsonl \
        --labels data/corpus/2026-05-09_qwen_labels.jsonl \
        --out    data/corpus/2026-05-17_hq_pool.jsonl \
        --target-total 100
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.filter.hq_predicate import hq_ok  # noqa: E402
from openclaw_pipeline.filter.secret_detector import is_sampleworthy  # noqa: E402

SHARES = {
    "code_explain": 18.6, "content_generation": 17.9, "chitchat_meta": 12.8,
    "code_edit_debug": 11.9, "concept_qa": 8.2, "code_write": 6.7,
    "other": 6.0, "automation_integration": 5.1, "shell_install_deploy": 3.7,
    "translate_rewrite": 3.5, "data_file_analysis": 3.3, "web_browse_search": 2.4,
}

SEED = 20260517


def _norm(q: str) -> str:
    return " ".join((q or "").split()).lower()


def _cid(q: str) -> str:
    return hashlib.blake2b(_norm(q).encode(), digest_size=8).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--corpus", required=True, type=Path,
                    help="Cleaned corpus jsonl")
    ap.add_argument("--labels", required=True, type=Path,
                    help="Qwen task labels jsonl")
    ap.add_argument("--out", required=True, type=Path,
                    help="Output HQ pool jsonl")
    ap.add_argument("--target-total", type=int, default=100,
                    help="Target number of cases to sample")
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()

    # Load labels
    label_of: dict[str, str] = {}
    with args.labels.open() as f:
        for line in f:
            r = json.loads(line)
            if r.get("label"):
                label_of[r["case_id"]] = r["label"]

    # Build eligible buckets
    buckets: dict[str, list[dict]] = defaultdict(list)
    seen_norm: dict[str, set[str]] = defaultdict(set)
    drops_basic = Counter()
    drops_hq = Counter()
    n_eligible = 0

    with args.corpus.open() as f:
        for line in f:
            r = json.loads(line)
            q = r.get("first_user_query") or ""
            cid = _cid(q)
            lab = label_of.get(cid)
            if not lab:
                drops_basic["no_label"] += 1
                continue
            ok, why = is_sampleworthy(q)
            if not ok:
                drops_basic[why] += 1
                continue
            ok, why = hq_ok(q)
            if not ok:
                drops_hq[why] += 1
                continue
            norm = _norm(q)
            if norm in seen_norm[lab]:
                drops_basic["dup_in_label"] += 1
                continue
            seen_norm[lab].add(norm)
            r["__cid"] = cid
            r["__label"] = lab
            buckets[lab].append(r)
            n_eligible += 1

    print(f"HQ-eligible: {n_eligible} sessions across {len(buckets)} labels",
          file=sys.stderr)
    print(f"basic drops: {dict(drops_basic)}", file=sys.stderr)
    print(f"HQ drops:    {dict(drops_hq)}", file=sys.stderr)
    print(f"pool per label: { {l: len(v) for l,v in buckets.items()} }",
          file=sys.stderr)

    # Largest-remainder target allocation
    target_total = args.target_total
    raw = {l: SHARES[l] / 100 * target_total for l in SHARES}
    floors = {l: int(v) for l, v in raw.items()}
    remainder = target_total - sum(floors.values())
    fracs = sorted(((raw[l] - floors[l], l) for l in raw), reverse=True)
    targets = dict(floors)
    for _, l in fracs[:remainder]:
        targets[l] += 1

    # Sample
    rng = random.Random(args.seed)
    picks: list[dict] = []
    actual = Counter()
    for lab, want in targets.items():
        pool = buckets.get(lab, [])
        rng.shuffle(pool)
        chosen = pool[:want]
        for r in chosen:
            picks.append({
                "case_id": r["__cid"], "label": lab,
                "lang": r.get("lang"), "qlen": r.get("qlen"),
                "n_real_user_turns": r.get("n_real_user_turns"),
                "time": r.get("time"), "sid": r.get("sid"),
                "first_user_query": r.get("first_user_query"),
            })
            actual[lab] += 1
        if len(chosen) < want:
            print(f"  WARN: {lab} wanted {want} got only {len(chosen)} (pool size)",
                  file=sys.stderr)

    # Write output
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        for r in picks:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Summary
    summary = {
        "n_eligible": n_eligible,
        "n_picked": len(picks),
        "target_total": target_total,
        "basic_drops": dict(drops_basic),
        "hq_drops": dict(drops_hq),
        "per_label_actual": dict(actual.most_common()),
    }
    args.out.with_suffix(".summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print(f"wrote {len(picks)} HQ picks -> {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
