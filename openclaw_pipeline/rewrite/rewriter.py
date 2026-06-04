"""Drive a single rewrite via the 360 gateway."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from openclaw_pipeline.eval import ChatClient
from .prompts import build_prompt

# Match a ```json ... ``` fenced block (greedy until closing fence).
_JSON_FENCE = re.compile(r"```json\s*(.+?)\s*```", re.S | re.I)


@dataclass
class RewriteRequest:
    text: str
    intensity: str = "light"  # "light" | "medium"
    lang: str = "zh"  # "zh" | "en"


@dataclass
class RewriteResult:
    rewritten: str
    rename_log: list[list[str]] = field(default_factory=list)
    param_log: list[list[str]] = field(default_factory=list)
    preserved_terms: list[str] = field(default_factory=list)
    notes: str = ""
    raw_response: str = ""
    parse_ok: bool = True


def _extract_json_block(text: str) -> str:
    m = _JSON_FENCE.search(text)
    if m:
        return m.group(1)
    # Fall back: assume the model returned bare JSON
    return text.strip()


def _try_parse(text: str) -> dict[str, Any] | None:
    block = _extract_json_block(text)
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        return None


# Reminder appended on retry when the first attempt failed to return valid JSON.
_RETRY_NUDGE_ZH = (
    "上一次回复不是合法的 JSON。请只输出 ```json 围起来的对象，不要任何额外文字。"
)
_RETRY_NUDGE_EN = (
    "Your previous reply was not valid JSON. Output ONLY the ```json fenced object, no other text."
)


def rewrite_one(
    req: RewriteRequest,
    *,
    client: ChatClient,
    rewriter_model: str = "anthropic/claude-opus-4.7",
    max_tokens: int = 2000,
    temperature: float = 0.3,
    max_retries: int = 2,
) -> RewriteResult:
    """Call the rewriter; retry once on parse failure with a nudge appended.

    Returns a result with ``parse_ok=False`` only if every attempt fails.
    """
    sys_p, user_p = build_prompt(req.text, intensity=req.intensity, lang=req.lang)
    nudge = _RETRY_NUDGE_ZH if req.lang == "zh" else _RETRY_NUDGE_EN

    last_text = ""
    for attempt in range(max_retries + 1):
        user_msg = user_p if attempt == 0 else user_p + "\n\n" + nudge
        resp = client.chat(
            model=rewriter_model,
            messages=[
                {"role": "system", "content": sys_p},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
        )
        choices = resp.get("choices") or []
        last_text = (choices[0].get("message") or {}).get("content", "") if choices else ""
        obj = _try_parse(last_text)
        if obj is not None and obj.get("rewritten"):
            return RewriteResult(
                rewritten=str(obj.get("rewritten", "")).strip(),
                rename_log=list(obj.get("rename_log") or []),
                param_log=list(obj.get("param_log") or []),
                preserved_terms=list(obj.get("preserved_terms") or []),
                notes=str(obj.get("notes", "")),
                raw_response=last_text,
                parse_ok=True,
            )
    return RewriteResult(rewritten="", raw_response=last_text, parse_ok=False)
