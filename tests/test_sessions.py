"""Tests for session folding logic."""
from openclaw_pipeline.extract.sessions import (
    conversation_prefix_hash,
    SessionFolder,
)


class TestConversationPrefixHash:
    def test_same_prefix_same_hash(self):
        msgs = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "help me"},
        ]
        h1 = conversation_prefix_hash(msgs, n=3)
        h2 = conversation_prefix_hash(msgs, n=3)
        assert h1 == h2

    def test_different_content_different_hash(self):
        msgs1 = [{"role": "user", "content": "hello"}]
        msgs2 = [{"role": "user", "content": "goodbye"}]
        assert conversation_prefix_hash(msgs1) != conversation_prefix_hash(msgs2)

    def test_skips_tool_role(self):
        msgs_with_tool = [
            {"role": "user", "content": "query"},
            {"role": "tool", "content": "tool result"},
            {"role": "assistant", "content": "answer"},
        ]
        msgs_without_tool = [
            {"role": "user", "content": "query"},
            {"role": "assistant", "content": "answer"},
        ]
        assert conversation_prefix_hash(msgs_with_tool, n=2) == conversation_prefix_hash(
            msgs_without_tool, n=2
        )

    def test_whitespace_normalized(self):
        msgs1 = [{"role": "user", "content": "hello  world"}]
        msgs2 = [{"role": "user", "content": "hello world"}]
        assert conversation_prefix_hash(msgs1) == conversation_prefix_hash(msgs2)

    def test_longer_messages_same_prefix(self):
        base = [
            {"role": "user", "content": "turn 1"},
            {"role": "assistant", "content": "resp 1"},
        ]
        extended = base + [
            {"role": "user", "content": "turn 2"},
            {"role": "assistant", "content": "resp 2"},
        ]
        assert conversation_prefix_hash(base, n=2) == conversation_prefix_hash(extended, n=2)


class TestSessionFolder:
    def test_keeps_longest(self):
        folder = SessionFolder(n_prefix_turns=2)
        short_rec = {
            "model_params": {
                "messages": [{"role": "user", "content": "hi"}]
            }
        }
        long_rec = {
            "model_params": {
                "messages": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello"},
                    {"role": "user", "content": "help"},
                ]
            }
        }
        folder.add(short_rec)
        folder.add(long_rec)
        assert len(folder) == 1
        _, best = next(iter(folder.items()))
        assert len(best["model_params"]["messages"]) == 3

    def test_different_sessions_separate(self):
        folder = SessionFolder(n_prefix_turns=2)
        rec1 = {"model_params": {"messages": [{"role": "user", "content": "task A"}]}}
        rec2 = {"model_params": {"messages": [{"role": "user", "content": "task B"}]}}
        folder.add(rec1)
        folder.add(rec2)
        assert len(folder) == 2
