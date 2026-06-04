"""LLM-driven verifier builder.

For each benchmark case, produce on disk:

    data/verifiers/<case_id>/
        seed/                  optional: workspace files to put in place
        verify.py              python module exposing `verify(ctx) -> VerifierResult`
        meta.json              tier, subclass, seed source, LLM model used, ...

Build phases:
  1. seed_for_tier(case)        -> (list of (path, content), source_tag)
  2. generate_verifier(case, seed) -> python source
  3. validate(verifier_src, seed)  -> syntax + dry-run check, returns ok+diagnostics

Anything that fails validation is still written (with `validate.ok = false`
in meta.json) so a human can inspect later.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import textwrap
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openclaw_pipeline.eval import ChatClient
from openclaw_pipeline.verifiers.runtime import VerifierContext, VerifierResult

# --- Tier seed extraction --------------------------------------------------

_CODE_FENCE = re.compile(
    r"```(?P<lang>[A-Za-z0-9+_-]*)\s*\n(?P<body>.*?)\n```",
    re.S,
)
# Crude "path mentioned near a fence" -- we look at the 200 chars before each
# fence and pick the first absolute path found.
_NEAR_FENCE_PATH = re.compile(
    r"(/(?:Users|home|mnt|opt|tmp|var|workspace|data)/[A-Za-z0-9._\-]+"
    r"(?:/[A-Za-z0-9._\-]+)+|"
    r"[A-Za-z]:[\\/][A-Za-z0-9._\\/\- ]+)"
)
# Heuristic: extension -> seed filename if no path mentioned
_LANG_TO_EXT = {
    "python": "py", "py": "py",
    "javascript": "js", "js": "js", "jsx": "jsx", "ts": "ts",
    "tsx": "tsx", "typescript": "ts",
    "html": "html", "css": "css",
    "json": "json", "yaml": "yml", "yml": "yml", "toml": "toml",
    "bash": "sh", "sh": "sh", "shell": "sh",
    "java": "java", "kotlin": "kt", "kt": "kt",
    "go": "go", "rust": "rs", "rs": "rs",
    "c": "c", "cpp": "cpp", "h": "h",
    "swift": "swift", "rb": "rb", "ruby": "rb",
    "sql": "sql", "md": "md", "markdown": "md",
    "diff": "patch", "patch": "patch",
    "xml": "xml",
}


@dataclass
class SeedFile:
    relpath: str       # path inside sandbox (no leading slash)
    content: str
    source: str        # "paste" | "synth" | "manual"


@dataclass
class SeedPlan:
    files: list[SeedFile] = field(default_factory=list)
    notes: str = ""


def _basename_from_path(p: str) -> str:
    p = p.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    name = name.strip("`*\"' ()[]{}")
    return name


def extract_t2_seed(task_text: str) -> SeedPlan:
    """T2 seed: pull pasted code/log blocks out of the user query and put
    them on disk as the seed workspace state."""
    plan = SeedPlan()
    fences = list(_CODE_FENCE.finditer(task_text))
    if not fences:
        return plan

    seen_names: dict[str, int] = {}
    for i, m in enumerate(fences, 1):
        lang = (m.group("lang") or "").lower()
        body = m.group("body")
        if not body or len(body.strip()) < 8:
            continue
        # Look 200 chars before for a filename
        before = task_text[max(0, m.start() - 200):m.start()]
        path_m = _NEAR_FENCE_PATH.search(before)
        if path_m:
            relpath = _basename_from_path(path_m.group(0))
        else:
            ext = _LANG_TO_EXT.get(lang, "txt")
            relpath = f"seed_{i}.{ext}"
        # Avoid duplicate names
        key = relpath.lower()
        seen_names[key] = seen_names.get(key, 0) + 1
        if seen_names[key] > 1:
            stem, _, ext = relpath.rpartition(".")
            relpath = f"{stem}_{seen_names[key]}.{ext}" if stem else f"{relpath}_{seen_names[key]}"
        plan.files.append(SeedFile(relpath=relpath, content=body, source="paste"))
    plan.notes = f"extracted {len(plan.files)} paste block(s) from task text"
    return plan


# --- LLM verifier generation -----------------------------------------------

SYSTEM_PROMPT = (
    "You write deterministic verifier scripts for an agent benchmark. "
    "You output ONLY a Python module -- no markdown fences, no commentary."
)


_VERIFY_INSTRUCTION = """\
You will write a function `verify(ctx)` that checks whether an agent has
completed a task correctly.

