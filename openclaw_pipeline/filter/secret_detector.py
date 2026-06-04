"""Secret and low-value query detector for benchmark sampling.

Keeps credentials and integration setup prompts out of the benchmark.
The benchmark should measure task execution quality, not secret handling
or private account onboarding.
"""
from __future__ import annotations

import re

# Patterns that hint at credentials or secrets in the query text.
_SECRET_HINTS = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|secret[_-]?key|bearer\s+[a-z0-9._-]+|"
    r"password|passwd|我的token|token是|discord.*token|线上.*key|密钥|cookie|"
    r"\buser[_-]?id\b)"
)

# Discord bot token pattern (3-segment base64-ish string).
_DISCORD_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}\b")

# Exact low-value queries that are too trivial or non-actionable.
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

# Pattern-based low-value queries.
_LOW_VALUE_PATTERNS = (
    re.compile(r"^(你有哪些\s*skill|你有哪些技能|有哪些技能)\??$", re.I),
    re.compile(r"^有没有.*(skill|技能)\??$", re.I),
)

# Framework/benchmark leak hints -- these are internal test harness
# artifacts, not organic user queries.
_FRAMEWORK_LEAK_HINTS = re.compile(
    r"(/tmp/oc-bench|oc-bench-|clawsbenchv2|模拟邮箱环境|"
    r"任务主题：\**查询 GitHub 仓库 Star 数\**|"
    r"^#\s*Role:|^##\s*Profile:|##\s*Workflow:|##\s*参考内容：|##\s*Constrains:|"
    r"^ACP doctor:|agent errorCode=|tool call:|configuredBackend:)",
    re.I,
)


def _norm_for_dedupe(q: str) -> str:
    """Normalise query for deduplication."""
    return " ".join(q.split()).lower()


def is_sampleworthy(q: str) -> tuple[bool, str]:
    """Check if a query is worth sampling for the benchmark.

    Returns (ok, reason). If ok is False, reason explains why.
    """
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
