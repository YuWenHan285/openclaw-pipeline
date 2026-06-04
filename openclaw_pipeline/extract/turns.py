"""Identify real user queries inside an OpenClaw conversation.

OpenClaw injects framework text as `role: user` turns. The first user
turn in particular is almost never the user's actual question — it's
session-startup boilerplate, a `<system-reminder>`, or a conversation
compaction summary. This module walks a `messages` array and yields
the turns that look like real user input, with their wrappers stripped.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

# Wrapper #1: "Sender (untrusted metadata): ```json {...}```"
_SENDER_BLOCK = re.compile(
    r"^\s*Sender \(untrusted metadata\):\s*```json\s*\{.*?\}\s*```\s*",
    re.S,
)
# Wrapper #2: "Conversation info (untrusted metadata): ```json {...}```"
_CONV_INFO_BLOCK = re.compile(
    r"^\s*Conversation info \(untrusted metadata\):\s*```json\s*\{.*?\}\s*```\s*",
    re.S,
)
# Leading timestamp like "[Sat 2026-03-14 19:55 GMT+8]" or "[Sat 2026-03-14 19:55:01 GMT+8]"
_LEADING_TS = re.compile(
    r"^\s*\[(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat)\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?\s+GMT[+\-]\d{1,2}\]\s*",
)
# Anywhere-leading <system-reminder> ... </system-reminder>
_SYSTEM_REMINDER_LEAD = re.compile(
    r"^\s*<system-reminder>.*?</system-reminder>\s*", re.S
)
# Some serialized tool outputs leak a literal backslash-n + quote before
# a system-reminder closing tag: "\\n\"\n</system-reminder>".
_ESCAPED_SYSTEM_REMINDER_LEAD = re.compile(
    r'^\\n"\s*</system-reminder>\s*(?:<system-reminder>.*?</system-reminder>\s*)?',
    re.S,
)
# iMessage relay prefix: "[iMessage <email> +<N>s 2026-02-02 10:41 GMT+8]"
_IMESSAGE_PREFIX = re.compile(
    r"^\s*\[iMessage\s+\S+\s+\+\d+s\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?\s+GMT[+\-]\d{1,2}\]\s*",
)
# Trailing "[message_id: <uuid>]" tag (or "[message...id: ...]")
_MESSAGE_ID_SUFFIX = re.compile(r"\s*\[message[^\]]*\]\s*$", re.I)
# Anywhere-leading <ide_opened_file>...</ide_opened_file> or <environment_details>...</...>
_IDE_BLOCK = re.compile(r"^\s*<ide_opened_file>.*?</ide_opened_file>\s*", re.S)
_ENV_BLOCK = re.compile(r"^\s*<environment_details>.*?</environment_details>\s*", re.S)
# <ide_selection>...</ide_selection> — IDE-selected-line context; same shape as
# _IDE_BLOCK but a different tag.
_IDE_SELECTION_BLOCK = re.compile(
    r"^\s*<ide_selection>.*?</ide_selection>\s*", re.S
)
# Telegram audio relay: "[Audio] User text: [Telegram <handle> +<N>s <ts>] <media:audio> Transcript: <text>"
# We strip just the leading metadata so the actual transcript survives as the user's content.
_TG_AUDIO_PREFIX = re.compile(
    r"^\s*\[Audio\]\s+User text:\s+\[Telegram[^\]]+\]\s+<media:audio>\s+Transcript:\s*",
)

# Substrings that, if present at the *start* of the stripped content,
# mark the turn as framework-injected (not a real user query).
_FRAMEWORK_PREFIXES = (
    # session lifecycle
    "A new session was started via /new or /reset",
    "Execute your Session Startup sequence now",
    "The conversation history before this point was compacted into the following summary",
    "This session is being continued from a previous conversation",
    "(session bootstrap)",
    "<conversation_summary>",
    "[system-reminder",
    "</system-reminder>",
    "(system message)",
    "I'll continue this conversation",
    # OpenClaw heartbeat / TODO continuation injections
    "Read HEARTBEAT.md if it exists",
    "[SYSTEM DIRECTIVE:",
    "[SYSTEM REMINDER:",
    "[Queued messages while agent was busy]",
    "Attached image(s) from tool result:",
    # Cron / scheduler reminders the user set up. The text varies but
    # all start with `System: [<ts>]` after wrapper-strip.
    "System: [",
    "[cron:",
    # IDE / harness context dumps
    "<ide_opened_file>",
    "<environment_details>",
    "<workspace_context>",
    # OpenClaw internal sub-agent / orchestration system prompts that
    # are sent as role=user to the underlying Claude model. These are
    # not user queries — they're OpenClaw machinery.
    "你是 OpenClaw 的",
    "你是OpenClaw的",
    "You are OpenClaw's",
    "You are the OpenClaw ",
    "[Subagent Context]",
    "[Subagent context]",
    "[Earlier conversation rounds",
    "[Earlier conversation",
    "Skills routing policy",
    "Skills store policy",
    "<local-command-caveat>",  # Claude Code self-injection that leaked
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "Hello memory agent",
    "Based on this conversation, generate a",
    # Generic Chinese internal-role pattern: the OpenClaw internal
    # prompts overwhelmingly start with "你是一个「" or "你是一个\""
    # naming a role like "对话历史轮次选择器", "意图与关键词提取助手", etc.
    "你是一个「",
    "你是一个“",  # left curly double quote “
    "你是一个\"",  # straight double quote
    "# 意图与关键词提取助手",
    "# 背景：以下是openclaw",
    # Self-targeted security audits running as automated tests
    "You are performing a security audit of the OpenClaw",
    "Security audit of the OpenClaw codebase",
    "You are a security researcher",
    "You are doing a security audit of the OpenClaw",
    "You are conducting a security audit of the OpenClaw",
    "Perform a deep security analysis",
    # Memory / compaction / context machinery
    "Pre-compaction memory flush",
    "OpenClaw runtime context (internal)",
    "<relevant-memories>",
    "You are a Claude-Mem",
    "You are Claude-Mem",
    # Cron / scheduler reminders we missed earlier
    "A scheduled reminder has been triggered",
    "[SYSTEM: You are running as a scheduled cron",
    # Inner-conversation injections and policy/runtime spec dumps
    "<conversation>",
    "<policy_spec>",
    "Web page content: ---",
    "Web page content:\n---",
    "请求详情\n",
    # Stray "</system-reminder>" / "<system-reminder>" residue at start
    # (covered by _SYSTEM_REMINDER_LEAD plus this belt-and-braces match)
    "\\n\" </system-reminder>",
    "\" </system-reminder>",
    # OpenClaw internal scheduled-task / test-suite drivers
    "Write a dream diary entry from these memory fragments",
    "Task name: 0",  # "Task name: 04-meeting-summary", "Task name: 07-session-memory"
    "Task name:",
    "The container has the following file:",
    "Implement the following plan:\n\n# Plan:",
    "你是一个对话历史筛选助手",
    "Wake up, my friend!",
    # Untrusted-context / replayed-conversation injections
    "Chat history since last reply (untrusted",
    "Replied message (untrusted",
    # Leftover prompt-template placeholders
    "{{用户输入}}",
    "{{user_input}}",
    # OpenClaw multi-round controller header
    "【第 1 轮",
    "【第 2 轮",
    "【第 3 轮",
    # OpenClaw memory-agent extractor (sent as role=user)
    "Extract one compact work-memory entry from this session transcript",
    "Extract a compact work-memory entry",
    # OpenClaw search-quality batch-evaluation harness
    "请对以下 ",  # "请对以下 30 个 host 依次做判断"
    "请对下列 ",
    # Daily-digest ingestion tasks (model fed a news dump, asked to summarise)
    "以下是今天搜索到的新闻素材",
    # Synthetic benchmark/task harnesses and OpenClaw skill prompts.
    "# Skill:",
    "任务主题：**访问 bilibili**",
    "任务：自主任务分解与执行",
    "任务名称：",
    "工作目录：",
    "[Startup context loaded by runtime]",
    "[Bootstrap pending]",
    "[SYSTEM: The user has invoked",
    "An async command you ran earlier has completed",
    "An async command the user already approved has completed",
    "Continue where you left off. The previous model attempt failed",
    "Please write a 5-10 word title for the following conversation",
    "You are a documentation analysis expert",
    "You are reviewing whether an implementation matches its spec",
    "You are a summarization agent creating a context checkpoint",
    "Generate an overview document based on the following directory",
    "Summarize the following content in <=200 Chinese characters",
    "Summarize the following conversation history",
    "You are merging one existing memory with one new memory update",
    "You are asked to generate a concise chat title",
    "请完成以下 PPT 文档生成或修改任务",
    "用户问题:我的个人基础信息如下",
    "你是一名资深反钓鱼邮件分析专家",
    "你是一个专业的信息提取助手",
    "🎬 漫剧画师已上线",
    "🎬 漫剧导演已上线",
    "🎬 漫剧编剧已上线",
    "<ide_selection>",
    "深入分析所有的模块功能，使用explore/task",
    # Offline benchmark / sandbox replay cases. They are useful for
    # testing agents, but they are not organic OpenClaw user demand.
    "<角色>\n你是一个“任务规划器",
    "<task>",
    "[analyze-mode]",
    "Round 1 of 2:",
    "Write long content to memory/",
    "Command:",
    "GatewayRestart:",
    "Caveat: The messages below were generated",
    "Search the openclaw source code at /Users/",
    "Search the codebase under /Users/",
    "Search for recent AI agent news using tavily-search",
    "工作目录是 `/Users/wangzhengyang/clawsbenchv2-5/data/test/sandbox/",
    "请阅读工作区 **`/Users/wangzhengyang/clawsbenchv2-5/data/test/sandbox/",
    "你在模拟邮箱环境中处理 **`/Users/wangzhengyang/clawsbenchv2-5/data/test/sandbox/",
    "你在办公目录 **`/Users/wangzhengyang/clawsbenchv2-5/data/test/sandbox/",
    "[media attached:",
    "<子agent的执行记忆>",
    "你现在是一位世界顶尖的智能体组装专家",
    "## **【角色定义】**",
    "## Directory Structure",
    # Runtime / heartbeat / multi-agent chatter that gets injected as role=user
    # but is never an organic query (found by qualitative pass over the
    # 2026-05-19 100-turn raw sample).
    "Agent-to-agent announce step.",
    "Status check - are you there?",
    "It seems that you have not completed the task.",
    "请选择工具调用或者回答用户问题。",
    "[search-mode]",
    "Base directory for this skill:",
    "<teammate-message teammate_id=",
    "[Request interrupted by user]",
    "Review the conversation above and consider saving or updating a skill",
    "[CONTEXT COMPACTION]",
    "Container files:\n\n- /workspace/fixtures/",
)

_FRAMEWORK_SUBSTRINGS = (
    # Offline benchmark harness paths frequently appear after natural-ish
    # lead-in words ("在 ...", "Read ..."), so prefix matching misses them.
    "clawsbenchv2",
    "/data/test/sandbox/oc-bench",
    "/data/sandbox/oc-bench",
    "/tmp/oc-bench",
    "oc-bench-",
    "模拟邮箱环境",
    "任务主题：查询 GitHub 仓库 Star 数",
    "任务主题：**查询 GitHub 仓库 Star 数**",
    "<available-deferred-tools>",
    "<observed_from_primary_session>",
    "<previous-summary>",
    "<transcript>",
    "[Memory Context]",
    "sourceSession=agent:",
    "previous turn was interrupted by a gateway reload",
    "previous model attempt failed or timed out",
)


def _content_to_text(content: Any) -> str:
    """Flatten Anthropic-style message content (list of segments) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for seg in content:
            if isinstance(seg, dict):
                t = seg.get("text")
                if isinstance(t, str):
                    out.append(t)
        return "\n".join(out)
    return ""


