"""Single-pass corpus builder: raw logs → unique-session real-user-queries.

Streams every record under raw/ exactly once. For each healthy record
(status=='0', http==200) it computes a session-prefix hash, keeps the
record with the longest message history per session, and at the end
emits one corpus row per session containing the first real user query
plus light metadata used for stratified sampling.

Run:

    uv run python scripts/01_build_corpus.py \
        --root /home/jovyan/zhaoguangxiang-data-zzzc/data/openclaw_claude_api_logs_20260508/raw \
        --out  data/corpus/2026-05-09_real_queries.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

# Make package importable when invoked as a script.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.extract.iter_logs import iter_records, list_raw_files  # noqa: E402
from openclaw_pipeline.extract.sessions import SessionFolder  # noqa: E402
from openclaw_pipeline.extract.turns import (  # noqa: E402
    _content_to_text,
    real_user_turns,
    strip_wrappers,
)


def _normalise_model_name(s: str | None) -> str:
    """Strip reseller prefix (`ppinfra/`, `qiniu/`, `wmsg/anthropic/databricks-`, …)."""
    if not s:
        return ""
    # take everything after the last "/"
    return s.rsplit("/", 1)[-1].lower()


_ZH_CHAR = re.compile(r"[一-鿿]")


def _lang_guess(text: str) -> str:
    if _ZH_CHAR.search(text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "other"


def _is_healthy(rec: dict) -> bool:
    return str(rec.get("status", "")) == "0" and rec.get("http_code") == 200


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", required=True, help="raw/ root containing month subdirs")
    ap.add_argument("--out", required=True, help="output corpus jsonl")
    ap.add_argument(
        "--prefix-turns",
        type=int,
        default=5,
        help="how many leading turns participate in the session-prefix hash",
    )
    ap.add_argument(
        "--limit-files",
        type=int,
        default=0,
        help="if >0, process only this many raw files (for smoke-testing)",
    )
    args = ap.parse_args()

    files = list_raw_files(args.root)
    if args.limit_files > 0:
        files = files[: args.limit_files]
    if not files:
        sys.exit(f"no raw files under {args.root}")
    print(f"scanning {len(files)} raw files", file=sys.stderr)

    folder = SessionFolder(n_prefix_turns=args.prefix_turns)
    n_seen = 0
    n_unhealthy = 0
    t0 = time.perf_counter()

    for fp in files:
        per_file = 0
        for rec in iter_records(fp):
            n_seen += 1
            per_file += 1
            if not _is_healthy(rec):
                n_unhealthy += 1
                continue
            folder.add(rec)
        elapsed = time.perf_counter() - t0
        rate = n_seen / elapsed if elapsed else 0
        print(
            f"  {fp.parent.name}/{fp.name}: +{per_file} seen "
            f"(running totals: {n_seen} seen, {len(folder)} sessions, "
            f"{n_unhealthy} unhealthy, {rate:.0f} rec/s)",
            file=sys.stderr,
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    n_kept = 0
    n_no_query = 0
    lang_count = Counter()
    model_count = Counter()
    qlen_bins = Counter()

    with out_path.open("w", encoding="utf-8") as out_f:
        for sid, rec in folder.items():
            mp = rec.get("model_params") or {}
            msgs = mp.get("messages") or []
            real = list(real_user_turns(msgs))
            if not real:
                n_no_query += 1
                continue
            first_idx, first_q = real[0]
            tools = mp.get("tools") or []
            outer = rec.get("_outer") or {}
            row = {
                "sid": sid,
                "first_user_query": first_q,
                "n_real_user_turns": len(real),
                "n_messages": len(msgs),
                "n_tools_defined": len(tools) if isinstance(tools, list) else 0,
                "real_model": _normalise_model_name(rec.get("real_model")),
                "request_model": _normalise_model_name(rec.get("request_model")),
                "time": rec.get("time") or outer.get("time"),
                "lang": _lang_guess(first_q),
                "qlen": len(first_q),
            }
            out_f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n_kept += 1
            lang_count[row["lang"]] += 1
            model_count[row["real_model"] or "<unknown>"] += 1
            for lo, hi, label in (
                (0, 50, "0-49"),
                (50, 200, "50-199"),
                (200, 1000, "200-999"),
                (1000, 5000, "1000-4999"),
                (5000, 1_000_000, "5000+"),
            ):
                if lo <= row["qlen"] < hi:
                    qlen_bins[label] += 1
                    break

    summary = {
        "n_records_seen": n_seen,
        "n_unhealthy_skipped": n_unhealthy,
        "n_unique_sessions": len(folder),
        "n_corpus_rows": n_kept,
        "n_sessions_dropped_no_real_query": n_no_query,
        "lang": dict(lang_count.most_common()),
        "real_model_top20": dict(model_count.most_common(20)),
        "first_query_len_bins": dict(qlen_bins.most_common()),
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    out_path.with_suffix(".summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2)
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), file=sys.stderr)


if __name__ == "__main__":
    main()
