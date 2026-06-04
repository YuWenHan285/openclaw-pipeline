"""Re-apply the current turns.py framework filter to the corpus.

The 110k-session corpus was built before several framework-injection
prefixes were added to extract/turns.py. Re-running the raw scan would
take ~2 hours; this script just re-applies the *current*
`is_framework_injection` filter to the existing corpus rows, which is
sound because the filter operates on `first_user_query` which is
already wrapper-stripped.

Outputs:
- data/corpus/2026-05-17_real_queries.cleaned.jsonl    (kept rows)
- data/corpus/2026-05-17_real_queries.dropped.jsonl    (dropped rows, for audit)
- data/corpus/2026-05-17_real_queries.cleaned.summary.json
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openclaw_pipeline.extract.turns import is_framework_injection, strip_wrappers  # noqa: E402

IN = Path("data/corpus/2026-05-09_real_queries.jsonl")
OUT_KEEP = Path("data/corpus/2026-05-17_real_queries.cleaned.jsonl")
OUT_DROP = Path("data/corpus/2026-05-17_real_queries.dropped.jsonl")
OUT_SUM = Path("data/corpus/2026-05-17_real_queries.cleaned.summary.json")


def main() -> None:
    n_in = n_keep = n_drop = 0
    lang_keep = Counter()
    qlen_bin_keep = Counter()
    per_month_keep = Counter()

    with IN.open() as fin, OUT_KEEP.open("w") as fout, OUT_DROP.open("w") as fdrop:
        for line in fin:
            r = json.loads(line)
            n_in += 1
            q = r.get("first_user_query") or ""
            # Re-run current filter on the already-stripped text. strip_wrappers
            # is idempotent so this is safe.
            cleaned = strip_wrappers(q)
            if is_framework_injection(cleaned):
                fdrop.write(line)
                n_drop += 1
                continue
            fout.write(line)
            n_keep += 1
            lang_keep[r.get("lang") or "other"] += 1
            ql = int(r.get("qlen") or 0)
            for lo, hi, lab in (
                (0, 50, "0-49"), (50, 200, "50-199"),
                (200, 1000, "200-999"), (1000, 5000, "1000-4999"),
                (5000, 1_000_000, "5000+"),
            ):
                if lo <= ql < hi:
                    qlen_bin_keep[lab] += 1
                    break
            per_month_keep[(r.get("time") or "")[:7]] += 1

    summary = {
        "n_in": n_in,
        "n_kept": n_keep,
        "n_dropped_framework": n_drop,
        "drop_share": round(n_drop / n_in, 4) if n_in else 0,
        "lang_kept": dict(lang_keep.most_common()),
        "qlen_bin_kept": dict(qlen_bin_keep.most_common()),
        "per_month_kept": dict(sorted(per_month_keep.items())),
    }
    OUT_SUM.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
