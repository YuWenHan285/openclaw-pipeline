"""Fine-grained task classification for the 110k-session corpus.

Uses the 4 local Qwen2.5-7B-Instruct vLLM servers (ports 8000-8003 on
127.0.0.1, started for the kv-reuse project). Each call is constrained
with vLLM's `guided_choice` so the model can ONLY emit one of the 12
pinned labels — no parsing needed.

Async, round-robin across the 4 ports, resumable by case_id.

Usage:
    uv run python scripts/03_classify_tasks.py \\
        --corpus data/corpus/2026-05-09_real_queries.jsonl \\
        --out    data/corpus/2026-05-09_qwen_labels.jsonl \\
        --concurrency 80

    # smoke 200 first
    uv run python scripts/03_classify_tasks.py \\
        --corpus data/corpus/2026-05-09_real_queries.jsonl \\
        --out    /tmp/_qwen_smoke.jsonl \\
        --limit 200 --concurrency 32
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx


PORTS = (8000, 8001, 8002, 8003)
MODEL = "qwen2.5-7b-instruct"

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


def _stable_case_id(q: str) -> str:
    norm = " ".join((q or "").split()).lower()
    return hashlib.blake2b(norm.encode("utf-8"), digest_size=8).hexdigest()


def _build_messages(query: str) -> list[dict]:
    msgs: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for q, lab in FEW_SHOTS:
        msgs.append({"role": "user", "content": q})
        msgs.append({"role": "assistant", "content": lab})
    msgs.append({"role": "user", "content": query})
    return msgs


def _truncate(q: str, max_chars: int) -> str:
    q = q or ""
    if len(q) <= max_chars:
        return q
    # keep head + tail — the wrapper prefix is often the most informative
    head = q[: max_chars - 200]
    tail = q[-200:]
    return f"{head}\n…<{len(q) - max_chars} chars elided>…\n{tail}"


async def classify_one(
    client: httpx.AsyncClient,
    port: int,
    query: str,
    *,
    timeout_s: float = 30.0,
) -> tuple[str | None, str | None]:
    """Return (label, error). Exactly one is None."""
    payload = {
        "model": MODEL,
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


async def main_async(args) -> None:
    out_path: Path = args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Resume set
    seen: set[str] = set()
    if out_path.exists():
        with out_path.open() as f:
            for line in f:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("label") and r.get("case_id"):
                    seen.add(r["case_id"])
    print(f"resume: {len(seen)} case_ids already labeled", file=sys.stderr)

    pending: list[dict] = []
    with args.corpus.open() as f:
        for line in f:
            r = json.loads(line)
            cid = _stable_case_id(r.get("first_user_query") or "")
            if cid in seen:
                continue
            r["__case_id"] = cid
            pending.append(r)
            if args.limit and len(pending) >= args.limit:
                break

    print(f"to classify: {len(pending)}", file=sys.stderr)
    if not pending:
        return

    sem = asyncio.Semaphore(args.concurrency)
    sink = out_path.open("a", encoding="utf-8")
    sink_lock = asyncio.Lock()

    t0 = time.perf_counter()
    done = 0
    n_err = 0
    counter_lock = asyncio.Lock()

    # round-robin port assignment via a shared counter
    rr = {"i": 0}

    async with httpx.AsyncClient() as client:
        async def worker(row: dict):
            nonlocal done, n_err
            async with sem:
                async with counter_lock:
                    port = PORTS[rr["i"] % len(PORTS)]
                    rr["i"] += 1
                query = _truncate(row["first_user_query"], args.max_chars)
                label, err = await classify_one(client, port, query)
                out_row = {
                    "case_id": row["__case_id"],
                    "sid": row.get("sid"),
                    "lang": row.get("lang"),
                    "qlen": row.get("qlen"),
                    "time": row.get("time"),
                    "label": label,
                    "error": err,
                    "port": port,
                }
                async with sink_lock:
                    sink.write(json.dumps(out_row, ensure_ascii=False) + "\n")
                    sink.flush()
                    done += 1
                    if err:
                        n_err += 1
                    if done % args.progress_every == 0 or done == len(pending):
                        elapsed = time.perf_counter() - t0
                        rate = done / elapsed if elapsed else 0
                        eta = (len(pending) - done) / rate if rate else 0
                        print(
                            f"  {done}/{len(pending)}  err={n_err}  "
                            f"rate={rate:.1f}/s  eta={eta/60:.1f} min",
                            file=sys.stderr,
                        )

        await asyncio.gather(*(worker(r) for r in pending))

    sink.close()
    print(
        f"done: {done} written, {n_err} errors, {(time.perf_counter()-t0)/60:.1f} min",
        file=sys.stderr,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--concurrency", type=int, default=80)
    ap.add_argument("--max-chars", type=int, default=800,
                    help="truncate first_user_query to this many chars")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--progress-every", type=int, default=200)
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