def strip_wrappers(text: str) -> str:
    """Remove OpenClaw's metadata/timestamp wrappers from a user turn.

    Idempotent: applies all known prefix/suffix scrubbers until the
    text stops changing, then trims whitespace.
    """
    prev = None
    cur = text
    while prev != cur:
        prev = cur
        cur = _SENDER_BLOCK.sub("", cur)
        cur = _CONV_INFO_BLOCK.sub("", cur)
        cur = _ESCAPED_SYSTEM_REMINDER_LEAD.sub("", cur)
        cur = _SYSTEM_REMINDER_LEAD.sub("", cur)
        cur = _IDE_BLOCK.sub("", cur)
        cur = _IDE_SELECTION_BLOCK.sub("", cur)
        cur = _ENV_BLOCK.sub("", cur)
        cur = _LEADING_TS.sub("", cur)
        cur = _IMESSAGE_PREFIX.sub("", cur)
        cur = _TG_AUDIO_PREFIX.sub("", cur)
        cur = _MESSAGE_ID_SUFFIX.sub("", cur)
    return cur.strip()


def is_framework_injection(stripped: str) -> bool:
    """Heuristic: does this stripped user turn look like framework text, not a real query?"""
    if not stripped:
        return True
    head = stripped.lstrip()
    return any(head.startswith(p) for p in _FRAMEWORK_PREFIXES) or any(
        s in head for s in _FRAMEWORK_SUBSTRINGS
    )


def real_user_turns(messages: list[dict]) -> Iterator[tuple[int, str]]:
    """Yield (turn_index, stripped_text) for every user turn that looks real.

    Caller can decide whether to pick the first, last, or all of them.
    """
    for i, m in enumerate(messages):
        if m.get("role") != "user":
            continue
        text = _content_to_text(m.get("content"))
        stripped = strip_wrappers(text)
        if is_framework_injection(stripped):
            continue
        yield i, stripped


def first_real_user_query(messages: list[dict]) -> str | None:
    """Convenience: the first user turn that survives wrapper-stripping + framework filter."""
    for _, t in real_user_turns(messages):
        return t
    return None
