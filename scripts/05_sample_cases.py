"""Stratified sampling: corpus rows -> ~target_size candidate cases.

Strata cross-cut axes that matter for OpenClaw evaluation:
- task family (agentic / llm_only)
- lang (zh / en / other)
- conversation depth (single 1-turn, short 2-3, medium 4-10, long 11+)
- whether the original session had tools defined (agentic vs chat)

Within each non-empty stratum we sample uniformly without replacement.
Quotas are proportional to the stratum's size in the corpus, with a
minimum-cell floor so every reasonable combination shows up.

Sanity filters before stratification:
- drop very short queries (< MIN_QLEN chars) — they're conversational
  fragments like "继续" / "好的" that aren't self-contained tasks
- drop very long queries (> MAX_QLEN chars) — usually framework dumps
  that slipped past the wrapper-strip
- de-duplicate on the normalised query string (one canonical case per
  identical query, even across different sessions)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.classify.agentic import classify_task  # noqa: E402
from openclaw_pipeline.io import read_jsonl  # noqa: E402

MIN_QLEN = 8
# Drop very long queries: they are typically OpenClaw search-quality
# batch tasks ("请对以下 30 个 host 依次做判断…") that paraphrase poorly
# and overflow the rewriter's JSON output budget. v1 evaluates concise
# user intents; bulk-evaluation prompts are out of scope.
MAX_QLEN = 3_000
MIN_CELL_FLOOR = 5  # don't budget less than this per non-empty stratum

# Keep credentials and integration setup prompts out of the benchmark.
# The benchmark should measure task execution quality, not secret handling
# or private account onboarding.
_SECRET_HINTS = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|secret[_-]?key|bearer\s+[a-z0-9._-]+|"
    r"password|passwd|我的token|token是|discord.*token|线上.*key|密钥|cookie|"
    r"\buser[_-]?id\b)"
)

_DISCORD_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}\b")

_LOW_VALUE_EXACT = {
    "你好",
    "你是谁",
    "hi",
    "hello",
    "继续",
    "好的",
    "ok",
    "1",
    "360智见",
}

_LOW_VALUE_PATTERNS = (
    re.compile(r"^(你有哪些\s*skill|你有哪些技能|有哪些技能)\??$", re.I),
    re.compile(r"^有没有.*(skill|技能)\??$", re.I),
)

_FRAMEWORK_LEAK_HINTS = re.compile(
    r"(/tmp/oc-bench|oc-bench-|clawsbenchv2|模拟邮箱环境|"
    r"任务主题：\**查询 GitHub 仓库 Star 数\**|"
    r"^#\s*Role:|^##\s*Profile:|##\s*Workflow:|##\s*参考内容：|##\s*Constrains:|"
    r"^ACP doctor:|agent errorCode=|tool call:|configuredBackend:)",
    re.I,
)


def _turn_bin(n: int) -> str:
    if n <= 1:
        return "single"
    if n <= 3:
        return "short"
    if n <= 10:
        return "medium"
    return "long"


def _qlen_bin(q: int) -> str:
    if q < 50:
        return "qs"
    if q < 200:
        return "qm"
    if q < 1000:
        return "ql"
    return "qxl"


def _stratum(row: dict, task_kind: str) -> tuple[str, str, str, str, str]:
    return (
        task_kind,
        row["lang"],
        _turn_bin(row["n_real_user_turns"]),
        _qlen_bin(row["qlen"]),
        "tools" if row["n_tools_defined"] > 0 else "notools",
    )


def _norm_for_dedupe(q: str) -> str:
    return " ".join(q.split()).lower()


def _is_sampleworthy(q: str) -> tuple[bool, str]:
    norm = _norm_for_dedupe(q)
    if norm in _LOW_VALUE_EXACT:
        return False, "low_value"
    if any(p.search(norm) for p in _LOW_VALUE_PATTERNS):
        return False, "low_value"
    if _FRAMEWORK_LEAK_HINTS.search(q):
        return False, "low_value"
    if _SECRET_HINTS.search(q) or _DISCORD_TOKEN.search(q):
        return False, "secret"
    return True, ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--task-mode",
        choices=("agentic", "llm_only", "mixed"),
        default="agentic",
        help=(
            "which task family to sample. agentic is the OpenClaw-agent benchmark; "
            "llm_only keeps plain QA/content tasks; mixed keeps both."
        ),
    )
    args = ap.parse_args()

    rows = list(read_jsonl(args.corpus))
    print(f"loaded {len(rows)} corpus rows", file=sys.stderr)

    # Filter
    kept: list[dict] = []
    seen_norm: set[str] = set()
    drop_short = drop_long = drop_dup = drop_low_value = drop_secret = drop_task_mode = 0
    task_kind_counts: defaultdict[str, int] = defaultdict(int)
    task_tag_counts: defaultdict[str, int] = defaultdict(int)
    for r in rows:
        q = r["first_user_query"]
        if r["qlen"] < MIN_QLEN:
            drop_short += 1
            continue
        if r["qlen"] > MAX_QLEN:
            drop_long += 1
            continue
        sampleworthy, reason = _is_sampleworthy(q)
        if not sampleworthy:
            if reason == "secret":
                drop_secret += 1
            else:
                drop_low_value += 1
            continue
        norm = _norm_for_dedupe(q)
        if norm in seen_norm:
            drop_dup += 1
            continue
        seen_norm.add(norm)
        route = classify_task(q, n_tools_defined=int(r.get("n_tools_defined") or 0))
        task_kind_counts[route.kind] += 1
        for tag in route.tags:
            task_tag_counts[tag] += 1
        if args.task_mode != "mixed" and route.kind != args.task_mode:
            drop_task_mode += 1
            continue
        r = dict(r)
        r["task_kind"] = route.kind
        r["task_tags"] = list(route.tags)
        r["task_route_reason"] = route.reason
        kept.append(r)
    print(
        f"after filter: {len(kept)} kept "
        f"(dropped: short={drop_short}, long={drop_long}, "
        f"low_value={drop_low_value}, secret={drop_secret}, dup={drop_dup}, "
        f"task_mode={drop_task_mode})",
        file=sys.stderr,
    )

    # Bucket
    by_stratum: dict[tuple, list[dict]] = defaultdict(list)
    for r in kept:
        by_stratum[_stratum(r, r["task_kind"])].append(r)

    # Quota per stratum: proportional to size, with a minimum floor.
    total_kept = len(kept)
    quotas: dict[tuple, int] = {}
    raw_quotas = {s: max(MIN_CELL_FLOOR, round(args.target * len(rs) / total_kept))
                  for s, rs in by_stratum.items()}
    # Cap to actual stratum size and sum to target via proportional re-scaling.
    feasible = {s: min(q, len(by_stratum[s])) for s, q in raw_quotas.items()}
    cur = sum(feasible.values())
    if cur > args.target:
        # Scale down proportionally
        scale = args.target / cur
        scaled = {s: max(1, int(q * scale)) for s, q in feasible.items()}
        # Adjust to hit target exactly
        diff = args.target - sum(scaled.values())
        if diff != 0:
            order = [s for s, _ in sorted(scaled.items(), key=lambda kv: -kv[1])]
            i = 0
            max_steps = max(1, len(order) * max(args.target, sum(scaled.values())))
            steps = 0
            while diff != 0 and order and steps < max_steps:
                s = order[i % len(order)]
                q = scaled[s]
                step = 1 if diff > 0 else -1
                if 0 < q + step <= len(by_stratum[s]):
                    scaled[s] = q + step
                    diff -= step
                i += 1
                steps += 1
        quotas = scaled
    else:
        quotas = feasible

    # Sample
    rng = random.Random(args.seed)
    picked: list[dict] = []
    for s, q in quotas.items():
        pool = by_stratum[s]
        if not pool or q <= 0:
            continue
        picked.extend(rng.sample(pool, min(q, len(pool))))

    # Assign case_id (stable hash of normalised query) and stratum tag.
    out_rows = []
    for r in picked:
        s = _stratum(r, r["task_kind"])
        case_id = hashlib.blake2b(
            _norm_for_dedupe(r["first_user_query"]).encode("utf-8"), digest_size=8
        ).hexdigest()
        out_rows.append({
            "case_id": case_id,
            "lang": r["lang"],
            "stratum": "/".join(s),
            "original_query": r["first_user_query"],
            "task_kind": r["task_kind"],
            "task_tags": r["task_tags"],
            "task_route_reason": r["task_route_reason"],
            "qlen": r["qlen"],
            "n_real_user_turns": r["n_real_user_turns"],
            "n_messages": r["n_messages"],
            "n_tools_defined": r["n_tools_defined"],
            "real_model": r["real_model"],
            "time": r.get("time"),
            "sid": r["sid"],
        })

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for row in out_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # Summary
    summary = {
        "target": args.target,
        "n_corpus_rows": len(rows),
        "n_after_filter": len(kept),
        "n_picked": len(out_rows),
        "filter_drops": {
            "short": drop_short,
            "long": drop_long,
            "low_value": drop_low_value,
            "secret": drop_secret,
            "dup": drop_dup,
            "task_mode": drop_task_mode,
        },
        "task_mode": args.task_mode,
        "task_kind_counts_before_mode_filter": dict(sorted(task_kind_counts.items())),
        "task_tag_counts_before_mode_filter": dict(
            sorted(task_tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "n_strata_total": len(by_stratum),
        "n_strata_used": sum(1 for q in quotas.values() if q > 0),
        "per_stratum": [
            {"stratum": "/".join(s), "pool": len(by_stratum[s]), "quota": quotas.get(s, 0)}
            for s in sorted(by_stratum.keys())
        ],
    }
    out_path.with_suffix(".summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print(json.dumps({k: v for k, v in summary.items() if k != "per_stratum"},
                     ensure_ascii=False, indent=2), file=sys.stderr)
    print(f"wrote {len(out_rows)} cases → {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
