"""Tests for HQ predicate and secret detection."""
import pytest

from openclaw_pipeline.filter.hq_predicate import hq_ok
from openclaw_pipeline.filter.secret_detector import is_sampleworthy


class TestHqOk:
    def test_normal_query_passes(self):
        ok, _ = hq_ok("帮我把 src/utils.py 里的同步调用全部改成异步")
        assert ok

    def test_too_short_rejected(self):
        ok, reason = hq_ok("ok")
        assert not ok
        assert reason == "too_short"

    def test_too_long_rejected(self):
        ok, reason = hq_ok("x" * 2500)
        assert not ok
        assert reason == "too_long"

    def test_continuation_opener_rejected(self):
        ok, reason = hq_ok("继续上面的工作，把剩下的也改了")
        assert not ok
        assert reason == "continuation_opener"

    def test_meta_command_rejected(self):
        ok, reason = hq_ok("切换到 opus 模型")
        assert not ok
        assert reason == "meta_only"

    def test_greeting_only_rejected(self):
        ok, reason = hq_ok("你好")
        assert not ok
        assert reason == "too_short"  # caught by length first

    def test_no_intent_signal_rejected(self):
        ok, reason = hq_ok("这个东西不太行啊感觉不是很好用呢说实话")
        assert not ok
        assert reason == "no_intent_signal"

    def test_question_mark_is_intent(self):
        ok, _ = hq_ok("这个函数的返回值类型是什么？能帮我看看吗")
        assert ok

    def test_path_marker_is_intent(self):
        ok, _ = hq_ok("看看 /home/user/project/config.yaml 这个配置文件")
        assert ok


class TestIsSampleworthy:
    def test_normal_query_passes(self):
        ok, _ = is_sampleworthy("帮我修改 src/main.py 的代码逻辑")
        assert ok

    def test_secret_rejected(self):
        ok, reason = is_sampleworthy("我的 api_key 是 sk-abc123，帮我配置一下")
        assert not ok
        assert reason == "secret"

    def test_low_value_rejected(self):
        ok, reason = is_sampleworthy("你好")
        assert not ok
        assert reason == "low_value"

    def test_framework_leak_rejected(self):
        ok, reason = is_sampleworthy("在 /tmp/oc-bench-42/sandbox 中执行任务")
        assert not ok
        assert reason == "low_value"

    def test_discord_token_rejected(self):
        ok, reason = is_sampleworthy(
            "我的 token 是 ***************************"
        )
        assert not ok
        assert reason == "secret"