CASE CONTEXT
============
subclass: <<SUBCLASS>>
tier: <<TIER>>
task_tags: <<TASK_TAGS>>

Task the agent was given (Chinese or English; treat literally):
\"\"\"<<TASK>>\"\"\"

Workspace files seeded BEFORE the agent runs (relative paths, content shown
truncated). The agent may modify these or create new files in the same
workspace dir. If the list is empty, the workspace started empty.
<<SEED_LISTING>>

Hint signals from preprocessor: <<SIGNALS>>

REQUIRED OUTPUT
===============
Generate a Python module body that:

1. Imports only from the project ('from openclaw_pipeline.verifiers import Check,
   VerifierContext, VerifierResult'). Do not import third-party packages
   beyond stdlib (re, json, pathlib, subprocess are OK; no network).

2. Defines exactly one function:
       def verify(ctx: VerifierContext) -> VerifierResult:

3. The function inspects ctx.workspace (a Path with the agent's final
   files), ctx.stdout (the agent's final assistant text), and at most one
   side effect (a subprocess.run with timeout <= 10s if the task explicitly
   asks to run something).

4. Returns 1 to 5 named Check entries inside VerifierResult.checks, with
   ok=True only when the task is structurally satisfied. Aesthetic
   ("looks modern") or judgement ("is well-written") properties MUST be
   ignored -- check structural things only (file exists, key substring,
   exit code, schema valid, exact count, content matches a regex).

5. Be conservative. If the task is too underspecified to check
   deterministically, generate one Check with ok=False and detail
   explaining what is missing -- never return ok=True by default.

6. The function MUST tolerate ctx.workspace being empty and ctx.stdout
   being empty without raising. Catch exceptions inside and surface them
   as a failing Check with detail.

EXAMPLE for a "create file with content hello":

from openclaw_pipeline.verifiers import Check, VerifierContext, VerifierResult

def verify(ctx):
    target = ctx.workspace / "hello.txt"
    checks = []
    checks.append(Check("file_exists", target.exists(),
                        detail=str(target)))
    try:
        content = target.read_text(encoding="utf-8", errors="replace").strip()
    except Exception as e:
        content = ""
        checks.append(Check("read_ok", False, detail=str(e)))
    checks.append(Check("content_matches", content == "hello",
                        detail=f"got {content!r}"))
    return VerifierResult(ok=all(c.ok for c in checks), checks=checks)

OUTPUT NOW (Python module body only, no fences):
"""


def _format_seed_listing(seed: SeedPlan) -> str:
    if not seed.files:
        return "(empty workspace)"
    lines = []
    for f in seed.files[:10]:
        preview = f.content[:300]
        if len(f.content) > 300:
            preview += f"\n... [truncated, total {len(f.content)} chars]"
        lines.append(f"- {f.relpath} (source={f.source}, {len(f.content)} chars):")
        for ln in preview.splitlines()[:8]:
            lines.append(f"    {ln}")
    if len(seed.files) > 10:
        lines.append(f"- ... and {len(seed.files) - 10} more files")
    return "\n".join(lines)


def build_verifier_prompt(case: dict, seed: SeedPlan) -> str:
    # Plain string replace -- using .format would barf on the Python example
    # that contains its own {placeholder} syntax.
    out = _VERIFY_INSTRUCTION
    for token, value in (
        ("<<SUBCLASS>>", case.get("subclass", "?")),
        ("<<TIER>>", case.get("tier", "?")),
        ("<<TASK_TAGS>>", ",".join(case.get("task_tags") or [])),
        ("<<TASK>>", (case.get("task") or "")[:3500]),
        ("<<SEED_LISTING>>", _format_seed_listing(seed)),
        ("<<SIGNALS>>", ",".join(case.get("tier_signals") or [])),
    ):
        out = out.replace(token, value)
    return out


def _strip_fences(text: str) -> str:
    """LLM sometimes wraps the python module in ``` despite instructions."""
    text = text.strip()
    m = re.match(r"^```(?:python|py)?\s*\n(.*?)\n```\s*$", text, re.S | re.I)
    if m:
        return m.group(1).strip()
    return text


def generate_verifier(
    case: dict,
    seed: SeedPlan,
    *,
    client: ChatClient,
    model_id: str,
    max_tokens: int = 4000,
    max_retries: int = 1,
) -> tuple[str, str]:
    """Returns (cleaned_source, raw_response)."""
    user = build_verifier_prompt(case, seed)
    last_raw = ""
    last_err = ""
    for attempt in range(max_retries + 1):
        try:
            resp = client.chat(
                model=model_id,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
                max_tokens=max_tokens,
                temperature=0.0,
            )
        except Exception as e:
            last_err = str(e)[:300]
            continue
        choices = resp.get("choices") or []
        raw = (choices[0].get("message") or {}).get("content") if choices else ""
        last_raw = raw or ""
        if last_raw.strip():
            return _strip_fences(last_raw), last_raw
        # Empty content (reasoning model ran out of budget) -- retry.
    if last_err:
        # Surface upstream error so caller can record it
        raise RuntimeError(last_err)
    return _strip_fences(last_raw), last_raw


# --- Validation -----------------------------------------------------------


@dataclass
class ValidationReport:
    ok: bool
    syntax_ok: bool = False
    has_verify: bool = False
    smoke_no_crash: bool = False
    diagnostics: list[str] = field(default_factory=list)


_VERIFIER_REQUIRED_IMPORT = "openclaw_pipeline.verifiers"


def validate_verifier(source: str, sandbox_root: Path) -> ValidationReport:
    """Static + runtime smoke. Does NOT trust the source's claims of pass."""
    report = ValidationReport(ok=False)

    # 1) AST parse + has `def verify`
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        report.diagnostics.append(f"syntax_error: {e}")
        return report
    report.syntax_ok = True

    has_verify = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "verify":
            has_verify = True
            break
    report.has_verify = has_verify
    if not has_verify:
        report.diagnostics.append("missing_def_verify")
        return report

    if _VERIFIER_REQUIRED_IMPORT not in source:
        report.diagnostics.append("missing_openclaw_pipeline_verifiers_import")

    # 2) Smoke import + call with an empty context. We do not assert any
    # particular result -- we just want to know it doesn't crash.
    mod_path = sandbox_root / "verify.py"
    mod_path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("verifier_under_test", mod_path)
    if spec is None or spec.loader is None:
        report.diagnostics.append("spec_load_failed")
        return report
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:
        report.diagnostics.append(f"import_error: {e}")
        return report

    fn = getattr(mod, "verify", None)
    if fn is None:
        report.diagnostics.append("verify_not_callable_after_import")
        return report

    # 3) Run on empty context
    try:
        ctx = VerifierContext(workspace=sandbox_root, stdout="", exit_code=0)
        res = fn(ctx)
        if not isinstance(res, VerifierResult):
            report.diagnostics.append(
                f"wrong_return_type: {type(res).__name__}"
            )
        else:
            report.smoke_no_crash = True
    except Exception:
        report.diagnostics.append(
            "runtime_error_on_empty_ctx: " + traceback.format_exc(limit=3)
        )
        return report

    report.ok = report.syntax_ok and report.has_verify and report.smoke_no_crash
    return report
