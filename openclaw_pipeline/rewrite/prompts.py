"""Prompt templates for case rewriting.

Two intensity levels per the project's "轻 + 部分中" decision:
- "light": paraphrase the wording + rename entities (people, file paths,
  library/framework names that are not essential to the task).
- "medium": light + perturb numeric parameters / dataset names / inputs
  that are not load-bearing for the task semantics.

The rewriter must preserve task intent and answerability. It must NOT
invent facts, change the user's actual goal, or remove constraints.

The model returns a JSON object inside a ```json fence so we can parse
robustly across different providers' free-form output styles.
"""
from __future__ import annotations

LIGHT_RULES_ZH = """\
1. **改写**：用不同的句式和措辞重新表述任务，保持原意 100% 不变。
2. **重命名**（若出现）：人名 → 同等性别/角色的随机中文/英文名；
   私人文件/目录路径 → 风格相近的替换路径；
   私有项目/模块/品牌名 → 同领域的虚构名（不要改公开的库/框架/语言/标准/协议名，例如 PyTorch、Linux、HTTP、Python）。
3. **保留不动**：技术名词、库名、API 名、错误信息、代码片段、专业术语、数字常量（除非属于显然可替换的样例参数）。
4. **不许**：增加任务里没有的约束、回答用户的问题、解释思路、改变语言（中文输入仍输出中文，英文输入仍输出英文）。
"""

MEDIUM_EXTRA_RULES_ZH = """\
5. **轻度参数扰动**：示例中的非语义关键参数可替换为同量级的不同值（端口号、阈值、文件名后缀、配置项默认值等）。
   例如 `port: 8080` → `port: 9090`，`top_k=5` → `top_k=8`。**禁止**改动公认的语义性常量（HTTP 200、FP16 / FP32、Pi、e 之类）。
6. 输入数据（CSV 字段名、URL 参数、变量名）可适度替换为同义但不同字面的表达。
"""

LIGHT_RULES_EN = """\
1. **Paraphrase**: rewrite the wording with different phrasing and sentence structure; keep the original task intent 100% unchanged.
2. **Rename** (if present): personal names → equally plausible random names; personal file/directory paths → similar but different paths; private project/module/brand names → fictional names from the same domain. **Do NOT** rename public libraries/frameworks/languages/standards/protocols (e.g. PyTorch, Linux, HTTP, Python).
3. **Keep verbatim**: technical terms, library names, API names, error messages, code snippets, jargon, numeric constants (unless clearly an example parameter that can be replaced).
4. **Do NOT**: add constraints not present in the original; answer the question; explain your reasoning; switch languages.
"""

MEDIUM_EXTRA_RULES_EN = """\
5. **Light parameter perturbation**: replace non-semantic example values with equivalent-magnitude alternatives (port numbers, thresholds, file extensions, config defaults). E.g. `port: 8080` → `port: 9090`, `top_k=5` → `top_k=8`. **Do NOT** alter semantically meaningful constants (HTTP 200, FP16/FP32, Pi, e, etc.).
6. Input data (CSV column names, URL params, variable names) may be substituted with synonymous but distinct expressions.
"""

OUTPUT_SPEC_ZH = """\
请仅以下面格式返回（用 ```json 围起来），不要在 JSON 之外加任何说明：

```json
{
  "rewritten": "<改写后的任务描述>",
  "rename_log": [["原词1", "替换词1"], ["原词2", "替换词2"]],
  "param_log":  [["原参数=原值", "新参数=新值"]],
  "preserved_terms": ["保留不动的关键术语1", "..."],
  "notes": "（可选）一句话说明改写策略"
}
```

如果某个字段无内容，写空数组或空字符串。
"""

OUTPUT_SPEC_EN = """\
Return ONLY the JSON object below, wrapped in a ```json fence. No prose outside the JSON.

```json
{
  "rewritten": "<rewritten task statement>",
  "rename_log": [["orig1", "replacement1"], ["orig2", "replacement2"]],
  "param_log":  [["orig_param=orig_val", "new_param=new_val"]],
  "preserved_terms": ["term1 kept verbatim", "..."],
  "notes": "(optional) one-line strategy note"
}
```

Use empty arrays / empty strings if a field has no content.
"""


def build_prompt(text: str, *, intensity: str = "light", lang: str = "zh") -> tuple[str, str]:
    """Return (system_prompt, user_prompt) for one rewrite call."""
    if intensity not in ("light", "medium"):
        raise ValueError(f"intensity must be 'light' or 'medium', got {intensity!r}")
    if lang not in ("zh", "en"):
        # treat 'other' as English by default
        lang = "en"

    if lang == "zh":
        rules = LIGHT_RULES_ZH
        if intensity == "medium":
            rules = rules + "\n" + MEDIUM_EXTRA_RULES_ZH
        sys_p = (
            "你是一个评测数据集构建助手。你的任务是把真实的用户提问改写成抗污染的等价版本，"
            "用于评测大模型——既要保留原任务的语义和可解性，又要让字面表述与原始用户输入显著不同。\n\n"
            "改写规则：\n" + rules + "\n" + OUTPUT_SPEC_ZH
        )
        user_p = "请改写下面这条用户提问：\n\n<<<原始提问开始>>>\n" + text + "\n<<<原始提问结束>>>"
    else:
        rules = LIGHT_RULES_EN
        if intensity == "medium":
            rules = rules + "\n" + MEDIUM_EXTRA_RULES_EN
        sys_p = (
            "You are a benchmark-construction assistant. Your job is to rewrite a real user query "
            "into a contamination-resistant paraphrase used to evaluate LLMs. The rewrite must "
            "preserve the original task's semantics and answerability while looking lexically different.\n\n"
            "Rules:\n" + rules + "\n" + OUTPUT_SPEC_EN
        )
        user_p = "Rewrite the following user query:\n\n<<<ORIGINAL BEGIN>>>\n" + text + "\n<<<ORIGINAL END>>>"
    return sys_p, user_p
