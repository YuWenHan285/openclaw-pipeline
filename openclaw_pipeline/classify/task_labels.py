"""Fine-grained task classification using a local LLM.

Contains the label taxonomy, system prompt, few-shot examples, and the
async classification function for labeling user queries into one of 12
task categories.

Originally designed for Qwen2.5-7B-Instruct with vLLM's guided_choice,
but the prompts work with any instruction-following model.
"""
from __future__ import annotations

from typing import Any

import httpx


LABELS: tuple[str, ...] = (
    "code_write",
    "code_edit_debug",
    "code_explain",
    "data_file_analysis",
    "shell_install_deploy",
    "content_generation",
    "translate_rewrite",
    "web_browse_search",
    "automation_integration",
    "concept_qa",
    "chitchat_meta",
    "other",
)

SYSTEM_PROMPT = """你是任务分类助手。给定一段「用户对 OpenClaw 代理的请求」，请只输出下列 12 个标签中的**一个**英文标签：

- code_write          写新代码/脚本/函数/组件/页面（从 0 到 1）
- code_edit_debug     修改/重构现有代码，或排错、分析报错、看 traceback、修 bug
- code_explain        理解、阅读、解释具体代码/项目结构/配置文件
- data_file_analysis  读/分析本地文件，CSV/Excel/log 统计、可视化、信息提取
- shell_install_deploy 跑命令、安装、升级、部署、git、docker、CI、环境配置
- content_generation  生成 PPT/网页/报告/文档/海报/视频/营销文案/小红书帖等可交付产物
- translate_rewrite   翻译/润色/改写/总结/摘要（语言转换为主）
- web_browse_search   打开浏览器、搜索、查网页、抓取页面
- automation_integration  定时任务/cron/自动化、IM（iMessage/飞书/钉钉/微信）、API 集成、回调、工作流编排
- concept_qa          概念性/知识性问答（什么是 X / 为什么 / 原理 / 区别）
- chitchat_meta       闲聊、打招呼、问助手能力/技能列表、切换模型、单字回复
- other               都不符合时兜底

规则：
1. 严格只输出上述某一个英文标签，不要解释、不要标点、不要换行。
2. 如果同时涉及多类，按「主要目的」选一个：用户最终想得到什么。
3. 用户提供的是命令/报错/路径/代码片段也都正常分类。"""

FEW_SHOTS: tuple[tuple[str, str], ...] = (
    ("帮我写一个 Python 脚本，遍历目录下所有 csv 并合并", "code_write"),
    ("这是为什么\n[root@sandbox4v]# npm install -g openclaw@latest\nchanged 1 package", "shell_install_deploy"),
    ("帮我生成北京春节七日游旅游攻略 ppt，商务风，10 页", "content_generation"),
    ("翻译为简体中文：Onboarding + skills — wizard-driven setup", "translate_rewrite"),
    ("openclaw 的 skill 系统是什么原理", "concept_qa"),
    ("你好", "chitchat_meta"),
    ("打开桌面的谷歌浏览器", "web_browse_search"),
    ("[cron:abc 10 分钟后] 发 iMessage 给妈妈，问她回家没", "automation_integration"),
    ("下载目录有个最新的模型消费文件，给我看看哪个模型请求次数最多", "data_file_analysis"),
    ("我需要你理解这个项目的配置是如何写的，也就是 .openclaw/openclaw.json", "code_explain"),
    ("把 src/foo.py 里的同步调用全部改成异步", "code_edit_debug"),
)


def _build_messages(query: str) -> list[dict[str, str]]:
    """Build the message list with system prompt and few-shot examples."""
    msgs: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for q, lab in FEW_SHOTS:
        msgs.append({"role": "user", "content": q})
        msgs.append({"role": "assistant", "content": lab})
    msgs.append({"role": "user", "content": query})
    return msgs


def _truncate(q: str, max_chars: int = 800) -> str:
    """Truncate a query, keeping head + tail for context."""
    q = q or ""
    if len(q) <= max_chars:
        return q
    head = q[: max_chars - 200]
    tail = q[-200:]
    return f"{head}\n…<{len(q) - max_chars} chars elided>…\n{tail}"


async def classify_one(
    client: httpx.AsyncClient,
    port: int,
    query: str,
    *,
    model: str = "qwen2.5-7b-instruct",
    timeout_s: float = 30.0,
) -> tuple[str | None, str | None]:
    """Classify a single query. Return (label, error). Exactly one is None."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": _build_messages(query),
        "max_tokens": 8,
        "temperature": 0.0,
        "guided_choice": list(LABELS),
    }
    try:
        r = await client.post(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            json=payload,
            timeout=timeout_s,
        )
        r.raise_for_status()
        data = r.json()
        content = (data["choices"][0]["message"].get("content") or "").strip()
        if content in LABELS:
            return content, None
        # vLLM guided_choice should make this impossible, but be defensive
        return None, f"unexpected_label:{content[:40]}"
    except Exception as e:
        return None, f"{type(e).__name__}:{str(e)[:80]}"
