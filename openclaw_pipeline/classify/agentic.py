"""Heuristics for separating OpenClaw-agent tasks from plain LLM QA.

The benchmark's target is OpenClaw as an agent system, not just an LLM
answering questions. This module labels user intents that require the
OpenClaw runtime: files, tools, skills, browser/search, shell commands,
workspace inspection, or producing concrete artifacts.

The classifier is intentionally conservative and transparent. It should
be easy to audit and tune from sampled false positives/negatives.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskRoute:
    kind: str  # "agentic" or "llm_only"
    tags: tuple[str, ...]
    reason: str


_CONCEPTUAL_QA = re.compile(
    r"(是否支持|支持.*吗|能否|可不可以|可以吗|是什么|为什么|原理|区别|怎么理解|"
    r"\bsupports?\b|\bwhat is\b|\bwhy\b|\bexplain\b)",
    re.I,
)

_LLM_ONLY_PREFIX = re.compile(
    r"^(?:请|帮我)?(?:翻译(?:为|成)?|润色|改写|解释|总结|摘要|概括|"
    r"translate|proofread|summari[sz]e|explain)",
    re.I,
)

_ACTION_VERBS = re.compile(
    r"(帮我|请你|麻烦|给我|替我|用|调用|查|搜索|查询|看看|分析|排查|修复|"
    r"安装|升级|创建|生成|制作|下载|运行|执行|改|改成|更新|整理|统计|导出|"
    r"\bsearch\b|\bfind\b|\binspect\b|\brun\b|\bfix\b|\bcreate\b|\bgenerate\b|\binstall\b)",
    re.I,
)

_TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "file_or_workspace",
        re.compile(
            r"(下载目录|文件夹|目录|工作区|代码库|仓库|项目里|本地|路径|日志|"
            r"\.(csv|xlsx?|jsonl?|ya?ml|toml|ini|env|md|py|ts|tsx|js|go|rs|java)\b|"
            r"\bfile\b|\bfolder\b|\bdirectory\b|\brepo\b|\bworkspace\b|\blog\b)",
            re.I,
        ),
    ),
    (
        "tool_or_skill",
        re.compile(
            r"(技能|skill|工具|tool|调用|pc-performance-master|secure-skills|"
            r"MiniMax海螺|漫画下载|小红书写作)",
            re.I,
        ),
    ),
    (
        "browser_or_search",
        re.compile(
            r"(搜索|搜一下|查一下|查询|浏览器|网页|网站|小红书|bilibili|github|"
            r"\bsearch\b|\bbrowse\b|\bweb\b|\bsite\b)",
            re.I,
        ),
    ),
    (
        "shell_or_runtime",
        re.compile(
            r"(命令|终端|shell|运行|执行|安装|升级|部署|启动|报错|修复|redis|docker|git|"
            r"curl|timeout|traceback|exception|"
            r"\bcommand\b|\bterminal\b|\bshell\b|\brun\b|\binstall\b|\bdeploy\b|\bdebug\b)",
            re.I,
        ),
    ),
    (
        "artifact",
        re.compile(
            r"(PPT|幻灯片|页面|网站|网页|报告|文档|表格|图表|视频|图片|海报|"
            r"\bpresentation\b|\bslides?\b|\bwebsite\b|\breport\b|\bdocument\b|\bvideo\b)",
            re.I,
        ),
    ),
    (
        "automation_or_integration",
        re.compile(
            r"(回调|接口|同步|自动化|助手没反应|消息.*不响应|任务.*怎么样|"
            r"\bapi\b|\bcallback\b|\bautomation\b|\bintegration\b|\bsync\b)",
            re.I,
        ),
    ),
)


def classify_task(text: str, *, n_tools_defined: int = 0) -> TaskRoute:
    """Classify a query as OpenClaw-agent work or LLM-only work.

    `n_tools_defined` is a weak signal only. Many OpenClaw sessions have
    tools available even when the user asks a plain knowledge question,
    so it cannot by itself make a task agentic.
    """
    q = " ".join((text or "").split())
    if not q:
        return TaskRoute("llm_only", (), "empty")

    tags = tuple(tag for tag, pat in _TAG_PATTERNS if pat.search(q))
    has_action = bool(_ACTION_VERBS.search(q))
    conceptual = bool(_CONCEPTUAL_QA.search(q))
    tag_set = set(tags)

    if _LLM_ONLY_PREFIX.search(q) and not {"browser_or_search", "shell_or_runtime"} & tag_set:
        return TaskRoute("llm_only", tags, "language_transform_task")

    # Conceptual support/definition questions are LLM-only unless the
    # user explicitly asks to inspect/search/run something.
    if conceptual and not has_action:
        return TaskRoute("llm_only", tags, "conceptual_question")

    runtime_tags = {
        "file_or_workspace",
        "tool_or_skill",
        "browser_or_search",
        "shell_or_runtime",
        "automation_or_integration",
    }
    if tag_set & runtime_tags and (has_action or "tool_or_skill" in tag_set):
        return TaskRoute("agentic", tags, "actionable_runtime_task")

    if tag_set & {"file_or_workspace", "shell_or_runtime", "automation_or_integration"} and not conceptual:
        return TaskRoute("agentic", tags, "runtime_context_task")

    if tags and n_tools_defined > 0 and not conceptual:
        return TaskRoute("agentic", tags, "tool_context_with_runtime_signal")

    return TaskRoute("llm_only", tags, "no_runtime_requirement")
