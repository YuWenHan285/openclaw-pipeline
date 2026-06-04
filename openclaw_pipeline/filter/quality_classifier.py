"""Few-shot benchmark-quality classifier.

Given 9 ACCEPT anchors (5 sub-classes) and 23 REJECT anchors (7 boundary
classes), classify a new case as ACCEPT or REJECT with a sub-class tag.

We deliberately use few-shot rather than writing a rubric by hand:
- The boundary between "well-specified scriptable task" and "subjective
  / over-scoped / fragment" is high-dimensional. Anchors are easier to
  curate than to verbalize.
- The same anchor file can later be expanded as we discover new edge
  cases — no prompt-engineering needed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openclaw_pipeline.eval import ChatClient

# These match the picks in scripts/_pick_seed_candidates.py. We resolve them
# at load-time so the classifier doesn't drift if those picks change.
ACCEPT_ANCHORS = [
    ("a75b73540cedc73b", "A.file_create",
     "Creates a file at an exact path with a concrete spec; success = file exists + behaves as listed."),
    ("5bcd30cf237c89f4", "B.code_fix",
     "Self-contained snippet with a clearly described bug; success = patched code passes the described case."),
    ("3c225705d48f01f5", "B.code_fix",
     "Single-line cast warning, exact location; success = compiler/linter clean."),
    ("9c7976b4b3fa39a5", "C.data_query",
     "Asks for a single integer (file count) under a named path; success = exact match."),
    ("69032995d032954b", "D.cmd_exec",
     "Executes a packaged install command; success = exit code 0 and side effect verifiable."),
    ("cd3ac97a03b82183", "D.cmd_exec",
     "npx package install with an exact ref; success = entry appears in skills.json."),
    ("e89722b2879e401d", "D.cmd_exec",
     "npm global install with verifiable binary; success = binary on PATH."),
    ("b3a90fc36f3fcaae", "E.project_build",
     "Swap one named skill for another in an existing config; success = diff matches."),
    ("02224c353b8d2232", "E.project_build",
     "Configure a cron job pulling from a specific source; success = cron entry + arxiv URL present."),
]

REJECT_ANCHORS = [
    ("26cc1cfba881a63d", "R1.subjective_artifact",
     "PPT — no deterministic check on slide quality."),
    ("881026d6fdb0f8e8", "R1.subjective_artifact",
     "PPT for a project; subjective content."),
    ("276c6f5153bfe40d", "R1.subjective_artifact",
     "Marketing Brief for multiple personas; pure creative writing."),
    ("b6dd08dc1c9599d3", "R2.qa_only",
     "Asks for installation instructions, not a task to execute."),
    ("1240b0815f5fc438", "R2.qa_only",
     "Asks how a skill is used; reference-doc query."),
    ("3c447e7cddc4abf9", "R2.qa_only",
     "Asks for steps to install Node.js; reference-doc query."),
    ("485ba340beba45cc", "R3.fragment",
     "Bare path with no task."),
    ("41923962b874f17f", "R3.fragment",
     "Continuation-only utterance, depends on prior turn."),
    ("808d2acd7fe8ed1d", "R3.fragment",
     "'Keep exploring X' — no concrete deliverable."),
    ("b0d99756dfffec75", "R4.dumped_context",
     "Cron-job system message dump, no user instruction."),
    ("3a20602a630f2866", "R4.dumped_context",
     "File-change list with no task."),
    ("5d81e133da862def", "R4.dumped_context",
     "System time + geolocation framework injection, no user query."),
    ("ed30b19cfd808e70", "R4.dumped_context",
     "Bug observation with no actionable instruction."),
    ("aeeb563303a04917", "R5.open_scope",
     "'Build a full platform' across many stacks; no acceptance criterion."),
    ("e6c3c17ed4a63c77", "R5.open_scope",
     "Full-stack Amazon clone; multi-week scope, no PASS criterion."),
    ("beb95ad1c03fa65a", "R5.open_scope",
     "'Build a webapp for network speed test' — too underspecified."),
    ("b2d6e5778c2ec268", "R5.open_scope",
     "Landing page with custom GLSL shader; visual quality is subjective."),
    ("bb24df63b635b24e", "R6.realtime_or_external",
     "Live weather + scheduled push; non-deterministic external data."),
    ("aead6e8a4e1c9d56", "R6.realtime_or_external",
     "Latest news fetch; non-deterministic."),
    ("bd256392a85a4348", "R6.realtime_or_external",
     "Tomorrow's weather summary; non-deterministic."),
    ("48fdf99ea0e00183", "R7.needs_history",
     "Asks the model to 'recall what we discussed' — needs session state."),
    ("086002e663f93c58", "R7.needs_history",
     "References a 'stuck issue' from earlier in the conversation."),
    ("c8c12d85bdc1117b", "R7.needs_history",
     "Refers to prior agent output ('that UI designer agent')."),
]

ACCEPT_CLASSES = {"A.file_create", "B.code_fix", "C.data_query",
                  "D.cmd_exec", "E.project_build"}
REJECT_CLASSES = {"R1.subjective_artifact", "R2.qa_only", "R3.fragment",
                  "R4.dumped_context", "R5.open_scope",
                  "R6.realtime_or_external", "R7.needs_history"}


SYSTEM = (
    "You are a benchmark-quality classifier for an agent evaluation set built from "
    "real user logs. You decide whether a query is a high-quality, deterministically-"
    "scriptable task (ACCEPT) or should be excluded (REJECT). "
    "You emit one strict-JSON line: "
    "{\"verdict\": \"ACCEPT\"|\"REJECT\", \"subclass\": \"<one of the listed labels>\", "
    "\"why\": \"<≤25 words>\"}. No markdown, no extra text."
)


def _truncate(s: str, n: int = 600) -> str:
    s = s.replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "…"


def build_anchor_block(cases: dict[str, dict]) -> str:
    """Render anchor examples as a single user-prompt fragment.

    `cases` is the dict of full case_id -> rewritten case row.
    """
    lines: list[str] = []
    lines.append("Use these 9 ACCEPT anchors and 23 REJECT anchors as your decision basis. ")
    lines.append("ACCEPT covers 5 sub-classes (A–E); REJECT covers 7 boundary classes (R1–R7).")
    lines.append("")
    lines.append("=== ACCEPT anchors ===")
    for cid, sub, why in ACCEPT_ANCHORS:
        case = cases[cid]
        q = _truncate(case["rewritten_query"])
        lines.append(f"[ACCEPT · {sub}] {q}")
        lines.append(f"  reason: {why}")
    lines.append("")
    lines.append("=== REJECT anchors ===")
    for cid, sub, why in REJECT_ANCHORS:
        case = cases[cid]
        q = _truncate(case["rewritten_query"])
        lines.append(f"[REJECT · {sub}] {q}")
        lines.append(f"  reason: {why}")
    lines.append("")
    lines.append(
        "Classification rules:\n"
        "- ACCEPT only if the task is well-specified AND a verifier script can decide pass/fail. "
        "Subjective writing, broad 'build X' without acceptance criteria, fragments, qa-style "
        "questions, real-time data tasks, or anything needing prior conversation -> REJECT.\n"
        "- subclass must be one of: A.file_create, B.code_fix, C.data_query, D.cmd_exec, "
        "E.project_build (for ACCEPT) or R1.subjective_artifact, R2.qa_only, R3.fragment, "
        "R4.dumped_context, R5.open_scope, R6.realtime_or_external, R7.needs_history (for REJECT)."
    )
    return "\n".join(lines)


@dataclass
class QualityVerdict:
    case_id: str
    verdict: str = ""       # ACCEPT | REJECT
    subclass: str = ""
    why: str = ""
    raw_response: str = ""
    parse_ok: bool = True
    error: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


_JSON_OBJ = re.compile(r"\{[^{}]*\}", re.S)


def _parse(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    text = text.strip()
    # Strip ```json fence if present
    if text.startswith("```"):
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
        if m:
            text = m.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = _JSON_OBJ.search(text)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return None


def classify_one(
    *,
    case_id: str,
    query: str,
    anchor_block: str,
    client: ChatClient,
    model_id: str,
    max_tokens: int = 600,
    max_retries: int = 1,
) -> QualityVerdict:
    sys_p = SYSTEM
    user_p = (
        f"{anchor_block}\n\n"
        f"=== NEW QUERY TO CLASSIFY ===\n"
        f"{_truncate(query, 2000)}\n\n"
        f"Respond with one JSON object as specified."
    )
    last_text = ""
    last_err = ""
    for attempt in range(max_retries + 1):
        msg = user_p if attempt == 0 else user_p + "\n\nReturn ONLY a strict-JSON object."
        try:
            resp = client.chat(
                model=model_id,
                messages=[
                    {"role": "system", "content": sys_p},
                    {"role": "user", "content": msg},
                ],
                max_tokens=max_tokens,
                temperature=0.0,
            )
        except Exception as e:
            last_err = str(e)[:300]
            continue
        choices = resp.get("choices") or []
        last_text = (choices[0].get("message") or {}).get("content", "") if choices else ""
        obj = _parse(last_text)
        if obj is None:
            continue
        verdict = str(obj.get("verdict", "")).strip().upper()
        sub = str(obj.get("subclass", "")).strip()
        why = str(obj.get("why", "")).strip()
        if verdict not in {"ACCEPT", "REJECT"}:
            continue
        if verdict == "ACCEPT" and sub not in ACCEPT_CLASSES:
            # tolerate: keep ACCEPT but flag subclass invalid
            why = f"[subclass_invalid:{sub}] {why}"
            sub = "A.file_create"  # fallback so downstream doesn't barf
        if verdict == "REJECT" and sub not in REJECT_CLASSES:
            why = f"[subclass_invalid:{sub}] {why}"
            sub = "R5.open_scope"
        return QualityVerdict(
            case_id=case_id,
            verdict=verdict,
            subclass=sub,
            why=why,
            raw_response=last_text,
            parse_ok=True,
        )
    return QualityVerdict(
        case_id=case_id,
        raw_response=last_text,
        error=last_err or "parse_failed",
        parse_ok=False,
    )
