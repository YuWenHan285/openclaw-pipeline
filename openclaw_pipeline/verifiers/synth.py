"""T3 (needs_synth) -- LLM-generated seed files for cases referencing
user-private workspaces.

We feed the LLM the task text and any path/project signals from the tier
classifier, and ask it to invent the minimum file set the agent would
need to plausibly run. The output is a JSON dict:

    [
      {"relpath": "users/foo/proj/main.py", "content": "..."},
      ...
    ]

These get placed into the sandbox at the same shape that `path_remap`
already maps the agent's queries onto (i.e. /Users/foo/proj/... in the
prompt -> $WORKSPACE/sandbox/foo/proj/main.py on disk).

We deliberately do NOT ask the LLM to also write the verifier -- that is
generate_verifier's job, in a separate call, after the seed files are on
disk. Splitting keeps each LLM step shorter and cheaper.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from openclaw_pipeline.eval import ChatClient
from .builder import SeedFile, SeedPlan

SYSTEM_PROMPT = (
    "You materialise a small synthetic workspace for an agent benchmark. "
    "You output ONLY one JSON array -- no markdown fences, no commentary."
)

USER_TEMPLATE = """\
A benchmark task references files on a user's private machine that we cannot
see. Synthesize the SMALLEST plausible workspace the agent would need.

TASK
====
\"\"\"<<TASK>>\"\"\"

REFERENCED PATHS (from the task; pick the most relevant 1-4):
<<PATHS>>

REQUIREMENTS
============
- Output a JSON array, each element shaped {"relpath": "...", "content": "..."}.
- relpath is RELATIVE (no leading "/"), strip drive letters and home prefixes.
  Example: "/Users/alex/Repo/main.py" -> "alex/Repo/main.py".
  Example: "D:\\proj\\foo.py" -> "proj/foo.py".
- Each file should be 5-80 lines, realistic enough that the agent could
  actually grep / read / edit it for the requested task.
- Do NOT generate massive boilerplate. 1 file is fine if 1 file is enough.
- Limit total payload to ~6000 chars across all files.
- Use the LANGUAGE / file extension hinted by the task itself.
- If the task references no concrete file (just "this repo"), emit ONE
  README.md describing the synthetic repo plus 1-2 plausible source files.

OUTPUT JSON ARRAY NOW:
"""


_PATH_RE = re.compile(
    r"(/(?:Users|home|mnt|opt|tmp|var|workspace|data)/[A-Za-z0-9._\-]+"
    r"(?:/[A-Za-z0-9._\-]+)+|"
    r"[A-Za-z]:[\\/][A-Za-z0-9._\\/\- ]+)"
)


def _normalise_relpath(p: str) -> str:
    """Strip leading slashes, drive letters, sandbox prefix words."""
    p = p.replace("\\", "/").strip()
    # Strip windows drive letter like 'd:/'
    p = re.sub(r"^[A-Za-z]:/", "", p)
    # Strip leading slash
    while p.startswith("/"):
        p = p[1:]
    # Strip common host-side prefixes
    for prefix in ("Users/", "home/", "mnt/", "opt/", "var/", "workspace/", "data/"):
        if p.startswith(prefix):
            p = p[len(prefix):]
            break
    p = p.strip("/")
    return p or "synth.txt"


def synth_t3_seed(
    case: dict,
    *,
    client: ChatClient,
    model_id: str,
    # Reasoning models: leave headroom for CoT before the JSON array.
    max_tokens: int = 5000,
) -> SeedPlan:
    referenced = case.get("tier_referenced_paths") or []
    if not referenced:
        # fall back to scanning the task text for paths
        referenced = list(set(_PATH_RE.findall(case.get("task") or "")))[:4]

    paths_listing = "\n".join(f"  - {p}" for p in referenced[:8]) or "  (none - no concrete paths in task)"
    user = USER_TEMPLATE.replace("<<TASK>>", (case.get("task") or "")[:3500]) \
                         .replace("<<PATHS>>", paths_listing)
    resp = client.chat(
        model=model_id,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.0,
    )
    choices = resp.get("choices") or []
    raw = (choices[0].get("message") or {}).get("content", "") if choices else ""

    # Try strict parse first; LLM may still wrap in ```.
    text = raw.strip()
    m = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", text, re.S | re.I)
    if m:
        text = m.group(1).strip()
    arr = None
    try:
        arr = json.loads(text)
    except json.JSONDecodeError:
        # Fallback: extract first [...] block
        i = text.find("[")
        j = text.rfind("]")
        if i >= 0 and j > i:
            try:
                arr = json.loads(text[i:j + 1])
            except json.JSONDecodeError:
                arr = None

    plan = SeedPlan(notes="t3_synth")
    if not isinstance(arr, list):
        plan.notes += " (parse_failed)"
        return plan

    total = 0
    for entry in arr[:8]:
        if not isinstance(entry, dict):
            continue
        rel = _normalise_relpath(str(entry.get("relpath") or "synth.txt"))
        body = str(entry.get("content") or "")
        if not body:
            continue
        # Cap individual file
        if len(body) > 4000:
            body = body[:4000]
        total += len(body)
        if total > 8000:
            break
        plan.files.append(SeedFile(relpath=rel, content=body, source="synth"))
    return plan
