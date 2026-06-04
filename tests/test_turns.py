"""Tests for the framework injection detection and wrapper stripping."""
import pytest

from openclaw_pipeline.extract.turns import (
    is_framework_injection,
    strip_wrappers,
    real_user_turns,
    first_real_user_query,
)


class TestStripWrappers:
    def test_plain_text_unchanged(self):
        assert strip_wrappers("帮我修复这个 bug") == "帮我修复这个 bug"

    def test_strips_sender_block(self):
        text = 'Sender (untrusted metadata): ```json {"name": "test"}```\n帮我看看代码'
        assert strip_wrappers(text) == "帮我看看代码"

    def test_strips_timestamp(self):
        text = "[Sat 2026-03-14 19:55 GMT+8] 帮我查一下日志"
        assert strip_wrappers(text) == "帮我查一下日志"

    def test_strips_system_reminder(self):
        text = "<system-reminder>some internal stuff</system-reminder> 真正的问题"
        assert strip_wrappers(text) == "真正的问题"

    def test_strips_message_id_suffix(self):
        text = "帮我修改代码 [message_id: abc-123-def]"
        assert strip_wrappers(text) == "帮我修改代码"

    def test_strips_ide_block(self):
        text = "<ide_opened_file>src/main.py</ide_opened_file> 这个文件有bug"
        assert strip_wrappers(text) == "这个文件有bug"

    def test_idempotent(self):
        text = "[Mon 2026-01-01 10:00 GMT+8] hello"
        result = strip_wrappers(text)
        assert strip_wrappers(result) == result

    def test_nested_wrappers(self):
        text = (
            'Sender (untrusted metadata): ```json {"x":1}```\n'
            "[Mon 2026-01-01 10:00 GMT+8] 问题"
        )
        assert strip_wrappers(text) == "问题"


class TestIsFrameworkInjection:
    def test_real_query_passes(self):
        assert not is_framework_injection("帮我修复 src/parser.py 的 bug")
        assert not is_framework_injection("search for recent papers on LLM agents")

    def test_empty_is_framework(self):
        assert is_framework_injection("")
        assert is_framework_injection("   ")

    def test_session_lifecycle(self):
        assert is_framework_injection("A new session was started via /new or /reset")
        assert is_framework_injection(
            "The conversation history before this point was compacted into the following summary"
        )

    def test_subagent_context(self):
        assert is_framework_injection("[Subagent Context] you are a helper")
        assert is_framework_injection("你是 OpenClaw 的记忆管理助手")

    def test_cron_scheduler(self):
        assert is_framework_injection("System: [2026-03-14 10:00] 提醒做日报")
        assert is_framework_injection("[cron:abc] time to check")

    def test_memory_compaction(self):
        assert is_framework_injection("Pre-compaction memory flush")
        assert is_framework_injection("<relevant-memories>some memories</relevant-memories>")

    def test_benchmark_harness(self):
        assert is_framework_injection("工作目录：/tmp/oc-bench-123/sandbox")

    def test_chinese_internal_roles(self):
        assert is_framework_injection('你是一个「对话历史轮次选择器」')
        assert is_framework_injection('你是一个"意图提取助手"')


class TestRealUserTurns:
    def test_extracts_real_turns(self):
        messages = [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "A new session was started via /new or /reset"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "帮我修复 bug"},
        ]
        turns = list(real_user_turns(messages))
        assert len(turns) == 1
        assert turns[0][0] == 3  # index
        assert turns[0][1] == "帮我修复 bug"

    def test_first_real_user_query(self):
        messages = [
            {"role": "user", "content": "[Subagent Context] internal"},
            {"role": "user", "content": "帮我写个脚本"},
        ]
        assert first_real_user_query(messages) == "帮我写个脚本"

    def test_no_real_turns(self):
        messages = [
            {"role": "user", "content": "A new session was started via /new or /reset"},
        ]
        assert first_real_user_query(messages) is None
