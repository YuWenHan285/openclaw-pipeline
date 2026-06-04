"""Build final benchmark = base cases with rewrites applied where rewrite OK.
Untouched cases (those where rewrite failed or was not attempted) are kept
verbatim from the base version.

Reads:
  data/bench/cases/<cid>/...           (source for all cases)
  data/bench/cases.jsonl               (master case list)
  data/bench/rewritten_cases/<cid>/... (overrides for harden/realign OK)
  data/bench/rewrite_log.jsonl         (per-case outcome)

Writes:
  data/bench_final/cases/<cid>/{task.md, rubric.md, verify.py, seed/, meta.json}
  data/bench_final/cases.jsonl
  data/bench_final/manifest.jsonl
  data/bench_final/build_report.md
"""
from __future__ import annotations

import collections
import json
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

REPO = pathlib.Path(__file__).resolve().parents[1]
BASE_DIR = REPO / "data/bench/cases"
BASE_CASES_JSONL = REPO / "data/bench/cases.jsonl"
REWRITTEN_CASES = REPO / "data/bench/rewritten_cases"
REWRITE_LOG = REPO / "data/bench/rewrite_log.jsonl"
DST = REPO / "data/bench_final"


def has_full(d: pathlib.Path) -> bool:
    return all((d / f).is_file() for f in ("task.md", "rubric.md", "verify.py"))


def copy_case(src: pathlib.Path, dst: pathlib.Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("task.md", "rubric.md", "verify.py", "meta.json"):
        if (src / name).is_file():
            shutil.copy2(src / name, dst / name)
    src_seed = src / "seed"
    if src_seed.is_dir():
        shutil.copytree(src_seed, dst / "seed")
    else:
        (dst / "seed").mkdir(exist_ok=True)


def main() -> int:
    DST.mkdir(parents=True, exist_ok=True)
    cases_dst = DST / "cases"
    cases_dst.mkdir(exist_ok=True)

    # All base case ids in order
    base_cases: list[dict] = []
    if BASE_CASES_JSONL.is_file():
        with BASE_CASES_JSONL.open() as fh:
            for line in fh:
                base_cases.append(json.loads(line))

    # Last rewrite outcome per cid
    rewrite_outcome: dict[str, dict] = {}
    if REWRITE_LOG.is_file():
        with REWRITE_LOG.open() as fh:
            for line in fh:
                r = json.loads(line)
                rewrite_outcome[r["case_id"]] = r

    # Build cases
    sources = collections.Counter()
    manifest_rows = []
    cases_rows = []
    for r in base_cases:
        cid = r["case_id"]
        rewritten_src = REWRITTEN_CASES / cid
        rewrite_state = rewrite_outcome.get(cid, {})
        if has_full(rewritten_src) and rewrite_state.get("tag") == "OK":
            copy_case(rewritten_src, cases_dst / cid)
            source_tag = f"rewrite_{rewrite_state.get('mode', '?')}"
        else:
            copy_case(BASE_DIR / cid, cases_dst / cid)
            source_tag = r.get("source", "base_kept")
            if rewrite_state.get("tag") and rewrite_state.get("tag") != "OK":
                source_tag = f"base_kept_rewrite_{rewrite_state['tag'].lower()}"
        sources[source_tag] += 1
        manifest_rows.append({"case_id": cid, "source": source_tag})

        # Refresh task from the (possibly new) task.md
        task_path = cases_dst / cid / "task.md"
        new_task = task_path.read_text(encoding="utf-8") if task_path.is_file() else ""
        cases_rows.append({
            **{k: r.get(k) for k in ("case_id", "lang", "subclass", "tier", "stratum", "task_tags")},
            "source": source_tag,
            "task": new_task,
            "benchmark": "realclawbench",
        })

    with (DST / "cases.jsonl").open("w") as fh:
        for r in cases_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (DST / "manifest.jsonl").open("w") as fh:
        for r in manifest_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # report
    lines = [
        "# realclawbench final — build report",
        "",
        f"- total cases: **{len(manifest_rows)}**",
        "",
        "## by source",
        "",
    ]
    for src, n in sources.most_common():
        lines.append(f"- {src}: {n}")
    (DST / "build_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"built {len(manifest_rows)} cases")
    for src, n in sources.most_common():
        print(f"  {src}: {n}")
    print(f"-> {DST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
