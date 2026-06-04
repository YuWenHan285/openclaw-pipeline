"""High-quality predicate for benchmark case selection.

Determines whether a query is self-contained and actionable enough to
serve as a benchmark item using only its own text -- no implicit prior
turn, no need to know who the user is talking to.

Rejected by the HQ predicate:
- continuation openers (reference earlier turns we don't have)
- pure meta commands (not a task, not a query)
- greeting-only
- short fragments (qlen < MIN_QLEN_HQ) without any intent signal
- huge dumps (qlen > MAX_QLEN_HQ) -- likely include private context
- queries that have no '?', no verb, and no path/file/code marker
"""
from __future__ import annotations

import re

MIN_QLEN_HQ = 30
MAX_QLEN_HQ = 2000

# Continuation openers -- reference earlier turns we don't have access to.
_CONTINUATION = re.compile(
    r"^(继续|接着|然后|再来|再给|再说|再试|再帮|再写|再做|再生成|再产出|"
    r"上面|刚才|刚刚|刚说|你刚|对了|还有|另外|顺便|"
    r"无\s*再|算了|忽略|不\s*[，。]|没事|"
    r"continue\b|also\b|and\s+also\b|btw\b|by\s+the\s+way\b)",
    re.I,
)

# Pure meta / model switch -- not a task.
_META_ONLY = re.compile(
    r"^\s*(切换到|换成|换个|换一个|改用|use|switch\s+to)\s*\S{1,40}\s*[。.?？!！]?\s*$",
    re.I,
)

# Greeting-only (with at most a few stray punctuation / words).
_GREETING_ONLY = re.compile(
    r"^\s*(你好|您好|嗨|hi|hello|hey|早(上好)?|晚(上好)?|wake\s+up)"
    r"[\W\s]{0,5}\s*$",
    re.I,
)

# Anaphoric reference without local antecedent.
_ANAPHORA = re.compile(
    r"^\s*(那个|这个|上面那|刚才那|你说的那|前面)\S{0,20}\s*[。.?？!！]?\s*$",
)

# Intent signals -- must have AT LEAST ONE of:
# - a question mark (full-width or ASCII)
# - a path / file extension / URL
# - a backtick code marker
# - a verb that signals action
_PATH_MARK = re.compile(r"[/\\][\w.\-]+|\.\w{1,5}\b|https?://|`[^`]+`|```|<\w+>")
_INTENT_VERB = re.compile(
    r"(帮|请|让|麻烦|希望|想|需要|可以|能否|是否|怎么|如何|为什么|"
    r"写|生成|创建|新建|做个|搭建|设计|实现|"
    r"修|改|改成|修复|调整|优化|重构|重写|"
    r"查|搜|搜索|查询|查找|查看|看看|找|分析|排查|检查|审查|"
    r"解释|说明|介绍|总结|理解|读|阅读|"
    r"翻译|润色|改写|"
    r"安装|升级|部署|配置|启动|运行|执行|跑|"
    r"下载|上传|导出|导入|"
    r"\bwrite\b|\bcreate\b|\bbuild\b|\bgenerate\b|\bmake\b|"
    r"\bfix\b|\bedit\b|\bupdate\b|\brefactor\b|\bdebug\b|"
    r"\bfind\b|\bsearch\b|\bcheck\b|\banalyze\b|\binspect\b|\bexplain\b|"
    r"\bsummari[sz]e\b|\bunderstand\b|\bread\b|\btranslate\b|"
    r"\binstall\b|\bdeploy\b|\bconfigure\b|\bsetup\b|\brun\b|\bexecute\b)",
    re.I,
)


def hq_ok(q: str) -> tuple[bool, str]:
    """High-quality predicate. Return (ok, drop_reason if not ok)."""
    n = len(q)
    if n < MIN_QLEN_HQ:
        return False, "too_short"
    if n > MAX_QLEN_HQ:
        return False, "too_long"
    head = q.lstrip()[:60]
    if _CONTINUATION.match(head):
        return False, "continuation_opener"
    if _ANAPHORA.match(head):
        return False, "anaphora_only"
    if _META_ONLY.match(q.strip()):
        return False, "meta_only"
    if _GREETING_ONLY.match(q.strip()):
        return False, "greeting_only"
    # require at least one intent signal somewhere in the first 500 chars
    head_long = q[:500]
    has_q = ("?" in head_long) or ("？" in head_long)
    if not (has_q or _PATH_MARK.search(head_long) or _INTENT_VERB.search(head_long)):
        return False, "no_intent_signal"
    return True, "ok"
