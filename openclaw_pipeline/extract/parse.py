"""Parse one OpenClaw raw log line.

Each line in `*.raw.jsonl.gz` is an outer JSON object whose `msg` field
is itself a JSON string carrying the actual call payload. The inner
payload's `model_params` / `params` / `original_params` / `messages`
fields can themselves be JSON strings (a third layer). This module
unwraps all three layers consistently so downstream code never has to
worry about whether something is a str or a dict.
"""
from __future__ import annotations

import json
from typing import Any

# Inner fields that are sometimes carried as stringified JSON. We unwrap
# each one when present so downstream code sees uniform types.
_NESTED_JSON_FIELDS = (
    "model_params",
    "params",
    "original_params",
    "messages",
    "tools",
    "prompt_template_params",
)


def _maybe_load(v: Any) -> Any:
    if isinstance(v, str) and v and v[0] in "{[":
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


def parse_record(line: str | bytes) -> dict[str, Any]:
    """Decode one raw.jsonl.gz line into a flat dict.

    Returns a dict whose keys come from the unwrapped inner JSON, plus
    an `_outer` namespace that retains the original outer fields (minus
    `msg` itself) for traceability.
    """
    outer = json.loads(line)
    msg = outer.get("msg")
    if isinstance(msg, str):
        try:
            inner = json.loads(msg)
        except json.JSONDecodeError:
            inner = {"_msg_raw": msg}
    elif isinstance(msg, dict):
        inner = msg
    else:
        inner = {}

    if isinstance(inner, dict):
        for key in _NESTED_JSON_FIELDS:
            if key in inner:
                inner[key] = _maybe_load(inner[key])

    return {"_outer": {k: v for k, v in outer.items() if k != "msg"}, **inner}
