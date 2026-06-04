"""Tests for agentic task classification."""
from openclaw_pipeline.classify.agentic import classify_task, TaskRoute


class TestClassifyTask:
    def test_empty_is_llm_only(self):
        result = classify_task("")
        assert result.kind == "llm_only"

    def test_file_edit_is_agentic(self):
        result = classify_task("帮我修改 src/main.py 里的 bug")
        assert result.kind == "agentic"
        assert "file_or_workspace" in result.tags

    def test_shell_command_is_agentic(self):
        result = classify_task("运行 docker compose up 启动服务")
        assert result.kind == "agentic"
        assert "shell_or_runtime" in result.tags

    def test_conceptual_qa_is_llm_only(self):
        result = classify_task("什么是 transformer 的注意力机制")
        assert result.kind == "llm_only"

    def test_translation_is_llm_only(self):
        result = classify_task("翻译为英文：今天天气很好")
        assert result.kind == "llm_only"

    def test_search_with_action_is_agentic(self):
        result = classify_task("帮我搜索一下最近的 AI agent 论文")
        assert result.kind == "agentic"
        assert "browser_or_search" in result.tags

    def test_tool_skill_is_agentic(self):
        result = classify_task("调用 pc-performance-master 技能检查系统性能")
        assert result.kind == "agentic"
        assert "tool_or_skill" in result.tags

    def test_file_analysis_is_agentic(self):
        result = classify_task("看看下载目录里的 data.csv 有多少行")
        assert result.kind == "agentic"

    def test_install_is_agentic(self):
        result = classify_task("install numpy and pandas")
        assert result.kind == "agentic"

    def test_summarize_without_runtime_is_llm_only(self):
        result = classify_task("总结一下这段文字的要点")
        assert result.kind == "llm_only"
